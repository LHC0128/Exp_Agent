"""detection-chain-frequency-response 的旧路由历史：运行列表与摘要。"""

from __future__ import annotations

from fastapi import Depends, HTTPException

from lab_workflows.common import data_root
from lab_workflows.experiment_modules.detection_chain_frequency_response.models import DetectionChainFrequencyResponseParams

from ..run_paths import run_dir
from ..workflow_history import (
    CompactSummaryQuery, CompactRunListQuery, compact_run_list_response,
    compact_run_summary_response, compact_summary_query, compact_run_list_query,
    migrate_history_parameters,
)
from ._shared import router, runtime

DETECTION_CHAIN_FREQUENCY_ID = "detection-chain-frequency-response"


@router.get(f"/api/experiments/{DETECTION_CHAIN_FREQUENCY_ID}/runs")
def detection_chain_frequency_runs(
    limit: int = 50,
    offset: int = 0,
    query: CompactRunListQuery = Depends(compact_run_list_query),
):
    rt = runtime()
    base = data_root(rt.root()) / rt.experiment_or_404(DETECTION_CHAIN_FREQUENCY_ID).data_type
    items = []
    for path in base.glob("*/experiment_config.yaml"):
        config = rt.read_yaml(path)
        if not config or config.get("experiment_id") != DETECTION_CHAIN_FREQUENCY_ID:
            continue
        items.append({
            "run_id": path.parent.name,
            "timestamp": str(config.get("started_at", "")),
            "run_tag": str(config.get("run_tag", "")),
            "completion_status": str(config.get("completion_status", "unknown")),
        })
    items.sort(key=lambda item: item["timestamp"], reverse=True)
    limit, offset = max(1, min(limit, 200)), max(0, offset)
    value = {"total": len(items), "limit": limit, "offset": offset, "runs": items[offset:offset + limit]}
    compact = compact_run_list_response(
        DETECTION_CHAIN_FREQUENCY_ID, value, query, limit=limit, offset=offset
    )
    return compact if compact is not None else value


@router.get(f"/api/experiments/{DETECTION_CHAIN_FREQUENCY_ID}/runs/{{run_id}}/summary")
def detection_chain_frequency_summary(
    run_id: str,
    query: CompactSummaryQuery = Depends(compact_summary_query),
):
    rt = runtime()
    directory = run_dir(rt, DETECTION_CHAIN_FREQUENCY_ID, run_id)
    config = rt.read_yaml(directory / "experiment_config.yaml") or {}
    if config.get("experiment_id") != DETECTION_CHAIN_FREQUENCY_ID:
        raise HTTPException(404, "不是探测链路频率响应标定运行")
    results = directory / "results"
    parameters = config.get("parameters") if isinstance(config.get("parameters"), dict) else {}
    try:
        parameters = migrate_history_parameters(
            DetectionChainFrequencyResponseParams, parameters, config.get("schema_version", 1))
    except (KeyError, TypeError, ValueError) as exc:
        raise HTTPException(422, f"历史参数迁移失败：{exc}") from exc
    value = {
        "run_id": run_id,
        "timestamp": str(config.get("started_at", "")),
        "run_tag": str(config.get("run_tag", "")),
        "completion_status": str(config.get("completion_status", "unknown")),
        "parameters": parameters,
        "analysis_status": config.get("analysis_status", "not_started"),
        "failure_reason": config.get("failure_reason") or "",
        "analysis_error": config.get("analysis_error") or "",
        "temperature_control": config.get("temperature_control") if isinstance(config.get("temperature_control"), dict) else None,
        "artifacts": {
            path.name: f"/api/runs/{DETECTION_CHAIN_FREQUENCY_ID}/{run_id}/artifacts/{path.name}?v={path.stat().st_mtime_ns}"
            for path in results.glob("*") if path.is_file()
        },
    }
    compact = compact_run_summary_response(
        None, DETECTION_CHAIN_FREQUENCY_ID, run_id, value, query,
        runtime_services=rt.workflow_session_services(),
    )
    return compact if compact is not None else value
