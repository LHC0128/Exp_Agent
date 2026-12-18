"""RF DirectAW 与已知噪声实验的新格式历史、对比与结果下载接口。

从 main.py 拆出后路径、响应模型、任务 kind 与错误语义不变。依赖由
create_router(runtime) 注入，与 runs_api 共用同一 Runtime。
"""

from __future__ import annotations

from pathlib import Path
from typing import Literal
from urllib.parse import quote

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import FileResponse

from lab_workflows.common import data_root
from lab_workflows.experiment_modules.rf_sensitivity_direct_aw.run_format import (
    COMPARISON_FILES as RF_DIRECT_AW_COMPARISON_FILES,
    EXPERIMENT_ID as RF_DIRECT_AW_ID,
    is_new_run as is_rf_direct_aw_run,
    normalize_comparison_runs,
)
from lab_workflows.experiment_modules.rf_sensitivity_direct_aw import run_format as rf_aw_format
from lab_workflows.experiment_modules.rf_sensitivity_aw_known_noise import run_format as rf_known_noise_format
from lab_workflows.experiment_modules.rf_sensitivity_aw_known_noise.models import RFSensitivityKnownNoiseParams
from lab_workflows.experiment_modules.rf_sensitivity_direct_aw.models import RFSensitivityDirectAWParams

from .run_management import checked_run_path, read_starred, rename_directory, save_starred, split_run_name
from .run_paths import (
    RF_RUN_FORMATS,
    Runtime,
    assert_run_idle,
    chart_export,
    run_dir,
    validate_run_identifier,
)
from .schemas import (
    RFDirectAWCompareBody,
    RFDirectAWRunItem,
    RFDirectAWRunRenameBody,
    RFDirectAWRunStarBody,
    RFDirectAWRunsResponse,
    RFDirectAWRunSummary,
)
from .workflow_history import (
    CompactRunListQuery, CompactSummaryQuery, compact_run_list_query, compact_run_list_response,
    compact_run_summary_response, compact_summary_query,
    load_run_charts, migrate_history_parameters,
)

_runtime: Runtime | None = None
router = APIRouter()


def create_router(runtime: Runtime) -> APIRouter:
    """注入 main 依赖并返回路由。"""
    global _runtime
    _runtime = runtime
    return router


def runtime() -> Runtime:
    if _runtime is None:
        raise RuntimeError("rf_aw_extra_api 未注入依赖，先调用 create_router(runtime)")
    return _runtime


def _rf_direct_aw_run_item(run_id: str, config: dict, directory: Path, *, identity=rf_aw_format) -> dict:
    reason = identity.comparison_block_reason(directory, config)
    return {
        "run_id": run_id,
        "name": split_run_name(run_id)[1],
        "starred": read_starred(directory) if identity is rf_aw_format else False,
        "timestamp": str(config.get("started_at", config.get("timestamp", ""))),
        "run_tag": str(config.get("run_tag", "")),
        "completion_status": str(config.get("completion_status", "unknown")),
        "phase_calibration_status": str(config.get("phase_calibration_status", "not_started")),
        "analysis_status": str(config.get("analysis_status", "not_started")),
        "can_compare": not reason,
        "comparison_block_reason": reason,
    }


@router.get(f"/api/experiments/{RF_DIRECT_AW_ID}/runs", response_model=RFDirectAWRunsResponse)
def rf_direct_aw_runs(
    limit: int = 50,
    offset: int = 0,
    starred_only: bool = False,
    query: CompactRunListQuery = Depends(compact_run_list_query),
):
    rt = runtime()
    value = _rf_aw_runs(rt, RF_DIRECT_AW_ID, limit, offset, starred_only=starred_only)
    compact = compact_run_list_response(
        RF_DIRECT_AW_ID, value, query, limit=max(1, min(limit, 200)), offset=max(0, offset),
        parameters_of=lambda run_id: _rf_aw_summary(rt, RF_DIRECT_AW_ID, run_id)["parameters"],
    )
    return compact if compact is not None else value


def _rf_aw_runs(rt: Runtime, experiment_id, limit, offset, *, starred_only=False):
    identity = RF_RUN_FORMATS[experiment_id]
    base = (data_root(rt.root()) / rt.experiment_or_404(experiment_id).data_type).resolve()
    items = []
    for path in base.glob("*/experiment_config.yaml"):
        directory = path.parent.resolve()
        if directory.parent != base:
            continue
        config = rt.read_yaml(path)
        if config is not None and identity.is_new_run(config):
            item = _rf_direct_aw_run_item(path.parent.name, config, directory, identity=identity)
            if not starred_only or item["starred"]:
                items.append(item)
    items.sort(key=lambda item: item["timestamp"], reverse=True)
    limit, offset = max(1, min(limit, 200)), max(0, offset)
    return {"runs": items[offset:offset + limit], "total": len(items), "limit": limit, "offset": offset}


def _manageable_rf_run(rt: Runtime, run_id: str, *, recursive=False):
    directory = checked_run_path(rt.root(), rf_aw_format.DATA_TYPE, run_id, recursive=recursive)
    config = rt.read_yaml(directory / "experiment_config.yaml")
    if config is None or not is_rf_direct_aw_run(config):
        raise HTTPException(404, "不是 RF 灵敏度 DirectAW 新格式运行")
    return directory, config


@router.post(f"/api/experiments/{RF_DIRECT_AW_ID}/runs/{{run_id}}/rename", response_model=RFDirectAWRunItem)
def rename_rf_direct_aw_run(run_id: str, body: RFDirectAWRunRenameBody):
    rt = runtime()
    rt.assert_not_dev_backend("改名")
    with rt.manager().jobs_lock:
        assert_run_idle(rt, rt.experiment_or_404(RF_DIRECT_AW_ID), run_id)
        directory, config = _manageable_rf_run(rt, run_id, recursive=True)
        target = rename_directory(directory, body.name, config)
        return _rf_direct_aw_run_item(target.name, config, target)


@router.put(f"/api/experiments/{RF_DIRECT_AW_ID}/runs/{{run_id}}/star", response_model=RFDirectAWRunItem)
def star_rf_direct_aw_run(run_id: str, body: RFDirectAWRunStarBody):
    rt = runtime()
    with rt.manager().jobs_lock:
        directory, config = _manageable_rf_run(rt, run_id)
        save_starred(directory, body.starred)
        return _rf_direct_aw_run_item(run_id, config, directory)


@router.get(f"/api/experiments/{RF_DIRECT_AW_ID}/runs/{{run_id}}/summary", response_model=RFDirectAWRunSummary)
def rf_direct_aw_summary(
    run_id: str,
    query: CompactSummaryQuery = Depends(compact_summary_query),
):
    value = _rf_aw_summary(runtime(), RF_DIRECT_AW_ID, run_id)
    compact = compact_run_summary_response(
        None, RF_DIRECT_AW_ID, run_id, value, query,
        runtime_services=runtime().workflow_session_services(),
    )
    return compact if compact is not None else value


@router.get(f"/api/experiments/{RF_DIRECT_AW_ID}/runs/{{run_id}}/charts/{{chart_id}}/export")
def rf_direct_aw_chart_export(run_id: str, chart_id: str, format: Literal["png", "pdf"]):
    return chart_export(runtime(), RF_DIRECT_AW_ID, run_id, chart_id, format)


def _rf_aw_summary(rt: Runtime, experiment_id, run_id):
    identity = RF_RUN_FORMATS[experiment_id]
    validate_run_identifier(run_id)
    directory = run_dir(rt, experiment_id, run_id)
    config = rt.read_yaml(directory / "experiment_config.yaml")
    if config is None or not identity.is_new_run(config):
        raise HTTPException(404, "不是 RF 灵敏度 DirectAW 新格式运行")
    reason = identity.analysis_block_reason(config)
    results = directory / "results"
    safe_results = directory in results.resolve().parents
    analysis = rt.read_yaml(results / "analysis.yaml") if not reason and safe_results else None
    artifacts = {
        path.name: f"/api/runs/{experiment_id}/{quote(run_id, safe='')}/artifacts/{quote(path.name, safe='')}?v={path.stat().st_mtime_ns}"
        for path in results.glob("*") if path.is_file() and not reason and safe_results and results.resolve() in path.resolve().parents
    }
    controls = (analysis or {}).get("controls", {})
    if experiment_id in (RF_DIRECT_AW_ID, rf_known_noise_format.EXPERIMENT_ID) and isinstance(controls, dict):
        for version in controls:
            if not isinstance(version, str) or "\x00" in version:
                continue
            try:
                validate_run_identifier(version)
            except HTTPException:
                continue
            for name in ("full_analysis.png", "full_analysis.pdf", "noise_psd.png", "noise_psd.pdf",
                         "response_curve.png", "response_curve.pdf", "sensitivity.png", "sensitivity.pdf",
                         "psd_avg.npz", "response_fit.npz", "sensitivity.npz", "noise_rejection_summary.json", "noise_record_quality.csv"):
                path = (directory / "controls" / version / "results" / name).resolve()
                if directory not in path.parents or not path.is_file():
                    continue
                artifacts[f"controls/{version}/{name}"] = (
                    f"/api/experiments/{experiment_id}/runs/{quote(run_id, safe='')}/controls/"
                    f"{quote(version, safe='')}/artifacts/{name}?v={path.stat().st_mtime_ns}")
    raw_parameters = config.get("parameters")
    if not isinstance(raw_parameters, dict):
        raise HTTPException(422, "运行参数快照必须为映射")
    params_types = {
        RF_DIRECT_AW_ID: RFSensitivityDirectAWParams,
        rf_known_noise_format.EXPERIMENT_ID: RFSensitivityKnownNoiseParams,
    }
    try:
        parameters = migrate_history_parameters(
            params_types.get(experiment_id), raw_parameters, config.get("schema_version", 1))
    except (KeyError, TypeError, ValueError) as exc:
        raise HTTPException(422, f"历史参数迁移失败：{exc}") from exc
    return {
        **_rf_direct_aw_run_item(run_id, config, directory, identity=identity),
        "parameters": parameters, "parameter_migrations": sorted(set(parameters) - set(raw_parameters)),
        "signal_chain": config.get("signal_chain", identity.SIGNAL_CHAIN), "can_analyze": not reason,
        "analysis_block_reason": reason,
        "failure_reason": config.get("failure_reason") or "",
        "analysis_error": config.get("analysis_error") or "",
        "analysis": analysis,
        "xy_phase_calibration": config.get("xy_phase_calibration", {}),
        "safety_shutdown": config.get("safety_shutdown", {}),
        "actual_rates": config.get("actual_rates", {}),
        "hf2_response_snapshot": config.get("hf2_response_snapshot", {}),
        "hf2_noise_snapshot": config.get("hf2_noise_snapshot", {}),
        "hf2_calibration_snapshot": config.get("hf2_calibration_snapshot", {}),
        "stage_frequencies": config.get("stage_frequencies", {}),
        "response_component": identity.RESPONSE_COMPONENT, "noise_component": "X",
        "temperature_control": config.get("temperature_control"),
        "artifacts": artifacts,
        "charts": load_run_charts(directory),
    }


@router.get("/api/experiments/rf-sensitivity-aw/runs/{run_id}/controls/{version}/artifacts/{name}")
def rf_direct_aw_control_artifact(run_id: str, version: str, name: str):
    return _rf_aw_control_artifact(runtime(), RF_DIRECT_AW_ID, run_id, version, name)


@router.get("/api/experiments/rf-sensitivity-aw-known-noise/runs/{run_id}/controls/{version}/artifacts/{name}")
def rf_known_noise_control_artifact(run_id: str, version: str, name: str):
    return _rf_aw_control_artifact(runtime(), rf_known_noise_format.EXPERIMENT_ID, run_id, version, name)


def _rf_aw_control_artifact(rt: Runtime, experiment_id: str, run_id: str, version: str, name: str):
    validate_run_identifier(version)
    if f"controls/{version}/{name}" not in _rf_aw_summary(rt, experiment_id, run_id)["artifacts"]:
        raise HTTPException(404, "控制版本结果文件不存在")
    directory = run_dir(rt, experiment_id, run_id)
    path = (directory / "controls" / version / "results" / name).resolve()
    if directory not in path.parents or not path.is_file():
        raise HTTPException(404, "控制版本结果必须位于运行目录内")
    return FileResponse(path)


def _rf_direct_aw_comparison_dir(comparison_id: str, *, experiment_id=RF_DIRECT_AW_ID) -> Path:
    rt = runtime()
    if len(comparison_id) != 32 or any(c not in "0123456789abcdef" for c in comparison_id):
        raise HTTPException(400, "对比 ID 无效")
    base = (rt.root() / "results" / experiment_id / "comparisons").resolve()
    directory = (base / comparison_id).resolve()
    if rt.root().resolve() not in base.parents or directory.parent != base:
        raise HTTPException(400, "对比目录超出允许范围")
    return directory


@router.post(f"/api/experiments/{RF_DIRECT_AW_ID}/compare")
def rf_direct_aw_compare(body: RFDirectAWCompareBody):
    return _rf_aw_compare(RF_DIRECT_AW_ID, body)


def _rf_aw_compare(experiment_id, body):
    rt = runtime()
    manager = rt.manager()
    identity = RF_RUN_FORMATS[experiment_id]
    try:
        entries = normalize_comparison_runs([item.model_dump() for item in body.runs])
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    with manager.jobs_lock:
        if manager.has_active_kind(identity.COMPARISON_JOB_KIND):
            raise rt.conflict("对比任务正在执行", "comparison_running")
        for item in entries:
            validate_run_identifier(item["run_id"])
            directory = run_dir(rt, experiment_id, item["run_id"])
            reason = identity.comparison_block_reason(directory, rt.read_yaml(directory / "experiment_config.yaml"))
            if reason:
                raise HTTPException(400, f"{item['run_id']}：{reason}")
            if manager.has_active_kind(f"analysis:{experiment_id}:{item['run_id']}"):
                raise rt.conflict("所选运行正在重新分析，请稍后对比", "run_busy")
            item["run_dir"] = str(directory)

        def execute(current):
            output = _rf_direct_aw_comparison_dir(current.id, experiment_id=experiment_id)
            runner = rt.comparison_runner()
            result = runner(entries, output,
                progress=lambda event: manager.event(current, event), cancellation=current.cancellation)
            return {**result, "comparison_id": current.id, "run_dir": str(output), "artifacts": {
                name: f"/api/experiments/{experiment_id}/comparisons/{current.id}/artifacts/{name}"
                for name in identity.COMPARISON_FILES
            }}

        return manager.create(identity.COMPARISON_JOB_KIND, execute, hardware_required=False).public()


@router.get(f"/api/experiments/{RF_DIRECT_AW_ID}/comparisons/{{comparison_id}}/artifacts/{{name}}")
def rf_direct_aw_comparison_artifact(comparison_id: str, name: str):
    return _rf_aw_comparison_artifact(RF_DIRECT_AW_ID, comparison_id, name)


def _rf_aw_comparison_artifact(experiment_id, comparison_id, name):
    directory = _rf_direct_aw_comparison_dir(comparison_id, experiment_id=experiment_id)
    manifest = directory / "comparison.json"
    if name not in RF_DIRECT_AW_COMPARISON_FILES or not manifest.is_file() or manifest.resolve().parent != directory:
        raise HTTPException(404, "对比结果尚未完整生成")
    path = (directory / name).resolve()
    if path.parent != directory or not path.is_file():
        raise HTTPException(404, "对比文件不存在")
    return FileResponse(path)


@router.get("/api/experiments/rf-sensitivity-aw-known-noise/runs", response_model=RFDirectAWRunsResponse)
def rf_known_noise_runs(
    limit: int = 50,
    offset: int = 0,
    query: CompactRunListQuery = Depends(compact_run_list_query),
):
    experiment_id = rf_known_noise_format.EXPERIMENT_ID
    rt = runtime()
    value = _rf_aw_runs(rt, experiment_id, limit, offset)
    compact = compact_run_list_response(
        experiment_id, value, query, limit=max(1, min(limit, 200)), offset=max(0, offset),
        parameters_of=lambda run_id: _rf_aw_summary(rt, experiment_id, run_id)["parameters"],
    )
    return compact if compact is not None else value


@router.get("/api/experiments/rf-sensitivity-aw-known-noise/runs/{run_id}/summary", response_model=RFDirectAWRunSummary)
def rf_known_noise_summary(
    run_id: str,
    query: CompactSummaryQuery = Depends(compact_summary_query),
):
    experiment_id = rf_known_noise_format.EXPERIMENT_ID
    value = _rf_aw_summary(runtime(), experiment_id, run_id)
    compact = compact_run_summary_response(
        None, experiment_id, run_id, value, query,
        runtime_services=runtime().workflow_session_services(),
    )
    return compact if compact is not None else value


@router.get("/api/experiments/rf-sensitivity-aw-known-noise/runs/{run_id}/charts/{chart_id}/export")
def rf_known_noise_chart_export(run_id: str, chart_id: str, format: Literal["png", "pdf"]):
    return chart_export(runtime(), rf_known_noise_format.EXPERIMENT_ID, run_id, chart_id, format)
