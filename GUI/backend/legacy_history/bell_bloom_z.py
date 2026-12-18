"""bell-bloom-z-field-calibration 的旧路由历史：运行列表、摘要与图表导出。"""

from __future__ import annotations

import json
from typing import Literal

from fastapi import Depends, HTTPException

from lab_workflows.common import data_root
from lab_workflows.experiment_modules.bell_bloom_z_field_calibration.models import BellBloomZFieldCalibrationParams

from ..run_paths import chart_export, run_dir
from ..workflow_history import (
    CompactSummaryQuery, CompactRunListQuery, compact_run_list_response,
    compact_run_summary_response, compact_summary_query, compact_run_list_query,
    load_run_charts, migrate_history_parameters,
)
from ._shared import router, runtime

BELL_BLOOM_Z_ID = "bell-bloom-z-field-calibration"


@router.get(f"/api/experiments/{BELL_BLOOM_Z_ID}/runs")
def bell_bloom_z_runs(
    limit: int = 50,
    offset: int = 0,
    query: CompactRunListQuery = Depends(compact_run_list_query),
):
    rt = runtime()
    base = data_root(rt.root()) / rt.experiment_or_404(BELL_BLOOM_Z_ID).data_type
    items = []
    for path in base.glob("*/experiment_config.yaml"):
        config = rt.read_yaml(path) or {}
        if config.get("experiment_id") == BELL_BLOOM_Z_ID and {"started_at", "run_tag", "completion_status"} <= config.keys():
            items.append({"run_id": path.parent.name, "timestamp": config["started_at"],
                          "run_tag": config["run_tag"], "completion_status": config["completion_status"]})
    items.sort(key=lambda item: item["timestamp"], reverse=True)
    limit, offset = max(1, min(limit, 200)), max(0, offset)
    value = {"total": len(items), "limit": limit, "offset": offset, "runs": items[offset:offset + limit]}
    compact = compact_run_list_response(BELL_BLOOM_Z_ID, value, query, limit=limit, offset=offset)
    return compact if compact is not None else value


@router.get(f"/api/experiments/{BELL_BLOOM_Z_ID}/runs/{{run_id}}/charts/{{chart_id}}/export")
def bell_bloom_z_chart_export(run_id: str, chart_id: str, format: Literal["png", "pdf"]):
    rt = runtime()
    return chart_export(rt, BELL_BLOOM_Z_ID, run_id, chart_id, format)


@router.get(f"/api/experiments/{BELL_BLOOM_Z_ID}/runs/{{run_id}}/summary")
def bell_bloom_z_summary(
    run_id: str,
    query: CompactSummaryQuery = Depends(compact_summary_query),
):
    rt = runtime()
    directory = run_dir(rt, BELL_BLOOM_Z_ID, run_id)
    config = rt.read_yaml(directory / "experiment_config.yaml") or {}
    if config.get("experiment_id") != BELL_BLOOM_Z_ID:
        raise HTTPException(404, "不是 Bell Bloom Z 标定运行")
    if not {"started_at", "run_tag", "completion_status", "parameters"} <= config.keys():
        raise HTTPException(409, "运行配置正在更新，请刷新后重试")
    try:
        parameters = migrate_history_parameters(
            BellBloomZFieldCalibrationParams, config["parameters"], config.get("schema_version", 1))
    except (KeyError, TypeError, ValueError) as exc:
        raise HTTPException(422, f"历史参数迁移失败：{exc}") from exc
    analysis_path = directory / "results" / "analysis.yaml"
    analysis = rt.read_yaml(analysis_path) if analysis_path.is_file() else None
    # 拟合失败产生的 NaN 在 API 边界转换为 null，保留磁盘诊断原值。
    analysis = json.loads(json.dumps(analysis), parse_constant=lambda _: None)
    value = {
        "run_id": run_id, "timestamp": config["started_at"], "run_tag": config["run_tag"],
        "completion_status": config["completion_status"], "parameters": parameters,
        "analysis_status": config.get("analysis_status", "not_started"),
        "failure_reason": config.get("failure_reason", ""),
        "analysis_error": config.get("analysis_error", ""),
        "safety_shutdown": config.get("safety_shutdown", {}), "analysis": analysis,
        "artifacts": {path.name: f"/api/runs/{BELL_BLOOM_Z_ID}/{run_id}/artifacts/{path.name}?v={path.stat().st_mtime_ns}"
                      for path in (directory / "results").glob("*") if path.is_file()},
        "charts": load_run_charts(directory),
    }
    compact = compact_run_summary_response(
        None, BELL_BLOOM_Z_ID, run_id, value, query,
        runtime_services=rt.workflow_session_services(),
    )
    return compact if compact is not None else value
