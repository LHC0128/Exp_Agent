"""运行目录访问辅助：Runtime 依赖视图、运行格式表、目录定位与身份校验。

从 runs_api 拆出，供运行管理路由、旧路由实验历史与 RF 扩展路由共用；
路径、异常与错误文案不变。依赖仍由各路由模块的 create_router(runtime) 注入。
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Literal

import yaml
from fastapi import HTTPException

from lab_workflows.common import data_root
from lab_workflows.experiments import list_experiments
from lab_workflows.experiment_modules.rf_sensitivity_direct_aw import run_format as rf_aw_format
from lab_workflows.experiment_modules.rf_sensitivity_aw_known_noise import run_format as rf_known_noise_format
from lab_workflows.experiment_modules.rf_control_scale_sensitivity import run_format as rf_control_scale_format
from lab_workflows.experiment_modules.scope_capture import run_format as scope_capture_format
from lab_workflows.experiment_modules.mx_y_rf_frequency_response import run_format as mx_y_rf_frequency_format
from lab_workflows.experiment_modules.mx_y_rf_power_optimization import run_format as mx_y_rf_power_format
from lab_workflows.experiment_modules.mx_y_optimal_control_rf_frequency_response import run_format as mx_y_optimal_frequency_format
from lab_workflows.experiment_modules.mx_z_optimal_control_rf_sensitivity import run_format as mx_z_optimal_rf_format
from lab_workflows.experiment_modules.mx_main_field_scope_noise_spectrum import run_format as mx_main_field_scope_format
from lab_workflows.experiment_modules.noise_spectrum_xy_demod3_r import run_format as demod3_r_format
from lab_workflows.experiment_modules.projection_noise import run_format as projection_noise_format
from lab_workflows.experiment_modules.photon_shot_noise import run_format as photon_format
from lab_workflows.experiment_modules.rf_sensitivity_constxy_frequency import run_format as constxy_format
from lab_workflows.experiment_modules.t1_calibration import run_format as t1_format
from lab_workflows.experiment_modules.rf_sensitivity_direct_aw_frequency import run_format as rf_direct_frequency_format
from lab_workflows.experiment_modules.xy_direct_aw_dc_calibration import run_format as xy_dc_format
from lab_workflows.experiment_modules.bb_power_scan_burst import run_format as bb_power_format
from lab_workflows.experiment_modules.bb_duty_scan_burst import run_format as bb_duty_format
from lab_workflows.experiment_modules.coil_drive_characterization import run_format as coil_drive_format
from lab_workflows.experiment_modules.z_field_bandwidth import run_format as z_bandwidth_format

from .file_responses import artifact_response
from .workflow_history import chart_export_file


RF_RUN_FORMATS = {rf_aw_format.EXPERIMENT_ID: rf_aw_format, rf_known_noise_format.EXPERIMENT_ID: rf_known_noise_format}
WORKFLOW_RUN_FORMATS = {item.EXPERIMENT_ID: item for item in (
    t1_format, rf_direct_frequency_format, xy_dc_format,
    bb_power_format,
    bb_duty_format,
    coil_drive_format,
    z_bandwidth_format, constxy_format, projection_noise_format, photon_format, demod3_r_format, mx_main_field_scope_format, rf_control_scale_format, scope_capture_format, mx_y_rf_power_format, mx_y_rf_frequency_format, mx_y_optimal_frequency_format, mx_z_optimal_rf_format,
)}
# 声明了 run_history 的实验由注册表提供资格判定，接入新实验不再改本文件。
WORKFLOW_RUN_FORMATS.update({
    definition.id: definition.run_history.run_format
    for definition in list_experiments()
    if definition.run_history is not None
})
STATIC_SENSITIVITY_ID = "static-sensitivity"
NOISE_SPECTRUM_XY_KNOWN_NOISE_ID = "noise-spectrum-xy-known-noise"


@dataclass(frozen=True)
class Runtime:
    """main 模块依赖的延迟读取器；字段为可调用对象，调用时取当前值。"""

    root: Callable[[], Path]
    manager: Callable[[], Any]
    experiment_or_404: Callable[[str], Any]
    read_yaml: Callable[[Path], dict[str, Any] | None]
    conflict: Callable[[str, str], HTTPException]
    workflow_session_services: Callable[[], tuple[Any, ...]]
    assert_not_dev_backend: Callable[[str], None]
    comparison_runner: Callable[[], Callable[..., dict[str, Any]]]


def read_yaml(path: Path) -> dict[str, Any] | None:
    """并发删除时容错读取 YAML；文件不存在或被截断返回 None。"""
    try:
        if not path.is_file():
            return None
        loaded = yaml.load(path.read_text(encoding="utf-8"), Loader=getattr(yaml, "CSafeLoader", yaml.SafeLoader))
    except (OSError, yaml.YAMLError):
        return None
    return loaded if isinstance(loaded, dict) else None


def is_existing_file(path: Path) -> bool:
    """文件存在性判断，并发删除时返回 False 而不是抛异常。"""
    try:
        return path.is_file()
    except OSError:
        return False


def validate_run_identifier(run_id: str) -> str:
    """运行 ID 必须是单段目录名，避免路径穿越。"""
    if not run_id or run_id.endswith((".", " ")) or any(c in run_id for c in "/\\:"):
        raise HTTPException(400, "运行 ID 必须是单个目录名")
    return run_id


def assert_run_identity(rt: Runtime, experiment_id: str, path: Path) -> None:
    """共享类型目录不等于同一实验，禁止借主实验入口访问或删除归档批次。"""
    config = rt.read_yaml(path / "experiment_config.yaml")
    if config and config.get("experiment_id") not in (None, experiment_id):
        raise HTTPException(404, "运行目录与实验身份不匹配")


def run_dir(rt: Runtime, experiment_id: str, run_id: str) -> Path:
    definition = rt.experiment_or_404(experiment_id)
    base = (data_root(rt.root()) / definition.data_type).resolve()
    path = (base / run_id).resolve()
    if base not in path.parents or not path.is_dir():
        raise HTTPException(404, "运行目录不存在")
    if identity := WORKFLOW_RUN_FORMATS.get(definition.id):
        if reason := identity.format_block_reason(getattr(identity, "read_config", rt.read_yaml)(path / "experiment_config.yaml")):
            raise HTTPException(422, reason)
    assert_run_identity(rt, definition.id, path)
    return path


def chart_export(rt: Runtime, experiment_id: str, run_id: str, chart_id: str, format: Literal["png", "pdf"]):
    """旧路由实验的交互图静态导出；与 workflow_history.add_history_routes 同一契约。"""
    directory = run_dir(rt, experiment_id, run_id)
    return artifact_response(chart_export_file(directory, chart_id, format))


def assert_run_idle(rt: Runtime, definition, run_id: str):
    # 采集和存活会话可能继续写入同类目录，与目录修改共用任务注册锁。
    manager = rt.manager()
    ids = {item.id for item in list_experiments() if item.data_type == definition.data_type}
    if any(
        item.status in {"queued", "running"} and (
            item.kind in {f"experiment:{value}" for value in ids}
            or item.kind in {f"session:{value}" for value in ids}
            or item.kind in {f"analysis:{value}:{run_id}" for value in ids}
            or item.kind in {RF_RUN_FORMATS[value].COMPARISON_JOB_KIND for value in ids if value in RF_RUN_FORMATS}
        ) for item in manager.jobs.values()
    ):
        raise rt.conflict("该数据正在采集、分析或对比，暂时不能修改目录", "run_busy")
