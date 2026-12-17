"""后台选步会话：POST /sessions 可选 step_ids 的协议、错误与兼容测试。

全部使用真实 JobManager 与假会话执行器，不连接仪器、不启动服务。
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from queue import Empty
from threading import Barrier, Event
from time import monotonic, sleep
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from test_support import scaled_timeout
from lab_workflows.common import ProgressEvent, WorkflowCancelled
from lab_workflows.workflow_stages import Stage, bind_rules, initial_states, stages_definition

from .job_ledger import INTERRUPTED_MESSAGE, JobLedger
from .jobs import JobManager
from .workflow_sessions import WorkflowSessionService, XYSession, create_router

BASE = "/api/experiments/fake-background"
ACQUISITION = (
    Stage("A01", "准备", "启动", ()),
    Stage("A02", "采集", "采集", ("A01",)),
    Stage("A03", "复核", "采集", ("A02",)),
    Stage("A04", "安全结束", "结束", ()),
)
ANALYSIS = (Stage("B01", "分析", "分析", ()),)
_, _, _, VALIDATE_SELECTION = bind_rules("A04")
FLOW = stages_definition(
    ACQUISITION, ANALYSIS, run_step_id="A02", finish_id="A04", diagram_url="/diagram",
)
TERMINAL = ("completed", "failed", "cancelled")


def wait_until(predicate, timeout=10.0):
    deadline = monotonic() + scaled_timeout(timeout)
    while monotonic() < deadline:
        if predicate():
            return
        sleep(0.01)
    raise AssertionError("等待条件超时")


class FakeStages:
    ACQUISITION = ACQUISITION
    ANALYSIS = ANALYSIS

    @staticmethod
    def validate_selection(stages, states, selected):
        return VALIDATE_SELECTION(stages, states, selected)

    @staticmethod
    def definition():
        return deepcopy(FLOW)


class FakeParams:
    def __init__(self, values=None):
        self.values = dict(values or {})

    def to_external(self):
        return dict(self.values)

    @classmethod
    def from_external(cls, values):
        return cls(values)


class FakeSessionContext:
    def __init__(self, parameters):
        self.parameters = dict(parameters)
        self.parameters.pop("session_id", None)
        self.revision = 0
        self.closed = False
        self.steps = initial_states(ACQUISITION)
        self.safety_shutdown = None
        self.run_id = None
        self.outputs = {}

    def snapshot(self):
        return deepcopy({
            "revision": self.revision,
            "status": "closed" if self.closed else "waiting",
            "parameters": self.parameters,
            "steps": self.steps,
            "current_step": None,
            "run_id": self.run_id,
            "outputs": self.outputs,
            "safety_shutdown": self.safety_shutdown,
        })


class FakeAdapter:
    id = "fake-background"
    data_type = "Fake_Background"
    params_type = FakeParams

    def __init__(self):
        self.mode = "normal"
        self.received = []
        self.initial_publish_entered = Event()
        self.initial_publish_gate = Event()
        self.initial_publish_gate.set()
        self.steps_started = Event()
        self.steps_gate = Event()
        self.steps_gate.set()
        self.finish_count = 0

    def defaults(self):
        return FakeParams()

    def _resolved(self, values):
        return FakeParams(values)

    def release_all(self):
        self.initial_publish_gate.set()
        self.steps_gate.set()

    def _execute(self, module, *, parameters, commands, progress, cancellation):
        ctx = FakeSessionContext(parameters)

        def report(data, *, stage="waiting", message="等待选择下一模块"):
            progress(ProgressEvent(stage, message, data=data))

        def finish_safely():
            ctx.safety_shutdown = {"completed": True}
            ctx.closed = True
            ctx.revision += 1
            ctx.steps["A04"] = {"status": "completed", "error": ""}
            report({"workflow_session": ctx.snapshot()}, stage="finished", message="会话已结束")

        if not self.initial_publish_gate.is_set():
            self.initial_publish_entered.set()
            while not self.initial_publish_gate.wait(0.01):
                if cancellation.cancelled:
                    finish_safely()
                    raise WorkflowCancelled("收到 GUI 安全停止请求")
        if cancellation.cancelled:
            finish_safely()
            raise WorkflowCancelled("收到 GUI 安全停止请求")
        report({"workflow_session": ctx.snapshot()})
        while not ctx.closed:
            if cancellation.cancelled:
                finish_safely()
                raise WorkflowCancelled("收到 GUI 安全停止请求")
            try:
                command = commands.get(timeout=0.01)
            except Empty:
                continue
            if command is None:
                finish_safely()
                # 真实 serve 在读到 EOF 且已收尾时可正常返回。
                return
            self.received.append(deepcopy(command))
            request_id = command.get("request_id")
            if command.get("revision") != ctx.revision:
                report({"command_result": {"request_id": request_id, "error": "会话修订已改变，请刷新后重试"},
                        "workflow_session": ctx.snapshot()})
                continue
            action = command.get("action")
            if action == "steps":
                self.steps_started.set()
                if not self.steps_gate.is_set():
                    while not self.steps_gate.wait(0.01):
                        if cancellation.cancelled:
                            finish_safely()
                            raise WorkflowCancelled("收到 GUI 安全停止请求")
                if cancellation.cancelled:
                    finish_safely()
                    raise WorkflowCancelled("收到 GUI 安全停止请求")
                if self.mode == "steps_protocol_error":
                    report({"command_result": {"request_id": request_id, "error": "模拟步骤错误：质量门槛未通过"},
                            "workflow_session": ctx.snapshot()})
                    continue
                # 与真实 execute 相同：步骤执行中先发布等待快照（无 command_result）。
                report({"workflow_session": ctx.snapshot()})
                ctx.revision += 1
                for step_id in command.get("step_ids") or []:
                    ctx.steps[step_id] = {"status": "completed", "error": ""}
                if self.mode == "incomplete":
                    ctx.steps["A02"]["status"] = "pending"
                if self.mode == "steps_quality_failed":
                    last = (command.get("step_ids") or ["A01"])[-1]
                    ctx.steps[last] = {"status": "quality_failed", "error": "模拟质量失败"}
                report({"command_result": {"request_id": request_id, "error": None},
                        "workflow_session": ctx.snapshot()})
            elif action == "finish":
                self.finish_count += 1
                if self.mode == "finish_rejected":
                    report({"command_result": {"request_id": request_id, "error": "模拟拒绝结束"},
                            "workflow_session": ctx.snapshot()})
                    continue
                ctx.revision += 1
                ctx.safety_shutdown = {"completed": True}
                ctx.closed = True
                ctx.steps["A04"] = {"status": "completed", "error": ""}
                ctx.run_id = "run-auto"
                if self.mode == "shutdown_failed":
                    ctx.safety_shutdown = {"completed": False}
                if self.mode == "missing_receipt":
                    report({"workflow_session": ctx.snapshot()})
                    return
                report({"command_result": {"request_id": request_id, "error": None},
                        "workflow_session": ctx.snapshot()}, stage="finished", message="会话已结束")
            else:
                report({"command_result": {"request_id": request_id, "error": "未知会话命令"},
                        "workflow_session": ctx.snapshot()})


@pytest.fixture
def harness(tmp_path):
    adapter = FakeAdapter()
    manager = JobManager(ledger=JobLedger(tmp_path / "jobs.sqlite3"))
    service = WorkflowSessionService(
        lambda: tmp_path, manager,
        adapter=adapter,
        preflight=lambda params, root: (params,),
        stages=FakeStages,
        analysis_workflow=None,
        session_module="fake_background",
        diagram_file="fake.excalidraw",
    )
    app = FastAPI()
    app.include_router(create_router(service))
    with TestClient(app) as client:
        yield SimpleNamespace(client=client, adapter=adapter, manager=manager, service=service)
    adapter.release_all()
    for job in list(manager.jobs.values()):
        if job.status in ("queued", "running"):
            job.cancellation.cancel()
    service.close_communication()
    wait_until(lambda: all(job.status in TERMINAL for job in list(manager.jobs.values())), 5)


def test_background_session_auto_runs_selected_steps_and_single_finish(harness):
    response = harness.client.post(
        BASE + "/sessions", json={"parameters": {}, "step_ids": ["A01", "A02", "A03"]},
    )
    assert response.status_code == 200, response.text
    payload = response.json()
    XYSession.model_validate(payload)
    session_id, job_id = payload["session_id"], payload["job_id"]

    wait_until(lambda: harness.manager.get(job_id).status in TERMINAL)
    job = harness.manager.get(job_id)
    assert job.status == "completed", job.error
    state = harness.service.get(session_id)
    assert state["status"] == "closed" and state["error"] is None
    assert [item["action"] for item in harness.adapter.received] == ["steps", "finish"]
    steps_command, finish_command = harness.adapter.received
    assert steps_command["revision"] == 0
    assert steps_command["step_ids"] == ["A01", "A02", "A03"]
    assert finish_command["revision"] == 1
    assert harness.adapter.finish_count == 1
    assert all(state["steps"][step]["status"] == "completed" for step in ("A01", "A02", "A03", "A04"))
    assert state["safety_shutdown"]["completed"] is True
    wait_until(lambda: not harness.manager.hardware_lock.locked())


def test_background_session_rejects_external_commands(harness):
    harness.adapter.steps_gate.clear()
    response = harness.client.post(
        BASE + "/sessions", json={"parameters": {}, "step_ids": ["A01", "A02"]},
    )
    assert response.status_code == 200, response.text
    session_id, job_id = response.json()["session_id"], response.json()["job_id"]
    assert harness.adapter.steps_started.wait(scaled_timeout(5))

    rejected = [
        ("post", f"{BASE}/sessions/{session_id}/steps", {"revision": 0, "step_ids": ["A01"]}),
        ("post", f"{BASE}/sessions/{session_id}/finish", {"revision": 0}),
        ("patch", f"{BASE}/sessions/{session_id}/parameters", {"revision": 0, "parameters": {}}),
    ]
    for method, path, body in rejected:
        result = getattr(harness.client, method)(path, json=body)
        assert result.status_code == 409, result.text
        assert result.headers.get("X-Error-Code") == "session_auto"
    assert [item["action"] for item in harness.adapter.received] == ["steps"]

    harness.adapter.steps_gate.set()
    wait_until(lambda: harness.manager.get(job_id).status in TERMINAL)
    assert harness.manager.get(job_id).status == "completed"
    assert [item["action"] for item in harness.adapter.received] == ["steps", "finish"]
    state = harness.service.get(session_id)
    result = harness.client.post(f"{BASE}/sessions/{session_id}/finish", json={"revision": state["revision"]})
    assert result.status_code == 409 and result.headers.get("X-Error-Code") == "session_auto"
    wait_until(lambda: not harness.manager.hardware_lock.locked())


def test_background_session_step_error_is_not_cleared_by_successful_finish(harness):
    harness.adapter.mode = "steps_protocol_error"
    response = harness.client.post(
        BASE + "/sessions", json={"parameters": {}, "step_ids": ["A01", "A02"]},
    )
    assert response.status_code == 200, response.text
    session_id, job_id = response.json()["session_id"], response.json()["job_id"]

    wait_until(lambda: harness.manager.get(job_id).status in TERMINAL)
    job = harness.manager.get(job_id)
    state = harness.service.get(session_id)
    assert job.status == "failed"
    assert [item["action"] for item in harness.adapter.received] == ["steps", "finish"]
    assert harness.adapter.received[0]["revision"] == 0
    assert harness.adapter.received[1]["revision"] == 0
    assert harness.adapter.finish_count == 1
    error = "模拟步骤错误：质量门槛未通过"
    assert error in (job.error or "")
    assert error in (state["error"] or "")
    assert state["status"] == "closed"
    assert state["safety_shutdown"]["completed"] is True
    wait_until(lambda: not harness.manager.hardware_lock.locked())


def test_background_session_quality_failed_step_fails_job(harness):
    harness.adapter.mode = "steps_quality_failed"
    response = harness.client.post(
        BASE + "/sessions", json={"parameters": {}, "step_ids": ["A01", "A02"]},
    )
    assert response.status_code == 200, response.text
    session_id, job_id = response.json()["session_id"], response.json()["job_id"]

    wait_until(lambda: harness.manager.get(job_id).status in TERMINAL)
    job = harness.manager.get(job_id)
    state = harness.service.get(session_id)
    assert job.status == "failed"
    assert harness.adapter.finish_count == 1
    assert state["steps"]["A02"]["status"] == "quality_failed"
    assert state["steps"]["A04"]["status"] == "completed"
    assert "自动步骤 A02" in (job.error or "") and "模拟质量失败" in (job.error or "")
    assert "自动步骤 A02" in (state["error"] or "") and "模拟质量失败" in (state["error"] or "")
    assert [item["action"] for item in harness.adapter.received] == ["steps", "finish"]
    wait_until(lambda: not harness.manager.hardware_lock.locked())


def test_background_session_cancel_stops_auto_and_keeps_safe_cleanup(harness):
    harness.adapter.steps_gate.clear()
    response = harness.client.post(
        BASE + "/sessions", json={"parameters": {}, "step_ids": ["A01", "A02"]},
    )
    assert response.status_code == 200, response.text
    session_id, job_id = response.json()["session_id"], response.json()["job_id"]
    assert harness.adapter.steps_started.wait(scaled_timeout(5))

    harness.manager.cancel(job_id)
    wait_until(lambda: harness.manager.get(job_id).status == "cancelled")
    state = harness.service.get(session_id)
    assert [item["action"] for item in harness.adapter.received] == ["steps"]
    assert harness.adapter.finish_count == 0
    assert state["status"] == "closed"
    assert state["safety_shutdown"]["completed"] is True
    wait_until(lambda: not harness.manager.hardware_lock.locked())


def test_background_session_close_communication_prevents_auto_commands(harness):
    harness.adapter.initial_publish_gate.clear()
    response = harness.client.post(
        BASE + "/sessions", json={"parameters": {}, "step_ids": ["A01", "A02"]},
    )
    assert response.status_code == 200, response.text
    session_id, job_id = response.json()["session_id"], response.json()["job_id"]
    assert harness.adapter.initial_publish_entered.wait(scaled_timeout(5))

    harness.service.close_communication()
    harness.adapter.initial_publish_gate.set()
    wait_until(lambda: harness.manager.get(job_id).status in TERMINAL)
    state = harness.service.get(session_id)
    assert harness.manager.get(job_id).status == "failed"
    assert harness.adapter.received == []
    assert state["status"] == "closed"
    assert state["safety_shutdown"]["completed"] is True
    wait_until(lambda: not harness.manager.hardware_lock.locked())


def test_legacy_interactive_session_lists_no_auto_commands(harness):
    response = harness.client.post(BASE + "/sessions", json={"parameters": {}})
    assert response.status_code == 200, response.text
    payload = response.json()
    XYSession.model_validate(payload)
    session_id, job_id = payload["session_id"], payload["job_id"]
    wait_until(lambda: harness.service.get(session_id)["status"] == "waiting")
    assert harness.adapter.received == []
    state = harness.service.get(session_id)
    assert state["pending_request"] is None

    steps = harness.client.post(
        f"{BASE}/sessions/{session_id}/steps",
        json={"revision": 0, "step_ids": ["A01", "A02"]},
    )
    assert steps.status_code == 200, steps.text
    wait_until(lambda: harness.service.get(session_id)["pending_request"] is None)
    state = harness.service.get(session_id)
    assert state["revision"] == 1 and state["steps"]["A02"]["status"] == "completed"
    finish = harness.client.post(
        f"{BASE}/sessions/{session_id}/finish", json={"revision": state["revision"]},
    )
    assert finish.status_code == 200, finish.text
    wait_until(lambda: harness.manager.get(job_id).status == "completed")
    assert [item["action"] for item in harness.adapter.received] == ["steps", "finish"]
    state = harness.service.get(session_id)
    assert state["status"] == "closed" and state["safety_shutdown"]["completed"] is True
    wait_until(lambda: not harness.manager.hardware_lock.locked())

    # 显式 step_ids=None 仍走旧交互路径，不自动发命令。
    response = harness.client.post(
        BASE + "/sessions", json={"parameters": {}, "step_ids": None},
    )
    assert response.status_code == 200, response.text
    session_id, job_id = response.json()["session_id"], response.json()["job_id"]
    wait_until(lambda: harness.service.get(session_id)["status"] == "waiting")
    assert harness.service.sessions[session_id].get("auto") is None
    state = harness.service.get(session_id)
    assert state["pending_request"] is None
    finish = harness.client.post(
        f"{BASE}/sessions/{session_id}/finish", json={"revision": state["revision"]},
    )
    assert finish.status_code == 200, finish.text
    wait_until(lambda: harness.manager.get(job_id).status == "completed")


@pytest.mark.parametrize("step_ids, fragment", [
    ([], "有效且不重复"),
    (["A01", "A01"], "有效且不重复"),
    (["UNKNOWN"], "有效且不重复"),
    (["A04"], "结束节点"),
    (["A01", "A02", "A03", "A04"], "结束节点"),
    (["A02"], "缺少前置"),
    (["A03"], "缺少前置"),
])
def test_background_session_rejects_invalid_step_ids_before_job(harness, step_ids, fragment):
    response = harness.client.post(
        BASE + "/sessions", json={"parameters": {}, "step_ids": step_ids},
    )
    assert response.status_code == 422, response.text
    assert fragment in response.text
    assert harness.manager.jobs == {}
    assert harness.service.sessions == {}
    assert not harness.manager.hardware_lock.locked()


@pytest.mark.parametrize("step_ids", ["A01", [1]])
def test_background_session_rejects_invalid_step_ids_type(harness, step_ids):
    response = harness.client.post(
        BASE + "/sessions", json={"parameters": {}, "step_ids": step_ids},
    )
    assert response.status_code == 422, response.text
    assert harness.manager.jobs == {}
    assert harness.service.sessions == {}


def test_background_rejected_finish_closes_input_and_releases_lock(harness):
    harness.adapter.mode = "finish_rejected"
    response = harness.client.post(BASE + "/sessions", json={"step_ids": ["A01"]})
    assert response.status_code == 200
    session = response.json()
    job = harness.manager.get(session["job_id"])
    wait_until(lambda: job.status in TERMINAL)
    assert job.status in ("failed", "cancelled")
    state = harness.service.get(session["session_id"])
    assert state["safety_shutdown"]["completed"] is True
    assert harness.adapter.finish_count == 1
    assert not harness.manager.hardware_lock.locked()


@pytest.mark.parametrize("mode, reason", [
    ("incomplete", "A02"),
    ("missing_receipt", "结束回执"),
    ("shutdown_failed", "安全收尾未完成"),
])
def test_background_normal_exit_needs_complete_steps_and_receipt(harness, mode, reason):
    harness.adapter.mode = mode
    response = harness.client.post(BASE + "/sessions", json={"step_ids": ["A01", "A02"]})
    assert response.status_code == 200
    job = harness.manager.get(response.json()["job_id"])
    wait_until(lambda: job.status in TERMINAL)
    assert job.status == "failed"
    assert reason in job.error
    assert harness.adapter.finish_count == 1
    assert not harness.manager.hardware_lock.locked()


def test_background_session_request_id_replays_and_conflicts(harness):
    harness.adapter.steps_gate.clear()
    body = {
        "parameters": {},
        "step_ids": ["A01", "A02"],
        "request_id": "req-session-1",
    }
    response = harness.client.post(BASE + "/sessions", json=body)
    assert response.status_code == 200, response.text
    payload = response.json()
    session_id, job_id = payload["session_id"], payload["job_id"]
    assert harness.adapter.steps_started.wait(scaled_timeout(5))

    record = harness.manager.ledger.find_by_request_id("req-session-1")
    assert record["id"] == job_id
    assert record["session_id"] == session_id
    assert record["kind"] == "session:fake-background"
    assert record["experiment_id"] == "fake-background"
    assert record["status"] == "queued"
    assert len(record["request_fingerprint"]) == 64
    assert "events" not in record and "result" not in record
    assert len(harness.manager.jobs) == 1
    assert len(harness.service.sessions) == 1

    active_replay = harness.client.post(BASE + "/sessions", json=body)
    assert active_replay.status_code == 200, active_replay.text
    assert active_replay.json()["session_id"] == session_id
    assert active_replay.json()["job_id"] == job_id
    assert active_replay.json()["status"] in ("queued", "starting", "waiting", "running")
    assert len(harness.manager.jobs) == 1
    assert len(harness.service.sessions) == 1

    conflict = harness.client.post(
        BASE + "/sessions",
        json={"parameters": {}, "step_ids": ["A01"], "request_id": "req-session-1"},
    )
    assert conflict.status_code == 409, conflict.text
    assert conflict.headers["X-Error-Code"] == "idempotency_conflict"
    assert job_id in conflict.json()["detail"]
    assert len(harness.manager.jobs) == 1
    assert len(harness.service.sessions) == 1

    harness.adapter.steps_gate.set()
    wait_until(lambda: harness.manager.get(job_id).status in TERMINAL)
    assert harness.manager.get(job_id).status == "completed"
    assert harness.adapter.finish_count == 1

    completed_replay = harness.client.post(BASE + "/sessions", json=body)
    assert completed_replay.status_code == 200, completed_replay.text
    XYSession.model_validate(completed_replay.json())
    assert completed_replay.json()["session_id"] == session_id
    assert completed_replay.json()["job_id"] == job_id
    assert completed_replay.json()["status"] == "closed"
    assert len(harness.manager.jobs) == 1
    assert len(harness.service.sessions) == 1
    assert [item["action"] for item in harness.adapter.received] == ["steps", "finish"]
    terminal = harness.manager.ledger.get(job_id)
    assert terminal["status"] == "completed"
    assert terminal["session_id"] == session_id
    assert "events" not in terminal and "result" not in terminal


def test_background_session_replay_after_restart_returns_conflict_with_original_job(harness, tmp_path):
    harness.adapter.steps_gate.clear()
    body = {
        "parameters": {},
        "step_ids": ["A01", "A02"],
        "request_id": "req-session-restart",
    }
    response = harness.client.post(BASE + "/sessions", json=body)
    assert response.status_code == 200, response.text
    session_id, job_id = response.json()["session_id"], response.json()["job_id"]
    assert harness.adapter.steps_started.wait(scaled_timeout(5))
    ledger_path = harness.manager.ledger.path

    manager2 = JobManager(ledger=JobLedger(ledger_path))
    manager2.recover_from_ledger()
    assert manager2.jobs == {}
    assert not manager2.hardware_lock.locked()
    record = manager2.ledger.find_by_request_id("req-session-restart")
    assert record["status"] == "failed"
    assert record["error"] == INTERRUPTED_MESSAGE
    assert record["finished_at"]
    assert record["recovered"] == 1

    adapter2 = FakeAdapter()
    service2 = WorkflowSessionService(
        lambda: tmp_path,
        manager2,
        adapter=adapter2,
        preflight=lambda params, root: (params,),
        stages=FakeStages,
        analysis_workflow=None,
        session_module="fake_background",
        diagram_file="fake.excalidraw",
    )
    app2 = FastAPI()
    app2.include_router(create_router(service2))
    client2 = TestClient(app2)
    replay = client2.post(BASE + "/sessions", json=body)
    assert replay.status_code == 409, replay.text
    assert replay.headers["X-Error-Code"] == "idempotency_replay_unavailable"
    assert job_id in replay.json()["detail"]
    assert session_id in replay.json()["detail"]
    assert manager2.jobs == {}
    assert service2.sessions == {}
    assert adapter2.received == [] and adapter2.finish_count == 0
    assert len(manager2.ledger.list_records()) == 1

    harness.adapter.steps_gate.set()
    wait_until(lambda: harness.manager.get(job_id).status in TERMINAL)
    assert harness.manager.get(job_id).status == "completed"


@pytest.mark.parametrize(
    "request_id",
    ["", " ", "bad id", "bad\tid", "é", "A" * 129, 123, True],
)
def test_background_session_rejects_invalid_request_id(harness, request_id):
    response = harness.client.post(
        BASE + "/sessions",
        json={"parameters": {}, "step_ids": ["A01"], "request_id": request_id},
    )
    assert response.status_code == 422, response.text
    assert harness.manager.jobs == {}
    assert harness.service.sessions == {}
    assert harness.manager.ledger.list_records() == []


@pytest.mark.parametrize(
    "body",
    [
        {"parameters": {}, "request_id": "req-interactive"},
        {"parameters": {}, "step_ids": None, "request_id": "req-interactive"},
    ],
)
def test_background_session_rejects_request_id_for_interactive(harness, body):
    response = harness.client.post(BASE + "/sessions", json=body)
    assert response.status_code == 422, response.text
    assert harness.manager.jobs == {}
    assert harness.service.sessions == {}
    assert harness.manager.ledger.list_records() == []


def test_background_session_concurrent_same_request_id_single_session(harness):
    harness.adapter.steps_gate.clear()
    barrier = Barrier(4)

    def submit():
        barrier.wait(scaled_timeout(5))
        return harness.service.create(
            {},
            step_ids=["A01"],
            request_id="req-session-concurrent",
        )

    with ThreadPoolExecutor(max_workers=4) as pool:
        results = [future.result(timeout=scaled_timeout(15)) for future in [pool.submit(submit) for _ in range(4)]]
    identities = {(item["session_id"], item["job_id"]) for item in results}
    assert len(identities) == 1
    assert len(harness.manager.jobs) == 1
    assert len(harness.service.sessions) == 1
    assert harness.adapter.steps_started.wait(scaled_timeout(5))
    harness.adapter.steps_gate.set()
    session_id, job_id = next(iter(identities))
    wait_until(lambda: harness.manager.get(job_id).status in TERMINAL)
    assert harness.manager.get(job_id).status == "completed"
    assert harness.adapter.finish_count == 1
    assert harness.service.get(session_id)["status"] == "closed"


def test_background_session_tracks_only_background_sessions(harness):
    auto = harness.client.post(
        BASE + "/sessions", json={"parameters": {}, "step_ids": ["A01"]},
    )
    assert auto.status_code == 200, auto.text
    auto_job = auto.json()["job_id"]
    wait_until(lambda: harness.manager.get(auto_job).status in TERMINAL)
    assert harness.manager.get(auto_job).status == "completed"
    records = harness.manager.ledger.list_records()
    assert len(records) == 1
    assert records[0]["id"] == auto_job
    assert records[0]["request_id"] is None
    assert records[0]["status"] == "completed"

    interactive = harness.client.post(BASE + "/sessions", json={"parameters": {}})
    assert interactive.status_code == 200, interactive.text
    session_id, job_id = interactive.json()["session_id"], interactive.json()["job_id"]
    wait_until(lambda: harness.service.get(session_id)["status"] == "waiting")
    state = harness.service.get(session_id)
    assert harness.client.post(
        f"{BASE}/sessions/{session_id}/finish",
        json={"revision": state["revision"]},
    ).status_code == 200
    wait_until(lambda: harness.manager.get(job_id).status in TERMINAL)
    assert harness.manager.get(job_id).status == "completed"
    records = harness.manager.ledger.list_records()
    assert [item["id"] for item in records] == [auto_job]
