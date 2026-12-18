"""运行管理接口：运行记录接线、目录删除、离线分析与结果文件。

运行目录访问辅助已拆到 run_paths。依赖由 create_router(runtime) 注入：Runtime
的每个字段在调用时读取 main 模块全局，测试对 main.* 的 monkeypatch 仍然生效。
"""

from __future__ import annotations

import shutil
from typing import Any

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, ValidationError

from lab_workflows.experiments import list_experiments
from lab_workflows.experiment_modules.noise_spectrum_xy import run_format as xy_format
from lab_workflows.experiment_modules.noise_spectrum_xy_known_noise.analysis import analysis_block_reason as known_noise_analysis_block_reason
from lab_workflows.experiment_modules.static_sensitivity.analysis import analysis_block_reason as static_analysis_block_reason
from lab_workflows.experiment_modules.static_sensitivity.run_format import format_block_reason as static_format_block_reason
from lab_workflows.wiring import (
    WiringCurrent,
    WiringFlatDocument,
    WiringObject,
    WiringPlan,
    WiringStorageError,
    read_wiring_revision,
)

from .file_responses import artifact_response
from .run_management import checked_run_path
from .run_paths import (
    NOISE_SPECTRUM_XY_KNOWN_NOISE_ID,
    RF_RUN_FORMATS,
    STATIC_SENSITIVITY_ID,
    Runtime,
    assert_run_identity,
    assert_run_idle,
    run_dir,
    validate_run_identifier,
)


class AnalysisBody(BaseModel):
    experiment_id: str


class RunWiringResponse(BaseModel):
    """运行时记录的接线快照；只读，不代表硬件实际状态。"""

    available: bool
    recorded_revision: str | None = None
    recorded_at: str | None = None
    objects: list[WiringObject] | None = None
    current: WiringCurrent | None = None
    targets: dict[str, WiringPlan] | None = None
    live_revision: str | None = None
    matches_live: bool | None = None
    current_error: str | None = None
    reason: str | None = None
    note: str


_runtime: Runtime | None = None
router = APIRouter()


def create_router(runtime: Runtime) -> APIRouter:
    """注入 main 依赖并返回路由。"""
    global _runtime
    _runtime = runtime
    return router


def runtime() -> Runtime:
    if _runtime is None:
        raise RuntimeError("runs_api 未注入依赖，先调用 create_router(runtime)")
    return _runtime


_RUN_WIRING_NOTE = "运行记录中的接线快照，不代表当时硬件实际状态或安全校验"
_OLD_RUN_WIRING_REASON = "该运行早于接线快照记录，未保存当时的接线图"


def recorded_wiring(config: dict[str, Any]) -> tuple[WiringFlatDocument | None, str | None]:
    """只解析运行配置中的记录快照；缺失、失败与损坏分别说明原因。"""
    if "wiring_snapshot" not in config:
        return None, _OLD_RUN_WIRING_REASON
    stored = config["wiring_snapshot"]
    if stored is None:
        error = config.get("wiring_snapshot_error")
        detail = f"：{error}" if isinstance(error, str) and error.strip() else ""
        return None, f"运行创建时未能记录接线快照{detail}"
    try:
        if not isinstance(stored, dict):
            raise ValueError("接线快照必须是映射")
        if stored.get("schema_version") != 3:
            return None, f"该运行记录的是旧版接线图（schema_version {stored.get('schema_version')!r}），新版不再解析"
        return WiringFlatDocument.model_validate(stored), None
    except (ValidationError, ValueError, TypeError) as exc:
        return None, f"运行记录中的接线快照无法解析：{exc}"


@router.get("/api/runs/{experiment_id}/{run_id}/wiring", response_model=RunWiringResponse)
def run_wiring(experiment_id: str, run_id: str) -> RunWiringResponse:
    """只读运行创建时记录的接线快照；不补写旧运行，也不改当前接线。"""
    rt = runtime()
    directory = run_dir(rt, experiment_id, run_id)
    config = rt.read_yaml(directory / "experiment_config.yaml")
    if config is None:
        return RunWiringResponse(
            available=False, reason="运行配置不可读，无法读取记录的接线快照",
            current_error=None, note=_RUN_WIRING_NOTE,
        )
    recorded_at = config.get("timestamp")
    if not isinstance(recorded_at, str):
        recorded_at = None
    recorded_revision = config.get("wiring_revision")
    if not isinstance(recorded_revision, str) or not recorded_revision.strip():
        recorded_revision = None
    document, reason = recorded_wiring(config)
    try:
        live_revision = read_wiring_revision(rt.root()).revision
        current_error = None
    except WiringStorageError as exc:
        live_revision = None
        current_error = str(exc)
    matches_live = None
    if document is not None and recorded_revision is not None and live_revision is not None:
        matches_live = recorded_revision == live_revision
    return RunWiringResponse(
        available=document is not None,
        recorded_revision=recorded_revision,
        recorded_at=recorded_at,
        objects=document.objects if document is not None else None,
        current=document.current if document is not None else None,
        targets=document.targets if document is not None else None,
        live_revision=live_revision,
        matches_live=matches_live,
        current_error=current_error,
        reason=reason,
        note=_RUN_WIRING_NOTE,
    )


@router.delete("/api/runs/{experiment_id}/{run_id}")
def delete_run(experiment_id: str, run_id: str):
    """选定运行目录的永久删除，与 GUI 采集/分析任务注册原子互斥。"""
    rt = runtime()
    rt.assert_not_dev_backend("删除")
    definition = rt.experiment_or_404(experiment_id)
    validate_run_identifier(run_id)
    with rt.manager().jobs_lock:
        assert_run_idle(rt, definition, run_id)
        path = checked_run_path(rt.root(), definition.data_type, run_id, recursive=True)
        assert_run_identity(rt, definition.id, path)
        try:
            shutil.rmtree(path)
        except OSError as exc:
            raise HTTPException(409, f"删除失败，请刷新历史后重试: {exc}") from exc
    return {"ok": True, "experiment_id": experiment_id, "run_id": run_id}


@router.post("/api/runs/{run_id}/analyze")
def analyze_run(run_id: str, body: AnalysisBody):
    rt = runtime()
    with rt.manager().jobs_lock:
        return _create_analysis_job(run_id, body)


def _create_analysis_job(run_id: str, body: AnalysisBody):
    rt = runtime()
    manager = rt.manager()
    definition = rt.experiment_or_404(body.experiment_id)
    if definition.id in RF_RUN_FORMATS and manager.has_active_kind(RF_RUN_FORMATS[definition.id].COMPARISON_JOB_KIND):
        raise rt.conflict("对比任务正在读取结果，请稍后重新分析", "run_busy")
    if any(manager.has_active_kind(f"experiment:{item.id}") for item in list_experiments()
           if item.data_type == definition.data_type):
        raise rt.conflict("同类数据仍在采集或自动分析，请稍后重新分析", "run_busy")
    directory = run_dir(rt, body.experiment_id, run_id)
    if definition.id in RF_RUN_FORMATS:
        validate_run_identifier(run_id)
        reason = RF_RUN_FORMATS[definition.id].analysis_block_reason(rt.read_yaml(directory / "experiment_config.yaml"))
        if reason:
            raise HTTPException(400, reason)
    if definition.id == STATIC_SENSITIVITY_ID:
        config = rt.read_yaml(directory / "experiment_config.yaml")
        if reason := static_analysis_block_reason(config):
            if config is not None and config.get("completion_status") == "running" and not static_format_block_reason(config):
                raise rt.conflict(reason, "run_busy")
            raise HTTPException(400, reason)
    for service in rt.workflow_session_services():
        if service.adapter.id == definition.id:
            service.run_directory(run_id)
    if definition.id == xy_format.EXPERIMENT_ID:
        reason = xy_format.analysis_block_reason(rt.read_yaml(directory / "experiment_config.yaml"))
        if reason:
            raise HTTPException(400, reason)
    if definition.id == NOISE_SPECTRUM_XY_KNOWN_NOISE_ID:
        reason = known_noise_analysis_block_reason(rt.read_yaml(directory / "experiment_config.yaml"))
        if reason:
            raise HTTPException(400, reason)
    if not definition.analysis_runner:
        raise rt.conflict("该实验没有独立离线分析器", "no_analyzer")
    kind = f"analysis:{definition.id}:{run_id}"
    if manager.has_active_kind(kind):
        raise rt.conflict("该运行目录的分析任务正在执行", "analysis_running")
    job = manager.create(
        kind,
        lambda current: definition.analyze(
            directory, progress=lambda event: manager.event(current, event)
        ),
        hardware_required=False,
    )
    return job.public()


@router.get("/api/runs/{experiment_id}/{run_id}/artifacts/{name}")
def artifact(experiment_id: str, run_id: str, name: str):
    rt = runtime()
    directory = run_dir(rt, experiment_id, run_id)
    results = (directory / "results").resolve()
    if directory not in results.parents:
        raise HTTPException(404, "结果目录必须位于运行目录内")
    path = (results / name).resolve()
    if results not in path.parents or not path.is_file():
        raise HTTPException(404, "结果文件不存在")
    return artifact_response(path)
