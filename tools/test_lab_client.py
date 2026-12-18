"""用假 GUI 接口（FastAPI TestClient）验证 lab_client 的授权、空闲检查、运行、取消与收尾等待。

不启动真实 GUI，不连接硬件；时钟与等待由测试控制，每次等待推进假任务一拍。
"""
import json
from pathlib import Path

import httpx
import pytest
from fastapi import FastAPI, HTTPException, Request
from fastapi.testclient import TestClient

from lab_workflows import agent_readout
from lab_workflows.experiments.contracts import AgentReadout, ReadoutMetric, ReadoutTable
from tools import lab_client
from tools.lab_client import (
    EXIT_CLEANUP_UNCONFIRMED,
    EXIT_OK,
    EXIT_REFUSED,
    EXIT_RUN_FAILED,
    LabClient,
)

FIELDS = [
    {
        "name": "amp",
        "default": 0.1,
        "label": "幅度",
        "unit": "Vpp",
        "type": "float",
        "minimum": 0.0,
        "maximum": 1.0,
        "description": "不进入紧凑投影",
        "group": "basic",
        "read_only": False,
    },
    {
        "name": "mode",
        "default": "sine",
        "label": "模式",
        "unit": "",
        "type": "str",
        "options": [
            {"value": "sine", "label": "正弦"},
            {"value": "square", "label": "方波"},
        ],
        "read_only": False,
    },
    {
        "name": "freqs",
        "default": [10, 20],
        "label": "频率",
        "unit": "Hz",
        "type": "array",
        "minimum": 0,
        "maximum": None,
        "options": [],
        "read_only": False,
        "roles": ["scan"],
    },
]
WORKFLOW = {
    "run_step_id": "scan",
    "finish_step_id": "finish",
    "acquisition": [
        {"id": "prepare", "title": "准备", "dependencies": []},
        {"id": "scan", "title": "扫描", "dependencies": ["prepare"]},
        {"id": "finish", "title": "安全结束", "dependencies": []},
    ],
    "analysis": [
        {
            "id": "fit",
            "title": "拟合",
            "dependencies": [],
            "artifacts": ["fit.json"],
            "quality_gates": ["residual"],
            "parameters": ["amp"],
            "display_parameters": ["amp"],
        },
        {
            "id": "report",
            "title": "报告",
            "dependencies": ["fit"],
            "artifacts": [],
            "quality_gates": [],
            "parameters": [],
            "display_parameters": [],
        },
    ],
}
LEGACY_WORKFLOW = {
    "run_step_id": "prepare",
    "finish_step_id": "finish",
    "acquisition": [
        {"id": "prepare", "title": "准备", "dependencies": []},
        {"id": "finish", "title": "安全结束", "dependencies": []},
    ],
}


SCRIPT = "scripts/rf_phase_sensitivity/noise_breakdown_4states.py"


class FakeLab:
    """模拟 GUI 后端：任务每拍推进一次，取消后经若干拍安全收尾才进入 cancelled。"""

    def __init__(self):
        self.health = {
            "status": "ok", "hardware_busy": False, "queued_hardware_jobs": 0,
            "runtime_mode": "lab", "agent_api_version": 1,
            "agent_capabilities": ["compact_views", "readout"],
        }
        self.readout: AgentReadout | None = None
        self.jobs: dict[str, dict] = {}
        self.extra_jobs: list[dict] = []
        self.calls: list[tuple] = []
        self.http_requests: list[tuple[str, str, list[tuple[str, str]]]] = []
        self.run_ticks: int | None = 2  # None：永不自行完成
        self.cleanup_ticks: int | None = 1  # None：取消后永不收尾
        self.session: dict | None = None
        self.step_status = "completed"
        self.session_polls = 0
        self.reject_step_ids = False
        self.reject_request_id = False
        self.submit_failure: tuple[int, str, str | None] | None = None
        self.submit_bodies: list[dict] = []
        self.analyze_failure: tuple[int, str, str | None] | None = None
        self.analysis_response: dict = {
            "run_id": "run42",
            "revision": 2,
            "options": {"amp": 0.1},
            "steps": {
                "B01": {
                    "status": "completed",
                    "error": "",
                    "artifacts": ["fit.json"],
                    "files": {"fit.json": [1, 2]},
                    "parameters": {"amp": 0.1},
                },
                "B02": {"status": "failed", "error": "拟合失败", "artifacts": []},
            },
            "summary": {"status": "partial", "error": "拟合失败", "extra": "drop"},
            "fingerprint": {"raw": "drop"},
            "source_signature": {"hash": "drop"},
        }

    def new_job(self, kind):
        job_id = f"job{len(self.jobs) + 1}"
        self.jobs[job_id] = {
            "id": job_id, "kind": kind, "status": "queued", "stage": "queued", "percent": 0,
            "message": "等待执行", "result": None, "error": None, "_ticks": 0, "_cancel": None,
        }
        return self.jobs[job_id]

    def tick(self):
        for job in self.jobs.values():
            if job["status"] in lab_client.TERMINAL_STATUSES:
                continue
            if job["_cancel"] is not None:
                job["_cancel"] += 1
                if self.cleanup_ticks is not None and job["_cancel"] >= self.cleanup_ticks:
                    job.update(status="cancelled", message="已安全停止")
                    if self.session and self.session["job_id"] == job["id"]:
                        self.session["status"] = "closed"
                continue
            job["status"] = "running"
            job["_ticks"] += 1
            if job["kind"].startswith("experiment:") and self.run_ticks is not None and job["_ticks"] >= self.run_ticks:
                job.update(status="completed", stage="complete", percent=100,
                           result={"run_dir": r"D:\Code\exp_agent_run\data\fake\run1"})
            if job["kind"].startswith("script:") and self.run_ticks is not None and job["_ticks"] >= self.run_ticks:
                job.update(status="completed", stage="running", percent=None,
                           result={"exit_code": 0, "log_path": r"D:\Code\exp_agent_run\tmp\script_jobs\x.log"})
            if job["kind"].startswith("analysis:") and self.run_ticks is not None and job["_ticks"] >= self.run_ticks:
                job.update(status="completed", stage="complete", percent=100,
                           result={"run_dir": r"D:\Code\exp_agent_run\data\fake\run1"})
        session = self.session
        if session and session["status"] != "closed":
            if session["status"] == "queued":
                session["status"] = "waiting"
            elif session["pending_request"] == "steps" and self.run_ticks is not None:
                for step in session["_selected"]:
                    session["steps"][step] = {"status": self.step_status, "error": "", "artifacts": [f"{step}.npz"]}
                session.update(pending_request=None, revision=session["revision"] + 1, run_id="run42")
            elif session["pending_request"] == "finish":
                session["steps"]["finish"] = {"status": "completed", "error": "", "artifacts": []}
                session.update(status="closed", pending_request=None, safety_shutdown={"ok": True})
                self.jobs[session["job_id"]].update(status="completed", result={"run_id": "run42"})

    def public_session(self):
        return {key: value for key, value in self.session.items() if not key.startswith("_")}


def build_app(lab: FakeLab) -> FastAPI:
    app = FastAPI()
    experiments = {"one-shot": None, "session-exp": WORKFLOW, "legacy-flow": LEGACY_WORKFLOW}

    @app.middleware("http")
    async def record_http(request: Request, call_next):
        lab.http_requests.append(
            (request.method, request.url.path, list(request.query_params.multi_items()))
        )
        return await call_next(request)

    def experiment_or_404(experiment_id):
        if experiment_id not in experiments:
            raise HTTPException(404, "未知实验")
        return experiment_id

    @app.get("/api/health")
    def health():
        return lab.health

    @app.get("/api/jobs")
    def jobs():
        return [{"id": j["id"], "kind": j["kind"], "status": j["status"]} for j in lab.jobs.values()] + lab.extra_jobs

    @app.get("/api/jobs/{job_id}")
    def job(job_id: str, request: Request):
        payload = {k: v for k, v in lab.jobs[job_id].items() if not k.startswith("_")}
        params = request.query_params
        if params.get("view") == "compact":
            return lab_client._agent_views.project_job_summary(
                payload, job_id=job_id, compact=params.get("compact") == "true"
            )
        return payload

    @app.post("/api/jobs/{job_id}/cancel")
    def cancel(job_id: str):
        job = lab.jobs[job_id]
        lab.calls.append(("cancel", job_id))
        if job["status"] in lab_client.TERMINAL_STATUSES:
            raise HTTPException(400, "任务已经结束，无法取消")
        job["_cancel"] = 0
        return job

    @app.get("/api/experiments/{experiment_id}")
    def experiment(experiment_id: str, request: Request):
        experiment_or_404(experiment_id)
        payload = {
            "id": experiment_id,
            "title": experiment_id,
            "description": f"{experiment_id} 说明",
            "data_type": f"{experiment_id}-data",
            "archived": False,
        }
        params = request.query_params
        if params.get("view") == "compact":
            return lab_client._agent_views.project_show(
                payload, {"fields": FIELDS}, experiments[experiment_id],
                experiment_id=experiment_id, full=params.get("full") == "true",
            )
        return payload

    @app.get("/api/experiments/{experiment_id}/schema")
    def schema(experiment_id: str):
        experiment_or_404(experiment_id)
        return {"fields": FIELDS}

    @app.get("/api/experiments/{experiment_id}/workflow")
    def workflow(experiment_id: str):
        flow = experiments[experiment_or_404(experiment_id)]
        if flow is None:
            raise HTTPException(404, "Not Found")
        return flow

    @app.get("/api/experiments/{experiment_id}/runs/{run_id}/analysis")
    def analysis(experiment_id: str, run_id: str, request: Request):
        experiment_or_404(experiment_id)
        params = request.query_params
        if params.get("view") != "compact":
            return lab.analysis_response
        projected, summary = lab_client._agent_views.project_analysis_payload(
            experiment_id, run_id, lab.analysis_response)
        try:
            return agent_readout.compact_analysis(
                projected, summary, readout=lab.readout, table=params.get("table"),
                columns=params.getlist("columns") or None,
                limit=int(params.get("limit", "50")), offset=int(params.get("offset", "0")),
            )
        except LookupError as exc:
            raise HTTPException(404, str(exc)) from exc

    @app.post("/api/experiments/{experiment_id}/runs/{run_id}/analysis")
    def analyze(experiment_id: str, run_id: str, body: dict):
        experiment_or_404(experiment_id)
        lab.calls.append(("analyze", experiment_id, run_id, body))
        if lab.analyze_failure is not None:
            status, detail, code = lab.analyze_failure
            headers = {"X-Error-Code": code} if code else None
            raise HTTPException(status, detail, headers=headers)
        if run_id == "missing":
            raise HTTPException(404, "运行目录不存在")
        job = lab.new_job(f"analysis:{experiment_id}:{run_id}")
        return {key: value for key, value in job.items() if not key.startswith("_")}

    @app.post("/api/experiments/{experiment_id}/preflight")
    def preflight(experiment_id: str, body: dict):
        lab.calls.append(("preflight", experiment_id, body["parameters"]))
        errors = ["amp 超出安全限值"] if body["parameters"]["amp"] > 1 else []
        return {"ok": not errors, "errors": errors, "acquisition": []}

    @app.post("/api/experiments/{experiment_id}/runs")
    def runs(experiment_id: str, body: dict):
        lab.calls.append(("run", experiment_id, body["parameters"]))
        return lab.new_job(f"experiment:{experiment_id}")

    @app.post("/api/experiments/session-exp/sessions")
    def create_session(body: dict):
        if "step_ids" in body:
            lab.calls.append(("submit-session", body["parameters"], body["step_ids"]))
            lab.submit_bodies.append(body)
            if lab.reject_request_id and "request_id" in body:
                raise HTTPException(
                    422,
                    [{
                        "type": "extra_forbidden",
                        "loc": ["body", "request_id"],
                        "msg": "Extra inputs are not permitted",
                    }],
                )
            if lab.submit_failure is not None:
                status, detail, code = lab.submit_failure
                headers = {"X-Error-Code": code} if code else None
                raise HTTPException(status, detail, headers=headers)
            if lab.reject_step_ids:
                raise HTTPException(
                    422,
                    [{
                        "type": "extra_forbidden",
                        "loc": ["body", "step_ids"],
                        "msg": "Extra inputs are not permitted",
                    }],
                )
            job = lab.new_job("session:session-exp")
            lab.session = {
                "session_id": "s1", "job_id": job["id"], "revision": 0, "status": "queued",
                "parameters": body["parameters"], "steps": {}, "run_id": None,
                "pending_request": None, "error": None, "safety_shutdown": None,
                "_selected": list(body["step_ids"]),
            }
            return lab.public_session()
        lab.calls.append(("session", body["parameters"]))
        job = lab.new_job("session:session-exp")
        lab.session = {"session_id": "s1", "job_id": job["id"], "revision": 0, "status": "queued",
                       "parameters": body["parameters"], "steps": {}, "run_id": None, "pending_request": None,
                       "error": None, "safety_shutdown": None, "_selected": []}
        return lab.public_session()

    @app.get("/api/experiments/session-exp/sessions/s1")
    def get_session():
        lab.session_polls += 1
        return lab.public_session()

    @app.post("/api/experiments/session-exp/sessions/s1/steps")
    def steps(body: dict):
        assert body["revision"] == lab.session["revision"]
        lab.calls.append(("steps", body["step_ids"]))
        lab.session.update(pending_request="steps", _selected=body["step_ids"])
        return lab.public_session()

    @app.post("/api/experiments/session-exp/sessions/s1/finish")
    def finish(body: dict):
        assert body["revision"] == lab.session["revision"]
        lab.calls.append(("finish",))
        lab.session["pending_request"] = "finish"
        return lab.public_session()

    @app.post("/api/scripts/preflight")
    def script_preflight(body: dict):
        lab.calls.append(("script-preflight", body["path"], body["argv"]))
        if body["path"] != SCRIPT:
            raise HTTPException(400, "脚本未在当前版本（HEAD）中跟踪")
        return {"path": body["path"], "argv": body["argv"], "commit": "abc1234"}

    @app.post("/api/scripts/runs")
    def script_runs(body: dict):
        lab.calls.append(("script-run", body["path"], body["argv"]))
        return lab.new_job(f"script:{body['path']}")

    @app.post("/api/devices/{device_id}/refresh")
    def refresh(device_id: str):
        lab.calls.append(("refresh", device_id))
        return {"id": device_id, "timebase": 0.001}

    return app


@pytest.fixture
def lab():
    return FakeLab()


@pytest.fixture
def cli(lab, capsys):
    clock = {"now": 0.0}

    def sleep(seconds):
        clock["now"] += seconds
        lab.tick()

    client = LabClient(
        TestClient(build_app(lab)), poll_s=1.0, clock=lambda: clock["now"], sleep=sleep,
        log=lambda message: None, run_root=Path(r"D:\Code\exp_agent_run"),
    )

    def run(*argv):
        code = lab_client.main(list(argv), client=client)
        out = capsys.readouterr()
        return code, (json.loads(out.out) if out.out else None), out.err

    return run


def started(lab):
    return [call for call in lab.calls if call[0] in ("run", "session")]


# ---------------------------------------------------------------- 开始前拒绝


@pytest.mark.parametrize("health, extra_jobs", [
    ({"hardware_busy": True}, []),
    ({"queued_hardware_jobs": 1}, []),
    ({"runtime_mode": "dev"}, []),
    ({}, [{"id": "other", "kind": "experiment:x", "status": "running"}]),
])
def test_refuses_when_gui_not_idle(lab, cli, health, extra_jobs):
    lab.health.update(health)
    lab.extra_jobs = extra_jobs
    code, _, err = cli("run", "one-shot", "--allow", "one-shot")
    assert code == EXIT_REFUSED and "拒绝" in err
    assert not started(lab)


@pytest.mark.parametrize("args, message", [
    (["--allow", "session-exp"], "授权清单"),
    (["--allow", "one-shot", "--param", "bogus=1", "--allow-param", "bogus=0:1"], "schema"),
    (["--allow", "one-shot", "--param", "amp=0.2"], "未经 --allow-param"),
    (["--allow", "one-shot", "--allow-param", "amp=0:0.5", "--param", "amp=0.8"], "超出授权区间"),
    (["--allow", "one-shot", "--allow-param", "freqs=0:50", "--param", "freqs=[10,60]"], "超出授权区间"),
    (["--allow", "one-shot", "--allow-param", "amp=0:0.5", "--param", "amp=\"0.2\""], "数值区间"),
    (["--allow", "one-shot", "--allow-param", "mode=sine|square", "--param", "mode=dc"], "授权候选"),
])
def test_refuses_unauthorized_requests(lab, cli, args, message):
    code, _, err = cli("run", "one-shot", *args)
    assert code == EXIT_REFUSED and message in err
    assert not lab.calls


def test_preflight_failure_does_not_start(lab, cli):
    code, _, err = cli("run", "one-shot", "--allow", "one-shot", "--allow-param", "amp=0:5", "--param", "amp=2")
    assert code == EXIT_REFUSED and "预检未通过" in err
    assert not started(lab)


def test_dry_run_only_preflights_with_defaults_merged(lab, cli):
    code, report, _ = cli("run", "one-shot", "--allow", "one-shot", "--allow-param", "mode=sine|square",
                          "--param", "mode=square", "--dry-run")
    assert code == EXIT_OK and report["status"] == "dry_run"
    assert report["parameters"] == {"amp": 0.1, "mode": "square", "freqs": [10, 20]}
    assert not started(lab)


# ---------------------------------------------------------------- 运行


def test_one_shot_run_completes_and_reports(lab, cli):
    code, report, _ = cli("run", "one-shot", "--allow", "one-shot", "--allow-param", "amp=0:0.5", "--param", "amp=0.3",
                          "--full")
    assert code == EXIT_OK
    assert report["status"] == "completed" and report["mode"] == "job"
    assert report["parameters"]["amp"] == 0.3 and report["authorized_params"] == {"amp": "0:0.5"}
    assert report["run_dir"] == r"D:\Code\exp_agent_run\data\fake\run1"
    assert started(lab) == [("run", "one-shot", {"amp": 0.3, "mode": "sine", "freqs": [10, 20]})]
    assert not [call for call in lab.calls if call[0] == "cancel"]


def test_progress_log_records_stage_changes_and_ten_percent_steps():
    lines: list[str] = []
    client = LabClient(httpx.Client(base_url="http://unused"), log=lines.append)
    record = client._progress_logger("job1")
    for percent in range(0, 101):
        record({"status": "running", "stage": "scan", "percent": percent, "message": f"点 {percent}"})
    record({"status": "running", "stage": "save", "percent": 100})
    record({"status": "completed", "stage": "complete", "percent": 100})
    assert len(lines) == 11 + 2
    assert lines[0].startswith("[job1] running scan 0%") and lines[-1].startswith("[job1] completed complete 100%")


def test_run_terminal_output_is_compact_by_default(lab, cli):
    code, report, _ = cli("run", "session-exp", "--allow", "session-exp")
    assert code == EXIT_OK and report["status"] == "completed" and report["mode"] == "session"
    for key in ("parameters", "authorized_params", "preflight", "result", "step_states"):
        assert key not in report
    assert report["steps"] == {"prepare": "completed", "scan": "completed", "finish": "completed"}
    assert report["safety_shutdown"]["ok"]
    assert report["run_dir"] == str(Path(r"D:\Code\exp_agent_run") / "data" / "session-exp-data" / "run42")
    assert report["next"] == ["results session-exp run42 --text", "analysis session-exp run42"]


def test_session_runs_selected_steps_then_safe_finish(lab, cli):
    code, report, _ = cli("run", "session-exp", "--allow", "session-exp", "--full")
    assert code == EXIT_OK and report["status"] == "completed" and report["mode"] == "session"
    names = [call[0] for call in lab.calls]
    assert names == ["preflight", "session", "steps", "finish"]
    assert ("steps", ["prepare", "scan"]) in lab.calls
    assert report["run_dir"] == str(Path(r"D:\Code\exp_agent_run") / "data" / "session-exp-data" / "run42")
    assert report["step_states"]["scan"]["artifacts"] == ["scan.npz"]


def test_session_failed_step_still_finishes_and_exits_nonzero(lab, cli):
    lab.step_status = "failed"
    code, report, _ = cli("run", "session-exp", "--allow", "session-exp", "--steps", "prepare")
    assert code == EXIT_RUN_FAILED
    assert ("finish",) in lab.calls and ("steps", ["prepare"]) in lab.calls


def test_session_rejects_finish_or_unknown_step(lab, cli):
    code, _, err = cli("run", "session-exp", "--allow", "session-exp", "--steps", "finish")
    assert code == EXIT_REFUSED and "不可直接选择" in err
    assert not lab.calls


def test_submit_returns_immediately_after_single_session_post(lab, cli):
    code, report, err = cli(
        "submit", "session-exp", "--allow", "session-exp",
        "--steps", "prepare,scan", "--allow-param", "amp=0:0.5", "--param", "amp=0.2",
    )
    assert code == EXIT_OK, err
    assert report["experiment_id"] == "session-exp" and report["mode"] == "session"
    assert report["steps"] == ["prepare", "scan"]
    assert report["parameters"] == {"amp": 0.2, "mode": "sine", "freqs": [10, 20]}
    assert report["authorized_params"] == {"amp": "0:0.5"}
    assert report["session_id"] == "s1" and report["job_id"] == "job1"
    assert report["status"] == "queued" and report["preflight"]["ok"] is True
    assert [call[0] for call in lab.calls] == ["preflight", "submit-session"]
    assert lab.calls[1] == (
        "submit-session",
        {"amp": 0.2, "mode": "sine", "freqs": [10, 20]},
        ["prepare", "scan"],
    )
    assert lab.session_polls == 0
    assert lab.jobs["job1"]["status"] == "queued"
    assert not [call for call in lab.calls if call[0] in ("session", "steps", "finish", "run", "cancel")]


def test_submit_dry_run_only_preflights_without_creating_session(lab, cli):
    code, report, err = cli(
        "submit", "session-exp", "--allow", "session-exp", "--steps", "prepare,scan",
        "--allow-param", "amp=0:5", "--param", "amp=0.2", "--dry-run",
    )
    assert code == EXIT_OK, err
    assert report["status"] == "dry_run" and report["steps"] == ["prepare", "scan"]
    assert report["parameters"]["amp"] == 0.2 and report["preflight"]["ok"] is True
    assert "session_id" not in report and "job_id" not in report
    assert [call[0] for call in lab.calls] == ["preflight"]
    assert not lab.jobs


@pytest.mark.parametrize("args, message", [
    ([], "显式指定非空"),
    (["--steps", ""], "显式指定非空"),
    (["--steps", "prepare,prepare"], "不能重复"),
    (["--steps", "prepare,finish"], "结束节点"),
    (["--steps", "prepare,bogus"], "未知或不可提交"),
])
def test_submit_rejects_invalid_explicit_steps_before_preflight(lab, cli, args, message):
    code, _, err = cli("submit", "session-exp", "--allow", "session-exp", *args)
    assert code == EXIT_REFUSED and message in err
    assert not lab.calls and not lab.jobs


def test_submit_requires_explicit_session_mode(lab, cli):
    code, _, err = cli("submit", "one-shot", "--allow", "one-shot", "--steps", "prepare")
    assert code == EXIT_REFUSED and "仅分步会话" in err
    assert not lab.calls and not lab.jobs


def test_submit_reuses_run_authorization_and_preflight(lab, cli):
    code, _, err = cli("submit", "session-exp", "--allow", "other", "--steps", "prepare")
    assert code == EXIT_REFUSED and "授权清单" in err and not lab.calls

    code, _, err = cli(
        "submit", "session-exp", "--allow", "session-exp", "--steps", "prepare",
        "--allow-param", "amp=0:0.5", "--param", "amp=0.8",
    )
    assert code == EXIT_REFUSED and "超出授权区间" in err and not lab.calls

    code, _, err = cli(
        "submit", "session-exp", "--allow", "session-exp", "--steps", "prepare",
        "--allow-param", "amp=0:5", "--param", "amp=2",
    )
    assert code == EXIT_REFUSED and "预检未通过" in err
    assert [call[0] for call in lab.calls] == ["preflight"]
    assert not lab.jobs


def test_submit_old_server_422_refuses_without_fallback(lab, cli):
    lab.reject_step_ids = True
    code, report, err = cli("submit", "session-exp", "--allow", "session-exp", "--steps", "prepare")
    assert code == EXIT_REFUSED and report is None
    assert "后台提交被拒绝" in err and "422" in err
    assert [call[0] for call in lab.calls] == ["preflight", "submit-session"]
    assert not lab.jobs


@pytest.mark.parametrize("mode, fragment", [
    ("transport", "后台提交结果未知"),
    ("non_json", "后台提交结果未知"),
    ("missing_ids", "缺少有效 session_id/job_id"),
])
def test_submit_lost_or_bad_response_says_check_status_without_rerun(mode, fragment):
    requests: list[tuple[str, str]] = []

    def handle(request: httpx.Request) -> httpx.Response:
        requests.append((request.method, request.url.path))
        if request.method == "GET":
            payloads = {
                "/api/experiments/session-exp": {
                    "id": "session-exp", "title": "session-exp",
                    "data_type": "session-exp-data", "archived": False,
                },
                "/api/experiments/session-exp/schema": {"fields": FIELDS},
                "/api/experiments/session-exp/workflow": WORKFLOW,
                "/api/health": {
                    "status": "ok", "runtime_mode": "lab", "hardware_busy": False,
                    "queued_hardware_jobs": 0,
                    "agent_api_version": 1, "agent_capabilities": ["compact_views"],
                },
                "/api/jobs": [],
            }
            return httpx.Response(200, json=payloads[request.url.path])
        if request.url.path == "/api/experiments/session-exp/preflight":
            return httpx.Response(200, json={"ok": True, "errors": [], "acquisition": []})
        if request.url.path == "/api/experiments/session-exp/sessions":
            if mode == "transport":
                raise httpx.ReadTimeout("response lost")
            if mode == "non_json":
                return httpx.Response(200, text="<html>lost</html>")
            return httpx.Response(200, json={"status": "queued"})
        raise AssertionError((request.method, request.url.path))

    http = httpx.Client(
        base_url="http://lab.test",
        transport=httpx.MockTransport(handle),
        trust_env=False,
    )
    try:
        with pytest.raises(lab_client.LabClientError) as excinfo:
            LabClient(http, log=lambda _: None).submit(
                "session-exp",
                allowed_experiments=["session-exp"],
                bounds=[],
                overrides={},
                steps=["prepare"],
            )
    finally:
        http.close()
    assert fragment in str(excinfo.value) and "勿直接重跑" in str(excinfo.value)
    assert [path for method, path in requests if method == "POST"] == [
        "/api/experiments/session-exp/preflight",
        "/api/experiments/session-exp/sessions",
    ]


def test_submit_keyboard_interrupt_during_post_reports_unknown_state(lab, cli, monkeypatch):
    original_post = LabClient.post

    def interrupted(self, path, body=None):
        if path.endswith("/sessions"):
            raise KeyboardInterrupt
        return original_post(self, path, body)

    monkeypatch.setattr(LabClient, "post", interrupted)
    code, report, err = cli("submit", "session-exp", "--allow", "session-exp", "--steps", "prepare")
    assert code == EXIT_REFUSED and report is None
    assert "后台提交结果未知" in err and "勿直接重跑" in err
    assert [call[0] for call in lab.calls] == ["preflight"]
    assert not lab.jobs


# ---------------------------------------------------------------- 超时、取消与收尾


def test_timeout_cancels_and_waits_for_safe_cleanup(lab, cli):
    lab.run_ticks, lab.cleanup_ticks = None, 3
    code, report, _ = cli("run", "one-shot", "--allow", "one-shot", "--timeout", "5")
    assert code == EXIT_RUN_FAILED
    assert report["interrupted"] == "timeout" and report["status"] == "cancelled"
    assert ("cancel", "job1") in lab.calls


def test_session_timeout_cancels_session_job(lab, cli):
    lab.run_ticks = None
    code, report, _ = cli("run", "session-exp", "--allow", "session-exp", "--timeout", "5")
    assert code == EXIT_RUN_FAILED and report["status"] == "cancelled"
    assert ("cancel", "job1") in lab.calls and ("finish",) not in lab.calls


def test_cleanup_not_confirmed_exits_with_dedicated_code(lab, cli):
    lab.run_ticks, lab.cleanup_ticks = None, None
    code, _, err = cli("run", "one-shot", "--allow", "one-shot", "--timeout", "3", "--cleanup-timeout", "4")
    assert code == EXIT_CLEANUP_UNCONFIRMED and "安全收尾未确认" in err


def test_keyboard_interrupt_cancels_before_exit(lab, cli, monkeypatch):
    lab.run_ticks = None
    original = LabClient.wait_job
    state = {"first": True}

    def interrupted(self, job_id, deadline):
        if state.pop("first", False):
            raise KeyboardInterrupt
        return original(self, job_id, deadline)

    monkeypatch.setattr(LabClient, "wait_job", interrupted)
    code, report, _ = cli("run", "one-shot", "--allow", "one-shot")
    assert code == EXIT_RUN_FAILED
    assert report["interrupted"] == "keyboard_interrupt" and report["status"] == "cancelled"


def test_cancel_command_waits_until_terminal(lab, cli):
    lab.run_ticks = None
    lab.new_job("experiment:one-shot")
    code, report, _ = cli("cancel", "job1")
    assert code == EXIT_OK and report["status"] == "cancelled"


def _old_gui_no_agent_api(lab):
    lab.health.pop("agent_api_version", None)
    lab.health.pop("agent_capabilities", None)


def _test_client_for(lab):
    clock = {"now": 0.0}

    def sleep(seconds):
        clock["now"] += seconds
        lab.tick()

    return LabClient(
        TestClient(build_app(lab)),
        poll_s=1.0,
        clock=lambda: clock["now"],
        sleep=sleep,
        log=lambda _: None,
        run_root=Path(r"D:\Code\exp_agent_run"),
    )


def test_cancel_cli_old_gui_without_agent_api_version_posts_cancel_and_uses_raw_job(lab, cli):
    _old_gui_no_agent_api(lab)
    lab.run_ticks = None
    lab.new_job("experiment:one-shot")
    code, report, err = cli("cancel", "job1")
    assert code == EXIT_OK and err == ""
    assert report == {"job_id": "job1", "status": "cancelled", "message": "已安全停止"}
    assert ("cancel", "job1") in lab.calls
    assert not [item for item in lab.http_requests if item[1] == "/api/health"]
    raw_gets = [
        item for item in lab.http_requests
        if item[0] == "GET" and item[1] == "/api/jobs/job1"
    ]
    assert raw_gets and all(query == [] for _, _, query in raw_gets)


def test_cancel_mcp_old_gui_without_agent_api_version_posts_cancel_and_uses_raw_job(lab):
    from tools import lab_mcp_server

    _old_gui_no_agent_api(lab)
    lab.run_ticks = None
    lab.new_job("experiment:one-shot")
    outcome = lab_mcp_server.call_cancel(_test_client_for(lab), "job1", cleanup_timeout=5.0)
    assert outcome["exit_code"] == EXIT_OK
    assert outcome["report"] == {
        "job_id": "job1", "status": "cancelled", "message": "已安全停止",
    }
    assert ("cancel", "job1") in lab.calls
    assert not [item for item in lab.http_requests if item[1] == "/api/health"]
    raw_gets = [
        item for item in lab.http_requests
        if item[0] == "GET" and item[1] == "/api/jobs/job1"
    ]
    assert raw_gets and all(query == [] for _, _, query in raw_gets)


def test_cancel_old_gui_wait_timeout_exits_cleanup_unconfirmed(lab, cli):
    _old_gui_no_agent_api(lab)
    lab.run_ticks, lab.cleanup_ticks = None, None
    lab.new_job("experiment:one-shot")
    code, report, err = cli("cancel", "job1", "--cleanup-timeout", "3")
    assert code == EXIT_CLEANUP_UNCONFIRMED
    assert report is None and "安全收尾未确认" in err
    assert ("cancel", "job1") in lab.calls
    assert not [item for item in lab.http_requests if item[1] == "/api/health"]


def test_mcp_cancel_old_gui_wait_timeout_returns_exit_3(lab):
    from tools import lab_mcp_server

    _old_gui_no_agent_api(lab)
    lab.run_ticks, lab.cleanup_ticks = None, None
    lab.new_job("experiment:one-shot")
    outcome = lab_mcp_server.call_cancel(_test_client_for(lab), "job1", cleanup_timeout=3.0)
    assert outcome["exit_code"] == EXIT_CLEANUP_UNCONFIRMED
    assert "安全收尾未确认" in outcome["error"]
    assert ("cancel", "job1") in lab.calls
    assert not [item for item in lab.http_requests if item[1] == "/api/health"]


def test_cancel_wait_version_mismatch_is_cleanup_unconfirmed(lab, cli, monkeypatch):
    lab.run_ticks = None
    lab.new_job("experiment:one-shot")

    def mismatch(self, job_id):
        raise lab_client.LabClientError("运行目录 GUI 版本过旧，需要发布：模拟等待中版本不符")

    monkeypatch.setattr(LabClient, "_raw_job", mismatch)
    code, report, err = cli("cancel", "job1")
    assert code == EXIT_CLEANUP_UNCONFIRMED
    assert report is None and "安全收尾未确认" in err and "版本不符" in err
    assert ("cancel", "job1") in lab.calls


def test_old_gui_still_refuses_run_submit_script_run_and_read_only_queries(lab, cli):
    _old_gui_no_agent_api(lab)
    for argv in (
        ["list"],
        ["show", "session-exp"],
        ["run", "one-shot", "--allow", "one-shot"],
        ["submit", "session-exp", "--allow", "session-exp", "--steps", "prepare"],
        ["script-run", SCRIPT, "--allow-script", SCRIPT],
    ):
        code, report, err = cli(*argv)
        assert code == EXIT_REFUSED and report is None
        assert "运行目录 GUI 版本过旧，需要发布" in err
    assert not lab.calls
    assert not [item for item in lab.http_requests if item[0] == "POST"]


# ---------------------------------------------------------------- 代跑脚本


def script_started(lab):
    return [call for call in lab.calls if call[0] == "script-run"]


def test_script_run_passes_argv_after_separator_and_reports(lab, cli):
    code, report, _ = cli("script-run", SCRIPT, "--allow-script", SCRIPT, "--", "--vpp", "0.2", "--skip-const-z")
    assert code == EXIT_OK
    assert report["status"] == "completed" and report["job_id"] == "job1"
    assert report["argv"] == ["--vpp", "0.2", "--skip-const-z"]
    assert report["preflight"]["commit"] == "abc1234"
    assert report["result"]["log_path"].endswith("x.log")
    assert script_started(lab) == [("script-run", SCRIPT, ["--vpp", "0.2", "--skip-const-z"])]


def test_script_run_requires_matching_allow(lab, cli):
    # 缺 --allow-script：argparse 以退出码 2 结束，与 EXIT_REFUSED 一致。
    with pytest.raises(SystemExit) as missing:
        cli("script-run", SCRIPT)
    assert missing.value.code == EXIT_REFUSED
    code, _, err = cli("script-run", SCRIPT, "--allow-script", "scripts/other.py")
    assert code == EXIT_REFUSED and "--allow-script" in err
    assert not script_started(lab) and not [c for c in lab.calls if c[0] == "script-preflight"]


def test_script_run_preflight_rejection_does_not_start(lab, cli):
    other = "scripts/unreleased.py"
    code, _, err = cli("script-run", other, "--allow-script", other)
    assert code == EXIT_REFUSED and "未在当前版本" in err
    assert not script_started(lab)


def test_script_run_dry_run_only_preflights(lab, cli):
    code, report, _ = cli("script-run", SCRIPT, "--allow-script", SCRIPT, "--dry-run", "--", "--vpp", "0.1")
    assert code == EXIT_OK and report["status"] == "dry_run"
    assert ("script-preflight", SCRIPT, ["--vpp", "0.1"]) in lab.calls
    assert not script_started(lab)


def test_script_run_refuses_when_gui_busy(lab, cli):
    lab.health["hardware_busy"] = True
    code, _, _ = cli("script-run", SCRIPT, "--allow-script", SCRIPT)
    assert code == EXIT_REFUSED and not script_started(lab)


def test_script_run_timeout_cancels_and_waits_for_cleanup(lab, cli):
    lab.run_ticks, lab.cleanup_ticks = None, 3
    code, report, _ = cli("script-run", SCRIPT, "--allow-script", SCRIPT, "--timeout", "5")
    assert code == EXIT_RUN_FAILED
    assert report["interrupted"] == "timeout" and report["status"] == "cancelled"
    assert ("cancel", "job1") in lab.calls


def test_script_run_unconfirmed_cleanup_exits_with_dedicated_code(lab, cli):
    lab.run_ticks, lab.cleanup_ticks = None, None
    code, _, err = cli("script-run", SCRIPT, "--allow-script", SCRIPT, "--timeout", "3", "--cleanup-timeout", "4")
    assert code == EXIT_CLEANUP_UNCONFIRMED and "安全收尾未确认" in err


# ---------------------------------------------------------------- 只读查询


def test_show_lists_fields_and_steps(cli):
    code, report, _ = cli("show", "session-exp")
    assert code == EXIT_OK and report == {
        "experiment_id": "session-exp",
        "title": "session-exp",
        "description": "session-exp 说明",
        "data_type": "session-exp-data",
        "mode": "session",
        "fields": [
            {"name": "amp", "default": 0.1, "label": "幅度", "unit": "Vpp"},
            {"name": "mode", "default": "sine", "label": "模式", "unit": ""},
            {"name": "freqs", "default": [10, 20], "label": "频率", "unit": "Hz"},
        ],
        "steps": [
            {"id": "prepare", "title": "准备", "dependencies": []},
            {"id": "scan", "title": "扫描", "dependencies": ["prepare"]},
            {"id": "finish", "title": "安全结束", "dependencies": []},
        ],
        "finish_step_id": "finish",
    }

    code, report, _ = cli("show", "session-exp", "--full")
    assert code == EXIT_OK and report["mode"] == "session"
    assert report["description"] == "session-exp 说明"
    assert [field["name"] for field in report["fields"]] == ["amp", "mode", "freqs"]
    assert report["fields"] == [
        {
            "name": "amp",
            "default": 0.1,
            "label": "幅度",
            "unit": "Vpp",
            "type": "float",
            "minimum": 0.0,
            "maximum": 1.0,
            "read_only": False,
        },
        {
            "name": "mode",
            "default": "sine",
            "label": "模式",
            "unit": "",
            "type": "str",
            "options": [
                {"value": "sine", "label": "正弦"},
                {"value": "square", "label": "方波"},
            ],
            "read_only": False,
        },
        {
            "name": "freqs",
            "default": [10, 20],
            "label": "频率",
            "unit": "Hz",
            "type": "array",
            "minimum": 0,
            "options": [],
            "read_only": False,
        },
    ]
    assert report["steps"] == [
        {"id": "prepare", "title": "准备", "dependencies": []},
        {"id": "scan", "title": "扫描", "dependencies": ["prepare"]},
        {"id": "finish", "title": "安全结束", "dependencies": []},
    ]
    assert report["finish_step_id"] == "finish"
    assert report["analysis_steps"] == [
        {
            "id": "fit",
            "title": "拟合",
            "dependencies": [],
            "artifacts": ["fit.json"],
            "quality_gates": ["residual"],
            "parameters": ["amp"],
            "display_parameters": ["amp"],
        },
        {"id": "report", "title": "报告", "dependencies": ["fit"]},
    ]


def test_show_old_flow_without_analysis_and_job_mode(cli):
    code, report, _ = cli("show", "legacy-flow")
    assert code == EXIT_OK and report["mode"] == "session"
    assert report["steps"] == [
        {"id": "prepare", "title": "准备", "dependencies": []},
        {"id": "finish", "title": "安全结束", "dependencies": []},
    ]
    assert report["finish_step_id"] == "finish"
    assert "analysis_steps" not in report
    assert report["description"] == "legacy-flow 说明"

    code, report, _ = cli("show", "legacy-flow", "--full")
    assert code == EXIT_OK and report["mode"] == "session"
    assert report["description"] == "legacy-flow 说明"
    assert report["analysis_steps"] == []

    code, report, _ = cli("show", "one-shot")
    assert code == EXIT_OK and report["mode"] == "job"
    assert set(report) == {"experiment_id", "title", "description", "data_type", "mode", "fields"}

    code, report, _ = cli("show", "one-shot", "--full")
    assert code == EXIT_OK and report["mode"] == "job"
    assert report["description"] == "one-shot 说明"
    assert set(report) == {
        "experiment_id",
        "title",
        "description",
        "data_type",
        "mode",
        "fields",
        "metrics",
    }
    assert report["metrics"] == []


def test_wait_returns_terminal_summary_without_cancel(lab, cli):
    lab.run_ticks = 2
    job = lab.new_job("experiment:one-shot")
    code, report, err = cli("wait", job["id"], "--timeout", "10")
    assert code == EXIT_OK, err
    assert report["job_id"] == job["id"] and report["status"] == "completed"
    assert "events" not in report
    assert "run_dir" in report
    assert lab.calls == []


def test_wait_timeout_exits_2_without_cancel_or_mutation(lab, cli):
    lab.run_ticks = None
    job = lab.new_job("experiment:one-shot")
    code, report, err = cli("wait", job["id"], "--timeout", "3")
    assert code == EXIT_REFUSED
    assert report is None
    assert "等待超时" in err and "未请求取消" in err
    assert job["status"] == "running"
    assert lab.calls == []


def test_wait_keyboard_interrupt_exits_2_without_cancel(lab, cli, monkeypatch):
    job = lab.new_job("experiment:one-shot")

    def interrupted(self, job_id, timeout=3600.0):
        raise KeyboardInterrupt

    monkeypatch.setattr(LabClient, "wait_job_summary", interrupted)
    code, report, err = cli("wait", job["id"])
    assert code == EXIT_REFUSED
    assert report is None
    assert "等待已中断" in err and "未请求取消" in err
    assert lab.calls == []
    assert job["status"] == "queued"


def test_analysis_projects_state_and_steps(cli):
    code, report, err = cli("analysis", "session-exp", "run42")
    assert code == EXIT_OK, err
    assert report == {
        "experiment_id": "session-exp",
        "run_id": "run42",
        "revision": 2,
        "status": "partial",
        "error": "拟合失败",
        "options": {"amp": 0.1},
        "steps": [
            {"id": "B01", "status": "completed", "error": "", "artifact_count": 1},
            {"id": "B02", "status": "failed", "error": "拟合失败", "artifact_count": 0},
        ],
        "summary": {"status": "partial", "error": "拟合失败", "extra": "drop"},
    }


def test_analysis_compact_readout_table_and_full(lab, cli):
    lab.readout = AgentReadout(
        tables=(ReadoutTable("rows", "rows", ("amp", "tag"), "逐行"),),
        metrics=(ReadoutMetric("best_amp", "Vpp", "最佳幅度", table="rows", column="amp",
                               reduce="max", at=("tag",)),),
    )
    lab.analysis_response["summary"]["rows"] = [{"amp": 0.1, "tag": "a"}, {"amp": 0.3, "tag": "b"}]
    code, report, err = cli("analysis", "session-exp", "run42", "--table", "rows", "--columns", "amp")
    assert code == EXIT_OK, err
    # 取表时 readout 用精简形，不含 meaning 与 source。
    assert report["readout"] == [{"name": "best_amp", "value": 0.3, "unit": "Vpp", "status": "ok", "at": {"tag": "b"}}]
    assert report["table"]["rows"] == [[0.1], [0.3]] and report["summary"]["rows"]["_table"] == 2
    assert lab.http_requests[-1][2] == [
        ("view", "compact"), ("table", "rows"), ("columns", "amp"), ("limit", "50"), ("offset", "0")]
    code, raw, err = cli("analysis", "session-exp", "run42", "--full")
    assert code == EXIT_OK, err
    assert raw == lab.analysis_response and lab.http_requests[-1][2] == []
    code, report, err = cli("analysis", "session-exp", "run42", "--table", "nope")
    assert code == EXIT_REFUSED and report is None and "可取的表：rows" in err


def test_analysis_get_uses_long_read_timeout(capsys):
    compact = {
        "experiment_id": "one-shot", "run_id": "run1", "revision": 0, "status": None, "error": None,
        "options": {}, "steps": [], "summary": {},
    }
    code, http, out = _run_with_response(
        capsys, ["analysis", "one-shot", "run1"], httpx.Response(200, json=compact))
    assert code == EXIT_OK, out.err
    assert json.loads(out.out) == compact
    timeouts = {path.split("?")[0]: kwargs.get("timeout") for _, path, _, kwargs in http.calls}
    assert timeouts["/api/experiments/one-shot/runs/run1/analysis"] >= 60
    assert timeouts["/api/health"] is None
    assert lab_client.ANALYSIS_TIMEOUT_S >= 60


def test_analyze_posts_once_returns_job_and_waits_with_existing_wait(lab, cli):
    code, report, err = cli(
        "analyze", "session-exp", "run42", "--revision", "2",
        "--steps", "B01,B02", "--param", "THRESH=0.5", "--param", "MODE=fast",
    )
    assert code == EXIT_OK, err
    assert report == {
        "experiment_id": "session-exp",
        "run_id": "run42",
        "revision": 2,
        "steps": ["B01", "B02"],
        "analysis_parameters": {"THRESH": 0.5, "MODE": "fast"},
        "job_id": "job1",
        "status": "queued",
        "message": "等待执行",
    }
    expected_call = (
        "analyze",
        "session-exp",
        "run42",
        {
            "revision": 2,
            "step_ids": ["B01", "B02"],
            "analysis_parameters": {"THRESH": 0.5, "MODE": "fast"},
        },
    )
    assert lab.calls == [expected_call]
    assert lab.jobs["job1"]["status"] == "queued"
    code, waited, err = cli("wait", report["job_id"], "--timeout", "5")
    assert code == EXIT_OK, err
    assert waited["job_id"] == "job1" and waited["status"] == "completed"
    assert lab.calls == [expected_call]


def test_analyze_defaults_parameters_to_empty_object(lab, cli):
    code, report, err = cli("analyze", "session-exp", "run42", "--revision", "0", "--steps", "B01")
    assert code == EXIT_OK, err
    assert report["analysis_parameters"] == {} and report["steps"] == ["B01"]
    assert lab.calls[-1] == (
        "analyze", "session-exp", "run42",
        {"revision": 0, "step_ids": ["B01"], "analysis_parameters": {}},
    )


def test_analyze_does_not_require_idle_or_check_health(lab, cli):
    lab.health.update(hardware_busy=True, queued_hardware_jobs=2, runtime_mode="dev")
    code, report, err = cli(
        "analyze", "session-exp", "run42", "--revision", "2", "--steps", "B01"
    )
    assert code == EXIT_OK, err
    assert report["job_id"] == "job1"
    assert [call[0] for call in lab.calls] == ["analyze"]


@pytest.mark.parametrize("args, message", [
    (["--steps", "B01"], "revision"),
    (["--revision", "-1", "--steps", "B01"], "非负"),
    (["--revision", "2"], "显式指定非空步骤"),
    (["--revision", "2", "--steps", ""], "显式指定非空步骤"),
    (["--revision", "2", "--steps", "B01,B01"], "不能重复"),
    (["--revision", "2", "--steps", "B01", "--param", "bad"], "名称=值"),
])
def test_analyze_rejects_invalid_inputs_before_http(lab, cli, args, message):
    code, report, err = cli("analyze", "session-exp", "run42", *args)
    assert code == EXIT_REFUSED and report is None and message in err
    assert lab.calls == [] and not lab.jobs


@pytest.mark.parametrize("experiment_id, run_id, kwargs", [
    ("../x", "run42", {"revision": 2, "steps": ["B01"]}),
    ("session-exp", "../x", {"revision": 2, "steps": ["B01"]}),
    ("session-exp", "run42", {"revision": True, "steps": ["B01"]}),
    ("session-exp", "run42", {"revision": "2", "steps": ["B01"]}),
    ("session-exp", "run42", {"revision": 1.0, "steps": ["B01"]}),
    ("session-exp", "run42", {"revision": 2, "steps": None}),
    ("session-exp", "run42", {"revision": 2, "steps": []}),
    ("session-exp", "run42", {"revision": 2, "steps": "B01"}),
    ("session-exp", "run42", {"revision": 2, "steps": ["B01", ""]}),
    ("session-exp", "run42", {"revision": 2, "steps": ["B01", 1]}),
    ("session-exp", "run42", {"revision": 2, "steps": ["B01"], "analysis_parameters": ["bad"]}),
])
def test_analyze_client_validates_inputs_without_http(experiment_id, run_id, kwargs):
    http = _StubHttp(httpx.Response(200, json={"id": "job1"}))
    with pytest.raises(lab_client.LabClientError):
        LabClient(http).analyze(experiment_id, run_id, **kwargs)
    assert http.calls == []


@pytest.mark.parametrize("status, detail, code", [
    (409, "分析修订已改变，请刷新后重试", "revision_conflict"),
    (409, "该运行目录的分析正在执行", "analysis_running"),
    (409, "对比任务正在执行", "comparison_running"),
    (409, "该实验没有独立离线分析器", "no_analyzer"),
    (422, "未知分析步骤：B99", None),
    (404, "运行目录不存在", None),
])
def test_analyze_http_errors_preserve_status_detail_and_code_without_retry(
    lab, cli, status, detail, code
):
    lab.analyze_failure = (status, detail, code)
    result_code, report, err = cli(
        "analyze", "session-exp", "run42", "--revision", "2", "--steps", "B01"
    )
    assert result_code == EXIT_REFUSED and report is None
    assert str(status) in err and detail in err
    if code is not None:
        assert code in err and "X-Error-Code" in err
    assert [call[0] for call in lab.calls] == ["analyze"]
    assert not lab.jobs


@pytest.mark.parametrize("mode, fragment", [
    ("transport", "分析提交结果未知"),
    ("non_json", "分析提交结果未知"),
    ("non_dict", "响应格式不符合预期"),
    ("missing_id", "缺少有效 job_id"),
    ("empty_id", "缺少有效 job_id"),
])
def test_analyze_lost_or_bad_response_checks_status_without_rerun(mode, fragment):
    requests: list[tuple[str, str, Any]] = []

    def handle(request: httpx.Request) -> httpx.Response:
        requests.append((request.method, request.url.path, json.loads(request.content)))
        if mode == "transport":
            raise httpx.ReadTimeout("response lost")
        if mode == "non_json":
            return httpx.Response(200, text="<html>lost</html>")
        if mode == "non_dict":
            return httpx.Response(200, json=["not-object"])
        if mode == "missing_id":
            return httpx.Response(200, json={"status": "queued"})
        return httpx.Response(200, json={"id": ""})

    http = httpx.Client(
        base_url="http://lab.test",
        transport=httpx.MockTransport(handle),
        trust_env=False,
    )
    try:
        with pytest.raises(lab_client.LabClientError) as excinfo:
            LabClient(http, log=lambda _: None).analyze(
                "session-exp",
                "run42",
                revision=2,
                steps=["B01", "B02"],
                analysis_parameters={"THRESH": 0.5},
            )
    finally:
        http.close()
    error = str(excinfo.value)
    assert fragment in error and "先查状态" in error and "勿直接重跑" in error
    assert requests == [(
        "POST",
        "/api/experiments/session-exp/runs/run42/analysis",
        {"revision": 2, "step_ids": ["B01", "B02"], "analysis_parameters": {"THRESH": 0.5}},
    )]


def test_analyze_keyboard_interrupt_during_post_reports_unknown_state(lab, cli, monkeypatch):
    def interrupted(self, path, body=None):
        raise KeyboardInterrupt

    monkeypatch.setattr(LabClient, "post", interrupted)
    code, report, err = cli(
        "analyze", "session-exp", "run42", "--revision", "2", "--steps", "B01"
    )
    assert code == EXIT_REFUSED and report is None
    assert "分析提交结果未知" in err and "先查状态" in err and "勿直接重跑" in err
    assert lab.calls == []


def test_submit_request_id_echo_and_json_body_only_when_provided(lab, cli):
    request_id = "req-&=?#!"
    code, report, err = cli(
        "submit", "session-exp", "--allow", "session-exp", "--steps", "prepare",
        "--request-id", request_id,
    )
    assert code == EXIT_OK, err
    assert report["request_id"] == request_id
    assert report["session_id"] == "s1" and report["job_id"] == "job1"
    assert lab.submit_bodies[-1] == {
        "parameters": {"amp": 0.1, "mode": "sine", "freqs": [10, 20]},
        "step_ids": ["prepare"],
        "request_id": request_id,
    }

    lab.jobs.clear()
    lab.session = None
    code, report, err = cli(
        "submit", "session-exp", "--allow", "session-exp", "--steps", "prepare"
    )
    assert code == EXIT_OK, err
    assert "request_id" not in report
    assert "request_id" not in lab.submit_bodies[-1]

    bodies_before = len(lab.submit_bodies)
    lab.jobs.clear()
    lab.session = None
    code, report, err = cli(
        "submit", "session-exp", "--allow", "session-exp", "--steps", "prepare",
        "--dry-run", "--request-id", "req-dry",
    )
    assert code == EXIT_OK, err
    assert report["status"] == "dry_run" and report["request_id"] == "req-dry"
    assert len(lab.submit_bodies) == bodies_before

    max_id = "r" * 128
    code, report, err = cli(
        "submit", "session-exp", "--allow", "session-exp", "--steps", "prepare",
        "--request-id", max_id,
    )
    assert code == EXIT_OK and report["request_id"] == max_id
    assert lab.submit_bodies[-1]["request_id"] == max_id


def test_analyze_request_id_echo_and_json_body_only_when_provided(lab, cli):
    request_id = "req-analysis-1"
    code, report, err = cli(
        "analyze", "session-exp", "run42", "--revision", "2", "--steps", "B01",
        "--request-id", request_id,
    )
    assert code == EXIT_OK, err
    assert report["request_id"] == request_id and report["job_id"] == "job1"
    assert lab.calls[-1] == (
        "analyze",
        "session-exp",
        "run42",
        {
            "revision": 2,
            "step_ids": ["B01"],
            "analysis_parameters": {},
            "request_id": request_id,
        },
    )

    code, report, err = cli(
        "analyze", "session-exp", "run42", "--revision", "2", "--steps", "B01"
    )
    assert code == EXIT_OK and "request_id" not in report
    assert "request_id" not in lab.calls[-1][3]


@pytest.mark.parametrize("request_id", [
    "", "bad id", "a\tb", "中文", "a" * 129, "a\x7fb", 1, True, [],
])
def test_request_id_validation_rejects_invalid_without_http(request_id):
    http = _StubHttp(httpx.Response(200, json={"id": "job1"}))
    client = LabClient(http)
    with pytest.raises(lab_client.LabClientError):
        client.submit(
            "session-exp",
            allowed_experiments=["session-exp"],
            bounds=[],
            overrides={},
            steps=["prepare"],
            request_id=request_id,
        )
    with pytest.raises(lab_client.LabClientError):
        client.analyze(
            "session-exp",
            "run42",
            revision=0,
            steps=["B01"],
            request_id=request_id,
        )
    assert http.calls == []


def test_submit_request_id_errors_preserve_code_and_lookup_hint(lab, cli):
    lab.reject_request_id = True
    code, report, err = cli(
        "submit", "session-exp", "--allow", "session-exp", "--steps", "prepare",
        "--request-id", "req-old",
    )
    assert code == EXIT_REFUSED and report is None
    assert "后台提交被拒绝" in err and "422" in err
    assert "req-old" in err and "jobs --request-id req-old" in err and "勿直接重跑" in err
    assert len(lab.submit_bodies) == 1 and lab.submit_bodies[0]["request_id"] == "req-old"
    assert not lab.jobs

    lab.reject_request_id = False
    lab.submit_failure = (
        409,
        "request_id 已绑定到其他请求（原任务 job_id=job9）；未创建新任务",
        "idempotency_conflict",
    )
    code, report, err = cli(
        "submit", "session-exp", "--allow", "session-exp", "--steps", "prepare",
        "--request-id", "req-conflict",
    )
    assert code == EXIT_REFUSED and report is None
    assert "409" in err and "idempotency_conflict" in err and "X-Error-Code" in err
    assert "原任务 job_id=job9" in err and "req-conflict" in err
    assert "jobs --request-id req-conflict" in err and "勿直接重跑" in err
    assert len(lab.submit_bodies) == 2 and not lab.jobs

    client = LabClient(TestClient(build_app(lab)), log=lambda _: None)
    with pytest.raises(lab_client.LabApiError) as excinfo:
        client.submit(
            "session-exp",
            allowed_experiments=["session-exp"],
            bounds=[],
            overrides={},
            steps=["prepare"],
            request_id="req-conflict",
        )
    error = excinfo.value
    assert error.status == 409 and error.error_code == "idempotency_conflict"
    assert "job_id=job9" in str(error.detail)
    assert "req-conflict" in str(error) and "jobs --request-id req-conflict" in str(error)
    lab.submit_failure = None


def test_submit_request_id_still_requires_idle_before_post(lab, cli):
    lab.health["hardware_busy"] = True
    code, report, err = cli(
        "submit", "session-exp", "--allow", "session-exp", "--steps", "prepare",
        "--request-id", "req-busy",
    )
    assert code == EXIT_REFUSED and report is None
    assert "硬件正忙" in err
    assert not lab.submit_bodies and not lab.jobs


def test_analyze_request_id_errors_preserve_code_and_lookup_hint(lab, cli):
    lab.analyze_failure = (
        409,
        "request_id 已绑定到其他请求（原任务 job_id=job9）；未创建新任务",
        "idempotency_conflict",
    )
    code, report, err = cli(
        "analyze", "session-exp", "run42", "--revision", "2", "--steps", "B01",
        "--request-id", "req-a",
    )
    assert code == EXIT_REFUSED and report is None
    assert "409" in err and "idempotency_conflict" in err and "X-Error-Code" in err
    assert "原任务 job_id=job9" in err and "req-a" in err
    assert "jobs --request-id req-a" in err and "勿直接重跑" in err
    assert len(lab.calls) == 1

    lab.calls.clear()
    lab.analyze_failure = (
        422,
        [{"type": "extra_forbidden", "loc": ["body", "request_id"], "msg": "Extra inputs are not permitted"}],
        None,
    )
    code, report, err = cli(
        "analyze", "session-exp", "run42", "--revision", "2", "--steps", "B01",
        "--request-id", "req-old-a",
    )
    assert code == EXIT_REFUSED and report is None
    assert "422" in err and "req-old-a" in err and "jobs --request-id req-old-a" in err
    assert "勿直接重跑" in err and "自动回退" in err
    assert len(lab.calls) == 1
    lab.analyze_failure = None


def test_submit_request_id_unknown_result_hints_lookup(lab, cli, monkeypatch):
    bodies: list[dict] = []
    original_post = LabClient.post

    def lost(self, path, body=None):
        if path.endswith("/sessions"):
            bodies.append(body)
            raise httpx.ReadTimeout("response lost")
        return original_post(self, path, body)

    monkeypatch.setattr(LabClient, "post", lost)
    code, report, err = cli(
        "submit", "session-exp", "--allow", "session-exp", "--steps", "prepare",
        "--request-id", "req-lost",
    )
    assert code == EXIT_REFUSED and report is None
    assert "后台提交结果未知" in err and "req-lost" in err
    assert "jobs --request-id req-lost" in err and "先查" in err and "勿直接重跑" in err
    assert bodies == [{
        "parameters": {"amp": 0.1, "mode": "sine", "freqs": [10, 20]},
        "step_ids": ["prepare"],
        "request_id": "req-lost",
    }]


def test_analyze_request_id_unknown_result_hints_lookup(lab, cli, monkeypatch):
    calls: list[tuple[str, dict]] = []

    def lost(self, path, body=None):
        calls.append((path, body))
        raise httpx.ReadTimeout("response lost")

    monkeypatch.setattr(LabClient, "post", lost)
    code, report, err = cli(
        "analyze", "session-exp", "run42", "--revision", "2", "--steps", "B01",
        "--request-id", "req-a-lost",
    )
    assert code == EXIT_REFUSED and report is None
    assert "分析提交结果未知" in err and "req-a-lost" in err
    assert "jobs --request-id req-a-lost" in err and "先查" in err and "勿直接重跑" in err
    assert calls == [(
        "/api/experiments/session-exp/runs/run42/analysis",
        {
            "revision": 2,
            "step_ids": ["B01"],
            "analysis_parameters": {},
            "request_id": "req-a-lost",
        },
    )]


def test_device_read_requires_idle(lab, cli):
    lab.health["hardware_busy"] = True
    code, _, _ = cli("device-read", "scope1")
    assert code == EXIT_REFUSED and not lab.calls
    lab.health["hardware_busy"] = False
    code, report, _ = cli("device-read", "scope1")
    assert code == EXIT_OK and report["timebase"] == 0.001
    assert lab.calls == [("refresh", "scope1")]


def test_tool_exposes_no_configuration_writes():
    source = Path(lab_client.__file__).read_text(encoding="utf-8")
    for forbidden in ("safety_limits", "/api/wiring", "physical-mappings", "device-library", "/defaults",
                      "control-targets", "/api/restart", "self.http.put", "\"PUT\"", "\"DELETE\""):
        assert forbidden not in source


# ---------------------------------------------------------------- 异常载荷


class _StubHttp:
    """固定返回一条响应，用于构造非法或错误载荷。"""

    def __init__(self, response: httpx.Response):
        self.response = response
        self.calls: list[tuple] = []

    def request(self, method: str, path: str, json=None, **kwargs):
        self.calls.append((method, path, json, kwargs))
        if path == "/api/health":
            return httpx.Response(200, json={
                "status": "ok", "runtime_mode": "lab",
                "agent_api_version": 1, "agent_capabilities": ["compact_views", "readout"],
            })
        return self.response


def _run_with_response(capsys, argv, response):
    http = _StubHttp(response)
    code = lab_client.main(list(argv), client=LabClient(http))
    out = capsys.readouterr()
    return code, http, out


@pytest.mark.parametrize("argv, body", [
    (["list"], {"experiments": []}),
    (["list"], [{
        "id": "one-shot", "title": "一次性", "category": "measurement",
        "category_label": "测量", "data_type": "one-shot-data", "archived": False,
    }]),
    (["job", "job1"], ["not-object"]),
    (["job", "job1"], {"id": "job1"}),
    (["job", "job1"], {"id": "job2", "status": "completed"}),
    (["results", "one-shot", "run1"], {"run_id": "run2"}),
    (["results", "one-shot", "run1", "--full"], {"run_id": "run2"}),
    (["results", "one-shot", "run1", "--full"], {"run_id": "run1", "experiment_id": "other"}),
    (["results", "one-shot"], {"runs": "not-list", "total": 0}),
    (["results", "one-shot"], {"runs": [], "total": "0"}),
    (["results", "one-shot"], {"runs": [{"timestamp": "x"}], "total": 1}),
    (["results", "one-shot", "run1"], ["not-object"]),
])
def test_malformed_payloads_are_refused(capsys, argv, body):
    code, _, out = _run_with_response(capsys, argv, httpx.Response(200, json=body))
    assert code == EXIT_REFUSED
    assert out.out == "" and "拒绝" in out.err
    assert "Traceback" not in out.err


@pytest.mark.parametrize("response, fragment", [
    (httpx.Response(200, text="<html>ok</html>"), "非 JSON"),
    (httpx.Response(500, json=["bad"]), "500"),
    (httpx.Response(502, text="Bad Gateway"), "502"),
])
def test_invalid_http_bodies_are_refused(capsys, response, fragment):
    code, _, out = _run_with_response(capsys, ["list"], response)
    assert code == EXIT_REFUSED
    assert out.out == "" and "拒绝" in out.err and fragment in out.err
    assert "Traceback" not in out.err


@pytest.mark.parametrize("argv", [
    ["job", "../x"],
    ["job", "a/b"],
    ["job", "a\\b"],
    ["results", "one?shot"],
    ["results", "one-shot", "run#1"],
    ["results", "one-shot", ""],
])
def test_illegal_path_segments_are_refused_before_request(capsys, argv):
    code, http, out = _run_with_response(capsys, argv, httpx.Response(200, json=[]))
    assert code == EXIT_REFUSED
    assert "路径段" in out.err and out.out == ""
    assert http.calls == []


@pytest.mark.parametrize("analysis_status, criteria, expected", [
    ("completed", True, True),
    ("completed", False, False),
    ("quality_failed", True, None),
])
def test_agent_session_to_exact_run_summary(lab, analysis_status, criteria, expected):
    """模拟 Agent 经同一客户端发现实验、预检、运行、核对收尾并读取本次分析结论。"""
    from tools import lab_mcp_server as mcp

    app = build_app(lab)

    @app.get("/api/experiments")
    def catalog(request: Request):
        raw = [{"id": "session-exp", "title": "模拟噪声谱", "category": "measurement",
                "category_label": "测量", "data_type": "session-exp-data",
                "archived": False, "can_analyze": True}]
        if request.query_params.get("view") == "compact":
            items = lab_client._agent_views.project_experiment_catalog(
                raw,
                include_archived=request.query_params.get("include_archived") == "true",
                query=request.query_params.get("query"),
            )
            return {"experiments": items, "total": len(items)}
        return raw

    @app.get("/api/experiments/session-exp/runs/{run_id}/summary")
    def summary(run_id: str, request: Request):
        assert lab.session["safety_shutdown"]["ok"] and run_id == lab.session["run_id"]
        raw = {"run_id": run_id, "completion_status": "completed",
               "analysis_quality": {"status": analysis_status, "comparison": {"criteria_pass": criteria}}}
        if request.query_params.get("view") == "compact":
            return lab_client._agent_views.project_run_summary("session-exp", run_id, raw)
        return raw

    with TestClient(app) as http:
        ticks = iter(range(100))
        client = LabClient(http, sleep=lambda _: lab.tick(), clock=lambda: next(ticks))
        [experiment] = mcp.call_list_experiments(client, query="噪声谱")["report"]["experiments"]
        exp = experiment["id"]
        info = mcp.call_show(client, exp)["report"]
        steps = [step["id"] for step in info["steps"] if step["id"] != info["finish_step_id"]]
        args = dict(allow=[exp], steps=steps, params={"amp": 0.2}, allow_param=["amp=0:0.3"])
        preview = mcp.call_run(client, exp, dry_run=True, **args)["report"]
        assert preview["preflight"]["ok"] and not lab.jobs
        result = mcp.call_run(client, exp, **args)
        assert result["exit_code"] == EXIT_OK
        report = result["report"]
        assert "parameters" not in report and report["overrides"] == {"amp": 0.2}
        assert report["safety_shutdown"]["ok"]
        job = mcp.call_job_summary(client, report["job_id"])["report"]
        assert job["status"] == "completed" and job["result"]["run_id"] == report["run_id"]
        code, summary = lab_client.execute(["results", exp, report["run_id"]], client)
        assert code == EXIT_OK and summary["criteria_pass"] is expected
        assert summary["analysis_status"] == analysis_status
        assert mcp.call_results(client, exp, report["run_id"])["report"] == summary
        assert len(lab.jobs) == 1
