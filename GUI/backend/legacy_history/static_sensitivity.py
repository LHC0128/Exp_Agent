"""static-sensitivity 的旧路由历史：运行列表、摘要与图表导出。"""

from __future__ import annotations

from typing import Any, Literal

from fastapi import Depends, HTTPException
from pydantic import BaseModel, Field

from lab_workflows.common import data_root
from lab_workflows.experiment_modules.static_sensitivity.models import StaticSensitivityParams

from ..run_paths import STATIC_SENSITIVITY_ID, chart_export, run_dir
from ..workflow_history import (
    CompactSummaryQuery, CompactRunListQuery, WorkflowChart, compact_run_list_response,
    compact_run_summary_response, compact_summary_query, compact_run_list_query,
    load_run_charts, migrate_history_parameters,
)
from ._shared import router, runtime


class StaticSensitivityRunSummary(BaseModel):
    """静磁场灵敏度 typed 运行摘要。"""

    run_id: str
    timestamp: str
    run_tag: str
    completion_status: str
    parameters: dict[str, Any] = Field(default_factory=dict)
    analysis: dict[str, Any] = Field(default_factory=dict)
    artifacts: dict[str, str] = Field(default_factory=dict)
    charts: dict[str, WorkflowChart] = Field(default_factory=dict)


def _static_sensitivity_runs(limit: int, offset: int) -> dict[str, Any]:
    rt = runtime()
    definition = rt.experiment_or_404(STATIC_SENSITIVITY_ID)
    base = (data_root(rt.root()) / definition.data_type).resolve()
    runs: list[dict[str, Any]] = []
    if base.is_dir():
        for path in base.iterdir():
            if not path.is_dir():
                continue
            config = rt.read_yaml(path / "experiment_config.yaml")
            if not config or config.get("experiment_id", STATIC_SENSITIVITY_ID) != STATIC_SENSITIVITY_ID:
                continue
            config.setdefault("completion_status", "unknown")
            runs.append({
                "run_id": path.name,
                "timestamp": str(config.get("timestamp", "")),
                "run_tag": str(config.get("run_tag", "")),
                "completion_status": str(config.get("completion_status", "completed")),
            })
    runs.sort(key=lambda item: item["run_id"], reverse=True)
    return {"total": len(runs), "offset": offset, "limit": limit, "runs": runs[offset:offset + limit]}


def _build_static_sensitivity_summary(run_id: str) -> StaticSensitivityRunSummary:
    rt = runtime()
    directory = run_dir(rt, STATIC_SENSITIVITY_ID, run_id)
    config = rt.read_yaml(directory / "experiment_config.yaml")
    if not config or config.get("experiment_id", STATIC_SENSITIVITY_ID) != STATIC_SENSITIVITY_ID:
        raise HTTPException(404, "该目录不是静磁场灵敏度运行")
    config.setdefault("completion_status", "unknown")
    analysis = rt.read_yaml(directory / "results" / "analysis.yaml") or rt.read_yaml(directory / "results" / "analysis.json") or {}
    # 只在内存中归一化历史结果键，不迁移或改写旧文件。
    for target, legacy in (("fit_valid", "fit_is_valid"), ("sensitivity_flat_fT_per_sqrt_Hz", "sens_flat_fT_per_sqrt_Hz"), ("fit_rejection_reasons", "rejection_reasons")):
        if target not in analysis and legacy in analysis:
            analysis[target] = analysis[legacy]
    results_dir = directory / "results"
    artifacts = {
        item.name: f"/api/runs/{STATIC_SENSITIVITY_ID}/{run_id}/artifacts/{item.name}"
        for item in results_dir.iterdir()
        if item.is_file()
    } if results_dir.is_dir() else {}
    parameters = config.get("parameters") or config.get("params")
    parameters = parameters if isinstance(parameters, dict) else {}
    try:
        parameters = migrate_history_parameters(
            StaticSensitivityParams, parameters, config.get("schema_version", 1))
    except (KeyError, TypeError, ValueError) as exc:
        raise HTTPException(422, f"历史参数迁移失败：{exc}") from exc
    return StaticSensitivityRunSummary(
        run_id=run_id,
        timestamp=str(config.get("timestamp", "")),
        run_tag=str(config.get("run_tag", "")),
        completion_status=str(config.get("completion_status", "completed")),
        parameters=parameters,
        analysis=analysis,
        artifacts=artifacts,
        charts={key: WorkflowChart.model_validate(chart) for key, chart in load_run_charts(directory).items()},
    )


@router.get(f"/api/experiments/{STATIC_SENSITIVITY_ID}/runs")
def static_sensitivity_runs(
    limit: int = 50,
    offset: int = 0,
    query: CompactRunListQuery = Depends(compact_run_list_query),
):
    limit, offset = max(1, min(limit, 200)), max(0, offset)
    value = _static_sensitivity_runs(limit, offset)
    compact = compact_run_list_response(STATIC_SENSITIVITY_ID, value, query, limit=limit, offset=offset)
    return compact if compact is not None else value


@router.get(
    f"/api/experiments/{STATIC_SENSITIVITY_ID}/runs/{{run_id}}/summary",
    response_model=StaticSensitivityRunSummary,
)
def static_sensitivity_run_summary(
    run_id: str,
    query: CompactSummaryQuery = Depends(compact_summary_query),
):
    value = _build_static_sensitivity_summary(run_id)
    compact = compact_run_summary_response(
        None, STATIC_SENSITIVITY_ID, run_id, value, query,
        runtime_services=runtime().workflow_session_services(),
    )
    return compact if compact is not None else value


@router.get(f"/api/experiments/{STATIC_SENSITIVITY_ID}/runs/{{run_id}}/charts/{{chart_id}}/export")
def static_sensitivity_chart_export(run_id: str, chart_id: str, format: Literal["png", "pdf"]):
    rt = runtime()
    return chart_export(rt, STATIC_SENSITIVITY_ID, run_id, chart_id, format)
