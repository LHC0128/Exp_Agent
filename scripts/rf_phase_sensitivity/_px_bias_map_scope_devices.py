"""px_bias_map_scope 的阶段子模块：泵浦/主磁场/X-Y 偏置写入（拆分自同名脚本）。"""
from __future__ import annotations
from typing import Any
from pyvisa.errors import VisaIOError
from lab_workflows.common import load_safety_limits, validate_safety_limit
from lab_workflows.experiment_modules.rf_phase_sensitivity import preparation
from lab_workflows.steps.coil_drive_chain import SafetyAbort
from _px_bias_map_scope_common import StudyContext
from _px_bias_map_scope_common import X_KEY, Y_KEY
from _rf_scope_devices import _connect_or_reuse_pump, _resolve_pump_config, _set_main_field_ma
from _rf_scope_devices import switch_pump_output


# ---------------------------------------------------------------- 泵浦、主磁场与偏置


def _set_pump_output(pump_dev: Any, enabled: bool) -> bool:
    return switch_pump_output(
        pump_dev, enabled, wait_complete=False, retry_errors=(VisaIOError,),
        retry_failure=lambda _exc: SafetyAbort("王湾pump 输出切换失败"),
    )


def _bias_route(ctx: StudyContext, role: str) -> tuple[Any, int]:
    """本实验 signals 路由只接 X 通道；Y 偏置直接写 X 所在 DG4000 的另一通道。"""
    device, channel = preparation._route(ctx, "x")
    if role == "x":
        return device, channel
    entry = ctx.mapping.get(Y_KEY) or {}
    endpoint = entry.get("endpoint") or {}
    index = int(entry.get("channel") or endpoint.get("index") or 0)
    if index not in (1, 2):
        raise SafetyAbort(f"Y 偏置映射通道异常：{entry}")
    resource = getattr(device, "resource_string", None)
    mapped_resource = str(entry.get("resource") or "").strip()
    if mapped_resource and mapped_resource != resource:
        raise SafetyAbort(
            f"Y 偏置映射在 {mapped_resource}，与 X 通道所在 {resource} 不是同一台 DG4000；本脚本不跨机写偏置"
        )
    return device, index


def _set_bias(ctx: StudyContext, role: str, volts: float) -> dict[str, Any]:
    """把 X 或 Y 通道的 DC 偏置写到目标值并回读；0 V 时明确关输出。"""
    key = X_KEY if role == "x" else Y_KEY
    limits = load_safety_limits(ctx.root)
    volts = float(volts)
    validate_safety_limit(key, 0.0, limits)
    if volts:
        validate_safety_limit(key, volts, limits)
    device, channel = _bias_route(ctx, role)
    device.set_burst_state(False, channel=channel)
    device.set_mod_state(False, channel=channel)
    device.set_output(False, channel=channel)
    if preparation.dg_output(device, channel):
        raise SafetyAbort(f"{role.upper()} 偏置未回读为 OFF，拒绝改写 DC 电平")
    # DG4162 在 DC 波形下忽略 APPLy/OFFSET 写入；先切正弦写偏置再切回 DC（与 preparation._dc_level 同一处理）。
    preparation._dc_level(device, channel, volts)  # noqa: SLF001
    device.set_output(abs(volts) > 0.0, channel=channel)
    device.wait_for_operation_complete()
    actual = float(device.get_dc_voltage(channel=channel))
    on = bool(device.get_output(channel=channel))
    if on is not (abs(volts) > 0.0) or abs(actual - volts) > 1e-4:
        raise SafetyAbort(f"{role.upper()} 偏置回读不符：设定 {volts:+.4f} V，回读 {actual:+.4f} V（output={on}）")
    ctx.state[f"{role}_bias_v"] = volts
    return dict(output_on=on, dc_v=actual)
