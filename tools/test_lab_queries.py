"""无硬件验收 list / job / results 查询命令与 LabClient 查询方法。

使用 httpx MockTransport 模拟运行目录 GUI 的纯 GET 接口，不启动服务、不连接仪器。
"""
from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any

import httpx
import pytest

from lab_workflows import agent_readout
from lab_workflows.experiments.contracts import AgentReadout, ReadoutMetric, ReadoutTable
from tools import lab_client
from tools.lab_client import EXIT_OK, EXIT_REFUSED, LabClient, LabClientError

EXP = "noise-spectrum-xy"
RUN = "run-3"
RUN_DIR = r"D:\Code\exp_agent_run\data\Noise_Spectrum_XY_Ctrl\run-3"
RUN_DIR_ALIAS = r"D:\Code\exp_agent_run\data\Mx_Y_RF_Sensitivity\run-43"

EXPERIMENTS = [
    {
        "id": "noise-spectrum-xy",
        "title": "XY 控制噪声谱",
        "description": "正弦噪声谱测量",
        "category": "measurement",
        "category_label": "静磁场",
        "data_type": "Noise_Spectrum_XY_Ctrl",
        "archived": False,
        "can_analyze": True,
        # 大字段不应进入列表投影。
        "required_devices": ["GS200", "DG900"],
        "safety_notes": ["安全说明"],
    },
    {
        "id": "mx-y-rf-sensitivity",
        "title": "Mx Y 向 RF 场灵敏度",
        "description": "色散与噪声灵敏度",
        "category": "calibration",
        "category_label": "射频场",
        "data_type": "Mx_Y_RF_Sensitivity",
        "archived": False,
        "can_analyze": True,
    },
    {
        "id": "bell-bloom-z-field-calibration",
        "title": "Bell-Bloom Frequency Calibration",
        "description": "Laser 激光与磁场",
        "category": "verification",
        "category_label": "标定",
        "data_type": "Bell_Bloom_Z_Field_Calibration",
        "archived": False,
        "can_analyze": True,
    },
    {
        "id": "noise-spectrum-xy-v2",
        "title": "XY 旧噪声谱",
        "description": "已归档 Legacy Laser",
        "category": "calibration",
        "category_label": "射频场",
        "data_type": "Noise_Spectrum_XY_Ctrl_v2",
        "archived": True,
        "can_analyze": False,
    },
]
LIST_KEYS = {"id", "title", "category", "category_label", "data_type", "archived", "can_analyze"}

SHOW_EXPERIMENT = {
    "id": EXP,
    "title": "XY 控制噪声谱",
    "description": "正弦噪声谱测量：扫描频率并标定灵敏度",
    "data_type": "Noise_Spectrum_XY_Ctrl",
    "archived": False,
    "category": "measurement",
    "required_devices": ["GS200", "DG900"],
}

SHOW_SCHEMA_FIELDS = [
    {
        "name": "RUN_TAG",
        "label": "运行标签",
        "type": "str",
        "default": "noise",
        "unit": "",
        "group": "basic",
        "minimum": None,
        "maximum": None,
        "description": "不进入紧凑投影",
        "read_only": False,
    },
    {
        "name": "Y_RF_VPP",
        "label": "Y 射频幅度",
        "type": "float",
        "default": 0.2,
        "unit": "Vpp",
        "group": "basic",
        "minimum": 0.0,
        "maximum": 5.0,
        "description": "不进入紧凑投影",
        "read_only": False,
    },
    {
        "name": "DEMOD_IDX",
        "label": "解调器索引",
        "type": "int",
        "default": 3,
        "unit": "",
        "minimum": 0,
        "maximum": 3,
        "options": [
            {"value": 0, "label": "基础正弦"},
            {"value": 3, "label": "MF-MOD"},
        ],
        "read_only": True,
    },
    {
        "name": "EMPTY_OPTIONS",
        "label": "空选项",
        "type": "str",
        "default": "a",
        "unit": "",
        "minimum": None,
        "maximum": None,
        "options": [],
        "read_only": False,
        "group": "advanced",
    },
    {
        "name": "legacy",
        "default": 1,
        "label": "旧字段",
        "unit": "",
        "min": 0,
        "max": 2,
    },
]

SHOW_EXPECTED_FIELDS = [
    {
        "name": "RUN_TAG",
        "default": "noise",
        "label": "运行标签",
        "unit": "",
        "type": "str",
        "read_only": False,
    },
    {
        "name": "Y_RF_VPP",
        "default": 0.2,
        "label": "Y 射频幅度",
        "unit": "Vpp",
        "type": "float",
        "minimum": 0.0,
        "maximum": 5.0,
        "read_only": False,
    },
    {
        "name": "DEMOD_IDX",
        "default": 3,
        "label": "解调器索引",
        "unit": "",
        "type": "int",
        "minimum": 0,
        "maximum": 3,
        "options": [
            {"value": 0, "label": "基础正弦"},
            {"value": 3, "label": "MF-MOD"},
        ],
        "read_only": True,
    },
    {
        "name": "EMPTY_OPTIONS",
        "default": "a",
        "label": "空选项",
        "unit": "",
        "type": "str",
        "options": [],
        "read_only": False,
    },
    {
        "name": "legacy",
        "default": 1,
        "label": "旧字段",
        "unit": "",
        "min": 0,
        "max": 2,
    },
]

SHOW_FLOW = {
    "run_step_id": "A02",
    "finish_step_id": "A09",
    "acquisition": [
        {
            "id": "A01",
            "title": "准备",
            "group": "basic",
            "dependencies": [],
            "parameters": ["RUN_TAG"],
            "display_parameters": [],
            "artifacts": [],
            "quality_gates": [],
        },
        {
            "id": "A02",
            "title": "采集",
            "group": "basic",
            "dependencies": ["A01"],
            "parameters": ["Y_RF_VPP"],
            "artifacts": ["raw.npz"],
            "quality_gates": ["snr"],
        },
        {
            "id": "A09",
            "title": "安全结束",
            "group": "basic",
            "dependencies": [],
            "parameters": [],
            "artifacts": [],
            "quality_gates": [],
        },
    ],
    "analysis": [
        {
            "id": "B01",
            "title": "拟合",
            "group": "analysis",
            "dependencies": [],
            "parameters": ["Y_RF_VPP"],
            "display_parameters": ["Y_RF_VPP"],
            "artifacts": ["fit.json"],
            "quality_gates": ["r2"],
        },
        {
            "id": "B02",
            "title": "报告",
            "group": "analysis",
            "dependencies": ["B01"],
            "artifacts": [],
            "quality_gates": [],
        },
        {"id": "B03", "title": "旧分析", "dependencies": ["B01"]},
    ],
    "parameter_impacts": {"Y_RF_VPP": {"A02": ["A01"]}},
    "diagram_url": f"/api/experiments/{EXP}/workflow/diagram",
}

SHOW_EXPECTED = {
    "experiment_id": EXP,
    "title": "XY 控制噪声谱",
    "description": "正弦噪声谱测量：扫描频率并标定灵敏度",
    "data_type": "Noise_Spectrum_XY_Ctrl",
    "mode": "session",
    "fields": SHOW_EXPECTED_FIELDS,
    "steps": [
        {"id": "A01", "title": "准备", "dependencies": []},
        {"id": "A02", "title": "采集", "dependencies": ["A01"]},
        {"id": "A09", "title": "安全结束", "dependencies": []},
    ],
    "finish_step_id": "A09",
    "metrics": [],
    "analysis_steps": [
        {
            "id": "B01",
            "title": "拟合",
            "dependencies": [],
            "artifacts": ["fit.json"],
            "quality_gates": ["r2"],
            "parameters": ["Y_RF_VPP"],
            "display_parameters": ["Y_RF_VPP"],
        },
        {"id": "B02", "title": "报告", "dependencies": ["B01"]},
        {"id": "B03", "title": "旧分析", "dependencies": ["B01"]},
    ],
}

SHOW_BASELINE_FIELDS = [
    {"name": "RUN_TAG", "default": "noise", "label": "运行标签", "unit": ""},
    {"name": "Y_RF_VPP", "default": 0.2, "label": "Y 射频幅度", "unit": "Vpp"},
    {"name": "DEMOD_IDX", "default": 3, "label": "解调器索引", "unit": ""},
    {"name": "EMPTY_OPTIONS", "default": "a", "label": "空选项", "unit": ""},
    {"name": "legacy", "default": 1, "label": "旧字段", "unit": "", "min": 0, "max": 2},
]
SHOW_BASELINE_EXPECTED = {
    "experiment_id": EXP,
    "title": "XY 控制噪声谱",
    "description": "正弦噪声谱测量：扫描频率并标定灵敏度",
    "data_type": "Noise_Spectrum_XY_Ctrl",
    "mode": "session",
    "fields": SHOW_BASELINE_FIELDS,
    "steps": SHOW_EXPECTED["steps"],
    "finish_step_id": "A09",
}

ANALYSIS_PATH = f"/api/experiments/{EXP}/runs/{RUN}/analysis"
ANALYSIS_OPTIONS = {
    "LOW_FREQ_SKIP_HZ": 7,
    "EXCLUDE_SUSPICIOUS_FOR_BANDWIDTH": True,
    "FIT_R_SQUARED_MIN": 0.2,
    "NOTE": "default",
    "UNSET": None,
}
ANALYSIS_PAYLOAD = {
    "run_id": RUN,
    "revision": 3,
    "options": ANALYSIS_OPTIONS,
    "steps": {
        "B01": {
            "status": "completed",
            "error": "",
            "artifacts": ["analysis_summary.json", "noise_spectrum.png"],
            "files": {"analysis_summary.json": [123, 456]},
            "input_fingerprint": {"raw": "hash"},
            "parameter_fingerprint": "f" * 64,
            "parameters": {"LOW_FREQ_SKIP_HZ": 7},
            "revision": 2,
        },
        "B02": {"status": "failed", "error": "拟合失败：残差不足", "artifacts": []},
        "B03": {"status": "pending", "error": "", "artifacts": []},
    },
    "summary": {
        "status": "quality_failed",
        "error": "拟合失败：残差不足",
        "analysis_summary": {"huge": "x" * 512},
        "per_amplitude": [{"amplitude": 0.1}],
    },
    "fingerprint": {"config_sha256": "a" * 64, "raw_files": {"raw.npz": [1, 2]}},
    "source_signature": {"hash": "b" * 64},
}
ANALYSIS_EXPECTED = {
    "experiment_id": EXP,
    "run_id": RUN,
    "revision": 3,
    "status": "quality_failed",
    "error": "拟合失败：残差不足",
    "options": ANALYSIS_OPTIONS,
    "steps": [
        {"id": "B01", "status": "completed", "error": "", "artifact_count": 2},
        {"id": "B02", "status": "failed", "error": "拟合失败：残差不足", "artifact_count": 0},
        {"id": "B03", "status": "pending", "error": "", "artifact_count": 0},
    ],
}

ANALYSIS_COMPACT_EXPECTED = {
    **ANALYSIS_EXPECTED,
    "summary": {
        "status": "quality_failed",
        "error": "拟合失败：残差不足",
        "analysis_summary": {"huge": "x" * 240 + "…"},
        "per_amplitude": {"_table": 1, "columns": ["amplitude"]},
    },
}

JOBS = {
    "job-42": {
        "id": "job-42",
        "kind": "experiment:noise-spectrum-xy",
        "setup_id": "setup-a",
        "status": "failed",
        "stage": "analysis",
        "percent": 100,
        "estimated_remaining_seconds": None,
        "message": "分析失败",
        "created_at": "2026-12-16T10:00:00",
        "started_at": "2026-12-16T10:00:01",
        "finished_at": "2026-12-16T10:00:05",
        "error": "analysis failed",
        "result": {"run_dir": RUN_DIR, "artifacts": ["a.png"]},
        "events": [
            {
                "index": 0,
                "timestamp": "2026-12-16T10:00:01",
                "stage": "start",
                "message": "开始",
                "percent": 0,
                "level": "info",
                "data": {},
            }
        ],
    },
    "job-43": {
        "id": "job-43",
        "kind": "experiment:mx-y-rf-sensitivity",
        "setup_id": None,
        "status": "completed",
        "stage": "complete",
        "percent": 100,
        "estimated_remaining_seconds": None,
        "message": "完成",
        "created_at": "2026-12-16T11:00:00",
        "started_at": None,
        "finished_at": None,
        "error": None,
        "result": {"run_directory": RUN_DIR_ALIAS},
        "events": [{"index": 0, "stage": "complete", "message": "完成"}],
    },
}

RUNS = [
    {
        "run_id": "run-3",
        "timestamp": "2026-12-16 10:00:00",
        "run_tag": "tag-a",
        "completion_status": "completed",
        "artifacts": ["analysis_summary.json", "fig.png"],
    },
    {
        "run_id": "run-2",
        "timestamp": "2026-12-15 09:00:00",
        "run_tag": "tag-b",
        "completion_status": "completed",
        "artifacts": [],
    },
]

RUNS_COMPACT = [
    {key: value for key, value in run.items() if key != "artifacts"}
    | {"artifact_count": len(run["artifacts"])}
    for run in RUNS
]

RAW_SUMMARY = {
    "run_id": RUN,
    "timestamp": "2026-12-16 10:00:00",
    "run_tag": "tag-a",
    "completion_status": "completed",
    "analysis_status": "completed",
    "analysis_error": None,
    "criteria_pass": True,
    "parameters": {"amp": 0.1, "freqs": [10, 20]},
    "artifacts": {
        "analysis_summary.json": (
            "/api/runs/noise-spectrum-xy/run-3/artifacts/analysis_summary.json"
        )
    },
    "charts": {"curve": {"chart_id": "curve", "title": "曲线", "has_png": True, "has_pdf": False}},
    "analysis": {"status": "completed", "criteria_pass": True},
    "huge": "x" * 4096,
}


class FakeQueryBackend:
    """只读假后端：记录请求并按路径返回实验、任务与历史摘要。"""

    def __init__(self) -> None:
        self.requests: list[httpx.Request] = []
        self.request_params: list[dict[str, str]] = []
        self.job_detail_params: list[dict[str, str]] = []
        self.job_queries: list[dict[str, str]] = []
        self.job_query_header = True
        self.job_query_payload: Any = []
        self.experiments = copy.deepcopy(EXPERIMENTS)
        self.jobs = copy.deepcopy(JOBS)
        self.raw_summary = copy.deepcopy(RAW_SUMMARY)
        self.show_experiment = copy.deepcopy(SHOW_EXPERIMENT)
        self.show_schema = {"schema_version": 4, "fields": copy.deepcopy(SHOW_SCHEMA_FIELDS)}
        self.show_workflow: dict[str, Any] | None = copy.deepcopy(SHOW_FLOW)
        self.analysis_payload = copy.deepcopy(ANALYSIS_PAYLOAD)
        self.analysis_payloads: dict[str, Any] = {}
        self.run_summaries: dict[str, Any] = {}
        self.show_experiments: dict[str, tuple[dict[str, Any], dict[str, Any], dict[str, Any] | None]] = {}
        self.malformed: dict[str, Any] = {}
        self.errors: dict[str, tuple[int, str]] = {}
        self.health: dict[str, Any] = {
            "status": "ok", "runtime_mode": "lab", "hardware_busy": False,
            "queued_hardware_jobs": 0, "agent_api_version": 1,
            "agent_capabilities": ["compact_views", "readout"],
        }
        # 自造的结果读回声明；None 表示实验未声明。
        self.readout: AgentReadout | None = None

    def _compact_summary(self, run_id: str, raw: Any, request: httpx.Request) -> httpx.Response:
        views = lab_client._agent_views
        params = request.url.params
        metrics = params.get_list("metrics") or None
        parameters = params.get_list("parameters") or None
        try:
            metric_paths = views.validate_metric_paths(metrics)
            parameter_names = views.validate_parameter_names(parameters)
        except ValueError as exc:
            return httpx.Response(422, json={"detail": str(exc)})
        analysis = None
        analysis_error = None
        if metric_paths is not None or self.readout is not None:
            analysis_path = f"/api/experiments/{EXP}/runs/{run_id}/analysis"
            if analysis_path in self.errors:
                status, detail = self.errors[analysis_path]
                if status not in (409, 422):
                    return httpx.Response(status, json={"detail": detail})
                analysis_error = {"status": status, "detail": detail, "error_code": None}
            else:
                if analysis_path in self.malformed:
                    raw_analysis = self.malformed[analysis_path]
                elif run_id in self.analysis_payloads:
                    raw_analysis = self.analysis_payloads[run_id]
                elif run_id == RUN:
                    raw_analysis = self.analysis_payload
                else:
                    return httpx.Response(404, json={"detail": "未知分析路径"})
                try:
                    projected, inner = views.project_analysis_payload(EXP, run_id, raw_analysis)
                except ValueError as exc:
                    return httpx.Response(500, json={"detail": f"分析状态投影失败：{exc}"})
                analysis = {"state": projected, "summary": inner}
        try:
            content = views.project_run_summary(
                EXP, run_id, raw,
                metrics=metric_paths, parameters=parameter_names,
                analysis=analysis, analysis_error=analysis_error,
            )
        except ValueError as exc:
            return httpx.Response(500, json={"detail": f"运行摘要投影失败：{exc}"})
        if self.readout is not None:
            content["readout"] = agent_readout.run_readout(
                self.readout, content, raw, analysis=analysis, analysis_error=analysis_error,
            )
        return httpx.Response(200, json=content)

    def _compact_analysis(self, run_id: str, raw: Any, params: httpx.QueryParams) -> httpx.Response:
        """与服务端 compact_analysis_response 同序：先校验查询（422），再投影（500），再取表（404）。"""
        table = params.get("table")
        columns = params.get_list("columns") or None
        try:
            limit = int(params.get("limit", "50"))
            offset = int(params.get("offset", "0"))
            if table is not None:
                agent_readout.validate_table_query(table, columns, limit, offset)
        except ValueError as exc:
            return httpx.Response(422, json={"detail": str(exc)})
        try:
            projected, summary = lab_client._agent_views.project_analysis_payload(EXP, run_id, raw)
        except ValueError as exc:
            return httpx.Response(500, json={"detail": f"分析状态投影失败：{exc}"})
        try:
            content = agent_readout.compact_analysis(
                projected, summary, readout=self.readout, table=table, columns=columns,
                limit=limit, offset=offset,
            )
        except LookupError as exc:
            return httpx.Response(404, json={"detail": str(exc)})
        return httpx.Response(200, json=content)

    def handle(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if request.method != "GET":
            return httpx.Response(405, json={"detail": "测试只接受纯 GET"})
        path = request.url.path
        params = request.url.params
        if path in self.malformed:
            return httpx.Response(200, json=self.malformed[path])
        if path in self.errors:
            status, detail = self.errors[path]
            return httpx.Response(status, json={"detail": detail})
        if path == "/api/health":
            return httpx.Response(200, json=copy.deepcopy(self.health))
        if path == "/api/experiments":
            if params.get("view") == "compact":
                try:
                    items = lab_client._agent_views.project_experiment_catalog(
                        copy.deepcopy(self.experiments),
                        include_archived=params.get("include_archived") == "true",
                        query=params.get("query"),
                    )
                except ValueError as exc:
                    return httpx.Response(500, json={"detail": str(exc)})
                return httpx.Response(200, json={"experiments": items, "total": len(items)})
            return httpx.Response(200, json=self.experiments)
        if path == "/api/jobs":
            self.job_queries.append(dict(params))
            headers = {"X-Lab-Job-Query": "1"} if self.job_query_header else None
            return httpx.Response(200, json=copy.deepcopy(self.job_query_payload), headers=headers)
        if path.startswith("/api/jobs/"):
            self.job_detail_params.append(dict(params))
            job_id = path.removeprefix("/api/jobs/")
            if job_id in self.jobs:
                raw = self.jobs[job_id]
                if params.get("view") == "compact":
                    try:
                        raw = lab_client._agent_views.project_job_summary(
                            raw, job_id=job_id, compact=params.get("compact") == "true"
                        )
                    except ValueError as exc:
                        return httpx.Response(500, json={"detail": str(exc)})
                return httpx.Response(200, json=raw)
            return httpx.Response(404, json={"detail": f"未知任务: {job_id}"})
        if path == f"/api/experiments/{EXP}/runs":
            self.request_params.append(dict(params))
            try:
                limit = int(params.get("limit", "50"))
                offset = int(params.get("offset", "0"))
            except ValueError:
                return httpx.Response(422, json={"detail": "分页参数无效"})
            if not 1 <= limit <= 500 or offset < 0:
                return httpx.Response(422, json={"detail": "分页参数无效"})
            value = {"runs": copy.deepcopy(RUNS), "total": 7}
            if params.get("view") == "compact":
                try:
                    value = lab_client._agent_views.project_run_list_response(
                        value, experiment_id=EXP, limit=limit, offset=offset
                    )
                except ValueError as exc:
                    return httpx.Response(500, json={"detail": str(exc)})
                for run in value["runs"] if (names := params.get_list("parameters")) else []:
                    run["parameters"] = {name: run["run_id"] for name in names if name != "missing_param"}
                    if "missing_param" in names:
                        run["parameters_missing"] = ["missing_param"]
            return httpx.Response(200, json=value)
        summary_prefix = f"/api/experiments/{EXP}/runs/"
        if path.startswith(summary_prefix) and path.endswith("/summary"):
            run_id = path[len(summary_prefix):-len("/summary")]
            self.request_params.append(dict(params))
            if run_id in self.run_summaries:
                raw = self.run_summaries[run_id]
            elif run_id == RUN:
                raw = self.raw_summary
            else:
                return httpx.Response(404, json={"detail": "运行目录不存在"})
            if params.get("view") == "compact":
                return self._compact_summary(run_id, raw, request)
            return httpx.Response(200, json=raw)
        analysis_prefix = f"/api/experiments/{EXP}/runs/"
        if path.startswith(analysis_prefix) and path.endswith("/analysis"):
            analysis_run = path[len(analysis_prefix):-len("/analysis")]
            if analysis_run in self.analysis_payloads:
                raw_analysis = self.analysis_payloads[analysis_run]
            elif analysis_run == RUN:
                raw_analysis = self.analysis_payload
            else:
                return httpx.Response(404, json={"detail": "未知分析路径"})
            if params.get("view") == "compact":
                return self._compact_analysis(analysis_run, raw_analysis, params)
            return httpx.Response(200, json=raw_analysis)
        if path == f"/api/experiments/{EXP}":
            if params.get("view") == "compact":
                try:
                    content = lab_client._agent_views.project_show(
                        self.show_experiment, self.show_schema, self.show_workflow,
                        experiment_id=EXP, full=params.get("full") == "true",
                    )
                except ValueError as exc:
                    return httpx.Response(500, json={"detail": str(exc)})
                return httpx.Response(200, json=content)
            return httpx.Response(200, json=self.show_experiment)
        if path == f"/api/experiments/{EXP}/schema":
            return httpx.Response(200, json=self.show_schema)
        if path == f"/api/experiments/{EXP}/workflow":
            if self.show_workflow is None:
                return httpx.Response(404, json={"detail": "Not Found"})
            return httpx.Response(200, json=self.show_workflow)
        if path.startswith("/api/experiments/"):
            rest = path.removeprefix("/api/experiments/").split("/")
            if rest[0] in self.show_experiments:
                experiment, schema, workflow = self.show_experiments[rest[0]]
                if len(rest) == 1:
                    if params.get("view") == "compact":
                        try:
                            content = lab_client._agent_views.project_show(
                                experiment, schema, workflow,
                                experiment_id=rest[0], full=params.get("full") == "true",
                            )
                        except ValueError as exc:
                            return httpx.Response(500, json={"detail": str(exc)})
                        return httpx.Response(200, json=content)
                    return httpx.Response(200, json=copy.deepcopy(experiment))
                if rest[1:] == ["schema"]:
                    return httpx.Response(200, json=copy.deepcopy(schema))
                if rest[1:] == ["workflow"]:
                    if workflow is None:
                        return httpx.Response(404, json={"detail": "Not Found"})
                    return httpx.Response(200, json=copy.deepcopy(workflow))
            return httpx.Response(404, json={"detail": "未知实验"})
        return httpx.Response(404, json={"detail": "未知路径"})


@pytest.fixture
def backend() -> FakeQueryBackend:
    return FakeQueryBackend()


@pytest.fixture
def http_client(backend: FakeQueryBackend):
    client = httpx.Client(
        base_url="http://lab.test",
        transport=httpx.MockTransport(backend.handle),
        trust_env=False,
    )
    yield client
    client.close()


@pytest.fixture
def client(http_client, backend) -> LabClient:
    lab = LabClient(http_client, run_root=Path(r"D:\Code\exp_agent_run"), log=lambda _: None)
    lab._negotiate_agent_api()
    backend.requests.clear()
    return lab


@pytest.fixture
def cli(client, capsys):
    def run(*argv: str):
        try:
            code = lab_client.main(list(argv), client=client)
        except SystemExit as exc:
            code = exc.code if isinstance(exc.code, int) else EXIT_REFUSED
        captured = capsys.readouterr()
        payload = json.loads(captured.out) if captured.out.strip() else None
        return code, payload, captured.err

    return run


def install_fake_summarizer(monkeypatch, calls, result):
    """记录 CLI 传给摘要函数的参数，独立验证查询分派。"""

    def fake(experiment_id: str, run_id: str, summary: dict[str, Any]) -> dict[str, Any]:
        calls.append((experiment_id, run_id, summary))
        return dict(result)

    monkeypatch.setattr("tools.lab_result_summary.summarize_run", fake)
    return fake


# ---------------------------------------------------------------- 版本协商


def test_compact_queries_negotiate_agent_api_once(http_client, backend):
    lab = LabClient(http_client, log=lambda _: None)
    lab.show(EXP)
    lab.list_experiments()
    lab.results(EXP)
    lab.job_summary("job-42")
    paths = [request.url.path for request in backend.requests]
    assert paths[0] == "/api/health"
    assert paths.count("/api/health") == 1
    assert paths[1:] == [
        f"/api/experiments/{EXP}",
        "/api/experiments",
        f"/api/experiments/{EXP}/runs",
        "/api/jobs/job-42",
    ]


@pytest.mark.parametrize(
    "patch",
    [
        {},
        {"agent_api_version": 0},
        {"agent_api_version": True},
        {"agent_api_version": "1"},
        {"agent_capabilities": []},
        {"agent_capabilities": "compact_views"},
        {"agent_capabilities": ["other"]},
    ],
)
def test_old_gui_without_agent_fields_is_refused_with_exit_2(
    http_client, backend, capsys, patch
):
    backend.health = {"status": "ok", "runtime_mode": "lab", "hardware_busy": False,
                      "queued_hardware_jobs": 0}
    backend.health.update(patch)
    lab = LabClient(http_client, log=lambda _: None)
    code = lab_client.main(["list"], client=lab)
    captured = capsys.readouterr()
    assert code == EXIT_REFUSED
    assert "运行目录 GUI 版本过旧，需要发布" in captured.err
    assert captured.out == ""
    assert [request.url.path for request in backend.requests] == ["/api/health"]

    backend.requests.clear()
    for call in (
        lambda: lab.show(EXP),
        lambda: lab.list_experiments(),
        lambda: lab.job_summary("job-42"),
        lambda: lab.results(EXP),
        lambda: lab.results(EXP, RUN),
        lambda: lab.compare(EXP, [RUN]),
        lambda: lab.compose(
            EXP, RUN, "pi-width-scan", metrics={"COIL_CONSTANT_HZ_PER_MA": "K_Hz_per_mA"}
        ),
    ):
        with pytest.raises(LabClientError, match="运行目录 GUI 版本过旧，需要发布"):
            call()
    assert [request.url.path for request in backend.requests] == ["/api/health"] * 7


# ---------------------------------------------------------------- show


def test_show_default_and_full_cli_mcp_and_client_share_one_compact_get(
    cli, client, backend
):
    from tools import lab_mcp_server

    def check_requests(full: bool = False) -> None:
        assert [(request.method, request.url.path) for request in backend.requests] == [
            ("GET", f"/api/experiments/{EXP}")
        ]
        params = dict(backend.requests[0].url.params)
        assert params.get("view") == "compact"
        assert ("full" in params) is full
        assert all(request.method == "GET" and not request.content for request in backend.requests)

    code, payload, err = cli("show", EXP)
    assert code == EXIT_OK, err
    assert payload == SHOW_BASELINE_EXPECTED
    assert "analysis_steps" not in payload
    check_requests()

    backend.requests.clear()
    code, payload, err = cli("show", EXP, "--full")
    assert code == EXIT_OK, err
    assert payload == SHOW_EXPECTED
    check_requests(full=True)

    backend.requests.clear()
    assert client.show(EXP) == SHOW_BASELINE_EXPECTED
    check_requests()

    backend.requests.clear()
    assert client.show(EXP, full=True) == SHOW_EXPECTED
    check_requests(full=True)

    backend.requests.clear()
    assert lab_mcp_server.call_show(client, EXP) == {
        "exit_code": EXIT_OK,
        "report": SHOW_BASELINE_EXPECTED,
    }
    check_requests()

    backend.requests.clear()
    assert lab_mcp_server.call_show(client, EXP, full=True) == {
        "exit_code": EXIT_OK,
        "report": SHOW_EXPECTED,
    }
    check_requests(full=True)


def test_show_rejects_non_bool_full_before_http(client, backend):
    with pytest.raises(LabClientError):
        client.show(EXP, full="yes")
    assert not backend.requests


def test_show_compatible_with_old_flow_without_analysis(client, backend):
    backend.show_workflow = {
        "run_step_id": "scan",
        "finish_step_id": "finish",
        "acquisition": [
            {"id": "prepare", "title": "准备", "dependencies": []},
            {"id": "scan", "title": "扫描", "dependencies": ["prepare"]},
            {"id": "finish", "title": "结束", "dependencies": []},
        ],
    }
    report = client.show(EXP)
    assert set(report) == {
        "experiment_id",
        "title",
        "description",
        "data_type",
        "mode",
        "fields",
        "steps",
        "finish_step_id",
    }
    assert report["mode"] == "session"
    assert report["fields"] == SHOW_BASELINE_FIELDS
    assert report["steps"] == [
        {"id": "prepare", "title": "准备", "dependencies": []},
        {"id": "scan", "title": "扫描", "dependencies": ["prepare"]},
        {"id": "finish", "title": "结束", "dependencies": []},
    ]
    assert report["finish_step_id"] == "finish"
    assert len(backend.requests) == 1

    backend.requests.clear()
    full = client.show(EXP, full=True)
    assert full["mode"] == "session"
    assert full["description"] == "正弦噪声谱测量：扫描频率并标定灵敏度"
    assert full["fields"] == SHOW_EXPECTED_FIELDS
    assert full["steps"] == report["steps"]
    assert full["finish_step_id"] == "finish"
    assert full["metrics"] == []
    assert full["analysis_steps"] == []
    assert len(backend.requests) == 1


def test_show_job_mode_omits_workflow_fields_and_keeps_description(client, backend):
    backend.show_workflow = None
    report = client.show(EXP)
    assert report == {
        "experiment_id": EXP,
        "title": "XY 控制噪声谱",
        "description": "正弦噪声谱测量：扫描频率并标定灵敏度",
        "data_type": "Noise_Spectrum_XY_Ctrl",
        "mode": "job",
        "fields": SHOW_BASELINE_FIELDS,
    }
    assert len(backend.requests) == 1

    backend.requests.clear()
    full = client.show(EXP, full=True)
    assert full == {
        "experiment_id": EXP,
        "title": "XY 控制噪声谱",
        "description": "正弦噪声谱测量：扫描频率并标定灵敏度",
        "data_type": "Noise_Spectrum_XY_Ctrl",
        "mode": "job",
        "fields": SHOW_EXPECTED_FIELDS,
        "metrics": [],
    }
    assert len(backend.requests) == 1


def test_show_old_response_without_new_keys_or_description(client, backend):
    backend.show_experiment = {"id": EXP, "title": "旧实验", "data_type": "Old_Data"}
    backend.show_schema = {"fields": [{"name": "amp", "default": 0.1, "label": "幅度", "unit": "V"}]}
    backend.show_workflow = None
    old_fields = [{"name": "amp", "default": 0.1, "label": "幅度", "unit": "V"}]
    assert client.show(EXP) == {
        "experiment_id": EXP,
        "title": "旧实验",
        "data_type": "Old_Data",
        "mode": "job",
        "fields": old_fields,
    }
    assert client.show(EXP, full=True) == {
        "experiment_id": EXP,
        "title": "旧实验",
        "description": None,
        "data_type": "Old_Data",
        "mode": "job",
        "fields": old_fields,
        "metrics": [],
    }


# ---------------------------------------------------------------- wait


def test_wait_cli_mcp_and_client_return_job_summary_with_one_get(cli, client, backend):
    from tools import lab_mcp_server

    job_code, job_payload, job_err = cli("job", "job-42")
    assert job_code == EXIT_OK, job_err
    assert job_payload is not None and "events" not in job_payload

    backend.requests.clear()
    code, payload, err = cli("wait", "job-42")
    assert code == EXIT_OK, err
    assert payload == job_payload
    assert [(request.method, request.url.path) for request in backend.requests] == [
        ("GET", "/api/jobs/job-42")
    ]

    backend.requests.clear()
    assert client.wait_job_summary("job-43", timeout=0.5)["status"] == "completed"
    assert [(request.method, request.url.path) for request in backend.requests] == [
        ("GET", "/api/jobs/job-43")
    ]

    backend.requests.clear()
    backend.jobs["job-44"] = {**backend.jobs["job-42"], "id": "job-44", "status": "cancelled"}
    code, payload, err = cli("wait", "job-44")
    assert code == EXIT_OK, err
    assert payload["status"] == "cancelled"
    assert [(request.method, request.url.path) for request in backend.requests] == [
        ("GET", "/api/jobs/job-44")
    ]

    backend.requests.clear()
    assert lab_mcp_server.call_wait(client, "job-42") == {
        "exit_code": EXIT_OK,
        "report": job_payload,
    }
    assert [(request.method, request.url.path) for request in backend.requests] == [
        ("GET", "/api/jobs/job-42")
    ]


@pytest.mark.parametrize("argv", [
    ("wait", "job-42", "--timeout", "0"),
    ("wait", "job-42", "--timeout", "-1"),
    ("wait", "job-42", "--timeout", "nan"),
    ("wait", "job-42", "--timeout", "inf"),
    ("wait", "job-42", "--timeout", "-inf"),
    ("wait", "../escape"),
    ("wait", "job/1"),
])
def test_wait_rejects_invalid_timeout_or_path_before_http(cli, backend, argv):
    code, payload, err = cli(*argv)
    assert code == EXIT_REFUSED
    assert payload is None and err
    assert "invalid choice" not in err
    assert not backend.requests


def test_wait_rejects_nonpositive_or_nan_timeout_in_client(client, backend):
    for timeout in (True, 0, -1.0, float("nan"), float("inf")):
        with pytest.raises(LabClientError):
            client.wait_job_summary("job-42", timeout)
    assert not backend.requests


def test_wait_missing_or_malformed_job_exits_2_without_cancel(cli, backend):
    code, payload, err = cli("wait", "missing")
    assert code == EXIT_REFUSED and payload is None and err
    assert [(request.method, request.url.path) for request in backend.requests] == [
        ("GET", "/api/jobs/missing")
    ]

    backend.requests.clear()
    backend.malformed["/api/jobs/job-42"] = {"id": "job-42"}
    code, payload, err = cli("wait", "job-42")
    assert code == EXIT_REFUSED and payload is None and err
    assert [(request.method, request.url.path) for request in backend.requests] == [
        ("GET", "/api/jobs/job-42")
    ]
    assert all("cancel" not in request.url.path for request in backend.requests)


# ---------------------------------------------------------------- compact / jobs


def test_job_and_wait_compact_cli_mcp_client_share_summary_projection(cli, client, backend):
    from tools import lab_mcp_server

    backend.requests.clear()
    backend.job_detail_params.clear()
    code, default_job, err = cli("job", "job-42")
    assert code == EXIT_OK, err
    assert default_job["result"] == JOBS["job-42"]["result"]
    assert default_job["run_dir"] == RUN_DIR
    assert "events" not in default_job
    assert backend.job_detail_params == [{"view": "compact"}]

    backend.requests.clear()
    backend.job_detail_params.clear()
    code, compact_job, err = cli("job", "job-42", "--compact")
    assert code == EXIT_OK, err
    assert set(compact_job) == {
        "job_id", "kind", "setup_id", "status", "stage", "percent",
        "estimated_remaining_seconds", "message", "created_at", "started_at",
        "finished_at", "error",
    }
    assert compact_job["job_id"] == "job-42" and compact_job["status"] == "failed"
    assert compact_job["error"] == "analysis failed"
    assert "result" not in compact_job and "run_dir" not in compact_job
    assert "events" not in compact_job
    assert backend.job_detail_params == [{"view": "compact", "compact": "true"}]
    assert [r.url.path for r in backend.requests] == ["/api/jobs/job-42"]

    backend.requests.clear()
    backend.job_detail_params.clear()
    assert client.job_summary("job-42", compact=True) == compact_job
    assert backend.job_detail_params == [{"view": "compact", "compact": "true"}]

    backend.requests.clear()
    backend.job_detail_params.clear()
    assert lab_mcp_server.call_job_summary(client, "job-42", compact=True) == {
        "exit_code": EXIT_OK,
        "report": compact_job,
    }
    assert backend.job_detail_params == [{"view": "compact", "compact": "true"}]

    backend.requests.clear()
    backend.job_detail_params.clear()
    code, compact_wait, err = cli("wait", "job-42", "--compact")
    assert code == EXIT_OK and compact_wait == compact_job
    assert backend.job_detail_params == [{"view": "compact", "compact": "true"}]
    assert [r.url.path for r in backend.requests] == ["/api/jobs/job-42"]

    backend.requests.clear()
    backend.job_detail_params.clear()
    assert lab_mcp_server.call_wait(client, "job-42", compact=True) == {
        "exit_code": EXIT_OK,
        "report": compact_job,
    }
    assert backend.job_detail_params == [{"view": "compact", "compact": "true"}]

    backend.requests.clear()
    backend.job_detail_params.clear()
    code, plain_wait, err = cli("wait", "job-42")
    assert code == EXIT_OK and plain_wait["result"] == JOBS["job-42"]["result"]
    assert backend.job_detail_params == [{"view": "compact"}]

    backend.requests.clear()
    for bad in ("yes", 1, None):
        with pytest.raises(LabClientError):
            client.job_summary("job-42", compact=bad)
        with pytest.raises(LabClientError):
            client.wait_job_summary("job-42", timeout=1.0, compact=bad)
    assert not backend.requests


def test_jobs_cli_mcp_and_client_share_filter_query_and_array(cli, client, backend):
    from tools import lab_mcp_server

    summaries = [
        {
            "id": "job-42",
            "kind": "experiment:noise-spectrum-xy",
            "setup_id": "setup-a",
            "status": "failed",
            "stage": "analysis",
            "percent": 100,
            "estimated_remaining_seconds": None,
            "message": "分析失败",
            "created_at": "2026-12-16T10:00:00",
            "started_at": "2026-12-16T10:00:01",
            "finished_at": "2026-12-16T10:00:05",
        }
    ]
    backend.job_query_payload = summaries
    request_id = "req-&=?#1"
    code, payload, err = cli(
        "jobs",
        "--request-id", request_id,
        "--experiment-id", "exp & one",
        "--status", "queued, running",
        "--kind", "analysis:exp:run",
        "--setup-id", "setup/a",
        "--limit", "5",
        "--offset", "2",
    )
    assert code == EXIT_OK, err
    assert payload == summaries
    assert len(backend.requests) == 1
    request = backend.requests[0]
    assert request.method == "GET" and request.url.path == "/api/jobs"
    assert dict(request.url.params) == {
        "request_id": request_id,
        "experiment_id": "exp & one",
        "status": "queued,running",
        "kind": "analysis:exp:run",
        "setup_id": "setup/a",
        "limit": "5",
        "offset": "2",
    }
    raw_query = request.url.query.decode()
    assert "request_id=req-%26%3D%3F%231" in raw_query
    assert "experiment_id=exp+%26+one" in raw_query
    assert "status=queued%2Crunning" in raw_query

    backend.requests.clear()
    backend.job_queries.clear()
    code, default_payload, err = cli("jobs")
    assert code == EXIT_OK and default_payload == summaries
    assert backend.job_queries == [{"limit": "20", "offset": "0"}]
    assert len(backend.requests) == 1

    backend.requests.clear()
    assert client.find_jobs() == summaries
    assert backend.job_queries[-1] == {"limit": "20", "offset": "0"}
    assert len(backend.requests) == 1

    backend.requests.clear()
    assert client.find_jobs(status=["queued", "running"], limit=2, offset=1) == summaries
    assert backend.job_queries[-1] == {
        "status": "queued,running", "limit": "2", "offset": "1"
    }
    assert len(backend.requests) == 1

    backend.requests.clear()
    assert lab_mcp_server.call_jobs(
        client, request_id="req-1", experiment_id=EXP, status="completed",
        kind="analysis:noise-spectrum-xy:run-3", setup_id="setup-a", limit=3, offset=4,
    ) == {"exit_code": EXIT_OK, "report": summaries}
    assert len(backend.requests) == 1
    assert backend.job_queries[-1] == {
        "request_id": "req-1",
        "experiment_id": EXP,
        "status": "completed",
        "kind": "analysis:noise-spectrum-xy:run-3",
        "setup_id": "setup-a",
        "limit": "3",
        "offset": "4",
    }


def test_jobs_rejects_old_server_header_and_request_id_multiple(cli, client, backend):
    backend.job_query_payload = [{"id": "other", "status": "completed"}]
    backend.job_query_header = False
    code, payload, err = cli("jobs", "--request-id", "req-1")
    assert code == EXIT_REFUSED and payload is None
    assert "X-Lab-Job-Query" in err and "旧服务" in err
    assert len(backend.requests) == 1

    backend.requests.clear()
    with pytest.raises(LabClientError) as excinfo:
        client.find_jobs(request_id="req-1")
    assert "X-Lab-Job-Query" in str(excinfo.value)
    assert len(backend.requests) == 1

    backend.job_query_header = True
    backend.requests.clear()
    backend.job_query_payload = [
        {"id": "job-1", "status": "completed"},
        {"id": "job-2", "status": "completed"},
    ]
    code, payload, err = cli("jobs", "--request-id", "req-1")
    assert code == EXIT_REFUSED and payload is None
    assert "request_id" in err and "1 条" in err
    assert len(backend.requests) == 1


@pytest.mark.parametrize("argv", [
    ("jobs", "--request-id", "bad id"),
    ("jobs", "--request-id", ""),
    ("jobs", "--request-id", "中"),
    ("jobs", "--request-id", "a" * 129),
    ("jobs", "--status", "bad"),
    ("jobs", "--status", "queued,,running"),
    ("jobs", "--status", ""),
    ("jobs", "--limit", "0"),
    ("jobs", "--limit", "501"),
    ("jobs", "--offset", "-1"),
])
def test_jobs_invalid_inputs_rejected_before_http(cli, backend, argv):
    code, payload, err = cli(*argv)
    assert code == EXIT_REFUSED and payload is None and err
    assert not backend.requests


def test_find_jobs_client_rejects_bad_types_before_http(client, backend):
    for kwargs in (
        {"experiment_id": 1},
        {"kind": 2},
        {"setup_id": 3},
        {"status": ["queued", 1]},
        {"status": []},
        {"limit": True},
        {"limit": 0},
        {"offset": -1},
        {"request_id": "bad id"},
    ):
        with pytest.raises(LabClientError):
            client.find_jobs(**kwargs)
    assert not backend.requests


def test_jobs_rejects_malformed_payload_with_new_header(cli, backend):
    for bad in ({"jobs": []}, [{"status": "completed"}], [{"id": "job-1"}]):
        backend.job_query_payload = bad
        backend.requests.clear()
        code, payload, err = cli("jobs")
        assert code == EXIT_REFUSED and payload is None and err
        assert len(backend.requests) == 1


# ---------------------------------------------------------------- analysis


def test_analysis_cli_mcp_and_client_project_state_with_one_get(cli, client, backend):
    from tools import lab_mcp_server

    code, payload, err = cli("analysis", EXP, RUN)
    assert code == EXIT_OK, err
    assert payload == ANALYSIS_COMPACT_EXPECTED
    assert "fingerprint" not in json.dumps(payload) and "readout" not in payload
    expected_requests = [("GET", ANALYSIS_PATH)]
    assert [(request.method, request.url.path) for request in backend.requests] == expected_requests
    assert all(not request.content for request in backend.requests)
    assert dict(backend.requests[0].url.params) == {"view": "compact"}

    backend.requests.clear()
    assert client.analysis_state(EXP, RUN) == ANALYSIS_COMPACT_EXPECTED
    assert [(request.method, request.url.path) for request in backend.requests] == expected_requests

    backend.requests.clear()
    assert lab_mcp_server.call_analysis(client, EXP, RUN) == {
        "exit_code": EXIT_OK,
        "report": ANALYSIS_COMPACT_EXPECTED,
    }
    assert [(request.method, request.url.path) for request in backend.requests] == expected_requests


def test_analysis_missing_summary_status_and_steps_project_null_and_empty(client, backend):
    backend.analysis_payload = {
        "run_id": RUN,
        "revision": 0,
        "options": {},
        "steps": {},
        "summary": {"success": False},
        "fingerprint": {"raw": []},
    }
    assert client.analysis_state(EXP, RUN) == {
        "experiment_id": EXP,
        "run_id": RUN,
        "revision": 0,
        "status": None,
        "error": None,
        "options": {},
        "steps": [],
        "summary": {"success": False},
    }


BAD_ANALYSIS_PAYLOADS = [
    [],
    {"revision": 0, "options": {}, "steps": {}, "summary": {}},
    {**ANALYSIS_PAYLOAD, "run_id": "other"},
    {**ANALYSIS_PAYLOAD, "revision": True},
    {**ANALYSIS_PAYLOAD, "revision": -1},
    {**ANALYSIS_PAYLOAD, "revision": 1.0},
    {**ANALYSIS_PAYLOAD, "options": []},
    {**ANALYSIS_PAYLOAD, "options": {"LOW": ["x"]}},
    {**ANALYSIS_PAYLOAD, "summary": []},
    {**ANALYSIS_PAYLOAD, "summary": {"status": 1}},
    {**ANALYSIS_PAYLOAD, "summary": {"error": 2}},
    {**ANALYSIS_PAYLOAD, "steps": []},
    {**ANALYSIS_PAYLOAD, "steps": {"B01": "bad"}},
    {**ANALYSIS_PAYLOAD, "steps": {"": {"status": "completed", "error": "", "artifacts": []}}},
    {**ANALYSIS_PAYLOAD, "steps": {"B01": {"error": "", "artifacts": []}}},
    {**ANALYSIS_PAYLOAD, "steps": {"B01": {"status": 1, "error": "", "artifacts": []}}},
    {**ANALYSIS_PAYLOAD, "steps": {"B01": {"status": "completed", "artifacts": []}}},
    {**ANALYSIS_PAYLOAD, "steps": {"B01": {"status": "completed", "error": 1, "artifacts": []}}},
    {**ANALYSIS_PAYLOAD, "steps": {"B01": {"status": "completed", "error": ""}}},
    {**ANALYSIS_PAYLOAD, "steps": {"B01": {"status": "completed", "error": "", "artifacts": "bad"}}},
    {**ANALYSIS_PAYLOAD, "steps": {"B01": {"status": "completed", "error": "", "artifacts": [1]}}},
]


@pytest.mark.parametrize("flags", [(), ("--full",)], ids=["compact", "full"])
@pytest.mark.parametrize("bad", BAD_ANALYSIS_PAYLOADS)
def test_analysis_rejects_malformed_payload_with_exit_2(cli, backend, bad, flags):
    backend.malformed[ANALYSIS_PATH] = bad
    code, payload, err = cli("analysis", EXP, RUN, *flags)
    assert code == EXIT_REFUSED
    assert payload is None and "拒绝" in err
    assert [(request.method, request.url.path) for request in backend.requests] == [
        ("GET", ANALYSIS_PATH)
    ]


@pytest.mark.parametrize("status, detail", [
    (404, "运行目录不存在"),
    (409, "本轮扫描仍在写入数据"),
    (422, "运行目录与实验不匹配"),
])
def test_analysis_http_errors_exit_2_without_retry(cli, backend, status, detail):
    backend.errors[ANALYSIS_PATH] = (status, detail)
    code, payload, err = cli("analysis", EXP, RUN)
    assert code == EXIT_REFUSED
    assert payload is None and detail in err
    assert [(request.method, request.url.path) for request in backend.requests] == [
        ("GET", ANALYSIS_PATH)
    ]


@pytest.mark.parametrize("argv", [
    ("analysis", "../escape", RUN),
    ("analysis", EXP, "../escape"),
    ("analysis", EXP, "run/1"),
])
def test_analysis_rejects_invalid_path_segments_before_http(cli, backend, argv):
    code, payload, err = cli(*argv)
    assert code == EXIT_REFUSED
    assert payload is None and err
    assert "invalid choice" not in err
    assert not backend.requests


# ---------------------------------------------------------------- compare


def test_compare_preserves_order_dedupes_and_projects_compact_fields(cli, client, backend):
    from tools import lab_mcp_server

    backend.run_summaries = {
        "run-b": {
            "run_id": "run-b",
            "experiment_id": EXP,
            "completion_status": "completed",
            "analysis_status": "completed",
            "criteria_pass": True,
            "artifacts": {"a.json": "/a", "b.png": "/b"},
            "huge": "x" * 512,
        },
        "run-a": {
            "run_id": "run-a",
            "completion_status": "completed",
            "analysis_status": "completed",
            "criteria_pass": False,
            "artifacts": [],
        },
        "run-failed": {
            "run_id": "run-failed",
            "completion_status": "failed",
            "analysis_status": "completed",
            "criteria_pass": True,
            "artifacts": ["x"],
        },
        "run-quality": {
            "run_id": "run-quality",
            "completion_status": "completed",
            "analysis_status": "quality_failed",
            "criteria_pass": True,
            "artifacts": ["q"],
        },
    }
    expected = {
        "experiment_id": EXP,
        "budget": 4,
        "total": 4,
        "runs": [
            {
                "run_id": "run-b",
                "completion_status": "completed",
                "analysis_status": "completed",
                "criteria_pass": True,
                "artifact_count": 2,
            },
            {
                "run_id": "run-a",
                "completion_status": "completed",
                "analysis_status": "completed",
                "criteria_pass": False,
                "artifact_count": 0,
            },
            {
                "run_id": "run-failed",
                "completion_status": "failed",
                "analysis_status": "completed",
                "criteria_pass": None,
                "artifact_count": 1,
            },
            {
                "run_id": "run-quality",
                "completion_status": "completed",
                "analysis_status": "quality_failed",
                "criteria_pass": None,
                "artifact_count": 1,
            },
        ],
    }
    code, payload, err = cli(
        "compare", EXP, "run-b", "run-a", "run-b", "run-failed", "run-quality", "--budget", "4"
    )
    assert code == EXIT_OK, err
    assert payload == expected
    assert [(r.method, r.url.path) for r in backend.requests] == [
        ("GET", f"/api/experiments/{EXP}/runs/run-b/summary"),
        ("GET", f"/api/experiments/{EXP}/runs/run-a/summary"),
        ("GET", f"/api/experiments/{EXP}/runs/run-failed/summary"),
        ("GET", f"/api/experiments/{EXP}/runs/run-quality/summary"),
    ]
    assert all(r.method == "GET" and not r.content for r in backend.requests)

    backend.requests.clear()
    assert client.compare(
        EXP, ["run-b", "run-a", "run-b", "run-failed", "run-quality"], budget=4
    ) == expected
    assert len(backend.requests) == 4

    backend.requests.clear()
    assert lab_mcp_server.call_compare(
        client, EXP, ["run-b", "run-a", "run-b", "run-failed", "run-quality"], budget=4
    ) == {"exit_code": EXIT_OK, "report": expected}
    assert len(backend.requests) == 4


@pytest.mark.parametrize("argv, fragment", [
    (("compare", EXP, "run-a", "run-b", "--budget", "1"), "超过 budget=1"),
    (("compare", EXP, "run-a", "--budget", "0"), "budget 必须是正整数"),
    (("compare", EXP, "run-a", "--budget", "-1"), "budget 必须是正整数"),
    (("compare", EXP, "../escape"), "路径段"),
])
def test_compare_budget_and_invalid_ids_rejected_before_http(cli, backend, argv, fragment):
    code, payload, err = cli(*argv)
    assert code == EXIT_REFUSED and payload is None and fragment in err
    assert not backend.requests


def test_compare_client_rejects_bad_budget_and_run_list(client, backend):
    with pytest.raises(LabClientError):
        client.compare(EXP, [])
    with pytest.raises(LabClientError):
        client.compare(EXP, "run-3")
    for budget in (True, 0, -1, "2"):
        with pytest.raises(LabClientError):
            client.compare(EXP, ["run-3"], budget=budget)
    assert not backend.requests


def test_compare_stops_at_first_failure_without_partial_output(cli, client, backend):
    backend.run_summaries = {
        "run-ok": {
            "run_id": "run-ok",
            "completion_status": "completed",
            "analysis_status": "completed",
            "artifacts": [],
        },
        "run-bad": {
            "run_id": "run-other",
            "completion_status": "completed",
            "analysis_status": "completed",
            "artifacts": [],
        },
        "run-later": {
            "run_id": "run-later",
            "completion_status": "completed",
            "analysis_status": "completed",
            "artifacts": [],
        },
    }
    code, payload, err = cli("compare", EXP, "run-ok", "run-bad", "run-later")
    assert code == EXIT_REFUSED and payload is None and err
    assert "不一致" in err or "结果摘要生成失败" in err
    assert [(r.method, r.url.path) for r in backend.requests] == [
        ("GET", f"/api/experiments/{EXP}/runs/run-ok/summary"),
        ("GET", f"/api/experiments/{EXP}/runs/run-bad/summary"),
    ]

    backend.requests.clear()
    backend.errors[f"/api/experiments/{EXP}/runs/run-bad/summary"] = (500, "后端故障")
    with pytest.raises(LabClientError) as excinfo:
        client.compare(EXP, ["run-ok", "run-bad", "run-later"])
    assert "500" in str(excinfo.value) and "后端故障" in str(excinfo.value)
    assert len(backend.requests) == 2


# ---------------------------------------------------------------- metrics / parameters


def _metric_analysis_payload(run_id: str, summary: dict[str, Any], *, status: str = "completed") -> dict[str, Any]:
    return {
        "run_id": run_id,
        "revision": 1,
        "options": {},
        "steps": {
            "B01": {"status": "completed", "error": "", "artifacts": []},
        },
        "summary": {"status": status, **summary},
        "fingerprint": {},
    }


def test_results_metrics_and_parameters_cli_mcp_client_share_shape_and_two_gets(
    cli, client, backend
):
    from tools import lab_mcp_server

    backend.raw_summary = {
        "run_id": RUN,
        "timestamp": "2026-12-16 10:00:00",
        "run_tag": "tag-a",
        "completion_status": "completed",
        "analysis_status": "completed",
        "parameters": {"amp": 0.1, "freqs": [10, 20]},
        "artifacts": {},
    }
    backend.analysis_payload = _metric_analysis_payload(
        RUN,
        {
            "quality_passed": True,
            "pressure_pa": 1.25,
            "nested": {"value": 2.5},
            "flag": True,
        },
    )
    expected = {
        "experiment_id": EXP,
        "run_id": RUN,
        "completion_status": "completed",
        "analysis_status": "completed",
        "criteria_pass": None,
        "artifact_count": 0,
        "parameters": [
            {"name": "amp", "value": 0.1, "status": "ok"},
            {
                "name": "missing_param",
                "value": None,
                "status": "missing",
                "reason": "历史参数快照中缺少该键",
            },
        ],
        "metrics": [
            {
                "path": "pressure_pa",
                "value": 1.25,
                "unit": None,
                "status": "ok",
            },
            {
                "path": "nested.value",
                "value": 2.5,
                "unit": None,
                "status": "ok",
            },
            {
                "path": "flag",
                "value": None,
                "unit": None,
                "status": "unavailable",
                "reason": "布尔值按约定排除",
            },
            {
                "path": "missing",
                "value": None,
                "unit": None,
                "status": "unavailable",
                "reason": "summary 缺少该路径",
            },
        ],
        "metrics_status": "ok",
        "metrics_reason": None,
        "native_quality": {"quality_passed": True},
    }
    metrics = ["pressure_pa", "nested.value", "flag", "missing"]
    parameters = ["amp", "missing_param"]
    argv = (
        "results",
        EXP,
        RUN,
        "--metric",
        "pressure_pa",
        "--metric",
        "nested.value",
        "--metric",
        "flag",
        "--metric",
        "missing",
        "--parameter",
        "amp",
        "--parameter",
        "missing_param",
    )
    code, payload, err = cli(*argv)
    assert code == EXIT_OK, err
    assert payload == expected
    expected_requests = [
        ("GET", f"/api/experiments/{EXP}/runs/{RUN}/summary"),
    ]
    assert [(r.method, r.url.path) for r in backend.requests] == expected_requests
    assert backend.requests[0].url.params.get("view") == "compact"
    assert backend.requests[0].url.params.get_list("metrics") == metrics
    assert backend.requests[0].url.params.get_list("parameters") == parameters
    assert all(not r.content for r in backend.requests)

    backend.requests.clear()
    assert client.results(EXP, RUN, metrics=metrics, parameters=parameters) == expected
    assert [(r.method, r.url.path) for r in backend.requests] == expected_requests

    backend.requests.clear()
    assert lab_mcp_server.call_results(
        client, EXP, RUN, metrics=metrics, parameters=parameters
    ) == {"exit_code": EXIT_OK, "report": expected}
    assert [(r.method, r.url.path) for r in backend.requests] == expected_requests

    # 仅 parameters 时只读一次 /summary，不发 /analysis；缺键不填 schema 默认值。
    backend.requests.clear()
    params_only = client.results(EXP, RUN, parameters=["amp", "missing_param"])
    assert params_only["parameters"] == expected["parameters"]
    assert "metrics" not in params_only and "native_quality" not in params_only
    assert [(r.method, r.url.path) for r in backend.requests] == [
        ("GET", f"/api/experiments/{EXP}/runs/{RUN}/summary")
    ]


@pytest.mark.parametrize(
    "argv",
    [
        ("results", EXP, RUN, "--full", "--metric", "pressure_pa"),
        ("results", EXP, RUN, "--full", "--parameter", "amp"),
        ("results", EXP, "--metric", "pressure_pa"),
        ("results", EXP, RUN, "--metric", "a", "--metric", "a"),
        ("results", EXP, RUN, "--parameter", "amp", "--parameter", "amp"),
        ("results", EXP, RUN, "--metric", "../escape"),
        ("results", EXP, RUN, "--parameter", "a b"),
    ],
)
def test_results_metric_parameter_inputs_rejected_before_http(cli, client, backend, argv):
    from tools import lab_mcp_server

    code, payload, err = cli(*argv)
    assert code == EXIT_REFUSED and payload is None and err
    assert "invalid choice" not in err
    assert not backend.requests
    with pytest.raises(LabClientError):
        client.results(EXP, RUN, full=True, metrics=["pressure_pa"])
    with pytest.raises(LabClientError):
        client.results(EXP, RUN, full=True, parameters=["amp"])
    with pytest.raises(LabClientError):
        client.results(EXP, RUN, metrics=[])
    with pytest.raises(LabClientError):
        client.results(EXP, RUN, parameters="amp")
    mcp_result = lab_mcp_server.call_results(
        client, EXP, RUN, full=True, metrics=["pressure_pa"]
    )
    assert mcp_result["exit_code"] == EXIT_REFUSED and "report" not in mcp_result
    assert not backend.requests


@pytest.mark.parametrize(
    "summary_patch, analysis_patch, expected_fragment",
    [
        ({"completion_status": "failed"}, None, "completion_status"),
        ({"completion_status": "running"}, None, "completion_status"),
        ({"completion_status": "unknown"}, None, "completion_status"),
        ({"analysis_status": "stale"}, None, "analysis_status"),
        ({"analysis_status": None}, None, "analysis_status"),
        (None, {"analysis_status": "quality_failed"}, "quality_failed"),
        (None, {"analysis_status": "stale"}, "冲突"),
    ],
)
def test_results_metrics_blocked_states_no_values_with_status_and_reason(
    cli, client, backend, summary_patch, analysis_patch, expected_fragment
):
    summary = {
        "run_id": RUN,
        "completion_status": "completed",
        "analysis_status": "completed",
        "parameters": {"amp": 0.1},
        "artifacts": {},
    }
    if summary_patch:
        summary.update(summary_patch)
    backend.raw_summary = summary
    analysis_state_status = "completed"
    if analysis_patch:
        analysis_state_status = analysis_patch["analysis_status"]
    backend.analysis_payload = _metric_analysis_payload(
        RUN,
        {"pressure_pa": 1.25, "quality_passed": True},
        status=analysis_state_status,
    )
    code, payload, err = cli("results", EXP, RUN, "--metric", "pressure_pa", "--parameter", "amp")
    assert code == EXIT_OK, err
    assert payload["metrics_status"] == "blocked"
    assert expected_fragment in payload["metrics_reason"]
    assert payload["metrics"] == [
        {
            "path": "pressure_pa",
            "value": None,
            "unit": None,
            "status": "blocked",
            "reason": payload["metrics_reason"],
        }
    ]
    assert "native_quality" not in payload
    assert payload["parameters"] == [{"name": "amp", "value": 0.1, "status": "ok"}]
    assert [(r.method, r.url.path) for r in backend.requests] == [
        ("GET", f"/api/experiments/{EXP}/runs/{RUN}/summary"),
    ]


def test_results_metrics_analysis_http_state_errors_and_malformed_payload(
    cli, client, backend
):
    backend.raw_summary = {
        "run_id": RUN,
        "completion_status": "completed",
        "analysis_status": "completed",
        "parameters": {},
        "artifacts": {},
    }
    backend.analysis_payload = _metric_analysis_payload(RUN, {"pressure_pa": 1.25})
    for status, detail in ((409, "本轮扫描仍在写入数据"), (422, "本轮采集未结束")):
        backend.errors[ANALYSIS_PATH] = (status, detail)
        backend.requests.clear()
        code, payload, err = cli("results", EXP, RUN, "--metric", "pressure_pa")
        assert code == EXIT_OK, err
        assert payload["metrics_status"] == "blocked"
        assert f"HTTP {status}" in payload["metrics_reason"]
        assert detail in payload["metrics_reason"]
        assert payload["metrics"][0]["value"] is None
        assert len(backend.requests) == 1
    backend.errors.clear()

    backend.malformed[ANALYSIS_PATH] = {**backend.analysis_payload, "run_id": "other"}
    backend.requests.clear()
    code, payload, err = cli("results", EXP, RUN, "--metric", "pressure_pa")
    assert code == EXIT_REFUSED and payload is None
    assert "不一致" in err or "返回格式不符合预期" in err
    assert [(r.method, r.url.path) for r in backend.requests] == [
        ("GET", f"/api/experiments/{EXP}/runs/{RUN}/summary"),
    ]


def test_compare_metrics_budget_precheck_dedupe_requests_and_shared_projection(
    cli, client, backend
):
    from tools import lab_mcp_server

    backend.run_summaries = {
        "run-a": {
            "run_id": "run-a",
            "completion_status": "completed",
            "analysis_status": "completed",
            "parameters": {"amp": 0.1},
            "artifacts": {"x": 1},
        },
        "run-b": {
            "run_id": "run-b",
            "completion_status": "completed",
            "analysis_status": "completed",
            "parameters": {"amp": 0.2},
            "artifacts": {},
        },
    }
    backend.analysis_payloads = {
        "run-a": _metric_analysis_payload("run-a", {"pressure_pa": 1.5, "quality_passed": True}),
        "run-b": _metric_analysis_payload("run-b", {"pressure_pa": 2.5, "quality_passed": False}),
    }
    argv = (
        "compare",
        EXP,
        "run-b",
        "run-a",
        "run-b",
        "--metric",
        "pressure_pa",
        "--parameter",
        "amp",
        "--budget",
        "4",
    )
    code, payload, err = cli(*argv)
    assert code == EXIT_OK, err
    assert payload["budget"] == 4 and payload["total"] == 2
    assert [item["run_id"] for item in payload["runs"]] == ["run-b", "run-a"]
    for item, value, flag in zip(payload["runs"], (2.5, 1.5), (False, True), strict=True):
        assert item["metrics_status"] == "ok"
        assert item["metrics"][0]["value"] == value
        assert item["metrics"][0]["status"] == "ok"
        assert item["native_quality"] == {"quality_passed": flag}
        assert item["parameters"][0]["status"] == "ok"
        assert "experiment_id" not in item
    expected_requests = [
        ("GET", f"/api/experiments/{EXP}/runs/run-b/summary"),
        ("GET", f"/api/experiments/{EXP}/runs/run-a/summary"),
    ]
    assert [(r.method, r.url.path) for r in backend.requests] == expected_requests

    backend.requests.clear()
    assert client.compare(
        EXP,
        ["run-b", "run-a", "run-b"],
        budget=4,
        metrics=["pressure_pa"],
        parameters=["amp"],
    ) == payload
    assert [(r.method, r.url.path) for r in backend.requests] == expected_requests

    backend.requests.clear()
    assert lab_mcp_server.call_compare(
        client,
        EXP,
        ["run-b", "run-a", "run-b"],
        budget=4,
        metrics=["pressure_pa"],
        parameters=["amp"],
    ) == {"exit_code": EXIT_OK, "report": payload}
    assert [(r.method, r.url.path) for r in backend.requests] == expected_requests

    # 预算按每唯一 RUN 一次 GET 在发请求前预拒。
    backend.requests.clear()
    code, refused, err = cli(
        "compare", EXP, "run-b", "run-a", "--metric", "pressure_pa", "--budget", "1"
    )
    assert code == EXIT_REFUSED and refused is None
    assert "比较需要 2 次 GET，超过 budget=1" in err
    assert not backend.requests

    # 仅 parameters：每唯一 RUN 仍只 1 次 GET，预算按 1/唯一 RUN 计算。
    backend.requests.clear()
    code, param_only, err = cli(
        "compare", EXP, "run-b", "run-a", "--parameter", "amp", "--budget", "2"
    )
    assert code == EXIT_OK, err
    assert [item["parameters"] for item in param_only["runs"]] == [
        [{"name": "amp", "value": 0.2, "status": "ok"}],
        [{"name": "amp", "value": 0.1, "status": "ok"}],
    ]
    assert all("metrics" not in item and "native_quality" not in item for item in param_only["runs"])
    assert [(r.method, r.url.path) for r in backend.requests] == [
        ("GET", f"/api/experiments/{EXP}/runs/run-b/summary"),
        ("GET", f"/api/experiments/{EXP}/runs/run-a/summary"),
    ]
    backend.requests.clear()
    code, _, err = cli(
        "compare", EXP, "run-b", "run-a", "--parameter", "amp", "--budget", "1"
    )
    assert code == EXIT_REFUSED and "比较需要 2 次 GET，超过 budget=1" in err
    assert not backend.requests


def test_compare_metrics_blocked_and_malformed_analysis_behaviour(cli, backend):
    backend.run_summaries = {
        "run-ok": {
            "run_id": "run-ok",
            "completion_status": "completed",
            "analysis_status": "completed",
            "parameters": {},
            "artifacts": {},
        },
        "run-stale": {
            "run_id": "run-stale",
            "completion_status": "completed",
            "analysis_status": "completed",
            "parameters": {},
            "artifacts": {},
        },
    }
    backend.analysis_payloads = {
        "run-ok": _metric_analysis_payload("run-ok", {"pressure_pa": 1.5}),
        "run-stale": _metric_analysis_payload("run-stale", {"pressure_pa": 2.5}, status="stale"),
    }
    code, payload, err = cli(
        "compare", EXP, "run-ok", "run-stale", "--metric", "pressure_pa", "--budget", "4"
    )
    assert code == EXIT_OK, err
    ok_run, stale_run = payload["runs"]
    assert ok_run["metrics_status"] == "ok" and ok_run["metrics"][0]["value"] == 1.5
    assert stale_run["metrics_status"] == "blocked"
    assert "冲突" in stale_run["metrics_reason"]
    assert stale_run["metrics"][0]["value"] is None
    assert "native_quality" not in stale_run
    assert len(backend.requests) == 2

    backend.requests.clear()
    backend.malformed[f"/api/experiments/{EXP}/runs/run-stale/analysis"] = {
        **backend.analysis_payloads["run-stale"],
        "run_id": "run-other",
    }
    code, payload, err = cli(
        "compare", EXP, "run-stale", "run-ok", "--metric", "pressure_pa", "--budget", "4"
    )
    assert code == EXIT_REFUSED and payload is None and err
    assert [(r.method, r.url.path) for r in backend.requests] == [
        ("GET", f"/api/experiments/{EXP}/runs/run-stale/summary"),
    ]


def test_show_full_has_empty_metrics_without_fixed_catalog(cli, client, backend):
    from tools import lab_mcp_server

    mapped = "mx-standard-rf-phase-sensitivity"
    experiment = {
        "id": mapped,
        "title": "Mx 标准射频相位灵敏度测量",
        "description": "示例",
        "data_type": "mx_standard_rf_phase_sensitivity",
    }
    backend.show_experiments[mapped] = (experiment, {"fields": []}, None)
    expected_requests = [("GET", f"/api/experiments/{mapped}")]
    code, payload, err = cli("show", mapped, "--full")
    assert code == EXIT_OK, err
    assert payload["metrics"] == []
    assert "unit_source" not in json.dumps(payload, ensure_ascii=False)
    assert [(r.method, r.url.path) for r in backend.requests] == expected_requests

    backend.requests.clear()
    assert client.show(mapped, full=True)["metrics"] == []
    assert [(r.method, r.url.path) for r in backend.requests] == expected_requests
    backend.requests.clear()
    assert lab_mcp_server.call_show(client, mapped, full=True)["report"]["metrics"] == []
    assert [(r.method, r.url.path) for r in backend.requests] == expected_requests

    backend.requests.clear()
    code, default_payload, err = cli("show", mapped)
    assert code == EXIT_OK, err
    assert "metrics" not in default_payload
    assert [(r.method, r.url.path) for r in backend.requests] == expected_requests

    sine = "mx-sine-control-rf-phase-sensitivity"
    sine_experiment = {
        "id": sine,
        "title": "Mx 正弦控制射频相位灵敏度测量",
        "description": "示例",
        "data_type": "mx_sine_control_rf_phase_sensitivity",
    }
    backend.show_experiments[sine] = (sine_experiment, {"fields": []}, None)
    backend.requests.clear()
    assert client.show(sine, full=True)["metrics"] == []
    assert len(backend.requests) == 1


# ---------------------------------------------------------------- list


def test_list_defaults_exclude_archived_and_project_minimal_fields(cli, backend):
    code, payload, err = cli("list")
    assert code == EXIT_OK, err
    assert payload["total"] == 3
    assert [item["id"] for item in payload["experiments"]] == [
        item["id"] for item in EXPERIMENTS[:3]
    ]
    for item in payload["experiments"]:
        assert set(item) == LIST_KEYS
    assert "required_devices" not in json.dumps(payload, ensure_ascii=False)
    assert "safety_notes" not in json.dumps(payload, ensure_ascii=False)
    assert [request.method for request in backend.requests] == ["GET"]
    assert [request.url.path for request in backend.requests] == ["/api/experiments"]
    assert dict(backend.requests[0].url.params) == {"view": "compact"}


def test_list_all_and_query_filter_match_id_title_description(cli, backend):
    code, payload, err = cli("list", "--all")
    assert code == EXIT_OK, err
    assert payload["total"] == 4
    assert [item["id"] for item in payload["experiments"]] == [
        item["id"] for item in EXPERIMENTS
    ]

    code, payload, err = cli("list", "--query", "NOISE")
    assert code == EXIT_OK, err
    assert payload["total"] == 1
    assert [item["id"] for item in payload["experiments"]] == ["noise-spectrum-xy"]

    code, payload, err = cli("list", "--all", "--query", "laser")
    assert code == EXIT_OK, err
    assert payload["total"] == 2
    assert [item["id"] for item in payload["experiments"]] == [
        "bell-bloom-z-field-calibration",
        "noise-spectrum-xy-v2",
    ]

    code, payload, err = cli("list", "--query", "噪声")
    assert code == EXIT_OK, err
    assert payload["total"] == 2
    assert [item["id"] for item in payload["experiments"]] == [
        "noise-spectrum-xy",
        "mx-y-rf-sensitivity",
    ]

    code, payload, err = cli("list", "--query", "frequency")
    assert code == EXIT_OK, err
    assert [item["id"] for item in payload["experiments"]] == ["bell-bloom-z-field-calibration"]

    code, payload, err = cli("list", "--query", "不存在")
    assert code == EXIT_OK, err
    assert payload == {"experiments": [], "total": 0}
    assert all(request.method == "GET" for request in backend.requests)
    assert all(request.url.params.get("view") == "compact" for request in backend.requests)


def test_lab_client_list_method_and_job_summary(client):
    listed = client.list_experiments()
    assert listed["total"] == 3

    filtered = client.list_experiments(include_archived=True, query="laser")
    assert filtered["total"] == 2
    assert [item["id"] for item in filtered["experiments"]] == [
        "bell-bloom-z-field-calibration",
        "noise-spectrum-xy-v2",
    ]
    assert all(set(item) == LIST_KEYS for item in filtered["experiments"])

    job = client.job_summary("job-43")
    assert job["job_id"] == "job-43"
    assert job["status"] == "completed"
    assert job["run_dir"] == RUN_DIR_ALIAS
    assert "events" not in job


# ---------------------------------------------------------------- job


def test_job_summary_projects_result_and_omits_events(cli, backend):
    code, payload, err = cli("job", "job-42")
    assert code == EXIT_OK, err
    assert payload["job_id"] == "job-42"
    assert payload["kind"] == "experiment:noise-spectrum-xy"
    assert payload["status"] == "failed"
    assert payload["error"] == "analysis failed"
    assert payload["result"] == JOBS["job-42"]["result"]
    assert payload["run_dir"] == RUN_DIR
    assert "events" not in payload
    assert [request.method for request in backend.requests] == ["GET"]
    assert [request.url.path for request in backend.requests] == ["/api/jobs/job-42"]


def test_job_unknown_exits_2_without_json(cli, backend):
    code, payload, err = cli("job", "missing")
    assert code == EXIT_REFUSED
    assert payload is None
    assert err
    assert "invalid choice" not in err
    assert [request.url.path for request in backend.requests] == ["/api/jobs/missing"]


# ---------------------------------------------------------------- results


def test_results_list_by_parameter_attaches_values_per_run(cli, backend):
    code, payload, err = cli("results", EXP, "--parameter", "amp", "--parameter", "missing_param")
    assert code == EXIT_OK, err
    assert backend.requests[-1].url.params.get_list("parameters") == ["amp", "missing_param"]
    assert [(run["run_id"], run["parameters"], run["parameters_missing"]) for run in payload["runs"]] == [
        (run["run_id"], {"amp": run["run_id"]}, ["missing_param"]) for run in RUNS_COMPACT]


def test_results_list_defaults_and_pagination_params(cli, backend):
    code, payload, err = cli("results", EXP)
    assert code == EXIT_OK, err
    assert payload == {
        "experiment_id": EXP,
        "total": 7,
        "limit": 20,
        "offset": 0,
        "runs": RUNS_COMPACT,
    }
    assert [run["artifact_count"] for run in payload["runs"]] == [2, 0]
    assert [request.method for request in backend.requests] == ["GET"]
    assert [request.url.path for request in backend.requests] == [f"/api/experiments/{EXP}/runs"]
    assert backend.request_params == [{"view": "compact", "limit": "20", "offset": "0"}]

    code, payload, err = cli("results", EXP, "--limit", "2", "--offset", "3")
    assert code == EXIT_OK, err
    assert payload["experiment_id"] == EXP
    assert payload["total"] == 7
    assert payload["limit"] == 2
    assert payload["offset"] == 3
    assert payload["runs"] == RUNS_COMPACT
    assert backend.request_params[-1] == {"view": "compact", "limit": "2", "offset": "3"}

    code, payload, err = cli("results", EXP, "--limit", "500", "--offset", "0")
    assert code == EXIT_OK, err
    assert backend.request_params[-1] == {"view": "compact", "limit": "500", "offset": "0"}


@pytest.mark.parametrize(
    "argv",
    [
        ("results", EXP, "--limit", "0"),
        ("results", EXP, "--limit", "501"),
        ("results", EXP, "--offset", "-1"),
    ],
)
def test_results_invalid_pagination_exits_2_before_http(cli, backend, argv):
    code, payload, err = cli(*argv)
    assert code == EXIT_REFUSED
    assert payload is None
    assert err
    assert "invalid choice" not in err
    assert not backend.requests


@pytest.mark.parametrize("criteria", [True, False, None])
def test_results_run_summary_requests_compact_projection(
    backend, cli, criteria
):
    backend.raw_summary["criteria_pass"] = criteria
    backend.raw_summary["analysis"]["criteria_pass"] = criteria
    compact = {
        "experiment_id": EXP,
        "run_id": RUN,
        "completion_status": "completed",
        "analysis_status": "completed",
        "criteria_pass": criteria,
        "artifact_count": 1,
    }

    code, payload, err = cli("results", EXP, RUN)
    assert code == EXIT_OK, err
    assert payload == compact
    assert [request.method for request in backend.requests] == ["GET"]
    assert [request.url.path for request in backend.requests] == [
        f"/api/experiments/{EXP}/runs/{RUN}/summary"
    ]
    assert backend.request_params == [{"view": "compact"}]


def test_results_run_full_returns_raw_summary_without_summarizer(monkeypatch, cli, backend):
    calls: list[tuple[str, str, dict[str, Any]]] = []
    install_fake_summarizer(monkeypatch, calls, {"should_not": True})

    code, payload, err = cli("results", EXP, RUN, "--full")
    assert code == EXIT_OK, err
    assert calls == []
    assert payload["run_id"] == RUN
    assert payload["analysis_status"] == "completed"
    assert payload["parameters"] == RAW_SUMMARY["parameters"]
    assert payload["artifacts"] == RAW_SUMMARY["artifacts"]
    assert payload["charts"] == RAW_SUMMARY["charts"]
    assert payload["huge"] == RAW_SUMMARY["huge"]
    assert "should_not" not in payload
    assert [request.url.path for request in backend.requests] == [
        f"/api/experiments/{EXP}/runs/{RUN}/summary"
    ]
    assert backend.request_params == [{}]


@pytest.mark.parametrize(
    "argv",
    [
        ("results", EXP, RUN, "--limit", "2"),
        ("results", EXP, RUN, "--offset", "1"),
        ("results", EXP, RUN, "--full", "--limit", "2"),
        ("results", EXP, "--full"),
    ],
)
def test_results_run_rejects_pagination_or_list_full_before_http(
    monkeypatch, backend, cli, argv
):
    calls: list[tuple[str, str, dict[str, Any]]] = []
    install_fake_summarizer(monkeypatch, calls, {})

    code, payload, err = cli(*argv)
    assert code == EXIT_REFUSED
    assert payload is None
    assert err
    assert "invalid choice" not in err
    assert calls == []
    assert not backend.requests


def test_results_http_errors_map_to_exit_2(monkeypatch, cli, backend):
    calls: list[tuple[str, str, dict[str, Any]]] = []
    install_fake_summarizer(monkeypatch, calls, {"should_not": True})

    code, payload, err = cli("results", "missing-exp")
    assert code == EXIT_REFUSED
    assert payload is None
    assert "invalid choice" not in err
    assert "未知实验" in err or "404" in err
    assert calls == []
    assert [request.url.path for request in backend.requests] == [
        "/api/experiments/missing-exp/runs"
    ]

    backend.errors[f"/api/experiments/{EXP}/runs/{RUN}/summary"] = (500, "后端故障")
    code, payload, err = cli("results", EXP, RUN)
    assert code == EXIT_REFUSED
    assert payload is None
    assert "invalid choice" not in err
    assert "后端故障" in err or "500" in err
    assert calls == []


# ---------------------------------------------------------------- 路径与只读


@pytest.mark.parametrize(
    "argv",
    [
        ("results", "../escape"),
        ("results", EXP, "../escape"),
        ("results", EXP, "run/1"),
        ("job", "../escape"),
        ("job", "job/1"),
    ],
)
def test_query_commands_reject_invalid_path_segments(cli, backend, argv):
    code, payload, err = cli(*argv)
    assert code == EXIT_REFUSED
    assert payload is None
    assert err
    assert "invalid choice" not in err
    assert not backend.requests


def test_query_commands_are_read_only_and_do_not_call_health(cli, backend):
    for argv in (("list",), ("job", "job-42"), ("results", EXP)):
        code, _, err = cli(*argv)
        assert code == EXIT_OK, err
    assert [request.method for request in backend.requests] == ["GET", "GET", "GET"]
    assert [request.url.path for request in backend.requests] == [
        "/api/experiments",
        "/api/jobs/job-42",
        f"/api/experiments/{EXP}/runs",
    ]
    assert all(not request.content for request in backend.requests)


def test_new_commands_reject_malformed_payloads(monkeypatch, cli, backend):
    calls: list[tuple[str, str, dict[str, Any]]] = []
    install_fake_summarizer(monkeypatch, calls, {"should_not": True})

    backend.malformed["/api/experiments"] = {"experiments": []}
    code, payload, err = cli("list")
    assert code == EXIT_REFUSED
    assert payload is None
    assert err
    assert "invalid choice" not in err

    backend.malformed["/api/jobs/job-42"] = []
    code, payload, err = cli("job", "job-42")
    assert code == EXIT_REFUSED
    assert payload is None
    assert err
    assert "invalid choice" not in err

    backend.malformed[f"/api/experiments/{EXP}/runs"] = []
    code, payload, err = cli("results", EXP)
    assert code == EXIT_REFUSED
    assert payload is None
    assert err
    assert "invalid choice" not in err

    backend.malformed.clear()
    backend.malformed[f"/api/experiments/{EXP}/runs/{RUN}/summary"] = []
    code, payload, err = cli("results", EXP, RUN)
    assert code == EXIT_REFUSED
    assert payload is None
    assert err
    assert "invalid choice" not in err
    assert calls == []


@pytest.mark.parametrize("filters", [{"query": " "}, {"offset": -1}, {"limit": True}, {"limit": 51}])
def test_catalog_invalid_before_http(client, backend, filters):
    with pytest.raises(LabClientError):
        client.capabilities(**filters)
    assert not backend.requests


def test_capabilities_invalid_response(client, monkeypatch):
    monkeypatch.setattr(client, "get", lambda path: {"items": []})
    with pytest.raises(LabClientError):
        client.capabilities()
    with pytest.raises(LabClientError):
        client.capabilities(query="实验")


@pytest.mark.parametrize("filters", [{"detail": 1}, {"topic": " "}, {"experiment_id": ""}, {"offset": True}])
def test_knowledge_invalid_before_http(client, backend, filters):
    with pytest.raises(LabClientError):
        client.knowledge(**filters)
    assert not backend.requests


# ---------------------------------------------------------------- 结果读回：紧凑分析视图、取表与 readout

READOUT = AgentReadout(
    tables=(ReadoutTable("amplitudes", "per_amplitude", ("amplitude", "floor"), "逐幅度结果",
                         units=(("amplitude", "Vpp"), ("floor", "µrad/√Hz"))),),
    metrics=(
        ReadoutMetric("best_floor", "µrad/√Hz", "最低底噪", table="amplitudes", column="floor",
                      reduce="min", at=("amplitude",)),
        ReadoutMetric("pressure", "Pa", "气压", path="pressure_pa"),
    ),
)
TABLE_SUMMARY = {
    "quality_passed": True,
    "pressure_pa": 1.2345678,
    "per_amplitude": [
        {"amplitude": 0.1, "floor": 20.0, "mode": "sine"},
        {"amplitude": 1.0, "floor": 1.6, "mode": "sine"},
        {"amplitude": 2.0, "floor": 3.2, "mode": "standard"},
    ],
}


def _completed_backend(backend):
    backend.readout = READOUT
    backend.raw_summary = {
        "run_id": RUN, "completion_status": "completed", "analysis_status": "completed",
        "artifacts": {},
    }
    backend.analysis_payload = _metric_analysis_payload(RUN, copy.deepcopy(TABLE_SUMMARY))


def test_analysis_table_cli_mcp_and_client_share_one_compact_get(cli, client, backend):
    from tools import lab_mcp_server

    _completed_backend(backend)
    code, payload, err = cli("analysis", EXP, RUN, "--table", "amplitudes", "--columns",
                             "amplitude,floor", "--limit", "2", "--offset", "1")
    assert code == EXIT_OK, err
    assert payload["table"] == {
        "name": "amplitudes", "path": "per_amplitude", "columns": ["amplitude", "floor"],
        "units": {"amplitude": "Vpp", "floor": "µrad/√Hz"}, "total": 3, "offset": 1,
        "rows": [[1.0, 1.6], [2.0, 3.2]],
    }
    # 取表时 readout 用精简形，不含 meaning 与 source。
    assert payload["readout"][0] == {
        "name": "best_floor", "value": 1.6, "unit": "µrad/√Hz", "status": "ok", "at": {"amplitude": 1.0},
    }
    assert payload["summary"]["per_amplitude"] == {"_table": 3, "columns": ["amplitude", "floor", "mode"]}
    assert [request.url.params.multi_items() for request in backend.requests] == [[
        ("view", "compact"), ("table", "amplitudes"), ("columns", "amplitude"),
        ("columns", "floor"), ("limit", "2"), ("offset", "1"),
    ]]
    kwargs = dict(table="amplitudes", columns=["amplitude", "floor"], limit=2, offset=1)
    assert client.analysis_state(EXP, RUN, **kwargs) == payload
    assert lab_mcp_server.call_analysis(client, EXP, RUN, **kwargs) == {"exit_code": EXIT_OK, "report": payload}
    assert len(backend.requests) == 3

    # summary 点路径与声明表名等价：沿用声明的默认列与单位。
    code, by_path, err = cli("analysis", EXP, RUN, "--table", "per_amplitude")
    assert code == EXIT_OK, err
    assert by_path["table"]["name"] == "amplitudes" and by_path["table"]["columns"] == ["amplitude", "floor"]
    backend.readout = None
    code, undeclared, err = cli("analysis", EXP, RUN, "--table", "per_amplitude")
    assert code == EXIT_OK, err
    assert undeclared["table"]["columns"] == ["amplitude", "floor", "mode"] and undeclared["table"]["units"] == {}
    assert "readout" not in undeclared
    assert dict(backend.requests[-1].url.params) == {
        "view": "compact", "table": "per_amplitude", "limit": "50", "offset": "0"}


def test_analysis_table_errors_and_inputs_rejected_before_http(cli, backend):
    _completed_backend(backend)
    code, payload, err = cli("analysis", EXP, RUN, "--table", "pressure_pa")
    assert code == EXIT_REFUSED and payload is None
    assert "404" in err and "可取的表：amplitudes、per_amplitude" in err
    code, _, err = cli("analysis", EXP, RUN, "--table", "amplitudes", "--columns", "nope")
    assert code == EXIT_REFUSED and "现有列：amplitude、floor、mode" in err
    backend.requests.clear()
    for argv in (
        ("--table", "../x"),
        ("--table", "amplitudes", "--limit", "0"),
        ("--table", "amplitudes", "--limit", "501"),
        ("--table", "amplitudes", "--offset", "-1"),
        ("--table", "amplitudes", "--columns", "a,a"),
        ("--columns", "amplitude"),
        ("--limit", "5"),
        ("--full", "--table", "amplitudes"),
    ):
        code, payload, err = cli("analysis", EXP, RUN, *argv)
        assert code == EXIT_REFUSED and payload is None and err, argv
    assert not backend.requests


def test_analysis_full_returns_raw_state_without_view(cli, backend):
    code, payload, err = cli("analysis", EXP, RUN, "--full")
    assert code == EXIT_OK, err
    assert payload == ANALYSIS_PAYLOAD
    assert [dict(request.url.params) for request in backend.requests] == [{}]


def test_analysis_compact_requires_readout_capability_others_unaffected(http_client, backend, capsys):
    backend.health["agent_capabilities"] = ["compact_views"]
    lab = LabClient(http_client, log=lambda _: None)
    code = lab_client.main(["analysis", EXP, RUN], client=lab)
    captured = capsys.readouterr()
    assert code == EXIT_REFUSED and captured.out == ""
    assert "运行目录 GUI 版本过旧，需要发布" in captured.err and "readout" in captured.err
    assert [request.url.path for request in backend.requests] == ["/api/health"]
    assert lab.results(EXP)["total"] == 7
    assert lab.analysis_state(EXP, RUN, full=True) == ANALYSIS_PAYLOAD
    assert [request.url.path for request in backend.requests].count("/api/health") == 1


def test_results_readout_json_text_compare_and_table(cli, client, backend):
    from tools import lab_mcp_server

    _completed_backend(backend)
    code, payload, err = cli("results", EXP, RUN)
    assert code == EXIT_OK, err
    assert [item["status"] for item in payload["readout"]] == ["ok", "ok"]
    assert payload["readout"][1]["value"] == 1.2345678
    assert lab_mcp_server.call_results(client, EXP, RUN)["report"] == payload
    compared = client.compare(EXP, [RUN])
    assert compared["runs"][0]["readout"] == payload["readout"]

    backend.requests.clear()
    code, payload, err = cli("results", EXP, RUN, "--table", "amplitudes", "--limit", "1")
    assert code == EXIT_OK, err
    assert payload["table"]["rows"] == [[0.1, 20.0]] and payload["readout"][0]["status"] == "ok"
    assert [request.url.path for request in backend.requests] == [
        f"/api/experiments/{EXP}/runs/{RUN}/summary", ANALYSIS_PATH]
    report = lab_mcp_server.call_results(client, EXP, RUN, table="amplitudes", limit=1)["report"]
    assert report == payload

    for argv in (
        ("results", EXP, "--table", "amplitudes"),
        ("results", EXP, RUN, "--full", "--table", "amplitudes"),
        ("results", EXP, RUN, "--columns", "floor"),
        ("results", EXP, RUN, "--limit", "1"),
        ("results", EXP, "--text"),
        ("results", EXP, RUN, "--full", "--text"),
    ):
        backend.requests.clear()
        code, payload, err = cli(*argv)
        assert code == EXIT_REFUSED and payload is None and err, argv
        assert not backend.requests, argv


def test_results_text_lines_list_headline_quantities(client, backend, capsys):
    _completed_backend(backend)
    assert lab_client.main(["results", EXP, RUN, "--text", "--metric", "pressure_pa",
                            "--table", "amplitudes", "--limit", "2"], client=client) == EXIT_OK
    lines = capsys.readouterr().out.splitlines()
    assert lines == [
        f"{EXP} {RUN}: completion=completed analysis=\"completed\" criteria_pass=null artifacts=0",
        "best_floor = 1.6 µrad/√Hz (at amplitude=1)",
        "pressure = 1.235 Pa",
        "pressure_pa = 1.235",
        "table amplitudes（第 1–2 行，共 3 行）",
        "amplitude [Vpp]\tfloor [µrad/√Hz]",
        "0.1\t20",
        "1\t1.6",
    ]


def test_results_readout_blocked_when_analysis_not_ready(cli, backend):
    _completed_backend(backend)
    backend.errors[ANALYSIS_PATH] = (409, "本轮扫描仍在写入数据")
    code, payload, err = cli("results", EXP, RUN)
    assert code == EXIT_OK, err
    assert [item["status"] for item in payload["readout"]] == ["blocked", "blocked"]
    assert all(item["value"] is None and "HTTP 409" in item["reason"] for item in payload["readout"])
    del backend.errors[ANALYSIS_PATH]
    backend.raw_summary["analysis_status"] = "stale"
    code, payload, err = cli("results", EXP, RUN)
    assert code == EXIT_OK and {item["status"] for item in payload["readout"]} == {"blocked"}


def test_show_passes_readout_description(cli, backend):
    backend.show_experiment = {**backend.show_experiment,
                               "readout": agent_readout.describe_readout(READOUT)}
    code, payload, err = cli("show", EXP)
    assert code == EXIT_OK, err
    assert payload["readout"]["tables"][0] == {
        "name": "amplitudes", "path": "per_amplitude", "columns": ["amplitude", "floor"],
        "units": {"amplitude": "Vpp", "floor": "µrad/√Hz"}, "meaning": "逐幅度结果",
    }
    assert [m["name"] for m in payload["readout"]["metrics"]] == ["best_floor", "pressure"]
