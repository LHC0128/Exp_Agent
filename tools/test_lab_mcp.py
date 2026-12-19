"""MCP stdio 适配的定向无硬件测试。

日用环境（agent_exp_env，未安装 mcp SDK）可以完成 pytest 收集并运行不依赖 SDK 的处理器与启动路径
测试；依赖 SDK 的协议与 stdio 测试用 stdlib subprocess 委托给已安装 mcp 的隔离环境（默认
.cache/mcp-env），缺少可用环境时失败而不是静默 skip。全部使用假客户端与临时目录，不连接 GUI、
不启动真实服务、不连接仪器。
"""
import functools
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import httpx
import pytest

from test_support import scaled_timeout
from tools import lab_mcp_server
from tools.lab_client import (
    EXIT_CLEANUP_UNCONFIRMED,
    EXIT_OK,
    EXIT_REFUSED,
    EXIT_RUN_FAILED,
    CleanupUnconfirmed,
    LabApiError,
    LabClientError,
    ParamBound,
    WaitTimeout,
)

ROOT = Path(__file__).resolve().parent.parent
SERVER = ROOT / "tools" / "lab_mcp_server.py"
EXPECTED_TOOLS = {
    "lab_status",
    "lab_list_experiments",
    "lab_show",
    "lab_doc",
    "lab_capabilities",
    "lab_knowledge",
    "lab_topology",
    "lab_job_summary",
    "lab_jobs",
    "lab_wait",
    "lab_results",
    "lab_compare",
    "lab_compose",
    "lab_analysis",
    "lab_analyze",
    "lab_run",
    "lab_submit",
    "lab_cancel",
    "lab_device_read",
}


class FakeLabClient:
    """按 Phase 1 约定签名实现的假 LabClient；只记录调用并返回预设载荷或异常。"""

    def __init__(self) -> None:
        self.calls: list[tuple[str, tuple[Any, ...], dict[str, Any]]] = []
        self.status_payload: dict[str, Any] = {
            "health": {"status": "ok", "runtime_mode": "lab", "hardware_busy": False},
            "jobs": [{"id": "job1", "status": "completed"}],
        }
        self.experiments_payload: dict[str, Any] = {
            "experiments": [
                {
                    "id": "noise-demo",
                    "title": "噪声演示",
                    "category": "measurement",
                    "category_label": "测量",
                    "data_type": "noise-demo-data",
                    "archived": False,
                    "can_analyze": True,
                }
            ],
            "total": 1,
        }
        self.show_payload: dict[str, Any] = {
            "experiment_id": "noise-demo",
            "title": "噪声演示",
            "data_type": "noise-demo-data",
            "mode": "session",
            "fields": [
                {"name": "amp", "default": 0.1, "label": "幅度", "unit": "Vpp"},
                {"name": "mode", "default": "sine"},
            ],
            "steps": [
                {"id": "prepare", "title": "准备", "dependencies": []},
                {"id": "scan", "title": "扫描", "dependencies": ["prepare"]},
                {"id": "finish", "title": "结束", "dependencies": []},
            ],
            "finish_step_id": "finish",
        }
        self.show_full_payload: dict[str, Any] = {
            "experiment_id": "noise-demo",
            "title": "噪声演示",
            "description": "噪声演示说明",
            "data_type": "noise-demo-data",
            "mode": "session",
            "fields": [
                {
                    "name": "amp",
                    "default": 0.1,
                    "label": "幅度",
                    "unit": "Vpp",
                    "type": "float",
                    "minimum": 0.0,
                    "maximum": 1.0,
                    "options": [],
                    "read_only": False,
                },
                {
                    "name": "mode",
                    "default": "sine",
                    "type": "str",
                    "options": [{"value": "sine", "label": "正弦"}],
                    "read_only": True,
                },
            ],
            "steps": [
                {"id": "prepare", "title": "准备", "dependencies": []},
                {"id": "scan", "title": "扫描", "dependencies": ["prepare"]},
                {"id": "finish", "title": "结束", "dependencies": []},
            ],
            "finish_step_id": "finish",
            "analysis_steps": [
                {"id": "fit", "title": "拟合", "dependencies": [], "artifacts": ["fit.json"]},
            ],
        }
        self.job_payload: dict[str, Any] = {
            "job_id": "job1",
            "status": "completed",
            "error": None,
            "result": {"run_dir": r"D:\Code\exp_agent_run\data\noise-demo-data\run1"},
            "run_dir": r"D:\Code\exp_agent_run\data\noise-demo-data\run1",
        }
        self.job_compact_payload: dict[str, Any] = {
            "job_id": "job1",
            "kind": "experiment:noise-demo",
            "setup_id": "setup-a",
            "status": "completed",
            "stage": "complete",
            "percent": 100,
            "estimated_remaining_seconds": None,
            "message": "完成",
            "created_at": "2026-12-16T10:00:00",
            "started_at": "2026-12-16T10:00:01",
            "finished_at": "2026-12-16T10:00:05",
            "error": None,
        }
        self.jobs_payload: list[dict[str, Any]] = [
            {
                "id": "job1",
                "kind": "experiment:noise-demo",
                "setup_id": "setup-a",
                "status": "completed",
                "stage": "complete",
                "percent": 100,
                "estimated_remaining_seconds": None,
                "message": "完成",
                "created_at": "2026-12-16T10:00:00",
                "started_at": "2026-12-16T10:00:01",
                "finished_at": "2026-12-16T10:00:05",
            }
        ]
        self.jobs_error: BaseException | None = None
        self.results_list_payload: dict[str, Any] = {
            "experiment_id": "noise-demo",
            "total": 1,
            "limit": 20,
            "offset": 0,
            "runs": [{"run_id": "run1", "completion_status": "completed"}],
        }
        self.results_summary_payload: dict[str, Any] = {
            "experiment_id": "noise-demo",
            "run_id": "run1",
            "completion_status": "completed",
            "analysis_status": "completed",
            "criteria_pass": True,
            "artifact_count": 2,
        }
        self.run_report: dict[str, Any] = {
            "experiment_id": "noise-demo",
            "mode": "job",
            "status": "completed",
            "parameters": {"amp": 0.2},
            "run_dir": r"D:\Code\exp_agent_run\data\noise-demo-data\run1",
        }
        self.run_error: BaseException | None = None
        self.submit_payload: dict[str, Any] = {
            "experiment_id": "noise-demo",
            "mode": "session",
            "status": "queued",
            "parameters": {"amp": 0.2},
            "steps": ["scan"],
            "session_id": "s1",
            "job_id": "job1",
            "preflight": {"ok": True, "errors": []},
        }
        self.submit_error: BaseException | None = None
        self.compare_payload: dict[str, Any] = {
            "experiment_id": "noise-demo",
            "budget": 10,
            "total": 2,
            "runs": [
                {
                    "run_id": "run1",
                    "completion_status": "completed",
                    "analysis_status": "completed",
                    "criteria_pass": True,
                    "artifact_count": 2,
                },
                {
                    "run_id": "run2",
                    "completion_status": "failed",
                    "analysis_status": "completed",
                    "criteria_pass": None,
                    "artifact_count": 0,
                },
            ],
        }
        self.compare_error: BaseException | None = None
        self.compose_payload: dict[str, Any] = {
            "source_experiment_id": "noise-demo",
            "run_id": "run1",
            "target_experiment_id": "noise-demo-target",
            "quality": {
                "completion_status": "completed",
                "analysis_status": "completed",
                "criteria_pass": True,
            },
            "metrics": [
                {
                    "target": "COIL_CONSTANT_HZ_PER_MA",
                    "source": "K_Hz_per_mA",
                    "value": 650.5,
                    "unit": None,
                    "status": "ok",
                    "target_field": {
                        "name": "COIL_CONSTANT_HZ_PER_MA",
                        "unit": "Hz/mA",
                    },
                }
            ],
            "parameters": [],
            "overrides": {"COIL_CONSTANT_HZ_PER_MA": 650.5},
        }
        self.compose_error: BaseException | None = None
        self.list_error: BaseException | None = None
        self.cancel_job: dict[str, Any] = {
            "status": "cancelled",
            "message": "已安全停止",
        }
        self.cancel_error: BaseException | None = None
        self.device_payload: dict[str, Any] = {"id": "scope1", "timebase": 0.001}
        self.device_error: BaseException | None = None
        self.wait_payload: dict[str, Any] = {
            "job_id": "job1",
            "status": "completed",
            "error": None,
            "result": {"run_dir": r"D:\Code\exp_agent_run\data\noise-demo-data\run1"},
            "run_dir": r"D:\Code\exp_agent_run\data\noise-demo-data\run1",
        }
        self.wait_compact_payload: dict[str, Any] = {
            key: value for key, value in self.job_compact_payload.items()
        }
        self.wait_error: BaseException | None = None
        self.analysis_payload: dict[str, Any] = {
            "experiment_id": "noise-demo",
            "run_id": "run1",
            "revision": 2,
            "status": "completed",
            "error": None,
            "options": {"amp": 0.1},
            "steps": [
                {"id": "B01", "status": "completed", "error": "", "artifact_count": 2},
            ],
        }
        self.analysis_error: BaseException | None = None
        self.analyze_payload: dict[str, Any] = {
            "experiment_id": "noise-demo",
            "run_id": "run1",
            "revision": 2,
            "steps": ["B01", "B02"],
            "analysis_parameters": {"THRESH": 0.5},
            "job_id": "analysis-job1",
            "status": "queued",
            "message": "等待执行",
        }
        self.analyze_error: BaseException | None = None

    def _record(self, name: str, *args: Any, **kwargs: Any) -> None:
        self.calls.append((name, args, kwargs))

    def status(self) -> dict[str, Any]:
        self._record("status")
        return self.status_payload

    def list_experiments(
        self, include_archived: bool = False, query: str | None = None
    ) -> dict[str, Any]:
        self._record("list_experiments", include_archived=include_archived, query=query)
        if self.list_error is not None:
            raise self.list_error
        return self.experiments_payload

    def show(self, experiment_id: str, *, full: bool = False) -> dict[str, Any]:
        self._record("show", experiment_id, full=full)
        return self.show_full_payload if full else self.show_payload

    def job_summary(self, job_id: str, *, compact: bool = False) -> dict[str, Any]:
        self._record("job_summary", job_id, **({"compact": True} if compact else {}))
        return self.job_compact_payload if compact else self.job_payload

    def wait_job_summary(
        self, job_id: str, timeout: float = 3600.0, *, compact: bool = False
    ) -> dict[str, Any]:
        kwargs: dict[str, Any] = {"timeout": timeout}
        if compact:
            kwargs["compact"] = True
        self._record("wait_job_summary", job_id, **kwargs)
        if self.wait_error is not None:
            raise self.wait_error
        return self.wait_compact_payload if compact else self.wait_payload

    def find_jobs(
        self,
        *,
        request_id: str | None = None,
        experiment_id: str | None = None,
        status: str | None = None,
        kind: str | None = None,
        setup_id: str | None = None,
        limit: int = 20,
        offset: int = 0,
    ) -> list[dict[str, Any]]:
        self._record(
            "find_jobs",
            request_id=request_id,
            experiment_id=experiment_id,
            status=status,
            kind=kind,
            setup_id=setup_id,
            limit=limit,
            offset=offset,
        )
        if self.jobs_error is not None:
            raise self.jobs_error
        return self.jobs_payload

    def results(
        self,
        experiment_id: str,
        run_id: str | None = None,
        *,
        limit: int | None = None,
        offset: int | None = None,
        full: bool = False,
        metrics: list[str] | None = None,
        parameters: list[str] | None = None,
        table: str | None = None,
        columns: list[str] | None = None,
    ) -> dict[str, Any]:
        kwargs: dict[str, Any] = {"limit": limit, "offset": offset, "full": full}
        for key, value in (("metrics", metrics), ("parameters", parameters),
                           ("table", table), ("columns", columns)):
            if value is not None:
                kwargs[key] = value
        self._record("results", experiment_id, run_id, **kwargs)
        return (
            self.results_summary_payload
            if run_id is not None
            else self.results_list_payload
        )

    def analysis_state(self, experiment_id: str, run_id: str, **kwargs: Any) -> dict[str, Any]:
        self._record("analysis_state", experiment_id, run_id, **kwargs)
        if self.analysis_error is not None:
            raise self.analysis_error
        return self.analysis_payload

    def analyze(
        self,
        experiment_id: str,
        run_id: str,
        *,
        revision: int,
        steps: list[str],
        analysis_parameters: dict[str, Any] | None = None,
        request_id: str | None = None,
    ) -> dict[str, Any]:
        kwargs: dict[str, Any] = {
            "revision": revision,
            "steps": steps,
            "analysis_parameters": analysis_parameters,
        }
        if request_id is not None:
            kwargs["request_id"] = request_id
        self._record(
            "analyze",
            experiment_id,
            run_id,
            **kwargs,
        )
        if self.analyze_error is not None:
            raise self.analyze_error
        return self.analyze_payload

    def run(
        self,
        experiment_id: str,
        *,
        allowed_experiments: list[str],
        bounds: list[ParamBound],
        overrides: dict[str, Any],
        steps: list[str] | None = None,
        timeout: float = 3600.0,
        cleanup_timeout: float = 600.0,
        dry_run: bool = False,
    ) -> dict[str, Any]:
        self._record(
            "run",
            experiment_id,
            allowed_experiments=allowed_experiments,
            bounds=bounds,
            overrides=overrides,
            steps=steps,
            timeout=timeout,
            cleanup_timeout=cleanup_timeout,
            dry_run=dry_run,
        )
        if self.run_error is not None:
            raise self.run_error
        return self.run_report

    def submit(
        self,
        experiment_id: str,
        *,
        allowed_experiments: list[str],
        bounds: list[ParamBound],
        overrides: dict[str, Any],
        steps: list[str] | None = None,
        dry_run: bool = False,
        request_id: str | None = None,
    ) -> dict[str, Any]:
        kwargs: dict[str, Any] = {
            "allowed_experiments": allowed_experiments,
            "bounds": bounds,
            "overrides": overrides,
            "steps": steps,
            "dry_run": dry_run,
        }
        if request_id is not None:
            kwargs["request_id"] = request_id
        self._record(
            "submit",
            experiment_id,
            **kwargs,
        )
        if self.submit_error is not None:
            raise self.submit_error
        return self.submit_payload

    def compare(
        self,
        experiment_id: str,
        run_ids: list[str] | tuple[str, ...],
        *,
        budget: int = 10,
        metrics: list[str] | None = None,
        parameters: list[str] | None = None,
    ) -> dict[str, Any]:
        kwargs: dict[str, Any] = {"budget": budget}
        if metrics is not None:
            kwargs["metrics"] = metrics
        if parameters is not None:
            kwargs["parameters"] = parameters
        self._record("compare", experiment_id, run_ids, **kwargs)
        if self.compare_error is not None:
            raise self.compare_error
        return self.compare_payload

    def compose(
        self,
        source_experiment_id: str,
        run_id: str,
        target_experiment_id: str,
        *,
        metrics: dict[str, str] | None = None,
        parameters: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        self._record(
            "compose",
            source_experiment_id,
            run_id,
            target_experiment_id,
            metrics=metrics,
            parameters=parameters,
        )
        if self.compose_error is not None:
            raise self.compose_error
        return self.compose_payload

    def cancel_and_wait(self, job_id: str, cleanup_timeout: float) -> dict[str, Any]:
        self._record("cancel_and_wait", job_id, cleanup_timeout)
        if self.cancel_error is not None:
            raise self.cancel_error
        return self.cancel_job

    def read_device(self, device_id: str) -> dict[str, Any]:
        self._record("read_device", device_id)
        if self.device_error is not None:
            raise self.device_error
        return self.device_payload


# ---------------------------------------------------------------- 不依赖 SDK 的处理器与启动路径测试


def test_mcp_source_has_no_config_writes_or_script_execution():
    source = SERVER.read_text(encoding="utf-8")
    for forbidden in (
        "safety_limits",
        "/api/wiring",
        "physical-mappings",
        "device-library",
        "/defaults",
        "control-targets",
        "/api/restart",
        "self.http.put",
        '"PUT"',
        '"DELETE"',
        "/api/scripts",
        "script_run",
        "script-run",
        "lab_workflows",
        "GUI/backend",
    ):
        assert forbidden not in source


def test_read_and_cancel_handlers_delegate_to_lab_client():
    fake = FakeLabClient()

    assert lab_mcp_server.call_status(fake) == {
        "exit_code": EXIT_OK,
        "report": fake.status_payload,
    }
    assert fake.calls[-1] == ("status", (), {})

    listed = lab_mcp_server.call_list_experiments(
        fake, include_archived=True, query="noise"
    )
    assert listed == {"exit_code": EXIT_OK, "report": fake.experiments_payload}
    assert fake.calls[-1] == (
        "list_experiments",
        (),
        {"include_archived": True, "query": "noise"},
    )

    assert lab_mcp_server.call_show(fake, "noise-demo") == {
        "exit_code": EXIT_OK,
        "report": fake.show_payload,
    }
    assert fake.calls[-1] == ("show", ("noise-demo",), {"full": False})

    assert lab_mcp_server.call_show(fake, "noise-demo", full=True) == {
        "exit_code": EXIT_OK,
        "report": fake.show_full_payload,
    }
    assert fake.calls[-1] == ("show", ("noise-demo",), {"full": True})

    assert lab_mcp_server.call_wait(fake, "job1", timeout=12.0) == {
        "exit_code": EXIT_OK,
        "report": fake.wait_payload,
    }
    assert fake.calls[-1] == ("wait_job_summary", ("job1",), {"timeout": 12.0})
    assert lab_mcp_server.call_wait(fake, "job1", timeout=12.0, compact=True) == {
        "exit_code": EXIT_OK,
        "report": fake.wait_compact_payload,
    }
    assert fake.calls[-1] == (
        "wait_job_summary",
        ("job1",),
        {"timeout": 12.0, "compact": True},
    )

    assert lab_mcp_server.call_job_summary(fake, "job1") == {
        "exit_code": EXIT_OK,
        "report": fake.job_payload,
    }
    assert fake.calls[-1] == ("job_summary", ("job1",), {})
    assert lab_mcp_server.call_job_summary(fake, "job1", compact=True) == {
        "exit_code": EXIT_OK,
        "report": fake.job_compact_payload,
    }
    assert fake.calls[-1] == ("job_summary", ("job1",), {"compact": True})

    jobs_result = lab_mcp_server.call_jobs(
        fake,
        request_id="req-1",
        experiment_id="noise-demo",
        status="completed",
        kind="experiment:noise-demo",
        setup_id="setup-a",
        limit=5,
        offset=2,
    )
    assert jobs_result == {"exit_code": EXIT_OK, "report": fake.jobs_payload}
    assert fake.calls[-1] == (
        "find_jobs",
        (),
        {
            "request_id": "req-1",
            "experiment_id": "noise-demo",
            "status": "completed",
            "kind": "experiment:noise-demo",
            "setup_id": "setup-a",
            "limit": 5,
            "offset": 2,
        },
    )

    listed_runs = lab_mcp_server.call_results(fake, "noise-demo", limit=5, offset=10)
    assert listed_runs == {
        "exit_code": EXIT_OK,
        "report": fake.results_list_payload,
    }
    assert fake.calls[-1] == (
        "results",
        ("noise-demo", None),
        {"limit": 5, "offset": 10, "full": False},
    )

    summary = lab_mcp_server.call_results(fake, "noise-demo", "run1", full=True)
    assert summary == {
        "exit_code": EXIT_OK,
        "report": fake.results_summary_payload,
    }
    assert fake.calls[-1] == (
        "results",
        ("noise-demo", "run1"),
        {"limit": None, "offset": None, "full": True},
    )

    selected = lab_mcp_server.call_results(
        fake,
        "noise-demo",
        "run1",
        metrics=["circle_fit.radius_v"],
        parameters=["amp"],
    )
    assert selected == {
        "exit_code": EXIT_OK,
        "report": fake.results_summary_payload,
    }
    assert fake.calls[-1] == (
        "results",
        ("noise-demo", "run1"),
        {
            "limit": None,
            "offset": None,
            "full": False,
            "metrics": ["circle_fit.radius_v"],
            "parameters": ["amp"],
        },
    )

    compared = lab_mcp_server.call_compare(fake, "noise-demo", ["run2", "run1"], budget=3)
    assert compared == {"exit_code": EXIT_OK, "report": fake.compare_payload}
    assert fake.calls[-1] == (
        "compare",
        ("noise-demo", ["run2", "run1"]),
        {"budget": 3},
    )

    compared_selected = lab_mcp_server.call_compare(
        fake,
        "noise-demo",
        ["run2", "run1"],
        budget=4,
        metrics=["circle_fit.radius_v"],
        parameters=["amp"],
    )
    assert compared_selected == {"exit_code": EXIT_OK, "report": fake.compare_payload}
    assert fake.calls[-1] == (
        "compare",
        ("noise-demo", ["run2", "run1"]),
        {
            "budget": 4,
            "metrics": ["circle_fit.radius_v"],
            "parameters": ["amp"],
        },
    )

    composed = lab_mcp_server.call_compose(
        fake,
        "coil-constant-calibration",
        "run1",
        "pi-width-scan",
        metrics={"COIL_CONSTANT_HZ_PER_MA": "K_Hz_per_mA"},
        parameters={"TARGET_ANGLE_PI": "TARGET_ANGLE_PI"},
    )
    assert composed == {"exit_code": EXIT_OK, "report": fake.compose_payload}
    assert fake.calls[-1] == (
        "compose",
        ("coil-constant-calibration", "run1", "pi-width-scan"),
        {
            "metrics": {"COIL_CONSTANT_HZ_PER_MA": "K_Hz_per_mA"},
            "parameters": {"TARGET_ANGLE_PI": "TARGET_ANGLE_PI"},
        },
    )
    composed_default = lab_mcp_server.call_compose(fake, "a", "b", "c")
    assert composed_default == {"exit_code": EXIT_OK, "report": fake.compose_payload}
    assert fake.calls[-1] == (
        "compose",
        ("a", "b", "c"),
        {"metrics": None, "parameters": None},
    )

    submitted = lab_mcp_server.call_submit(
        fake,
        "noise-demo",
        allow=["noise-demo"],
        allow_param=["amp=0:0.5"],
        params={"amp": 0.2},
        steps=["scan"],
        dry_run=True,
    )
    assert submitted == {"exit_code": EXIT_OK, "report": fake.submit_payload}
    assert fake.calls[-1] == (
        "submit",
        ("noise-demo",),
        {
            "allowed_experiments": ["noise-demo"],
            "bounds": [ParamBound.parse("amp=0:0.5")],
            "overrides": {"amp": 0.2},
            "steps": ["scan"],
            "dry_run": True,
        },
    )
    submitted_with_key = lab_mcp_server.call_submit(
        fake,
        "noise-demo",
        allow=["noise-demo"],
        steps=["scan"],
        request_id="req-submit",
    )
    assert submitted_with_key == {"exit_code": EXIT_OK, "report": fake.submit_payload}
    assert fake.calls[-1] == (
        "submit",
        ("noise-demo",),
        {
            "allowed_experiments": ["noise-demo"],
            "bounds": [],
            "overrides": {},
            "steps": ["scan"],
            "dry_run": False,
            "request_id": "req-submit",
        },
    )

    assert lab_mcp_server.call_analysis(fake, "noise-demo", "run1") == {
        "exit_code": EXIT_OK,
        "report": fake.analysis_payload,
    }
    assert fake.calls[-1] == ("analysis_state", ("noise-demo", "run1"), {})
    lab_mcp_server.call_analysis(
        fake, "noise-demo", "run1", table="points", columns=["vpp", "floor"], limit=5, offset=10)
    assert fake.calls[-1] == (
        "analysis_state", ("noise-demo", "run1"),
        {"table": "points", "columns": ["vpp", "floor"], "limit": 5, "offset": 10},
    )
    lab_mcp_server.call_analysis(fake, "noise-demo", "run1", full=True)
    assert fake.calls[-1] == ("analysis_state", ("noise-demo", "run1"), {"full": True})
    lab_mcp_server.call_results(fake, "noise-demo", "run1", table="points", columns=["vpp"], limit=3)
    assert fake.calls[-1] == (
        "results", ("noise-demo", "run1"),
        {"limit": 3, "offset": None, "full": False, "table": "points", "columns": ["vpp"]},
    )

    analyzed = lab_mcp_server.call_analyze(
        fake,
        "noise-demo",
        "run1",
        revision=2,
        steps=["B01", "B02"],
        analysis_parameters={"THRESH": 0.5},
    )
    assert analyzed == {"exit_code": EXIT_OK, "report": fake.analyze_payload}
    assert fake.calls[-1] == (
        "analyze",
        ("noise-demo", "run1"),
        {
            "revision": 2,
            "steps": ["B01", "B02"],
            "analysis_parameters": {"THRESH": 0.5},
        },
    )
    analyzed_with_key = lab_mcp_server.call_analyze(
        fake,
        "noise-demo",
        "run1",
        revision=2,
        steps=["B01"],
        request_id="req-analyze",
    )
    assert analyzed_with_key == {"exit_code": EXIT_OK, "report": fake.analyze_payload}
    assert fake.calls[-1] == (
        "analyze",
        ("noise-demo", "run1"),
        {
            "revision": 2,
            "steps": ["B01"],
            "analysis_parameters": None,
            "request_id": "req-analyze",
        },
    )

    assert lab_mcp_server.call_device_read(fake, "scope1") == {
        "exit_code": EXIT_OK,
        "report": fake.device_payload,
    }
    assert fake.calls[-1] == ("read_device", ("scope1",), {})

    assert lab_mcp_server.call_cancel(fake, "job1", cleanup_timeout=12.0) == {
        "exit_code": EXIT_OK,
        "report": {"job_id": "job1", **fake.cancel_job},
    }
    assert fake.calls[-1] == ("cancel_and_wait", ("job1", 12.0), {})


def test_read_errors_map_to_exit_2():
    fake = FakeLabClient()
    fake.list_error = LabClientError("实验目录响应不是列表")
    result = lab_mcp_server.call_list_experiments(fake)
    assert result["exit_code"] == EXIT_REFUSED
    assert "实验目录响应不是列表" in result["error"] and "report" not in result

    fake.device_error = LabClientError("GUI 硬件正忙，不开始")
    result = lab_mcp_server.call_device_read(fake, "scope1")
    assert result["exit_code"] == EXIT_REFUSED
    assert "硬件正忙" in result["error"] and "report" not in result

    fake.jobs_error = LabClientError(
        "旧服务不支持任务筛选查询（缺少 X-Lab-Job-Query: 1 响应头）"
    )
    result = lab_mcp_server.call_jobs(fake)
    assert result == {"exit_code": EXIT_REFUSED, "error": f"拒绝：{fake.jobs_error}"}
    assert "X-Lab-Job-Query" in result["error"]

    fake.compose_error = LabClientError("源运行结果缺少有效 metrics 数组")
    result = lab_mcp_server.call_compose(
        fake,
        "coil-constant-calibration",
        "run1",
        "pi-width-scan",
        metrics={"COIL_CONSTANT_HZ_PER_MA": "K_Hz_per_mA"},
    )
    assert result == {
        "exit_code": EXIT_REFUSED,
        "error": f"拒绝：{fake.compose_error}",
    }


def test_wait_and_analysis_errors_map_to_exit_2_without_cancel():
    fake = FakeLabClient()
    fake.wait_error = WaitTimeout()
    result = lab_mcp_server.call_wait(fake, "job1", timeout=1.0)
    assert result["exit_code"] == EXIT_REFUSED
    assert "等待超时" in result["error"] and "未请求取消" in result["error"]
    assert "report" not in result
    assert not [call for call in fake.calls if call[0] == "cancel_and_wait"]

    fake.wait_error = KeyboardInterrupt()
    result = lab_mcp_server.call_wait(fake, "job1")
    assert result["exit_code"] == EXIT_REFUSED
    assert "等待已中断" in result["error"] and "未请求取消" in result["error"]
    assert "report" not in result

    fake.wait_error = LabClientError("timeout 必须为正的有限秒数：0.0")
    result = lab_mcp_server.call_wait(fake, "job1", timeout=0.0)
    assert result["exit_code"] == EXIT_REFUSED
    assert "timeout" in result["error"]

    fake.wait_error = None
    fake.analysis_error = LabClientError("运行目录不存在")
    result = lab_mcp_server.call_analysis(fake, "noise-demo", "run1")
    assert result == {"exit_code": EXIT_REFUSED, "error": "拒绝：运行目录不存在"}
    fake.analysis_error = None
    assert lab_mcp_server.call_analysis(fake, "noise-demo", "run1")["report"] == fake.analysis_payload


def test_show_mcp_and_cli_share_projection_and_one_compact_get(capsys):
    from tools import lab_client

    requests: list[tuple[str, str]] = []
    experiment = {
        "id": "demo",
        "title": "演示",
        "description": "演示说明",
        "data_type": "Demo_Data",
    }
    schema = {
        "fields": [
            {
                "name": "amp",
                "label": "幅度",
                "type": "float",
                "default": 0.1,
                "unit": "V",
                "minimum": 0.0,
                "maximum": 2.0,
                "options": [],
                "read_only": False,
                "group": "basic",
            },
            {
                "name": "mode",
                "default": "sine",
                "type": "str",
                "options": [{"value": "sine", "label": "正弦"}],
                "read_only": True,
            },
        ]
    }
    flow = {
        "run_step_id": "scan",
        "finish_step_id": "finish",
        "acquisition": [
            {"id": "scan", "title": "扫描", "dependencies": []},
            {"id": "finish", "title": "结束", "dependencies": []},
        ],
        "analysis": [
            {
                "id": "fit",
                "title": "拟合",
                "dependencies": [],
                "artifacts": ["fit.json"],
                "quality_gates": [],
            },
        ],
    }
    payloads = {
        "/api/experiments/demo": experiment,
        "/api/experiments/demo/schema": schema,
        "/api/experiments/demo/workflow": flow,
    }

    def handle(request: httpx.Request) -> httpx.Response:
        requests.append((request.method, request.url.path))
        if request.url.path == "/api/health":
            return httpx.Response(200, json={
                "status": "ok", "runtime_mode": "lab",
                "agent_api_version": 1, "agent_capabilities": ["compact_views"],
            })
        if request.url.path == "/api/experiments/demo" and request.url.params.get("view") == "compact":
            return httpx.Response(200, json=lab_client._agent_views.project_show(
                experiment, schema, flow, experiment_id="demo",
                full=request.url.params.get("full") == "true",
            ))
        return httpx.Response(200, json=payloads[request.url.path])

    http = httpx.Client(
        base_url="http://lab.test",
        transport=httpx.MockTransport(handle),
        trust_env=False,
    )
    client = lab_client.LabClient(http, log=lambda _: None)
    client._negotiate_agent_api()
    requests.clear()
    expected_requests = [("GET", "/api/experiments/demo")]
    baseline_expected = {
        "experiment_id": "demo",
        "title": "演示",
        "description": "演示说明",
        "data_type": "Demo_Data",
        "mode": "session",
        "fields": [
            {"name": "amp", "default": 0.1, "label": "幅度", "unit": "V"},
            {"name": "mode", "default": "sine"},
        ],
        "steps": [
            {"id": "scan", "title": "扫描", "dependencies": []},
            {"id": "finish", "title": "结束", "dependencies": []},
        ],
        "finish_step_id": "finish",
    }
    full_expected = {
        "experiment_id": "demo",
        "title": "演示",
        "description": "演示说明",
        "data_type": "Demo_Data",
        "mode": "session",
        "fields": [
            {
                "name": "amp",
                "default": 0.1,
                "label": "幅度",
                "unit": "V",
                "type": "float",
                "minimum": 0.0,
                "maximum": 2.0,
                "options": [],
                "read_only": False,
            },
            {
                "name": "mode",
                "default": "sine",
                "type": "str",
                "options": [{"value": "sine", "label": "正弦"}],
                "read_only": True,
            },
        ],
        "steps": [
            {"id": "scan", "title": "扫描", "dependencies": []},
            {"id": "finish", "title": "结束", "dependencies": []},
        ],
        "finish_step_id": "finish",
        "metrics": [],
        "analysis_steps": [
            {"id": "fit", "title": "拟合", "dependencies": [], "artifacts": ["fit.json"]},
        ],
    }
    try:
        assert lab_mcp_server.call_show(client, "demo") == {
            "exit_code": EXIT_OK,
            "report": baseline_expected,
        }
        assert requests == expected_requests

        requests.clear()
        code = lab_client.main(["show", "demo"], client=client)
        captured = capsys.readouterr()
        assert code == EXIT_OK and json.loads(captured.out) == baseline_expected
        assert requests == expected_requests

        requests.clear()
        assert lab_mcp_server.call_show(client, "demo", full=True) == {
            "exit_code": EXIT_OK,
            "report": full_expected,
        }
        assert requests == expected_requests

        requests.clear()
        code = lab_client.main(["show", "demo", "--full"], client=client)
        captured = capsys.readouterr()
        assert code == EXIT_OK and json.loads(captured.out) == full_expected
        assert requests == expected_requests
    finally:
        http.close()


def test_wait_and_analysis_mcp_and_cli_share_read_only_projection(capsys):
    from tools import lab_client

    requests: list[tuple[str, str]] = []
    job_frames = [
        {
            "id": "job1",
            "status": "running",
            "stage": "scan",
            "percent": 50,
            "message": "运行中",
            "result": None,
            "error": None,
        },
        {
            "id": "job1",
            "status": "completed",
            "stage": "complete",
            "percent": 100,
            "message": "完成",
            "result": {"run_dir": r"D:\data\run1"},
            "error": None,
        },
    ]
    index = {"value": 0}
    analysis_payload = {
        "run_id": "run1",
        "revision": 4,
        "options": {"amp": 0.2, "flag": True},
        "steps": {
            "B01": {
                "status": "completed",
                "error": "",
                "artifacts": ["fit.json", "plot.png"],
                "files": {"fit.json": [1, 2]},
            },
            "B02": {"status": "quality_failed", "error": "残差过大", "artifacts": []},
        },
        "summary": {"status": "quality_failed", "error": "残差过大", "huge": "x" * 256},
        "fingerprint": {"raw": [1, 2]},
        "source_signature": {"hash": "a" * 64},
    }
    # 服务端紧凑 summary：长文本截到 240 字符（本模块不导入 lab_workflows，按契约手写）。
    compact_summary = {"status": "quality_failed", "error": "残差过大", "huge": "x" * 240 + "…"}

    def handle(request: httpx.Request) -> httpx.Response:
        requests.append((request.method, request.url.path))
        if request.method != "GET":
            return httpx.Response(405, json={"detail": "只读测试"})
        if request.url.path == "/api/health":
            return httpx.Response(200, json={
                "status": "ok", "runtime_mode": "lab",
                "agent_api_version": 1, "agent_capabilities": ["compact_views", "readout"],
            })
        if request.url.path == "/api/jobs/job1":
            position = min(index["value"], len(job_frames) - 1)
            index["value"] += 1
            raw = job_frames[position]
            if request.url.params.get("view") == "compact":
                raw = lab_client._agent_views.project_job_summary(raw, job_id="job1")
            return httpx.Response(200, json=raw)
        if request.url.path == "/api/jobs/slow":
            raw = {"id": "slow", "status": "running", "result": None, "error": None}
            if request.url.params.get("view") == "compact":
                raw = lab_client._agent_views.project_job_summary(raw, job_id="slow")
            return httpx.Response(200, json=raw)
        if request.url.path == "/api/experiments/demo/runs/run1/analysis":
            if request.url.params.get("view") == "compact":
                projected, _ = lab_client._agent_views.project_analysis_payload(
                    "demo", "run1", analysis_payload)
                return httpx.Response(200, json={**projected, "summary": compact_summary})
            return httpx.Response(200, json=analysis_payload)
        return httpx.Response(404, json={"detail": "未知路径"})

    http = httpx.Client(
        base_url="http://lab.test",
        transport=httpx.MockTransport(handle),
        trust_env=False,
    )
    client = lab_client.LabClient(
        http, poll_s=0.0, sleep=lambda _: None, clock=lambda: 0.0, log=lambda _: None
    )
    expected_wait_requests = [("GET", "/api/jobs/job1"), ("GET", "/api/jobs/job1")]
    expected_analysis = {
        "experiment_id": "demo",
        "run_id": "run1",
        "revision": 4,
        "status": "quality_failed",
        "error": "残差过大",
        "options": {"amp": 0.2, "flag": True},
        "steps": [
            {"id": "B01", "status": "completed", "error": "", "artifact_count": 2},
            {"id": "B02", "status": "quality_failed", "error": "残差过大", "artifact_count": 0},
        ],
        "summary": compact_summary,
    }
    try:
        result = lab_mcp_server.call_wait(client, "job1", timeout=5.0)
        assert result["exit_code"] == EXIT_OK
        assert result["report"]["status"] == "completed"
        assert result["report"]["run_dir"] == r"D:\data\run1"
        assert requests == [("GET", "/api/health")] + expected_wait_requests

        requests.clear()
        index["value"] = 0
        code = lab_client.main(["wait", "job1", "--timeout", "5"], client=client)
        captured = capsys.readouterr()
        assert code == EXIT_OK and json.loads(captured.out) == result["report"]
        assert requests == expected_wait_requests

        requests.clear()
        assert lab_mcp_server.call_analysis(client, "demo", "run1") == {
            "exit_code": EXIT_OK,
            "report": expected_analysis,
        }
        assert requests == [("GET", "/api/experiments/demo/runs/run1/analysis")]

        requests.clear()
        code = lab_client.main(["analysis", "demo", "run1"], client=client)
        captured = capsys.readouterr()
        assert code == EXIT_OK and json.loads(captured.out) == expected_analysis
        assert requests == [("GET", "/api/experiments/demo/runs/run1/analysis")]

        ticks: list[int] = []
        slow_http = httpx.Client(
            base_url="http://lab.test",
            transport=httpx.MockTransport(handle),
            trust_env=False,
        )
        slow = lab_client.LabClient(
            slow_http,
            poll_s=0.0,
            sleep=lambda _: ticks.append(1),
            clock=lambda: len(ticks),
            log=lambda _: None,
        )
        try:
            requests.clear()
            timeout_result = lab_mcp_server.call_wait(slow, "slow", timeout=1.0)
            assert timeout_result["exit_code"] == EXIT_REFUSED
            assert "等待超时" in timeout_result["error"]
            assert "未请求取消" in timeout_result["error"]
            assert requests == [
                ("GET", "/api/health"),
                ("GET", "/api/jobs/slow"),
                ("GET", "/api/jobs/slow"),
            ]
            assert all(method == "GET" for method, _ in requests)
            assert not any("cancel" in path for _, path in requests)
        finally:
            slow_http.close()
    finally:
        http.close()


def test_submit_and_compare_mcp_and_cli_share_shape(capsys):
    from tools import lab_client

    requests: list[tuple[str, str, Any]] = []

    def handle(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content) if request.content else None
        requests.append((request.method, request.url.path, body))
        if request.method == "GET":
            if request.url.path == "/api/experiments/demo":
                return httpx.Response(
                    200,
                    json={
                        "id": "demo",
                        "title": "演示",
                        "data_type": "Demo_Data",
                        "archived": False,
                    },
                )
            if request.url.path == "/api/experiments/demo/schema":
                return httpx.Response(
                    200, json={"fields": [{"name": "amp", "default": 0.1}]}
                )
            if request.url.path == "/api/experiments/demo/workflow":
                return httpx.Response(
                    200,
                    json={
                        "run_step_id": "scan",
                        "finish_step_id": "finish",
                        "acquisition": [
                            {"id": "prepare"},
                            {"id": "scan"},
                            {"id": "finish"},
                        ],
                        "analysis": [],
                        "parameter_impacts": {},
                        "diagram_url": "/diagram",
                    },
                )
            if request.url.path == "/api/health":
                return httpx.Response(
                    200,
                    json={
                        "status": "ok",
                        "runtime_mode": "lab",
                        "hardware_busy": False,
                        "queued_hardware_jobs": 0,
                        "agent_api_version": 1,
                        "agent_capabilities": ["compact_views"],
                    },
                )
            if request.url.path == "/api/jobs":
                return httpx.Response(200, json=[])
            if request.url.path.startswith("/api/experiments/demo/runs/"):
                run_id = request.url.path.rsplit("/", 2)[-2]
                raw = {
                    "run-2": {
                        "run_id": "run-2",
                        "completion_status": "completed",
                        "analysis_status": "completed",
                        "criteria_pass": True,
                        "artifacts": {"a": 1, "b": 2},
                    },
                    "run-1": {
                        "run_id": "run-1",
                        "completion_status": "completed",
                        "analysis_status": "completed",
                        "criteria_pass": False,
                        "artifacts": {},
                    },
                }[run_id]
                if request.url.params.get("view") == "compact":
                    raw = lab_client._agent_views.project_run_summary("demo", run_id, raw)
                return httpx.Response(200, json=raw)
        if request.url.path == "/api/experiments/demo/preflight":
            return httpx.Response(
                200, json={"ok": True, "errors": [], "acquisition": []}
            )
        if request.url.path == "/api/experiments/demo/sessions":
            return httpx.Response(
                200,
                json={
                    "session_id": "s1",
                    "job_id": "job1",
                    "status": "queued",
                    "parameters": {"amp": 0.2},
                    "steps": {},
                },
            )
        if request.url.path == "/api/experiments/demo/runs/run1/analysis":
            return httpx.Response(
                200,
                json={
                    "id": "analysis-job1",
                    "kind": "analysis:demo:run1",
                    "status": "queued",
                    "stage": "queued",
                    "percent": 0,
                    "message": "等待执行",
                    "result": None,
                    "error": None,
                },
            )
        raise AssertionError((request.method, request.url.path))

    http = httpx.Client(
        base_url="http://lab.test",
        transport=httpx.MockTransport(handle),
        trust_env=False,
    )
    client = lab_client.LabClient(http, log=lambda _: None)
    try:
        code = lab_client.main(
            [
                "submit", "demo", "--allow", "demo", "--allow-param", "amp=0:0.5",
                "--param", "amp=0.2", "--steps", "prepare,scan",
            ],
            client=client,
        )
        captured = capsys.readouterr()
        assert code == EXIT_OK
        cli_submit = json.loads(captured.out)
        assert cli_submit["session_id"] == "s1" and cli_submit["job_id"] == "job1"
        assert cli_submit["status"] == "queued"
        assert cli_submit["steps"] == ["prepare", "scan"]
        assert requests == [
            ("GET", "/api/health", None),
            ("GET", "/api/experiments/demo", None),
            ("GET", "/api/experiments/demo/schema", None),
            ("GET", "/api/experiments/demo/workflow", None),
            ("GET", "/api/health", None),
            ("GET", "/api/jobs", None),
            ("POST", "/api/experiments/demo/preflight", {"parameters": {"amp": 0.2}}),
            (
                "POST",
                "/api/experiments/demo/sessions",
                {"parameters": {"amp": 0.2}, "step_ids": ["prepare", "scan"]},
            ),
        ]

        requests.clear()
        submitted = lab_mcp_server.call_submit(
            client,
            "demo",
            allow=["demo"],
            allow_param=["amp=0:0.5"],
            params={"amp": 0.2},
            steps=["prepare", "scan"],
        )
        assert submitted == {"exit_code": EXIT_OK, "report": cli_submit}
        assert len(requests) == 7
        assert requests[-1] == (
            "POST",
            "/api/experiments/demo/sessions",
            {"parameters": {"amp": 0.2}, "step_ids": ["prepare", "scan"]},
        )

        expected_compare = {
            "experiment_id": "demo",
            "budget": 2,
            "total": 2,
            "runs": [
                {
                    "run_id": "run-2",
                    "completion_status": "completed",
                    "analysis_status": "completed",
                    "criteria_pass": True,
                    "artifact_count": 2,
                },
                {
                    "run_id": "run-1",
                    "completion_status": "completed",
                    "analysis_status": "completed",
                    "criteria_pass": False,
                    "artifact_count": 0,
                },
            ],
        }
        requests.clear()
        code = lab_client.main(
            ["compare", "demo", "run-2", "run-1", "run-2", "--budget", "2"],
            client=client,
        )
        captured = capsys.readouterr()
        assert code == EXIT_OK and json.loads(captured.out) == expected_compare
        assert requests == [
            ("GET", "/api/experiments/demo/runs/run-2/summary", None),
            ("GET", "/api/experiments/demo/runs/run-1/summary", None),
        ]

        requests.clear()
        compared = lab_mcp_server.call_compare(
            client, "demo", ["run-2", "run-1", "run-2"], budget=2
        )
        assert compared == {"exit_code": EXIT_OK, "report": expected_compare}
        assert len(requests) == 2

        expected_analyze = {
            "experiment_id": "demo",
            "run_id": "run1",
            "revision": 2,
            "steps": ["B01", "B02"],
            "analysis_parameters": {"THRESH": 0.5},
            "job_id": "analysis-job1",
            "status": "queued",
            "message": "等待执行",
        }
        expected_analyze_request = (
            "POST",
            "/api/experiments/demo/runs/run1/analysis",
            {
                "revision": 2,
                "step_ids": ["B01", "B02"],
                "analysis_parameters": {"THRESH": 0.5},
            },
        )
        requests.clear()
        code = lab_client.main(
            [
                "analyze", "demo", "run1", "--revision", "2",
                "--steps", "B01,B02", "--param", "THRESH=0.5",
            ],
            client=client,
        )
        captured = capsys.readouterr()
        assert code == EXIT_OK and json.loads(captured.out) == expected_analyze
        assert requests == [expected_analyze_request]

        requests.clear()
        analyzed = lab_mcp_server.call_analyze(
            client,
            "demo",
            "run1",
            revision=2,
            steps=["B01", "B02"],
            analysis_parameters={"THRESH": 0.5},
        )
        assert analyzed == {"exit_code": EXIT_OK, "report": expected_analyze}
        assert requests == [expected_analyze_request]

        keyed_submit_report = {**cli_submit, "request_id": "req-cli"}
        keyed_submit_request = (
            "POST",
            "/api/experiments/demo/sessions",
            {
                "parameters": {"amp": 0.2},
                "step_ids": ["prepare", "scan"],
                "request_id": "req-cli",
            },
        )
        requests.clear()
        code = lab_client.main(
            [
                "submit", "demo", "--allow", "demo", "--allow-param", "amp=0:0.5",
                "--param", "amp=0.2", "--steps", "prepare,scan",
                "--request-id", "req-cli",
            ],
            client=client,
        )
        captured = capsys.readouterr()
        assert code == EXIT_OK and json.loads(captured.out) == keyed_submit_report
        assert len(requests) == 7 and requests[-1] == keyed_submit_request

        requests.clear()
        submitted_keyed = lab_mcp_server.call_submit(
            client,
            "demo",
            allow=["demo"],
            allow_param=["amp=0:0.5"],
            params={"amp": 0.2},
            steps=["prepare", "scan"],
            request_id="req-cli",
        )
        assert submitted_keyed == {"exit_code": EXIT_OK, "report": keyed_submit_report}
        assert len(requests) == 7 and requests[-1] == keyed_submit_request

        keyed_analyze = {**expected_analyze, "request_id": "req-an"}
        keyed_analyze_request = (
            "POST",
            "/api/experiments/demo/runs/run1/analysis",
            {
                "revision": 2,
                "step_ids": ["B01", "B02"],
                "analysis_parameters": {"THRESH": 0.5},
                "request_id": "req-an",
            },
        )
        requests.clear()
        code = lab_client.main(
            [
                "analyze", "demo", "run1", "--revision", "2", "--steps", "B01,B02",
                "--param", "THRESH=0.5", "--request-id", "req-an",
            ],
            client=client,
        )
        captured = capsys.readouterr()
        assert code == EXIT_OK and json.loads(captured.out) == keyed_analyze
        assert requests == [keyed_analyze_request]

        requests.clear()
        analyzed_keyed = lab_mcp_server.call_analyze(
            client,
            "demo",
            "run1",
            revision=2,
            steps=["B01", "B02"],
            analysis_parameters={"THRESH": 0.5},
            request_id="req-an",
        )
        assert analyzed_keyed == {"exit_code": EXIT_OK, "report": keyed_analyze}
        assert requests == [keyed_analyze_request]
    finally:
        http.close()


def test_run_handler_maps_authorization_bounds_and_flags():
    fake = FakeLabClient()
    fake.run_report = {
        "experiment_id": "noise-demo",
        "status": "dry_run",
        "preflight": {"ok": True, "errors": []},
    }
    result = lab_mcp_server.call_run(
        fake,
        "noise-demo",
        allow=["noise-demo"],
        allow_param=["amp=0:0.5", "mode=a|b"],
        params={"amp": 0.2, "mode": "a"},
        steps=["scan"],
        timeout=30.0,
        cleanup_timeout=4.0,
        dry_run=True,
    )
    assert result == {"exit_code": EXIT_OK, "report": fake.run_report}
    name, args, kwargs = fake.calls[-1]
    assert name == "run" and args == ("noise-demo",)
    assert kwargs["allowed_experiments"] == ["noise-demo"]
    assert kwargs["bounds"] == [
        ParamBound.parse("amp=0:0.5"),
        ParamBound.parse("mode=a|b"),
    ]
    assert kwargs["overrides"] == {"amp": 0.2, "mode": "a"}
    assert kwargs["steps"] == ["scan"]
    assert kwargs["timeout"] == 30.0
    assert kwargs["cleanup_timeout"] == 4.0
    assert kwargs["dry_run"] is True

    fake.calls.clear()
    lab_mcp_server.call_run(fake, "noise-demo", allow=["noise-demo"], steps=[])
    _, _, default_kwargs = fake.calls[-1]
    assert default_kwargs["bounds"] == [] and default_kwargs["overrides"] == {}
    assert default_kwargs["steps"] is None and default_kwargs["dry_run"] is False


def test_run_rejects_malformed_allow_param_before_client_call():
    fake = FakeLabClient()
    result = lab_mcp_server.call_run(
        fake, "noise-demo", allow=["noise-demo"], allow_param=["amp"]
    )
    assert result["exit_code"] == EXIT_REFUSED
    assert "名称=值" in result["error"]
    assert fake.calls == []


def test_submit_handler_maps_authorization_bounds_and_flags():
    fake = FakeLabClient()
    result = lab_mcp_server.call_submit(
        fake,
        "noise-demo",
        allow=["noise-demo"],
        allow_param=["amp=0:0.5"],
        params={"amp": 0.2},
        steps=["scan"],
        dry_run=True,
    )
    assert result == {"exit_code": EXIT_OK, "report": fake.submit_payload}
    name, args, kwargs = fake.calls[-1]
    assert name == "submit" and args == ("noise-demo",)
    assert kwargs == {
        "allowed_experiments": ["noise-demo"],
        "bounds": [ParamBound.parse("amp=0:0.5")],
        "overrides": {"amp": 0.2},
        "steps": ["scan"],
        "dry_run": True,
    }

    fake.calls.clear()
    lab_mcp_server.call_submit(fake, "noise-demo", allow=["noise-demo"], steps=[])
    _, _, default_kwargs = fake.calls[-1]
    assert default_kwargs == {
        "allowed_experiments": ["noise-demo"],
        "bounds": [],
        "overrides": {},
        "steps": None,
        "dry_run": False,
    }


def test_submit_rejects_malformed_allow_param_before_client_call():
    fake = FakeLabClient()
    result = lab_mcp_server.call_submit(
        fake, "noise-demo", allow=["noise-demo"], allow_param=["amp"], steps=["scan"]
    )
    assert result["exit_code"] == EXIT_REFUSED
    assert "名称=值" in result["error"]
    assert fake.calls == []


def test_submit_and_compare_errors_map_to_exit_2():
    fake = FakeLabClient()
    fake.submit_error = LabClientError(
        "后台提交结果未知：请先查 status/job 是否已创建会话/任务，勿直接重跑"
    )
    result = lab_mcp_server.call_submit(
        fake, "noise-demo", allow=["noise-demo"], steps=["scan"]
    )
    assert result == {
        "exit_code": EXIT_REFUSED,
        "error": f"拒绝：{fake.submit_error}",
    }

    fake.compare_error = LabClientError("比较需要 3 次 GET，超过 budget=2")
    result = lab_mcp_server.call_compare(
        fake, "noise-demo", ["run1", "run2", "run3"], budget=2
    )
    assert result == {
        "exit_code": EXIT_REFUSED,
        "error": f"拒绝：{fake.compare_error}",
    }


def test_analyze_errors_map_to_exit_2_preserving_conflict_info():
    fake = FakeLabClient()
    fake.analyze_error = LabApiError(
        "POST",
        "/api/experiments/noise-demo/runs/run1/analysis",
        409,
        "分析修订已改变，请刷新后重试",
        error_code="revision_conflict",
    )
    result = lab_mcp_server.call_analyze(
        fake, "noise-demo", "run1", revision=2, steps=["B01"]
    )
    assert result["exit_code"] == EXIT_REFUSED and "report" not in result
    error = result["error"]
    assert "409" in error and "分析修订已改变，请刷新后重试" in error
    assert "X-Error-Code" in error and "revision_conflict" in error

    fake.analyze_error = LabClientError(
        "分析提交结果未知（连接中断）：请先查状态（job/analysis）或 GUI 是否已创建分析任务，勿直接重跑"
    )
    result = lab_mcp_server.call_analyze(
        fake, "noise-demo", "run1", revision=2, steps=["B01"]
    )
    assert result == {"exit_code": EXIT_REFUSED, "error": f"拒绝：{fake.analyze_error}"}


@pytest.mark.parametrize(
    "report, expected",
    [
        ({"status": "completed"}, EXIT_OK),
        ({"status": "dry_run"}, EXIT_OK),
        (
            {"status": "completed", "step_states": {"scan": {"status": "completed"}}},
            EXIT_OK,
        ),
        ({"status": "failed"}, EXIT_RUN_FAILED),
        ({"status": "cancelled", "interrupted": "timeout"}, EXIT_RUN_FAILED),
        ({"status": "completed", "interrupted": "error: boom"}, EXIT_RUN_FAILED),
        ({"status": "completed", "session_error": "step failed"}, EXIT_RUN_FAILED),
        (
            {
                "status": "completed",
                "step_states": {"scan": {"status": "failed"}},
            },
            EXIT_RUN_FAILED,
        ),
        (
            {
                "status": "completed",
                "step_states": {"scan": {"status": "quality_failed"}},
            },
            EXIT_RUN_FAILED,
        ),
        (
            {
                "status": "completed",
                "step_states": {"scan": {"status": "cancelled"}},
            },
            EXIT_RUN_FAILED,
        ),
    ],
)
def test_run_exit_code_preserves_cli_semantics(report, expected):
    fake = FakeLabClient()
    fake.run_report = report
    result = lab_mcp_server.call_run(fake, "noise-demo", allow=["noise-demo"], full=True)
    assert result == {"exit_code": expected, "report": report}
    compact = lab_mcp_server.call_run(fake, "noise-demo", allow=["noise-demo"])
    assert compact["exit_code"] == expected
    assert "step_states" not in compact["report"]


@pytest.mark.parametrize(
    "error",
    [
        LabClientError("GUI 预检未通过：amp 超出安全限值"),
        LabApiError("GET", "/api/jobs/missing", 404, "未知任务"),
        httpx.ConnectError("connect refused"),
        TimeoutError("timed out"),
    ],
)
def test_run_refusal_or_interface_error_maps_to_exit_2(error):
    fake = FakeLabClient()
    fake.run_error = error
    result = lab_mcp_server.call_run(fake, "noise-demo", allow=["noise-demo"])
    assert result["exit_code"] == EXIT_REFUSED
    assert "report" not in result and result["error"]
    if isinstance(error, LabClientError):
        assert "预检未通过" in result["error"] or "404" in result["error"]
    else:
        assert "无法连接运行目录 GUI" in result["error"]


def test_cleanup_unconfirmed_and_interrupt_map_to_exit_3():
    fake = FakeLabClient()
    fake.run_error = CleanupUnconfirmed(
        "任务 job1 在 4 s 内未结束，安全收尾未确认，请到 GUI 核查"
    )
    run_result = lab_mcp_server.call_run(fake, "noise-demo", allow=["noise-demo"])
    assert run_result["exit_code"] == EXIT_CLEANUP_UNCONFIRMED
    assert "安全收尾未确认" in run_result["error"]
    assert "立即停止后续上机" in run_result["error"]
    assert "GUI 核查" in run_result["error"] and "不要重试" in run_result["error"]

    fake.cancel_error = CleanupUnconfirmed(
        "任务 job1 在 4 s 内未结束，安全收尾未确认，请到 GUI 核查"
    )
    cancel_result = lab_mcp_server.call_cancel(fake, "job1", cleanup_timeout=4.0)
    assert cancel_result["exit_code"] == EXIT_CLEANUP_UNCONFIRMED
    assert "安全收尾未确认" in cancel_result["error"]
    assert "不要重试" in cancel_result["error"]

    fake.run_error = KeyboardInterrupt()
    interrupt_result = lab_mcp_server.call_run(
        fake, "noise-demo", allow=["noise-demo"]
    )
    assert interrupt_result["exit_code"] == EXIT_CLEANUP_UNCONFIRMED
    assert "安全收尾未确认" in interrupt_result["error"]
    assert "不要重试" in interrupt_result["error"]


def _child_env() -> dict[str, str]:
    env = os.environ.copy()
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    return env


def test_absolute_script_path_bootstrap_from_other_cwd_without_mcp(tmp_path):
    probe = (
        "import runpy\n"
        f"ns = runpy.run_path({str(SERVER)!r}, run_name='lab_mcp_import_probe')\n"
        "assert callable(ns['create_server'])\n"
        "print('bootstrap_ok')\n"
    )
    env = _child_env()
    env.pop("PYTHONPATH", None)
    proc = subprocess.run(
        [sys.executable, "-B", "-c", probe],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=scaled_timeout(60),
    )
    assert proc.returncode == 0, proc.stderr
    assert "bootstrap_ok" in proc.stdout


# ---------------------------------------------------------------- 委托隔离环境的官方 SDK 协议/stdio 测试


def _mcp_venv_candidates() -> list[str]:
    candidates = [sys.executable]
    rel_python = Path(".cache") / "mcp-env" / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    roots = [ROOT]
    git_entry = ROOT / ".git"
    if git_entry.is_file():
        for line in git_entry.read_text(encoding="utf-8", errors="ignore").splitlines():
            if line.startswith("gitdir:"):
                gitdir = Path(line.split(":", 1)[1].strip())
                if not gitdir.is_absolute():
                    gitdir = (ROOT / gitdir).resolve()
                if gitdir.parent.name == "worktrees":
                    roots.append(gitdir.parent.parent.parent)
                break
    seen: set[str] = set()
    for base in roots:
        venv_python = base / rel_python
        if venv_python.is_file():
            resolved = str(venv_python)
            if os.path.normcase(resolved) not in seen:
                seen.add(os.path.normcase(resolved))
                candidates.append(resolved)
    return candidates


@functools.lru_cache(maxsize=1)
def _sdk_python() -> str:
    for candidate in _mcp_venv_candidates():
        probe = subprocess.run(
            [candidate, "-B", "-c", "import mcp, httpx, tools.lab_client"],
            cwd=ROOT,
            env=_child_env(),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=scaled_timeout(60),
        )
        if probe.returncode == 0:
            return candidate
    raise AssertionError(
        "未找到安装 mcp 与 httpx 的隔离环境；请按 docs/agent_mcp.md 创建 .cache/mcp-env"
        "（依赖见 tools/requirements-mcp.txt）"
    )


def _run_sdk_check(entry: str) -> None:
    python = _sdk_python()
    code = f"from tools.test_lab_mcp import {entry}; {entry}()"
    proc = subprocess.run(
        [python, "-B", "-c", code],
        cwd=ROOT,
        env=_child_env(),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=scaled_timeout(180),
    )
    assert proc.returncode == 0, (
        f"SDK 子进程失败（{entry}）：\nstdout:\n{proc.stdout}\nstderr:\n{proc.stderr}"
    )


def _sdk_in_memory_checks() -> None:
    import threading

    import anyio
    import mcp

    fake = FakeLabClient()
    server = lab_mcp_server.create_server(fake)

    class BlockingClient(FakeLabClient):
        def __init__(self) -> None:
            super().__init__()
            self.started = threading.Event()
            self.release = threading.Event()

        def run(self, experiment_id: str, **kwargs: Any) -> dict[str, Any]:
            self._record("run", experiment_id, **kwargs)
            self.started.set()
            assert self.release.wait(scaled_timeout(10)), "阻塞的假运行未被取消释放"
            return self.run_report

        def cancel_and_wait(
            self, job_id: str, cleanup_timeout: float
        ) -> dict[str, Any]:
            self._record("cancel_and_wait", job_id, cleanup_timeout)
            self.release.set()
            return self.cancel_job

    async def main() -> None:
        async with mcp.Client(server, raise_exceptions=True) as client:
            listing = await client.list_tools()
            by_name = {tool.name: tool for tool in listing.tools}
            assert set(by_name) == EXPECTED_TOOLS
            assert all("script" not in name for name in by_name)

            run_schema = by_name["lab_run"].input_schema
            assert {"experiment_id", "allow"} <= set(run_schema.get("required", []))
            assert "allow_param" in run_schema["properties"]
            submit_schema = by_name["lab_submit"].input_schema
            assert {"experiment_id", "allow", "steps"} <= set(
                submit_schema.get("required", [])
            )
            assert {"allow_param", "params", "dry_run", "request_id"} <= set(
                submit_schema["properties"]
            )
            compare_schema = by_name["lab_compare"].input_schema
            assert {"experiment_id", "run_ids"} <= set(
                compare_schema.get("required", [])
            )
            assert "budget" in compare_schema["properties"]
            assert compare_schema["properties"]["budget"].get("default") == 10
            assert {"metrics", "parameters"} <= set(compare_schema["properties"])
            compose_schema = by_name["lab_compose"].input_schema
            assert {"source_experiment_id", "run_id", "target_experiment_id"} <= set(
                compose_schema.get("required", [])
            )
            assert {"metrics", "parameters"} <= set(compose_schema["properties"])
            analyze_schema = by_name["lab_analyze"].input_schema
            assert {"experiment_id", "run_id", "revision", "steps"} <= set(
                analyze_schema.get("required", [])
            )
            assert {"analysis_parameters", "request_id"} <= set(
                analyze_schema["properties"]
            )
            jobs_schema = by_name["lab_jobs"].input_schema
            assert {
                "request_id", "experiment_id", "status", "kind", "setup_id", "limit", "offset"
            } <= set(jobs_schema["properties"])
            assert jobs_schema["properties"]["limit"].get("default") == 20
            assert jobs_schema["properties"]["offset"].get("default") == 0
            assert "request_id" in jobs_schema["properties"]
            assert {"include_archived", "query"} <= set(
                by_name["lab_list_experiments"].input_schema["properties"]
            )
            assert {"experiment_id", "run_id", "limit", "offset", "full", "metrics", "parameters"} <= set(
                by_name["lab_results"].input_schema["properties"]
            )
            assert {"job_id", "timeout", "compact"} <= set(
                by_name["lab_wait"].input_schema["properties"]
            )
            assert by_name["lab_wait"].input_schema["properties"]["compact"].get("default") is False
            assert {"job_id", "compact"} <= set(
                by_name["lab_job_summary"].input_schema["properties"]
            )
            assert by_name["lab_job_summary"].input_schema["properties"]["compact"].get("default") is False
            analysis_schema = by_name["lab_analysis"].input_schema
            assert {"experiment_id", "run_id", "full", "table", "columns", "limit", "offset"} <= set(
                analysis_schema["properties"]
            )
            assert set(analysis_schema.get("required", [])) == {"experiment_id", "run_id"}
            assert "table" in by_name["lab_analysis"].description
            assert {"table", "columns"} <= set(by_name["lab_results"].input_schema["properties"])
            show_schema = by_name["lab_show"].input_schema
            assert "full" in show_schema["properties"]
            assert show_schema["properties"]["full"].get("default") is False
            for name in (
                "lab_status",
                "lab_list_experiments",
                "lab_show",
                "lab_doc",
                "lab_capabilities",
                "lab_knowledge",
                "lab_topology",
                "lab_job_summary",
                "lab_jobs",
                "lab_wait",
                "lab_results",
                "lab_compare",
                "lab_compose",
                "lab_analysis",
            ):
                assert by_name[name].annotations.read_only_hint is True
            for name in (
                "lab_analyze",
                "lab_run",
                "lab_submit",
                "lab_cancel",
                "lab_device_read",
            ):
                annotations = by_name[name].annotations
                assert annotations is None or annotations.read_only_hint is not True

            result = await client.call_tool("lab_status", {})
            assert not result.is_error
            assert result.structured_content == {
                "exit_code": 0,
                "report": fake.status_payload,
            }
            assert json.loads(result.content[0].text) == result.structured_content

            result = await client.call_tool(
                "lab_list_experiments",
                {"include_archived": True, "query": "noise"},
            )
            assert not result.is_error
            assert result.structured_content == {
                "exit_code": 0,
                "report": fake.experiments_payload,
            }
            assert fake.calls[-1] == (
                "list_experiments",
                (),
                {"include_archived": True, "query": "noise"},
            )

            result = await client.call_tool(
                "lab_show", {"experiment_id": "noise-demo"}
            )
            assert result.structured_content == {
                "exit_code": 0,
                "report": fake.show_payload,
            }
            assert fake.calls[-1] == ("show", ("noise-demo",), {"full": False})

            result = await client.call_tool(
                "lab_show",
                {"experiment_id": "noise-demo", "full": True},
            )
            assert result.structured_content == {
                "exit_code": 0,
                "report": fake.show_full_payload,
            }
            assert fake.calls[-1] == ("show", ("noise-demo",), {"full": True})

            result = await client.call_tool("lab_job_summary", {"job_id": "job1"})
            assert result.structured_content == {
                "exit_code": 0,
                "report": fake.job_payload,
            }
            result = await client.call_tool(
                "lab_job_summary", {"job_id": "job1", "compact": True}
            )
            assert result.structured_content == {
                "exit_code": 0,
                "report": fake.job_compact_payload,
            }
            assert fake.calls[-1] == ("job_summary", ("job1",), {"compact": True})

            result = await client.call_tool(
                "lab_wait", {"job_id": "job1", "timeout": 12.0}
            )
            assert result.structured_content == {
                "exit_code": 0,
                "report": fake.wait_payload,
            }
            assert fake.calls[-1] == (
                "wait_job_summary",
                ("job1",),
                {"timeout": 12.0},
            )
            result = await client.call_tool(
                "lab_wait",
                {"job_id": "job1", "timeout": 12.0, "compact": True},
            )
            assert result.structured_content == {
                "exit_code": 0,
                "report": fake.wait_compact_payload,
            }
            assert fake.calls[-1] == (
                "wait_job_summary",
                ("job1",),
                {"timeout": 12.0, "compact": True},
            )
            result = await client.call_tool(
                "lab_jobs",
                {
                    "request_id": "req-1",
                    "experiment_id": "noise-demo",
                    "status": "completed",
                    "limit": 5,
                    "offset": 2,
                },
            )
            assert not result.is_error
            assert result.structured_content == {
                "exit_code": 0,
                "report": fake.jobs_payload,
            }
            assert fake.calls[-1] == (
                "find_jobs",
                (),
                {
                    "request_id": "req-1",
                    "experiment_id": "noise-demo",
                    "status": "completed",
                    "kind": None,
                    "setup_id": None,
                    "limit": 5,
                    "offset": 2,
                },
            )

            result = await client.call_tool(
                "lab_results",
                {"experiment_id": "noise-demo", "limit": 5, "offset": 10},
            )
            assert result.structured_content == {
                "exit_code": 0,
                "report": fake.results_list_payload,
            }
            assert fake.calls[-1] == (
                "results",
                ("noise-demo", None),
                {"limit": 5, "offset": 10, "full": False},
            )

            result = await client.call_tool(
                "lab_results",
                {"experiment_id": "noise-demo", "run_id": "run1", "full": True},
            )
            assert result.structured_content == {
                "exit_code": 0,
                "report": fake.results_summary_payload,
            }
            assert fake.calls[-1] == (
                "results",
                ("noise-demo", "run1"),
                {"limit": None, "offset": None, "full": True},
            )

            result = await client.call_tool(
                "lab_compare",
                {
                    "experiment_id": "noise-demo",
                    "run_ids": ["run2", "run1", "run2"],
                    "budget": 2,
                },
            )
            assert not result.is_error
            assert result.structured_content == {
                "exit_code": 0,
                "report": fake.compare_payload,
            }
            assert fake.calls[-1] == (
                "compare",
                ("noise-demo", ["run2", "run1", "run2"]),
                {"budget": 2},
            )

            result = await client.call_tool(
                "lab_compose",
                {
                    "source_experiment_id": "noise-demo",
                    "run_id": "run1",
                    "target_experiment_id": "noise-demo-target",
                    "metrics": {"COIL_CONSTANT_HZ_PER_MA": "K_Hz_per_mA"},
                },
            )
            assert not result.is_error
            assert result.structured_content == {
                "exit_code": 0,
                "report": fake.compose_payload,
            }
            assert fake.calls[-1] == (
                "compose",
                ("noise-demo", "run1", "noise-demo-target"),
                {
                    "metrics": {"COIL_CONSTANT_HZ_PER_MA": "K_Hz_per_mA"},
                    "parameters": None,
                },
            )

            result = await client.call_tool(
                "lab_analysis", {"experiment_id": "noise-demo", "run_id": "run1"}
            )
            assert result.structured_content == {
                "exit_code": 0,
                "report": fake.analysis_payload,
            }
            assert fake.calls[-1] == (
                "analysis_state",
                ("noise-demo", "run1"),
                {},
            )
            result = await client.call_tool(
                "lab_analysis",
                {"experiment_id": "noise-demo", "run_id": "run1", "table": "points",
                 "columns": ["vpp"], "limit": 5},
            )
            assert not result.is_error
            assert fake.calls[-1] == (
                "analysis_state",
                ("noise-demo", "run1"),
                {"table": "points", "columns": ["vpp"], "limit": 5},
            )

            result = await client.call_tool(
                "lab_analyze",
                {
                    "experiment_id": "noise-demo",
                    "run_id": "run1",
                    "revision": 2,
                    "steps": ["B01", "B02"],
                    "analysis_parameters": {"THRESH": 0.5},
                },
            )
            assert not result.is_error
            assert result.structured_content == {
                "exit_code": 0,
                "report": fake.analyze_payload,
            }
            assert fake.calls[-1] == (
                "analyze",
                ("noise-demo", "run1"),
                {
                    "revision": 2,
                    "steps": ["B01", "B02"],
                    "analysis_parameters": {"THRESH": 0.5},
                },
            )
            result = await client.call_tool(
                "lab_analyze",
                {
                    "experiment_id": "noise-demo",
                    "run_id": "run1",
                    "revision": 2,
                    "steps": ["B01"],
                    "request_id": "req-analyze",
                },
            )
            assert result.structured_content == {
                "exit_code": 0,
                "report": fake.analyze_payload,
            }
            assert fake.calls[-1] == (
                "analyze",
                ("noise-demo", "run1"),
                {
                    "revision": 2,
                    "steps": ["B01"],
                    "analysis_parameters": None,
                    "request_id": "req-analyze",
                },
            )

            calls_before = len(fake.calls)
            result = await client.call_tool(
                "lab_analyze",
                {
                    "experiment_id": "noise-demo",
                    "run_id": "run1",
                    "revision": 2,
                },
            )
            assert result.is_error is True
            assert len(fake.calls) == calls_before
            assert "steps" in result.content[0].text

            fake.analyze_error = LabApiError(
                "POST",
                "/api/experiments/noise-demo/runs/run1/analysis",
                409,
                "分析修订已改变，请刷新后重试",
                error_code="revision_conflict",
            )
            result = await client.call_tool(
                "lab_analyze",
                {
                    "experiment_id": "noise-demo",
                    "run_id": "run1",
                    "revision": 2,
                    "steps": ["B01"],
                },
            )
            assert result.is_error is True
            assert result.structured_content["exit_code"] == 2
            assert "409" in result.structured_content["error"]
            assert "X-Error-Code" in result.structured_content["error"]
            assert "revision_conflict" in result.structured_content["error"]
            fake.analyze_error = None

            result = await client.call_tool(
                "lab_device_read", {"device_id": "scope1"}
            )
            assert result.structured_content == {
                "exit_code": 0,
                "report": fake.device_payload,
            }

            fake.run_report = {
                "experiment_id": "noise-demo",
                "status": "dry_run",
                "preflight": {"ok": True, "errors": []},
            }
            result = await client.call_tool(
                "lab_run",
                {
                    "experiment_id": "noise-demo",
                    "allow": ["noise-demo"],
                    "allow_param": ["amp=0:0.5"],
                    "params": {"amp": 0.2},
                    "steps": ["scan"],
                    "dry_run": True,
                },
            )
            assert not result.is_error
            assert result.structured_content == {
                "exit_code": 0,
                "report": fake.run_report,
            }
            name, args, kwargs = fake.calls[-1]
            assert name == "run" and args == ("noise-demo",)
            assert kwargs["allowed_experiments"] == ["noise-demo"]
            assert kwargs["bounds"] == [ParamBound.parse("amp=0:0.5")]
            assert kwargs["overrides"] == {"amp": 0.2}
            assert kwargs["steps"] == ["scan"] and kwargs["dry_run"] is True

            fake.run_report = {
                "experiment_id": "noise-demo",
                "status": "failed",
                "error": "boom",
            }
            result = await client.call_tool(
                "lab_run",
                {"experiment_id": "noise-demo", "allow": ["noise-demo"]},
            )
            assert not result.is_error
            assert result.structured_content["exit_code"] == 1
            assert result.structured_content["report"]["status"] == "failed"

            fake.run_error = LabClientError("GUI 预检未通过：amp 超出安全限值")
            result = await client.call_tool(
                "lab_run",
                {"experiment_id": "noise-demo", "allow": ["noise-demo"]},
            )
            assert result.is_error is True
            assert result.structured_content["exit_code"] == 2
            assert "预检未通过" in result.structured_content["error"]
            assert "预检未通过" in result.content[0].text
            fake.run_error = None

            calls_before = len(fake.calls)
            result = await client.call_tool(
                "lab_run", {"experiment_id": "noise-demo"}
            )
            assert result.is_error is True
            assert len(fake.calls) == calls_before
            assert "allow" in result.content[0].text

            fake.run_error = CleanupUnconfirmed(
                "任务 job1 在 4 s 内未结束，安全收尾未确认，请到 GUI 核查"
            )
            result = await client.call_tool(
                "lab_run",
                {"experiment_id": "noise-demo", "allow": ["noise-demo"]},
            )
            assert result.is_error is True
            assert result.structured_content["exit_code"] == 3
            assert "安全收尾未确认" in result.structured_content["error"]
            assert "不要重试" in result.structured_content["error"]
            fake.run_error = None

            result = await client.call_tool(
                "lab_submit",
                {
                    "experiment_id": "noise-demo",
                    "allow": ["noise-demo"],
                    "steps": ["scan"],
                    "allow_param": ["amp=0:0.5"],
                    "params": {"amp": 0.2},
                },
            )
            assert not result.is_error
            assert result.structured_content == {
                "exit_code": 0,
                "report": fake.submit_payload,
            }
            name, args, kwargs = fake.calls[-1]
            assert name == "submit" and args == ("noise-demo",)
            assert kwargs == {
                "allowed_experiments": ["noise-demo"],
                "bounds": [ParamBound.parse("amp=0:0.5")],
                "overrides": {"amp": 0.2},
                "steps": ["scan"],
                "dry_run": False,
            }
            result = await client.call_tool(
                "lab_submit",
                {
                    "experiment_id": "noise-demo",
                    "allow": ["noise-demo"],
                    "steps": ["scan"],
                    "request_id": "req-submit",
                },
            )
            assert result.structured_content == {
                "exit_code": 0,
                "report": fake.submit_payload,
            }
            assert fake.calls[-1] == (
                "submit",
                ("noise-demo",),
                {
                    "allowed_experiments": ["noise-demo"],
                    "bounds": [],
                    "overrides": {},
                    "steps": ["scan"],
                    "dry_run": False,
                    "request_id": "req-submit",
                },
            )

            calls_before = len(fake.calls)
            result = await client.call_tool(
                "lab_submit",
                {"experiment_id": "noise-demo", "allow": ["noise-demo"]},
            )
            assert result.is_error is True
            assert len(fake.calls) == calls_before
            assert "steps" in result.content[0].text

            fake.submit_error = LabClientError(
                "后台提交结果未知：请先查 status/job 是否已创建会话/任务，勿直接重跑"
            )
            result = await client.call_tool(
                "lab_submit",
                {
                    "experiment_id": "noise-demo",
                    "allow": ["noise-demo"],
                    "steps": ["scan"],
                },
            )
            assert result.is_error is True
            assert result.structured_content["exit_code"] == 2
            assert "先查" in result.structured_content["error"]
            assert "勿直接重跑" in result.structured_content["error"]
            fake.submit_error = None

            result = await client.call_tool(
                "lab_cancel", {"job_id": "job1", "cleanup_timeout": 12.0}
            )
            assert not result.is_error
            assert result.structured_content == {
                "exit_code": 0,
                "report": {"job_id": "job1", **fake.cancel_job},
            }
            assert fake.calls[-1] == ("cancel_and_wait", ("job1", 12.0), {})

            fake.cancel_error = CleanupUnconfirmed(
                "任务 job1 在 4 s 内未结束，安全收尾未确认，请到 GUI 核查"
            )
            result = await client.call_tool("lab_cancel", {"job_id": "job1"})
            assert result.is_error is True
            assert result.structured_content["exit_code"] == 3
            assert "安全收尾未确认" in result.structured_content["error"]
            assert "不要重试" in result.structured_content["error"]

        blocking = BlockingClient()
        blocking_outcome: dict[str, Any] = {}
        async with mcp.Client(
            lab_mcp_server.create_server(blocking), raise_exceptions=True
        ) as client:

            async def do_run() -> None:
                blocking_outcome["result"] = await client.call_tool(
                    "lab_run",
                    {"experiment_id": "noise-demo", "allow": ["noise-demo"]},
                )

            async with anyio.create_task_group() as tg:
                tg.start_soon(do_run)
                started = await anyio.to_thread.run_sync(blocking.started.wait, scaled_timeout(5))
                assert started
                blocked_status = await client.call_tool("lab_status", {})
                blocked_cancel = await client.call_tool(
                    "lab_cancel", {"job_id": "job-block", "cleanup_timeout": 3.0}
                )
            assert not blocked_status.is_error
            assert not blocked_cancel.is_error
        assert not blocking_outcome["result"].is_error
        assert blocking_outcome["result"].structured_content["exit_code"] == 0

    anyio.run(main)


def _sdk_stdio_checks() -> None:
    import tempfile

    import anyio
    import mcp

    async def main() -> None:
        with tempfile.TemporaryDirectory() as tmp:
            env = _child_env()
            script_server = mcp.StdioServerParameters(
                command=sys.executable,
                args=[str(SERVER)],
                cwd=tmp,
                env=env,
            )
            async with mcp.Client(script_server) as client:
                listing = await client.list_tools()
                assert {tool.name for tool in listing.tools} == EXPECTED_TOOLS

            wrapper = (
                "import sys\n"
                f"sys.path.insert(0, {str(ROOT)!r})\n"
                "from tools.lab_mcp_server import create_server\n"
                "from tools.test_lab_mcp import FakeLabClient\n"
                "create_server(FakeLabClient()).run()\n"
            )
            fake_server = mcp.StdioServerParameters(
                command=sys.executable,
                args=["-c", wrapper],
                cwd=tmp,
                env=env,
            )
            async with mcp.Client(fake_server) as client:
                result = await client.call_tool(
                    "lab_list_experiments",
                    {"include_archived": False, "query": "noise"},
                )
                assert not result.is_error
                assert result.structured_content["exit_code"] == 0
                assert result.structured_content["report"]["total"] == 1
                result = await client.call_tool(
                    "lab_results",
                    {"experiment_id": "noise-demo", "run_id": "run1"},
                )
                assert not result.is_error
                assert result.structured_content["report"]["run_id"] == "run1"

    anyio.run(main)


def test_mcp_sdk_in_memory_registration_queries_preflight_and_cleanup():
    _run_sdk_check("_sdk_in_memory_checks")


def test_mcp_sdk_stdio_absolute_path_and_fake_client_roundtrip():
    _run_sdk_check("_sdk_stdio_checks")
