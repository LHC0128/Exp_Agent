"""mx-y-optimal-control-rf-frequency-response 的旧路由历史：运行列表、摘要与图表导出。"""

from __future__ import annotations

from typing import Any, Literal

from fastapi import Depends, HTTPException
from pydantic import BaseModel, Field

from lab_workflows.common import data_root
from lab_workflows.experiment_modules.mx_y_optimal_control_rf_frequency_response import run_format as mx_y_optimal_frequency_format
from lab_workflows.experiment_modules.mx_y_optimal_control_rf_frequency_response.models import MxYOptimalControlRFFrequencyResponseParams

from ..run_paths import chart_export, is_existing_file, run_dir, validate_run_identifier
from ..workflow_history import (
    CompactSummaryQuery, CompactRunListQuery, WorkflowChart, compact_run_list_response,
    compact_run_summary_response, compact_summary_query, compact_run_list_query,
    load_run_charts, migrate_history_parameters,
)
from ._shared import router, runtime

MX_Y_OPTIMAL_CONTROL_FREQUENCY_ID = "mx-y-optimal-control-rf-frequency-response"


class MxYOptimalControlFrequencyRunSummary(BaseModel):
    """Mx Y 最优控制 RF 频率响应单次运行摘要，供专属 GUI 历史 Tab 渲染。"""

    run_id: str
    timestamp: str
    run_tag: str
    completion_status: str
    comparison_enabled: bool
    parameters: dict[str, Any] = Field(default_factory=dict)
    calibration: dict[str, Any] = Field(default_factory=dict)
    control_source: dict[str, Any] = Field(default_factory=dict)
    optimal_response_metadata: dict[str, Any] = Field(default_factory=dict)
    constant_response_metadata: dict[str, Any] = Field(default_factory=dict)
    artifacts: dict[str, str] = Field(default_factory=dict)
    charts: dict[str, WorkflowChart] = Field(default_factory=dict)


@router.get(f"/api/experiments/{MX_Y_OPTIMAL_CONTROL_FREQUENCY_ID}/runs")
def mx_y_optimal_control_frequency_runs(
    limit: int = 50,
    offset: int = 0,
    query: CompactRunListQuery = Depends(compact_run_list_query),
):
    """新格式运行列表；旧格式运行不进入专属历史。"""
    value = _mx_y_optimal_control_frequency_runs(limit, offset)
    compact = compact_run_list_response(
        MX_Y_OPTIMAL_CONTROL_FREQUENCY_ID, value, query, limit=limit, offset=offset
    )
    return compact if compact is not None else value


@router.get(
    f"/api/experiments/{MX_Y_OPTIMAL_CONTROL_FREQUENCY_ID}/runs/{{run_id}}/summary",
    response_model=MxYOptimalControlFrequencyRunSummary,
)
def mx_y_optimal_control_frequency_run_summary(
    run_id: str,
    query: CompactSummaryQuery = Depends(compact_summary_query),
):
    """Mx Y 最优控制 RF 频率响应专属摘要端点。"""
    value = _build_mx_y_optimal_control_frequency_summary(
        MX_Y_OPTIMAL_CONTROL_FREQUENCY_ID,
        run_id,
    )
    compact = compact_run_summary_response(
        None, MX_Y_OPTIMAL_CONTROL_FREQUENCY_ID, run_id, value, query,
        runtime_services=runtime().workflow_session_services(),
    )
    return compact if compact is not None else value


@router.get(f"/api/experiments/{MX_Y_OPTIMAL_CONTROL_FREQUENCY_ID}/runs/{{run_id}}/charts/{{chart_id}}/export")
def mx_y_optimal_control_frequency_chart_export(run_id: str, chart_id: str, format: Literal["png", "pdf"]):
    rt = runtime()
    return chart_export(rt, MX_Y_OPTIMAL_CONTROL_FREQUENCY_ID, run_id, chart_id, format)


def _build_mx_y_optimal_control_frequency_summary(
    experiment_id: str,
    run_id: str,
) -> MxYOptimalControlFrequencyRunSummary:
    """只读取运行配置与已有分析结果，不重算采集数据。"""
    rt = runtime()
    validate_run_identifier(run_id)
    directory = run_dir(rt, experiment_id, run_id)
    config = rt.read_yaml(directory / "experiment_config.yaml")
    if not config:
        raise HTTPException(404, "运行配置不存在")
    analysis = rt.read_yaml(directory / "results" / "analysis.yaml") or {}
    parameters = config.get("parameters")
    if not isinstance(parameters, dict):
        parameters = {}
    try:
        parameters = migrate_history_parameters(
            MxYOptimalControlRFFrequencyResponseParams, parameters, config.get("schema_version", 1))
    except (KeyError, TypeError, ValueError) as exc:
        raise HTTPException(422, f"历史参数迁移失败：{exc}") from exc
    comparison = config.get("comparison")
    if not isinstance(comparison, dict):
        comparison = {}
    optimal = analysis.get("optimal_control")
    constant = analysis.get("constant_control")
    control_source = config.get("control_source")
    artifacts_dir = directory / "results"
    artifacts: dict[str, str] = {}
    try:
        if artifacts_dir.is_dir():
            artifacts = {
                item.name: f"/api/runs/{experiment_id}/{run_id}/artifacts/{item.name}"
                for item in artifacts_dir.iterdir()
                if is_existing_file(item) and item.suffix.lower() == ".png"
            }
    except OSError:
        artifacts = {}
    return MxYOptimalControlFrequencyRunSummary(
        run_id=run_id,
        timestamp=str(config.get("timestamp", "")),
        run_tag=str(parameters.get("RUN_TAG", "")),
        completion_status=str(config.get("completion_status", "unknown")),
        comparison_enabled=bool(comparison.get("enabled")),
        parameters=parameters,
        calibration=comparison,
        control_source=control_source if isinstance(control_source, dict) else {},
        optimal_response_metadata=optimal if isinstance(optimal, dict) else {},
        constant_response_metadata=constant if isinstance(constant, dict) else {},
        artifacts=artifacts,
        charts={key: WorkflowChart.model_validate(chart) for key, chart in load_run_charts(directory).items()},
    )


def _mx_y_optimal_control_frequency_runs(page_size: int, offset: int) -> dict[str, Any]:
    """按共用原始格式资格列出运行，尚未分析的分步采集同样可见。"""
    rt = runtime()
    definition = rt.experiment_or_404(MX_Y_OPTIMAL_CONTROL_FREQUENCY_ID)
    base = (data_root(rt.root()) / definition.data_type).resolve()
    runs: list[dict[str, Any]] = []
    if base.is_dir():
        for path in base.iterdir():
            if not path.is_dir():
                continue
            config = rt.read_yaml(path / "experiment_config.yaml")
            if config is None or mx_y_optimal_frequency_format.format_block_reason(config):
                continue
            comparison = config.get("comparison")
            runs.append(
                {
                    "run_id": path.name,
                    "timestamp": str(config.get("timestamp", "")),
                    "run_tag": str(config.get("parameters", {}).get("RUN_TAG", "")),
                    "completion_status": str(config.get("completion_status", "unknown")),
                    "comparison_enabled": bool(comparison.get("enabled")) if isinstance(comparison, dict) else False,
                }
            )
    runs.sort(key=lambda item: item["run_id"], reverse=True)
    return {
        "total": len(runs),
        "offset": offset,
        "limit": page_size,
        "runs": runs[offset:offset + page_size],
    }
