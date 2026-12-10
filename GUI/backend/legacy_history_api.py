"""旧路由实验的只读运行历史、摘要与交互图导出接口。

这些实验的历史页仍由专属路由提供；从 main.py 拆出后路径、响应模型与错误语义不变。
依赖由 create_router(runtime) 注入，与 runs_api 共用同一 Runtime。
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Literal

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from lab_workflows.common import data_root
from lab_workflows.experiment_modules.mx_y_optimal_control_rf_frequency_response import run_format as mx_y_optimal_frequency_format

from .runs_api import (
    NOISE_SPECTRUM_XY_KNOWN_NOISE_ID,
    STATIC_SENSITIVITY_ID,
    Runtime,
    chart_export,
    is_existing_file,
    run_dir,
    validate_run_identifier,
)
from .workflow_history import WorkflowChart, load_run_charts

MX_Y_OPTIMAL_CONTROL_FREQUENCY_ID = "mx-y-optimal-control-rf-frequency-response"
NOISE_SPECTRUM_XY_ID = "noise-spectrum-xy"
NOISE_SPECTRUM_XY_PROBE_AM_ID = "noise-spectrum-xy-uncontrolled-probe-am"
BELL_BLOOM_Z_ID = "bell-bloom-z-field-calibration"
DETECTION_CHAIN_FREQUENCY_ID = "detection-chain-frequency-response"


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


_runtime: Runtime | None = None
router = APIRouter()


def create_router(runtime: Runtime) -> APIRouter:
    """注入 main 依赖并返回路由。"""
    global _runtime
    _runtime = runtime
    return router


def runtime() -> Runtime:
    if _runtime is None:
        raise RuntimeError("legacy_history_api 未注入依赖，先调用 create_router(runtime)")
    return _runtime


@router.get(f"/api/experiments/{MX_Y_OPTIMAL_CONTROL_FREQUENCY_ID}/runs")
def mx_y_optimal_control_frequency_runs(limit: int = 50, offset: int = 0):
    """新格式运行列表；旧格式运行不进入专属历史。"""
    return _mx_y_optimal_control_frequency_runs(limit, offset)


@router.get(
    f"/api/experiments/{MX_Y_OPTIMAL_CONTROL_FREQUENCY_ID}/runs/{{run_id}}/summary",
    response_model=MxYOptimalControlFrequencyRunSummary,
)
def mx_y_optimal_control_frequency_run_summary(run_id: str):
    """Mx Y 最优控制 RF 频率响应专属摘要端点。"""
    return _build_mx_y_optimal_control_frequency_summary(
        MX_Y_OPTIMAL_CONTROL_FREQUENCY_ID,
        run_id,
    )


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
    comparison = config.get("comparison")
    if not isinstance(comparison, dict):
        comparison = {}
    optimal = analysis.get("optimal_control")
    constant = analysis.get("constant_control")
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
        control_source=config.get("control_source") if isinstance(config.get("control_source"), dict) else {},
        optimal_response_metadata=optimal if isinstance(optimal, dict) else {},
        constant_response_metadata=constant if isinstance(constant, dict) else {},
        artifacts=artifacts,
        charts=load_run_charts(directory),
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
            if mx_y_optimal_frequency_format.format_block_reason(config):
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
    return StaticSensitivityRunSummary(
        run_id=run_id,
        timestamp=str(config.get("timestamp", "")),
        run_tag=str(config.get("run_tag", "")),
        completion_status=str(config.get("completion_status", "completed")),
        parameters=parameters if isinstance(parameters, dict) else {},
        analysis=analysis,
        artifacts=artifacts,
        charts=load_run_charts(directory),
    )


@router.get(f"/api/experiments/{STATIC_SENSITIVITY_ID}/runs")
def static_sensitivity_runs(limit: int = 50, offset: int = 0):
    return _static_sensitivity_runs(max(1, min(limit, 200)), max(0, offset))


@router.get(
    f"/api/experiments/{STATIC_SENSITIVITY_ID}/runs/{{run_id}}/summary",
    response_model=StaticSensitivityRunSummary,
)
def static_sensitivity_run_summary(run_id: str):
    return _build_static_sensitivity_summary(run_id)


@router.get(f"/api/experiments/{STATIC_SENSITIVITY_ID}/runs/{{run_id}}/charts/{{chart_id}}/export")
def static_sensitivity_chart_export(run_id: str, chart_id: str, format: Literal["png", "pdf"]):
    rt = runtime()
    return chart_export(rt, STATIC_SENSITIVITY_ID, run_id, chart_id, format)


@router.get(f"/api/experiments/{NOISE_SPECTRUM_XY_ID}/runs")
def noise_spectrum_xy_runs(limit: int = 50, offset: int = 0):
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
    return {"total": len(items), "limit": limit, "offset": offset, "runs": items[offset:offset + limit]}


@router.get(f"/api/experiments/{NOISE_SPECTRUM_XY_ID}/runs/{{run_id}}/charts/{{chart_id}}/export")
def noise_spectrum_xy_chart_export(run_id: str, chart_id: str, format: Literal["png", "pdf"]):
    rt = runtime()
    return chart_export(rt, NOISE_SPECTRUM_XY_ID, run_id, chart_id, format)


@router.get(f"/api/experiments/{NOISE_SPECTRUM_XY_ID}/runs/{{run_id}}/summary")
def noise_spectrum_xy_summary(run_id: str):
    rt = runtime()
    directory = run_dir(rt, NOISE_SPECTRUM_XY_ID, run_id)
    config = rt.read_yaml(directory / "experiment_config.yaml")
    if not config or config.get("experiment_id") != NOISE_SPECTRUM_XY_ID:
        raise HTTPException(404, "不是 XY 控制噪声谱运行")
    parameters = config.get("parameters")
    if not isinstance(parameters, dict):
        raise HTTPException(409, "运行配置缺少参数快照")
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


@router.get(f"/api/experiments/{NOISE_SPECTRUM_XY_KNOWN_NOISE_ID}/runs")
def noise_spectrum_xy_known_noise_runs(limit: int = 50, offset: int = 0):
    return _noise_spectrum_injection_runs(NOISE_SPECTRUM_XY_KNOWN_NOISE_ID, limit, offset)


@router.get(f"/api/experiments/{NOISE_SPECTRUM_XY_PROBE_AM_ID}/runs")
def noise_spectrum_xy_probe_am_runs(limit: int = 50, offset: int = 0):
    return _noise_spectrum_injection_runs(NOISE_SPECTRUM_XY_PROBE_AM_ID, limit, offset)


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
def noise_spectrum_xy_known_noise_summary(run_id: str):
    return _noise_spectrum_injection_summary(NOISE_SPECTRUM_XY_KNOWN_NOISE_ID, run_id)


@router.get(f"/api/experiments/{NOISE_SPECTRUM_XY_PROBE_AM_ID}/runs/{{run_id}}/summary")
def noise_spectrum_xy_probe_am_summary(run_id: str):
    return _noise_spectrum_injection_summary(NOISE_SPECTRUM_XY_PROBE_AM_ID, run_id)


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


@router.get(f"/api/experiments/{BELL_BLOOM_Z_ID}/runs")
def bell_bloom_z_runs(limit: int = 50, offset: int = 0):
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
    return {"total": len(items), "limit": limit, "offset": offset, "runs": items[offset:offset + limit]}


@router.get(f"/api/experiments/{BELL_BLOOM_Z_ID}/runs/{{run_id}}/charts/{{chart_id}}/export")
def bell_bloom_z_chart_export(run_id: str, chart_id: str, format: Literal["png", "pdf"]):
    rt = runtime()
    return chart_export(rt, BELL_BLOOM_Z_ID, run_id, chart_id, format)


@router.get(f"/api/experiments/{BELL_BLOOM_Z_ID}/runs/{{run_id}}/summary")
def bell_bloom_z_summary(run_id: str):
    rt = runtime()
    directory = run_dir(rt, BELL_BLOOM_Z_ID, run_id)
    config = rt.read_yaml(directory / "experiment_config.yaml") or {}
    if config.get("experiment_id") != BELL_BLOOM_Z_ID:
        raise HTTPException(404, "不是 Bell Bloom Z 标定运行")
    if not {"started_at", "run_tag", "completion_status", "parameters"} <= config.keys():
        raise HTTPException(409, "运行配置正在更新，请刷新后重试")
    analysis_path = directory / "results" / "analysis.yaml"
    analysis = rt.read_yaml(analysis_path) if analysis_path.is_file() else None
    # 拟合失败产生的 NaN 在 API 边界转换为 null，保留磁盘诊断原值。
    analysis = json.loads(json.dumps(analysis), parse_constant=lambda _: None)
    return {
        "run_id": run_id, "timestamp": config["started_at"], "run_tag": config["run_tag"],
        "completion_status": config["completion_status"], "parameters": config["parameters"],
        "analysis_status": config.get("analysis_status", "not_started"),
        "failure_reason": config.get("failure_reason", ""),
        "analysis_error": config.get("analysis_error", ""),
        "safety_shutdown": config.get("safety_shutdown", {}), "analysis": analysis,
        "artifacts": {path.name: f"/api/runs/{BELL_BLOOM_Z_ID}/{run_id}/artifacts/{path.name}?v={path.stat().st_mtime_ns}"
                      for path in (directory / "results").glob("*") if path.is_file()},
        "charts": load_run_charts(directory),
    }


@router.get(f"/api/experiments/{DETECTION_CHAIN_FREQUENCY_ID}/runs")
def detection_chain_frequency_runs(limit: int = 50, offset: int = 0):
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
    return {"total": len(items), "limit": limit, "offset": offset, "runs": items[offset:offset + limit]}


@router.get(f"/api/experiments/{DETECTION_CHAIN_FREQUENCY_ID}/runs/{{run_id}}/summary")
def detection_chain_frequency_summary(run_id: str):
    rt = runtime()
    directory = run_dir(rt, DETECTION_CHAIN_FREQUENCY_ID, run_id)
    config = rt.read_yaml(directory / "experiment_config.yaml") or {}
    if config.get("experiment_id") != DETECTION_CHAIN_FREQUENCY_ID:
        raise HTTPException(404, "不是探测链路频率响应标定运行")
    results = directory / "results"
    return {
        "run_id": run_id,
        "timestamp": str(config.get("started_at", "")),
        "run_tag": str(config.get("run_tag", "")),
        "completion_status": str(config.get("completion_status", "unknown")),
        "parameters": config.get("parameters") if isinstance(config.get("parameters"), dict) else {},
        "analysis_status": config.get("analysis_status", "not_started"),
        "failure_reason": config.get("failure_reason") or "",
        "analysis_error": config.get("analysis_error") or "",
        "temperature_control": config.get("temperature_control") if isinstance(config.get("temperature_control"), dict) else None,
        "artifacts": {
            path.name: f"/api/runs/{DETECTION_CHAIN_FREQUENCY_ID}/{run_id}/artifacts/{path.name}?v={path.stat().st_mtime_ns}"
            for path in results.glob("*") if path.is_file()
        },
    }
