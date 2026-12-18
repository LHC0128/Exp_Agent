"""noise-spectrum-xy 三个变体的旧路由历史：运行列表、摘要与图表导出。"""

from __future__ import annotations

import json
from typing import Literal

from fastapi import Depends, HTTPException

from lab_workflows.common import data_root
from lab_workflows.experiment_modules.noise_spectrum_xy.models import NoiseSpectrumXYParams
from lab_workflows.experiment_modules.noise_spectrum_xy_known_noise.models import NoiseSpectrumXYKnownNoiseParams
from lab_workflows.experiment_modules.noise_spectrum_xy_probe_am.models import NoiseSpectrumXYProbeAMParams

from ..run_paths import NOISE_SPECTRUM_XY_KNOWN_NOISE_ID, chart_export, run_dir
from ..workflow_history import (
    CompactSummaryQuery, CompactRunListQuery, compact_run_list_response,
    compact_run_summary_response, compact_summary_query, compact_run_list_query,
    load_run_charts, migrate_history_parameters,
)
from ._shared import router, runtime

NOISE_SPECTRUM_XY_ID = "noise-spectrum-xy"
NOISE_SPECTRUM_XY_PROBE_AM_ID = "noise-spectrum-xy-uncontrolled-probe-am"


@router.get(f"/api/experiments/{NOISE_SPECTRUM_XY_ID}/runs")
def noise_spectrum_xy_runs(
    limit: int = 50,
    offset: int = 0,
    query: CompactRunListQuery = Depends(compact_run_list_query),
):
    rt = runtime()
    base = data_root(rt.root()) / rt.experiment_or_404(NOISE_SPECTRUM_XY_ID).data_type
    items = []
    for path in base.glob("*/experiment_config.yaml"):
        config = rt.read_yaml(path)
        if not config or config.get("experiment_id") != NOISE_SPECTRUM_XY_ID:
            continue
        parameters = config.get("parameters", {})
        items.append({
            "run_id": path.parent.name,
            "timestamp": str(config.get("timestamp", path.parent.name)),
            "run_tag": str(parameters.get("RUN_TAG", "")),
            "completion_status": str(config.get("completion_status", "completed")),
        })
    items.sort(key=lambda item: item["run_id"], reverse=True)
    limit, offset = max(1, min(limit, 200)), max(0, offset)
    value = {"total": len(items), "limit": limit, "offset": offset, "runs": items[offset:offset + limit]}
    compact = compact_run_list_response(NOISE_SPECTRUM_XY_ID, value, query, limit=limit, offset=offset)
    return compact if compact is not None else value


@router.get(f"/api/experiments/{NOISE_SPECTRUM_XY_ID}/runs/{{run_id}}/charts/{{chart_id}}/export")
def noise_spectrum_xy_chart_export(run_id: str, chart_id: str, format: Literal["png", "pdf"]):
    rt = runtime()
    return chart_export(rt, NOISE_SPECTRUM_XY_ID, run_id, chart_id, format)


@router.get(f"/api/experiments/{NOISE_SPECTRUM_XY_ID}/runs/{{run_id}}/summary")
def noise_spectrum_xy_summary(
    run_id: str,
    query: CompactSummaryQuery = Depends(compact_summary_query),
):
    rt = runtime()
    directory = run_dir(rt, NOISE_SPECTRUM_XY_ID, run_id)
    config = rt.read_yaml(directory / "experiment_config.yaml")
    if not config or config.get("experiment_id") != NOISE_SPECTRUM_XY_ID:
        raise HTTPException(404, "不是 XY 控制噪声谱运行")
    parameters = config.get("parameters")
    if not isinstance(parameters, dict):
        raise HTTPException(409, "运行配置缺少参数快照")
    try:
        parameters = migrate_history_parameters(
            NoiseSpectrumXYParams, parameters, config.get("schema_version", 1))
    except (KeyError, TypeError, ValueError) as exc:
        raise HTTPException(422, f"历史参数迁移失败：{exc}") from exc
    results = directory / "results"
    artifacts = {
        path.name: f"/api/runs/{NOISE_SPECTRUM_XY_ID}/{run_id}/artifacts/{path.name}?v={path.stat().st_mtime_ns}"
        for path in results.glob("*") if path.is_file()
    }
    analysis_status = config.get("analysis_status")
    quality = {}
    quality_path = results / "analysis_summary.json"
    if quality_path.is_file():
        try:
            quality = json.loads(quality_path.read_text(encoding="utf-8"))
            if not isinstance(quality, dict):
                raise ValueError("分析摘要必须是对象")
        except (OSError, ValueError):
            quality = {"status": "failed", "error": "分析摘要不可读，请重新分析"}
        analysis_status = quality.get("status", "failed")
    if not analysis_status:
        analysis_status = "completed" if "noise_spectra.npz" in artifacts else "not_started"
    value = {
        "run_id": run_id,
        "timestamp": str(config.get("timestamp", run_id)),
        "run_tag": str(parameters.get("RUN_TAG", "")),
        "completion_status": str(config.get("completion_status", "completed")),
        "analysis_status": str(analysis_status),
        "analysis_error": str(quality.get("error", "") if quality else config.get("analysis_error", "")),
        "analysis_quality": quality,
        "parameters": parameters,
        "artifacts": artifacts,
        "charts": load_run_charts(directory),
    }
    compact = compact_run_summary_response(
        None, NOISE_SPECTRUM_XY_ID, run_id, value, query,
        runtime_services=rt.workflow_session_services(),
    )
    return compact if compact is not None else value


@router.get(f"/api/experiments/{NOISE_SPECTRUM_XY_KNOWN_NOISE_ID}/runs")
def noise_spectrum_xy_known_noise_runs(
    limit: int = 50,
    offset: int = 0,
    query: CompactRunListQuery = Depends(compact_run_list_query),
):
    value = _noise_spectrum_injection_runs(NOISE_SPECTRUM_XY_KNOWN_NOISE_ID, limit, offset)
    compact = compact_run_list_response(
        NOISE_SPECTRUM_XY_KNOWN_NOISE_ID, value, query,
        limit=max(1, min(limit, 200)), offset=max(0, offset),
    )
    return compact if compact is not None else value


@router.get(f"/api/experiments/{NOISE_SPECTRUM_XY_PROBE_AM_ID}/runs")
def noise_spectrum_xy_probe_am_runs(
    limit: int = 50,
    offset: int = 0,
    query: CompactRunListQuery = Depends(compact_run_list_query),
):
    value = _noise_spectrum_injection_runs(NOISE_SPECTRUM_XY_PROBE_AM_ID, limit, offset)
    compact = compact_run_list_response(
        NOISE_SPECTRUM_XY_PROBE_AM_ID, value, query,
        limit=max(1, min(limit, 200)), offset=max(0, offset),
    )
    return compact if compact is not None else value


def _noise_spectrum_injection_runs(experiment_id: str, limit: int, offset: int):
    rt = runtime()
    base = data_root(rt.root()) / rt.experiment_or_404(experiment_id).data_type
    items = []
    for path in base.glob("*/experiment_config.yaml"):
        config = rt.read_yaml(path)
        if not config or config.get("experiment_id") != experiment_id:
            continue
        parameters = config.get("parameters", {})
        items.append({
            "run_id": path.parent.name,
            "timestamp": str(config.get("timestamp", path.parent.name)),
            "run_tag": str(parameters.get("RUN_TAG", "")),
            "completion_status": str(config.get("completion_status", "completed")),
        })
    items.sort(key=lambda item: item["run_id"], reverse=True)
    limit, offset = max(1, min(limit, 200)), max(0, offset)
    return {"total": len(items), "limit": limit, "offset": offset, "runs": items[offset:offset + limit]}


@router.get(f"/api/experiments/{NOISE_SPECTRUM_XY_KNOWN_NOISE_ID}/runs/{{run_id}}/summary")
def noise_spectrum_xy_known_noise_summary(
    run_id: str,
    query: CompactSummaryQuery = Depends(compact_summary_query),
):
    value = _noise_spectrum_injection_summary(NOISE_SPECTRUM_XY_KNOWN_NOISE_ID, run_id)
    compact = compact_run_summary_response(
        None, NOISE_SPECTRUM_XY_KNOWN_NOISE_ID, run_id, value, query,
        runtime_services=runtime().workflow_session_services(),
    )
    return compact if compact is not None else value


@router.get(f"/api/experiments/{NOISE_SPECTRUM_XY_PROBE_AM_ID}/runs/{{run_id}}/summary")
def noise_spectrum_xy_probe_am_summary(
    run_id: str,
    query: CompactSummaryQuery = Depends(compact_summary_query),
):
    value = _noise_spectrum_injection_summary(NOISE_SPECTRUM_XY_PROBE_AM_ID, run_id)
    compact = compact_run_summary_response(
        None, NOISE_SPECTRUM_XY_PROBE_AM_ID, run_id, value, query,
        runtime_services=runtime().workflow_session_services(),
    )
    return compact if compact is not None else value


@router.get(f"/api/experiments/{NOISE_SPECTRUM_XY_KNOWN_NOISE_ID}/runs/{{run_id}}/charts/{{chart_id}}/export")
def noise_spectrum_xy_known_noise_chart_export(run_id: str, chart_id: str, format: Literal["png", "pdf"]):
    rt = runtime()
    return chart_export(rt, NOISE_SPECTRUM_XY_KNOWN_NOISE_ID, run_id, chart_id, format)


@router.get(f"/api/experiments/{NOISE_SPECTRUM_XY_PROBE_AM_ID}/runs/{{run_id}}/charts/{{chart_id}}/export")
def noise_spectrum_xy_probe_am_chart_export(run_id: str, chart_id: str, format: Literal["png", "pdf"]):
    rt = runtime()
    return chart_export(rt, NOISE_SPECTRUM_XY_PROBE_AM_ID, run_id, chart_id, format)


def _noise_spectrum_injection_summary(experiment_id: str, run_id: str):
    rt = runtime()
    directory = run_dir(rt, experiment_id, run_id)
    config = rt.read_yaml(directory / "experiment_config.yaml")
    if not config or config.get("experiment_id") != experiment_id:
        raise HTTPException(404, "运行目录与 XY 噪声实验 ID 不匹配")
    parameters = config.get("parameters")
    if not isinstance(parameters, dict):
        raise HTTPException(409, "运行配置缺少参数快照")
    params_type = (NoiseSpectrumXYKnownNoiseParams
                   if experiment_id == NOISE_SPECTRUM_XY_KNOWN_NOISE_ID else NoiseSpectrumXYProbeAMParams)
    try:
        parameters = migrate_history_parameters(
            params_type, parameters, config.get("schema_version", 1))
    except (KeyError, TypeError, ValueError) as exc:
        raise HTTPException(422, f"历史参数迁移失败：{exc}") from exc
    results = directory / "results"
    artifacts = {
        path.name: f"/api/runs/{experiment_id}/{run_id}/artifacts/{path.name}?v={path.stat().st_mtime_ns}"
        for path in results.glob("*") if path.is_file()
    }
    analysis_status = config.get("analysis_status")
    quality = {}
    quality_path = results / "analysis_summary.json"
    if quality_path.is_file():
        try:
            quality = json.loads(quality_path.read_text(encoding="utf-8"))
            if not isinstance(quality, dict):
                raise ValueError("分析摘要必须是对象")
        except (OSError, ValueError):
            quality = {"status": "failed", "error": "分析摘要不可读，请重新分析"}
        analysis_status = quality.get("status", "failed")
    if not analysis_status:
        analysis_status = "completed" if "noise_spectra.npz" in artifacts else "not_started"
    return {
        "run_id": run_id,
        "timestamp": str(config.get("timestamp", run_id)),
        "run_tag": str(parameters.get("RUN_TAG", "")),
        "completion_status": str(config.get("completion_status", "completed")),
        "analysis_status": str(analysis_status),
        "analysis_error": str(quality.get("error", "") if quality else config.get("analysis_error", "")),
        "analysis_quality": quality,
        "parameters": parameters,
        "artifacts": artifacts,
        "charts": load_run_charts(directory),
    }
