"""第三批任务台账、幂等提交、重启找回与 /api/jobs 筛选回归。"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from threading import Barrier, Event, Lock
from time import monotonic, sleep
from types import SimpleNamespace

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

from test_support import scaled_timeout
from lab_workflows.common import ProgressEvent, WorkflowCancelled
from lab_workflows.workflow_stages import Stage, bind_rules, initial_states, stages_definition

from . import __main__ as backend_entry
from . import jobs as jobs_module
from . import main
from . import workflow_sessions
from .job_ledger import (
    INTERRUPTED_MESSAGE,
    JobLedger,
    RECORD_COLUMNS,
    validate_request_id,
)
from .jobs import IdempotencyConflict, JobManager, RestartInProgressError, ShutdownInProgressError
from .workflow_sessions import WorkflowSessionService, XYAnalysisBody, create_router

ACQUISITION = (
    Stage("A01", "准备", "启动", ()),
    Stage("A02", "采集", "采集", ("A01",)),
    Stage("A03", "复核", "采集", ("A02",)),
    Stage("A04", "安全结束", "结束", ()),
)
ANALYSIS = (Stage("B01", "分析", "分析", ()),)
_, _, _, VALIDATE_SELECTION = bind_rules("A04")
FLOW = stages_definition(
    ACQUISITION,
    ANALYSIS,
    run_step_id="A02",
    finish_id="A04",
    diagram_url="/diagram",
)
TERMINAL = ("completed", "failed", "cancelled")


def wait_until(predicate, timeout=10.0):
    deadline = monotonic() + scaled_timeout(timeout)
    while monotonic() < deadline:
        if predicate():
            return
        sleep(0.01)
    raise AssertionError("等待条件超时")


def _record(job_id, **overrides):
    record = {
        "id": job_id,
        "request_id": None,
        "request_fingerprint": None,
        "kind": "session:demo",
        "experiment_id": "demo",
        "setup_id": "setup-a",
        "status": "queued",
        "stage": "queued",
        "percent": 0,
        "message": "等待执行",
        "created_at": "2026-01-01T00:00:00",
        "started_at": None,
        "finished_at": None,
        "error": None,
        "run_dir": None,
        "session_id": None,
        "recovered": 0,
        "created_order": 1,
    }
    record.update(overrides)
    return record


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


class FakeAnalysisAdapter:
    id = "fake-analysis"
    data_type = "Fake_Analysis"
    params_type = FakeParams
    analysis_module = "fake_analysis"

    def __init__(self):
        self.calls = 0
        self.entered = Event()
        self.release = Event()
        self.release.set()

    def defaults(self):
        return FakeParams()

    def _resolved(self, values):
        return FakeParams(values)

    def _execute(self, module, *, run_dir, parameters, progress, cancellation):
        self.calls += 1
        self.entered.set()
        if not self.release.wait(scaled_timeout(15)):
            raise RuntimeError("分析执行等待超时")
        if cancellation.cancelled:
            raise WorkflowCancelled("已取消")
        progress(ProgressEvent("analysis", "分析中", 50))
        return {"run_dir": str(run_dir)}


class FakeAnalysisWorkflow:
    def __init__(self, revision=0):
        self.revision = revision

    def __call__(self, path, analysis_parameters=None):
        return SimpleNamespace(
            revision=self.revision,
            states=initial_states(ANALYSIS),
            snapshot=lambda: {
                "revision": self.revision,
                "summary": {"status": "completed"},
            },
        )


@pytest.fixture
def analysis_harness(tmp_path, monkeypatch):
    runs = tmp_path / "runs"
    run = runs / "historical"
    run.mkdir(parents=True)
    (run / "experiment_config.yaml").write_text(
        "experiment_id: fake-analysis\ncompletion_status: completed\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(workflow_sessions, "history_list_base", lambda: runs)
    adapter = FakeAnalysisAdapter()
    setup = {"id": "setup-a"}
    manager = JobManager(
        ledger=JobLedger(tmp_path / "jobs.sqlite3"),
        setup_resolver=lambda: setup["id"],
    )
    service = WorkflowSessionService(
        lambda: tmp_path,
        manager,
        adapter=adapter,
        preflight=lambda params, root: (params,),
        stages=FakeStages,
        analysis_workflow=FakeAnalysisWorkflow(),
        session_module="fake_analysis_session",
        diagram_file="fake.excalidraw",
    )
    app = FastAPI()
    app.include_router(create_router(service))
    client = TestClient(app)
    try:
        yield SimpleNamespace(
            client=client,
            adapter=adapter,
            manager=manager,
            service=service,
            run=run,
            root=tmp_path,
            ledger=manager.ledger,
            setup=setup,
        )
    finally:
        adapter.release.set()
        for job in list(manager.jobs.values()):
            if job.status in ("queued", "running"):
                job.cancellation.cancel()
        wait_until(
            lambda: all(job.status in TERMINAL for job in list(manager.jobs.values())),
            5,
        )


def _analysis_body(request_id=None, **overrides):
    body = {
        "revision": 0,
        "step_ids": ["B01"],
        "analysis_parameters": {"FLAG": 1},
    }
    if request_id is not None:
        body["request_id"] = request_id
    body.update(overrides)
    return body


# ---------------------------------------------------------------------------
# 台账本身
# ---------------------------------------------------------------------------


def test_job_ledger_is_lazy_compact_and_recovers_incomplete(tmp_path):
    path = tmp_path / "nested" / "jobs.sqlite3"
    ledger = JobLedger(path)

    assert not path.exists()
    assert ledger.get("missing") is None
    assert ledger.find_by_request_id("missing") is None
    assert ledger.list_records() == []
    assert ledger.max_order() == 0
    assert ledger.recover_incomplete() == []
    assert ledger.delete("missing") is None
    assert not path.exists(), "只读查询不得自动创建空库"

    ledger.insert(
        _record(
            "done",
            request_id="req-done",
            status="completed",
            created_order=1,
            run_dir="/tmp/run-done",
        )
    )
    ledger.insert(
        _record(
            "stale",
            request_id="req-stale",
            status="running",
            created_order=2,
            session_id="sess-stale",
        )
    )
    ledger.insert(
        _record(
            "leftover",
            request_id="req-leftover",
            status="queued",
            created_order=3,
            kind="analysis:demo:r1",
            experiment_id="demo",
            setup_id="setup-b",
        )
    )

    columns = {
        row[1]
        for row in ledger._connect(create=False).execute("PRAGMA table_info(job_records)")
    }
    assert columns == set(RECORD_COLUMNS)
    assert "events" not in columns and "result" not in columns
    assert ledger.find_by_request_id("req-stale")["session_id"] == "sess-stale"
    assert ledger.max_order() == 3
    assert [item["id"] for item in ledger.list_records()] == ["leftover", "stale", "done"]
    assert [item["id"] for item in ledger.list_records(experiment_id="demo")] == [
        "leftover",
        "stale",
        "done",
    ]
    assert [item["id"] for item in ledger.list_records(setup_id="setup-b")] == ["leftover"]
    assert [item["id"] for item in ledger.list_records(statuses=["completed"])] == ["done"]
    assert [item["id"] for item in ledger.list_records(limit=1, offset=1)] == ["stale"]

    recovered = ledger.recover_incomplete(now="2026-01-02T03:04:05")
    assert recovered == ["leftover", "stale"]
    stale = ledger.get("stale")
    assert stale["status"] == "failed"
    assert stale["message"] == stale["error"] == INTERRUPTED_MESSAGE
    assert stale["finished_at"] == "2026-01-02T03:04:05"
    assert stale["recovered"] == 1
    assert ledger.get("done")["status"] == "completed"
    assert ledger.get("done")["run_dir"] == "/tmp/run-done"

    done = ledger.get("done")
    done["status"] = "failed"
    done["error"] = "终态"
    ledger.update(done)
    assert ledger.get("done")["status"] == "failed"
    ledger.delete("leftover")
    assert ledger.get("leftover") is None


@pytest.mark.parametrize("value", ["req-ok", "A" * 128, "req:./-_~!@#$%^&*()"])
def test_validate_request_id_accepts_visible_ascii(value):
    assert validate_request_id(value) == value


@pytest.mark.parametrize(
    "value",
    [None, "", " ", "a b", "a\tb", "a\nb", "é", "A" * 129, 123, True, ["req"]],
)
def test_validate_request_id_rejects_invalid(value):
    with pytest.raises(ValueError):
        validate_request_id(value)


class ObservingLedger(JobLedger):
    def __init__(self, path):
        super().__init__(path)
        self.manager = None
        self.calls = []

    def insert(self, record):
        self.calls.append(("insert", record["status"], self.manager.hardware_lock.locked()))
        super().insert(record)

    def update(self, record):
        self.calls.append(("update", record["status"], self.manager.hardware_lock.locked()))
        super().update(record)


def test_tracked_job_writes_only_create_and_terminal_outside_hardware_lock(tmp_path):
    ledger = ObservingLedger(tmp_path / "jobs.sqlite3")
    manager = JobManager(ledger=ledger)
    ledger.manager = manager
    release = Event()
    runner_entered = Event()

    def runner(job):
        assert manager.hardware_lock.locked()
        runner_entered.set()
        assert release.wait(scaled_timeout(5))
        manager.event(job, ProgressEvent("running", "进行中", 50))
        return {"run_dir": "/tmp/run-order"}

    job = manager.create(
        "analysis:order:run",
        runner,
        hardware_required=True,
        request_id="req-order",
        request_binding={"action": "analysis"},
        record=True,
    )
    assert runner_entered.wait(scaled_timeout(5))
    assert manager.hardware_lock.locked()
    assert ledger.calls == [("insert", "queued", False)]
    release.set()
    wait_until(lambda: job.status in TERMINAL)
    assert job.status == "completed", job.error
    assert not manager.hardware_lock.locked()
    assert ledger.calls == [
        ("insert", "queued", False),
        ("update", "completed", False),
    ]
    record = ledger.find_by_request_id("req-order")
    assert record["status"] == "completed"
    assert record["run_dir"] == "/tmp/run-order"


class FailingFinishLedger(JobLedger):
    def update(self, record):
        if record["status"] == "completed":
            raise OSError("模拟终态台账写失败")
        super().update(record)


def test_terminal_ledger_failure_keeps_cleanup_and_recovers_failed(tmp_path):
    path = tmp_path / "jobs.sqlite3"
    ledger = FailingFinishLedger(path)
    manager = JobManager(ledger=ledger)
    job = manager.create(
        "analysis:exp:run",
        lambda current: {"run_dir": "/tmp/run-fail"},
        hardware_required=True,
        request_id="req-finish-fail",
        request_binding={},
        record=True,
    )
    wait_until(lambda: job.status in TERMINAL)
    assert job.status == "completed"
    assert job.error is None
    assert not manager.hardware_lock.locked()
    assert job.result == {"run_dir": "/tmp/run-fail"}
    assert ledger.get(job.id)["status"] == "queued", "终态写失败时旧记录保持未终态"

    restarted = JobManager(ledger=JobLedger(path))
    restarted.recover_from_ledger()
    recovered = restarted.get(job.id)
    assert recovered.status == "failed"
    assert recovered.error == INTERRUPTED_MESSAGE
    assert restarted.jobs == {}
    assert not restarted.hardware_lock.locked()


class BrokenThread:
    def __init__(self, *args, **kwargs):
        pass

    def start(self):
        raise RuntimeError("模拟线程启动失败")


def test_thread_start_failure_rolls_back_record_and_request_key(tmp_path, monkeypatch):
    path = tmp_path / "jobs.sqlite3"
    ledger = JobLedger(path)
    manager = JobManager(ledger=ledger)
    calls = []
    with monkeypatch.context() as patch:
        patch.setattr(jobs_module, "Thread", BrokenThread)
        with pytest.raises(RuntimeError, match="模拟线程启动失败"):
            manager.create(
                "analysis:exp:run",
                lambda job: calls.append(job.id),
                hardware_required=False,
                request_id="req-thread-fail",
                request_binding={},
                record=True,
            )
    assert manager.jobs == {}
    assert ledger.list_records() == []
    assert ledger.find_by_request_id("req-thread-fail") is None
    assert calls == []

    job = manager.create(
        "analysis:exp:run",
        lambda current: calls.append(current.id),
        hardware_required=False,
        request_id="req-thread-fail",
        request_binding={},
        record=True,
    )
    wait_until(lambda: job.status in TERMINAL)
    assert job.status == "completed"
    assert calls == [job.id]
    assert ledger.find_by_request_id("req-thread-fail")["id"] == job.id


def test_idempotent_create_concurrent_conflicts_and_validation(tmp_path):
    ledger = JobLedger(tmp_path / "jobs.sqlite3")
    setup = {"id": "setup-a"}
    manager = JobManager(ledger=ledger, setup_resolver=lambda: setup["id"])
    barrier = Barrier(2)
    release = Event()
    calls = []
    calls_lock = Lock()

    def runner(job):
        with calls_lock:
            calls.append(job.id)
        assert release.wait(scaled_timeout(10))
        return None

    def submit():
        barrier.wait(scaled_timeout(5))
        return manager.create_tracked(
            "analysis:exp:run",
            runner,
            hardware_required=False,
            request_id="req-concurrent",
            request_binding={"action": "analysis", "parameters": {"X": 1}},
            record=True,
        )

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = [future.result(timeout=scaled_timeout(10)) for future in [pool.submit(submit) for _ in range(2)]]
    ids = {job.id for job, _ in results}
    assert len(ids) == 1
    assert sorted(created for _, created in results) == [False, True]
    assert len(manager.jobs) == 1

    job = results[0][0]
    wait_until(lambda: calls == [job.id])
    record = ledger.find_by_request_id("req-concurrent")
    assert record["id"] == job.id
    assert len(record["request_fingerprint"]) == 64
    assert record["experiment_id"] == "exp"
    assert record["setup_id"] == "setup-a"

    with pytest.raises(IdempotencyConflict) as conflict:
        manager.lookup_idempotent(
            "analysis:exp:run",
            "req-concurrent",
            {"action": "analysis", "parameters": {"X": 2}},
        )
    assert conflict.value.original_job_id == job.id
    assert conflict.value.code == "idempotency_conflict"
    with pytest.raises(IdempotencyConflict):
        manager.create(
            "analysis:exp:run",
            runner,
            hardware_required=False,
            request_id="req-concurrent",
            request_binding={"action": "analysis", "parameters": {"X": 2}},
            record=True,
        )
    with pytest.raises(IdempotencyConflict):
        manager.create(
            "session:exp",
            runner,
            hardware_required=False,
            request_id="req-concurrent",
            request_binding={"action": "analysis", "parameters": {"X": 1}},
            record=True,
        )

    setup["id"] = "setup-b"
    with pytest.raises(IdempotencyConflict) as setup_conflict:
        manager.lookup_idempotent(
            "analysis:exp:run",
            "req-concurrent",
            {"action": "analysis", "parameters": {"X": 1}},
        )
    assert setup_conflict.value.original_job_id == job.id
    setup["id"] = "setup-a"

    for bad in ("", "bad id", "é", "A" * 129, 123):
        with pytest.raises(ValueError):
            manager.create(
                "analysis:exp:run",
                runner,
                hardware_required=False,
                request_id=bad,
                request_binding={},
                record=True,
            )
    assert len(manager.jobs) == 1
    assert len(ledger.list_records()) == 1

    release.set()
    wait_until(lambda: job.status in TERMINAL)
    replay, created = manager.create_tracked(
        "analysis:exp:run",
        runner,
        hardware_required=False,
        request_id="req-concurrent",
        request_binding={"action": "analysis", "parameters": {"X": 1}},
        record=True,
    )
    assert not created and replay.id == job.id and replay.status == "completed"
    assert calls == [job.id]


@pytest.mark.parametrize("with_ledger", [False, True])
def test_memory_eviction_does_not_rerun_tracked_request(tmp_path, with_ledger):
    ledger = JobLedger(tmp_path / "jobs.sqlite3") if with_ledger else None
    manager = JobManager(max_terminal_jobs=1, ledger=ledger)
    calls = []

    def runner(job):
        calls.append(job.id)

    first = manager.create(
        "analysis:exp:r1",
        runner,
        hardware_required=False,
        request_id="req-evict-1",
        request_binding={},
        record=True,
    )
    wait_until(lambda: first.status in TERMINAL)
    second = manager.create(
        "analysis:exp:r2",
        runner,
        hardware_required=False,
        request_id="req-evict-2",
        request_binding={},
        record=True,
    )
    wait_until(lambda: second.status in TERMINAL)
    assert first.id not in manager.jobs
    assert list(manager.jobs) == [second.id]

    replay, created = manager.create_tracked(
        "analysis:exp:r1",
        runner,
        hardware_required=False,
        request_id="req-evict-1",
        request_binding={},
        record=True,
    )
    assert not created
    assert replay.id == first.id
    assert replay.status == "completed"
    assert replay.events == []
    assert manager.get(first.id).id == first.id
    assert len(calls) == 2

    summaries = manager.list_summaries(request_id="req-evict-1")
    assert [item["id"] for item in summaries] == [first.id]
    assert summaries[0]["status"] == "completed"


def test_shutdown_and_restart_reject_new_tracked_requests_before_reservation(tmp_path):
    path = tmp_path / "shutdown.sqlite3"
    ledger = JobLedger(path)
    manager = JobManager(ledger=ledger)
    manager.begin_shutdown()
    with pytest.raises(ShutdownInProgressError):
        manager.create(
            "analysis:exp:run",
            lambda job: None,
            hardware_required=False,
            request_id="req-shutdown",
            request_binding={},
            record=True,
        )
    assert manager.jobs == {}
    assert ledger.list_records() == []

    other = JobManager(ledger=ledger)
    assert other.begin_restart()
    with pytest.raises(RestartInProgressError):
        other.create(
            "analysis:exp:run",
            lambda job: None,
            hardware_required=False,
            request_id="req-restart",
            request_binding={},
            record=True,
        )
    assert other.jobs == {}
    assert ledger.list_records() == []


# ---------------------------------------------------------------------------
# 离线分析 POST 幂等与重启
# ---------------------------------------------------------------------------


def test_analysis_idempotency_active_replay_conflict_and_restart(analysis_harness):
    harness = analysis_harness
    harness.adapter.release.clear()
    body = _analysis_body("req-analysis-1")

    first = harness.client.post("/api/experiments/fake-analysis/runs/historical/analysis", json=body)
    assert first.status_code == 200, first.text
    payload = first.json()
    job_id = payload["id"]
    assert harness.adapter.entered.wait(scaled_timeout(5))

    record = harness.ledger.find_by_request_id("req-analysis-1")
    assert record["id"] == job_id
    assert record["kind"] == "analysis:fake-analysis:historical"
    assert record["experiment_id"] == "fake-analysis"
    assert record["setup_id"] == "setup-a"
    assert record["status"] == "queued"
    assert record["request_id"] == "req-analysis-1"
    assert len(record["request_fingerprint"]) == 64
    assert "events" not in record and "result" not in record

    replay = harness.client.post("/api/experiments/fake-analysis/runs/historical/analysis", json=body)
    assert replay.status_code == 200, replay.text
    assert replay.json()["id"] == job_id
    assert replay.json()["status"] in ("queued", "running")
    assert harness.adapter.calls == 1
    assert list(harness.manager.jobs) == [job_id]

    different = harness.client.post(
        "/api/experiments/fake-analysis/runs/historical/analysis",
        json=_analysis_body("req-analysis-1", analysis_parameters={"FLAG": 2}),
    )
    assert different.status_code == 409
    assert different.headers["X-Error-Code"] == "idempotency_conflict"
    assert job_id in different.json()["detail"]
    assert harness.adapter.calls == 1
    assert list(harness.manager.jobs) == [job_id]

    different_key = harness.client.post(
        "/api/experiments/fake-analysis/runs/historical/analysis",
        json=_analysis_body("req-other-active"),
    )
    assert different_key.status_code == 409
    assert different_key.headers["X-Error-Code"] == "analysis_running"
    assert harness.adapter.calls == 1

    harness.adapter.release.set()
    wait_until(lambda: harness.manager.get(job_id).status in TERMINAL)
    assert harness.manager.get(job_id).status == "completed"
    terminal = harness.ledger.get(job_id)
    assert terminal["status"] == "completed"
    assert terminal["run_dir"] == str(harness.run)
    assert terminal["started_at"] and terminal["finished_at"]
    assert "events" not in terminal and "result" not in terminal

    completed_replay = harness.client.post(
        "/api/experiments/fake-analysis/runs/historical/analysis", json=body
    )
    assert completed_replay.status_code == 200, completed_replay.text
    assert completed_replay.json()["id"] == job_id
    assert completed_replay.json()["status"] == "completed"
    assert harness.adapter.calls == 1

    # 同键跨 setup 视为不同请求，拒绝复用或重跑。
    harness.setup["id"] = "setup-b"
    setup_conflict = harness.client.post(
        "/api/experiments/fake-analysis/runs/historical/analysis", json=body
    )
    assert setup_conflict.status_code == 409
    assert setup_conflict.headers["X-Error-Code"] == "idempotency_conflict"
    assert job_id in setup_conflict.json()["detail"]
    assert harness.adapter.calls == 1


@pytest.mark.parametrize(
    "bad_request_id",
    ["", " ", "bad id", "bad\tid", "é", "A" * 129, 123, True],
)
def test_analysis_request_id_validation_rejects_without_job(analysis_harness, bad_request_id):
    response = analysis_harness.client.post(
        "/api/experiments/fake-analysis/runs/historical/analysis",
        json=_analysis_body(bad_request_id),
    )
    assert response.status_code == 422, response.text
    assert analysis_harness.manager.jobs == {}
    assert analysis_harness.ledger.list_records() == []
    assert analysis_harness.adapter.calls == 0


def test_analysis_tracked_without_request_id_preserves_old_behavior(analysis_harness):
    harness = analysis_harness
    harness.adapter.release.clear()
    body = _analysis_body()
    first = harness.client.post("/api/experiments/fake-analysis/runs/historical/analysis", json=body)
    assert first.status_code == 200, first.text
    job_id = first.json()["id"]
    assert harness.adapter.entered.wait(scaled_timeout(5))
    assert harness.manager.get(job_id).status in ("queued", "running")
    assert harness.ledger.get(job_id)["status"] == "queued"
    assert harness.ledger.get(job_id)["request_id"] is None

    duplicate = harness.client.post("/api/experiments/fake-analysis/runs/historical/analysis", json=body)
    assert duplicate.status_code == 409
    assert duplicate.headers["X-Error-Code"] == "analysis_running"
    assert list(harness.manager.jobs) == [job_id]

    harness.adapter.release.set()
    wait_until(lambda: harness.manager.get(job_id).status in TERMINAL)
    assert harness.manager.get(job_id).status == "completed"
    assert harness.ledger.get(job_id)["status"] == "completed"


def test_analysis_concurrent_same_request_id_creates_single_job(analysis_harness):
    harness = analysis_harness
    harness.adapter.release.clear()
    body = XYAnalysisBody(
        revision=0,
        step_ids=["B01"],
        analysis_parameters={"FLAG": 1},
        request_id="req-analysis-concurrent",
    )
    barrier = Barrier(4)

    def submit():
        barrier.wait(scaled_timeout(5))
        return harness.service.analyze("historical", body)

    with ThreadPoolExecutor(max_workers=4) as pool:
        results = [future.result(timeout=scaled_timeout(15)) for future in [pool.submit(submit) for _ in range(4)]]
    ids = {item["id"] for item in results}
    assert len(ids) == 1
    assert harness.adapter.calls == 1
    assert len(harness.manager.jobs) == 1
    harness.adapter.release.set()
    wait_until(lambda: harness.manager.get(next(iter(ids))).status in TERMINAL)


def test_analysis_restart_recovery_blocks_rerun_and_returns_original_job(tmp_path, monkeypatch):
    runs = tmp_path / "runs"
    run = runs / "historical"
    run.mkdir(parents=True)
    (run / "experiment_config.yaml").write_text(
        "experiment_id: fake-analysis\ncompletion_status: completed\n",
        encoding="utf-8",
    )
    marker = run / "user-data.txt"
    marker.write_text("keep", encoding="utf-8")
    monkeypatch.setattr(workflow_sessions, "history_list_base", lambda: runs)

    path = tmp_path / "jobs.sqlite3"
    adapter1 = FakeAnalysisAdapter()
    adapter1.release.clear()
    manager1 = JobManager(ledger=JobLedger(path), setup_resolver=lambda: "setup-a")
    service1 = WorkflowSessionService(
        lambda: tmp_path,
        manager1,
        adapter=adapter1,
        preflight=lambda params, root: (params,),
        stages=FakeStages,
        analysis_workflow=FakeAnalysisWorkflow(),
        session_module="fake_analysis_session",
        diagram_file="fake.excalidraw",
    )
    body = _analysis_body("req-analysis-restart")
    body_model = XYAnalysisBody(**body)
    original = service1.analyze("historical", body_model)
    original_id = original["id"]
    assert adapter1.entered.wait(scaled_timeout(5))

    manager2 = JobManager(ledger=JobLedger(path), setup_resolver=lambda: "setup-a")
    manager2.recover_from_ledger()
    assert manager2.jobs == {}
    assert not manager2.hardware_lock.locked()
    recovered = manager2.get(original_id)
    assert recovered.status == "failed"
    assert recovered.error == INTERRUPTED_MESSAGE
    assert "未自动续跑/重跑" in recovered.message
    assert recovered.events == []
    assert recovered.result is None

    adapter2 = FakeAnalysisAdapter()
    service2 = WorkflowSessionService(
        lambda: tmp_path,
        manager2,
        adapter=adapter2,
        preflight=lambda params, root: (params,),
        stages=FakeStages,
        analysis_workflow=FakeAnalysisWorkflow(),
        session_module="fake_analysis_session",
        diagram_file="fake.excalidraw",
    )
    replay = service2.analyze("historical", body_model)
    assert replay["id"] == original_id
    assert replay["status"] == "failed"
    assert replay["error"] == INTERRUPTED_MESSAGE
    assert replay["events"] == []
    assert replay["result"] is None
    assert adapter2.calls == 0
    assert manager2.jobs == {}

    with pytest.raises(HTTPException) as conflict:
        service2.analyze(
            "historical",
            XYAnalysisBody(
                revision=0,
                step_ids=["B01"],
                analysis_parameters={"FLAG": 2},
                request_id=body["request_id"],
            ),
        )
    assert conflict.value.status_code == 409
    assert conflict.value.headers["X-Error-Code"] == "idempotency_conflict"
    assert original_id in conflict.value.detail
    assert adapter2.calls == 0
    assert manager2.jobs == {}
    assert marker.read_text(encoding="utf-8") == "keep", "恢复不得删除用户运行数据"
    adapter1.release.set()
    wait_until(lambda: manager1.get(original_id).status in TERMINAL)


def test_analysis_restart_replaces_no_live_running_and_completed_replays_without_rerun(tmp_path, monkeypatch):
    runs = tmp_path / "runs"
    run = runs / "historical"
    run.mkdir(parents=True)
    (run / "experiment_config.yaml").write_text(
        "experiment_id: fake-analysis\ncompletion_status: completed\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(workflow_sessions, "history_list_base", lambda: runs)
    path = tmp_path / "jobs.sqlite3"
    adapter1 = FakeAnalysisAdapter()
    manager1 = JobManager(ledger=JobLedger(path), setup_resolver=lambda: "setup-a")
    service1 = WorkflowSessionService(
        lambda: tmp_path,
        manager1,
        adapter=adapter1,
        preflight=lambda params, root: (params,),
        stages=FakeStages,
        analysis_workflow=FakeAnalysisWorkflow(),
        session_module="fake_analysis_session",
        diagram_file="fake.excalidraw",
    )
    body_model = XYAnalysisBody(
        revision=0,
        step_ids=["B01"],
        analysis_parameters={"FLAG": 1},
        request_id="req-analysis-complete",
    )
    created = service1.analyze("historical", body_model)
    job_id = created["id"]
    wait_until(lambda: manager1.get(job_id).status in TERMINAL)
    assert manager1.get(job_id).status == "completed"
    assert adapter1.calls == 1

    manager2 = JobManager(ledger=JobLedger(path), setup_resolver=lambda: "setup-a")
    manager2.recover_from_ledger()
    adapter2 = FakeAnalysisAdapter()
    service2 = WorkflowSessionService(
        lambda: tmp_path,
        manager2,
        adapter=adapter2,
        preflight=lambda params, root: (params,),
        stages=FakeStages,
        analysis_workflow=FakeAnalysisWorkflow(),
        session_module="fake_analysis_session",
        diagram_file="fake.excalidraw",
    )
    replay = service2.analyze("historical", body_model)
    assert replay["id"] == job_id
    assert replay["status"] == "completed"
    assert replay["result"] == {"run_dir": str(run)}
    assert adapter2.calls == 0
    assert manager2.jobs == {}


def test_analysis_memory_eviction_does_not_rerun(tmp_path, monkeypatch):
    runs = tmp_path / "runs"
    run = runs / "historical"
    run.mkdir(parents=True)
    (run / "experiment_config.yaml").write_text(
        "experiment_id: fake-analysis\ncompletion_status: completed\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(workflow_sessions, "history_list_base", lambda: runs)
    adapter = FakeAnalysisAdapter()
    manager = JobManager(
        max_terminal_jobs=1,
        ledger=JobLedger(tmp_path / "jobs.sqlite3"),
        setup_resolver=lambda: "setup-a",
    )
    service = WorkflowSessionService(
        lambda: tmp_path,
        manager,
        adapter=adapter,
        preflight=lambda params, root: (params,),
        stages=FakeStages,
        analysis_workflow=FakeAnalysisWorkflow(),
        session_module="fake_analysis_session",
        diagram_file="fake.excalidraw",
    )
    first_body = XYAnalysisBody(
        revision=0,
        step_ids=["B01"],
        analysis_parameters={"FLAG": 1},
        request_id="req-evict-a",
    )
    first = service.analyze("historical", first_body)
    wait_until(lambda: manager.get(first["id"]).status in TERMINAL)
    second_body = XYAnalysisBody(
        revision=0,
        step_ids=["B01"],
        analysis_parameters={"FLAG": 2},
        request_id="req-evict-b",
    )
    second = service.analyze("historical", second_body)
    wait_until(lambda: manager.get(second["id"]).status in TERMINAL)
    assert first["id"] not in manager.jobs
    replay = service.analyze("historical", first_body)
    assert replay["id"] == first["id"]
    assert replay["status"] == "completed"
    assert adapter.calls == 2


# ---------------------------------------------------------------------------
# GET /api/jobs 筛选、compact 与启动入口
# ---------------------------------------------------------------------------


def test_jobs_filters_compact_and_recovered_entries(tmp_path, monkeypatch):
    path = tmp_path / "jobs.sqlite3"
    setup = {"id": "setup-a"}
    manager1 = JobManager(
        ledger=JobLedger(path),
        setup_resolver=lambda: setup["id"],
    )
    first = manager1.create(
        "analysis:exp-one:run1",
        lambda job: {"run_dir": "/tmp/run-a"},
        hardware_required=False,
        request_id="req-a",
        request_binding={},
        record=True,
    )
    wait_until(lambda: first.status in TERMINAL)
    setup["id"] = "setup-b"
    second = manager1.create(
        "session:exp-two",
        lambda job: None,
        hardware_required=False,
        request_id="req-b",
        request_binding={},
        record=True,
    )
    wait_until(lambda: second.status in TERMINAL)
    setup["id"] = "setup-a"
    release = Event()
    third = manager1.create(
        "session:exp-one",
        lambda job: release.wait(scaled_timeout(30)),
        hardware_required=False,
        request_id="req-c",
        request_binding={},
        record=True,
    )
    wait_until(lambda: third.status == "running")

    manager2 = JobManager(
        ledger=JobLedger(path),
        setup_resolver=lambda: "setup-a",
    )
    manager2.recover_from_ledger()
    assert manager2.jobs == {}
    recovered_third = manager2.get(third.id)
    assert recovered_third.status == "failed"
    assert recovered_third.error == INTERRUPTED_MESSAGE

    release_second = Event()

    def live_runner(job):
        release_second.wait(scaled_timeout(30))

    live = manager2.create(
        "analysis:exp-one:run2",
        live_runner,
        hardware_required=False,
        request_id="req-d",
        request_binding={},
        record=True,
    )
    wait_until(lambda: live.status == "running")
    try:
        monkeypatch.setattr(main, "manager", manager2)
        client = TestClient(main.app)

        default = client.get("/api/jobs")
        assert default.status_code == 200
        assert [item["id"] for item in default.json()] == [live.id]
        summary_keys = {
            "id",
            "kind",
            "setup_id",
            "status",
            "stage",
            "percent",
            "estimated_remaining_seconds",
            "message",
            "created_at",
            "started_at",
            "finished_at",
        }
        assert set(default.json()[0]) == summary_keys

        limited = client.get("/api/jobs", params={"limit": 10})
        assert limited.status_code == 200
        assert [item["id"] for item in limited.json()] == [
            live.id,
            third.id,
            second.id,
            first.id,
        ]
        assert set(limited.json()[0]) == summary_keys

        by_request = client.get("/api/jobs", params={"request_id": "req-a"})
        assert by_request.headers["X-Lab-Job-Query"] == "1"
        assert [item["id"] for item in by_request.json()] == [first.id]
        assert by_request.json()[0]["status"] == "completed"
        assert by_request.json()[0]["setup_id"] == "setup-a"
        assert set(by_request.json()[0]) == summary_keys

        by_experiment = client.get("/api/jobs", params={"experiment_id": "exp-one"})
        assert [item["id"] for item in by_experiment.json()] == [
            live.id,
            third.id,
            first.id,
        ]
        by_status = client.get("/api/jobs", params={"status": "completed,failed"})
        assert [item["id"] for item in by_status.json()] == [
            third.id,
            second.id,
            first.id,
        ]
        # 实时 running 任务不能用台账中较旧的 queued 记录冒充。
        running = client.get("/api/jobs", params={"status": "running"})
        assert [item["id"] for item in running.json()] == [live.id]
        assert running.json()[0]["status"] == "running"
        queued = client.get("/api/jobs", params={"status": "queued"})
        assert queued.json() == []
        by_setup = client.get("/api/jobs", params={"setup_id": "setup-b"})
        assert [item["id"] for item in by_setup.json()] == [second.id]
        by_kind = client.get(
            "/api/jobs", params={"kind": "analysis:exp-one:run1"}
        )
        assert [item["id"] for item in by_kind.json()] == [first.id]
        window = client.get("/api/jobs", params={"limit": 2, "offset": 1})
        assert [item["id"] for item in window.json()] == [third.id, second.id]

        for params in (
            {"status": "unknown"},
            {"status": ""},
            {"status": "completed,"},
            {"limit": 0},
            {"limit": 501},
            {"offset": -1},
            {"request_id": "bad id"},
        ):
            assert client.get("/api/jobs", params=params).status_code == 422

        detail = client.get(f"/api/jobs/{first.id}")
        assert detail.status_code == 200
        body = detail.json()
        assert {
            "id",
            "kind",
            "setup_id",
            "status",
            "stage",
            "percent",
            "estimated_remaining_seconds",
            "message",
            "created_at",
            "started_at",
            "finished_at",
            "result",
            "error",
            "events",
        } <= body.keys()
        assert body["id"] == first.id
        assert body["status"] == "completed"
        assert body["setup_id"] == "setup-a"
        assert body["result"] == {"run_dir": "/tmp/run-a"}
        assert body["events"] == []

        compact = client.get(f"/api/jobs/{first.id}", params={"compact": "true"})
        assert compact.status_code == 200
        assert set(compact.json()) == {
            "id",
            "kind",
            "setup_id",
            "status",
            "stage",
            "percent",
            "estimated_remaining_seconds",
            "message",
            "created_at",
            "started_at",
            "finished_at",
            "error",
        }
        assert compact.json()["id"] == first.id
        assert compact.json()["error"] is None

        recovered_detail = client.get(f"/api/jobs/{third.id}")
        assert recovered_detail.status_code == 200
        recovered_body = recovered_detail.json()
        assert recovered_body["status"] == "failed"
        assert recovered_body["error"] == INTERRUPTED_MESSAGE
        assert recovered_body["events"] == []
        assert recovered_body["result"] is None

        live_compact = client.get(f"/api/jobs/{live.id}", params={"compact": "true"})
        assert live_compact.status_code == 200
        assert live_compact.json()["status"] == "running"
        assert "events" not in live_compact.json()
        assert "result" not in live_compact.json()

        assert client.get("/api/jobs/missing").status_code == 404
        assert client.get("/api/jobs/missing", params={"compact": "true"}).status_code == 404
        cancelled = client.post(f"/api/jobs/{first.id}/cancel")
        assert cancelled.status_code == 400
    finally:
        release_second.set()
        release.set()
        wait_until(lambda: live.status in TERMINAL)
        wait_until(lambda: third.status in TERMINAL)


def test_startup_entry_attaches_and_recovers_only_when_enabled(tmp_path, monkeypatch):
    manager = JobManager()
    monkeypatch.setattr(backend_entry, "manager", manager)
    monkeypatch.setattr(backend_entry, "ROOT", tmp_path)

    assert backend_entry._configure_job_ledger() is True
    assert manager.ledger is not None
    path = tmp_path / "tmp" / "gui_jobs" / "jobs.sqlite3"
    assert manager.ledger.path == path
    assert not path.exists(), "空台账启动不应创建数据库"
    manager.attach_ledger(None)

    path.parent.mkdir(parents=True)
    JobLedger(path).insert(
        _record(
            "interrupted-at-startup",
            request_id="req-startup",
            status="queued",
            created_order=1,
        )
    )
    manager = JobManager()
    monkeypatch.setattr(backend_entry, "manager", manager)
    assert backend_entry._configure_job_ledger() is True
    row = JobLedger(path).get("interrupted-at-startup")
    assert row["status"] == "failed"
    assert row["error"] == INTERRUPTED_MESSAGE
    assert row["recovered"] == 1
    assert manager.jobs == {}
    assert not manager.hardware_lock.locked()
    manager.attach_ledger(None)
