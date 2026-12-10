"""px_bias_map_scope 的阶段子模块：泵浦/主磁场/X-Y 偏置写入（拆分自同名脚本）。"""
from __future__ import annotations
import time
from typing import Any
from pyvisa.errors import VisaIOError
from signal_generator import DG900Instrument
from lab_workflows.common import load_safety_limits, validate_safety_limit
from lab_workflows.devices import create_signal_generator
from lab_workflows.experiment_modules.rf_phase_sensitivity import preparation
from lab_workflows.experiment_modules.z_chain_common.keys import MAIN_FIELD_KEY
from lab_workflows.instrument_config import load_device_definitions
from lab_workflows.steps.coil_drive_chain import SafetyAbort
from _px_bias_map_scope_common import PUMP_CHANNEL, PUMP_DEVICE_ID, PUMP_RESOURCE, StudyContext
from _px_bias_map_scope_common import X_KEY, Y_KEY


# ---------------------------------------------------------------- 泵浦、主磁场与偏置


def _resolve_pump_config(ctx: StudyContext) -> dict[str, Any]:
    mapped = ctx.mapping.get("Pump_modulation")
    if isinstance(mapped, dict) and mapped.get("resource") == PUMP_RESOURCE:
        ch = int(mapped.get("channel", PUMP_CHANNEL))
        if ch != PUMP_CHANNEL:
            raise SafetyAbort(f"Pump_modulation 当前映射在 CH{ch}，与目标 CH{PUMP_CHANNEL} 不一致")
        return {**mapped, "channel": PUMP_CHANNEL, "mapping_key": "Pump_modulation"}
    library = load_device_definitions(ctx.root)
    defn = library.get(PUMP_DEVICE_ID)
    if defn is None:
        raise SafetyAbort(f"设备库缺少 {PUMP_DEVICE_ID}（王湾pump {PUMP_RESOURCE}）")
    if defn.instrument != "signal_generator" or defn.resource != PUMP_RESOURCE:
        raise SafetyAbort(f"{PUMP_DEVICE_ID} 资源或类型与 {PUMP_RESOURCE} 不符：{defn}")
    return {**defn.to_config(), "channel": PUMP_CHANNEL, "mapping_key": "Pump_modulation"}


def _connect_or_reuse_pump(ctx: StudyContext) -> DG900Instrument | Any:
    pump_cfg = _resolve_pump_config(ctx)
    signals = ctx.devices.get("signals")
    if signals is not None:
        for route in signals.routes.values():
            if getattr(route.device, "resource_string", None) == PUMP_RESOURCE:
                if route.actual_channel == PUMP_CHANNEL:
                    raise SafetyAbort(
                        f"{PUMP_RESOURCE} CH{PUMP_CHANNEL} 已在本实验信号路径中占用，拒绝重复控制"
                    )
                return route.device
    device = ctx.device_session.connect(
        "pump",
        f"pump://{PUMP_RESOURCE}",
        lambda: create_signal_generator(pump_cfg, channel=PUMP_CHANNEL, apply_load_policy=False),
    )
    if not isinstance(device, DG900Instrument):
        raise SafetyAbort(f"王湾pump 驱动类型异常：{type(device).__name__}")
    return device


def _set_pump_output(pump_dev: Any, enabled: bool) -> bool:
    last_exc: VisaIOError | None = None
    can_reconnect = callable(getattr(pump_dev, "disconnect", None)) and callable(getattr(pump_dev, "connect", None))
    for attempt in range(3):
        if attempt > 0:
            print(f"[警告] 王湾pump CH{PUMP_CHANNEL} VISA 超时/异常，断开重连重试（{attempt}/2）：{last_exc}", flush=True)
            try:
                pump_dev.disconnect()
            except Exception:
                pass
            time.sleep(0.3)
        try:
            if attempt > 0:
                pump_dev.connect()
            pump_dev.set_output(bool(enabled), channel=PUMP_CHANNEL)
            pump_dev.wait_for_operation_complete()
            pump_dev.raise_for_errors()
            actual = bool(pump_dev.get_output(channel=PUMP_CHANNEL))
            if actual is not bool(enabled):
                raise SafetyAbort(
                    f"王湾pump ({PUMP_RESOURCE}) CH{PUMP_CHANNEL} 回读为 {'ON' if actual else 'OFF'}，"
                    f"与目标 {'ON' if enabled else 'OFF'} 不符"
                )
            return actual
        except VisaIOError as exc:
            last_exc = exc
            if attempt == 2 or not can_reconnect:
                raise
    raise SafetyAbort("王湾pump 输出切换失败")


def _set_main_field_ma(ctx: StudyContext, target_ma: float) -> dict[str, Any]:
    limits = load_safety_limits(ctx.root)
    target_ma = float(target_ma)
    validate_safety_limit(MAIN_FIELD_KEY, target_ma, limits)
    gs200 = ctx.devices["gs200"]
    target_a = target_ma / 1000.0
    cur_a = float(gs200.get_current())
    on_now = bool(gs200.get_output())
    if target_ma == 0.0:
        if on_now:
            gs200.set_output(False)
        if gs200.get_output():
            raise SafetyAbort("GS200 主磁场未回读为 OFF")
        return dict(output_on=False, current_ma=0.0)
    if not (on_now and abs(cur_a - target_a) <= 1e-6):
        limit_a = float(limits[MAIN_FIELD_KEY]["max"]) / 1000.0
        gs200.set_output(False)
        gs200.set_source_function("CURRent")
        if float(gs200.get_current_limit()) < abs(target_a):
            gs200.set_current_limit(limit_a)
        if float(gs200.get_current_range()) < abs(target_a):
            gs200.set_current_range(max(0.01, abs(target_a)))
        gs200.set_current(target_a)
        gs200.set_output(True)
    actual_a = float(gs200.get_current())
    actual_on = bool(gs200.get_output())
    if not actual_on or abs(actual_a - target_a) > max(1e-6, abs(target_a) * 0.01):
        raise SafetyAbort(
            f"GS200 主磁场回读不符：设定 {target_ma:g} mA，回读 {actual_a * 1000.0:g} mA（output={actual_on}）"
        )
    return dict(output_on=actual_on, current_ma=float(actual_a * 1000.0))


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
