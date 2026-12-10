"""px_field_states_scope 的阶段子模块：泵浦/主磁场/RF 关断与状态应用。"""
from __future__ import annotations
import time
from typing import Any
from pyvisa.errors import VisaIOError
from signal_generator import DG900Instrument
from lab_workflows.common import load_safety_limits, validate_safety_limit
from lab_workflows.devices import create_signal_generator
from lab_workflows.experiment_modules.rf_phase_sensitivity import preparation
from lab_workflows.experiment_modules.z_chain_common import prep as z_prep
from lab_workflows.experiment_modules.z_chain_common.keys import MAIN_FIELD_KEY
from lab_workflows.instrument_config import load_device_definitions
from lab_workflows.steps.coil_drive_chain import SafetyAbort, sleep
from _px_field_states_scope_common import PUMP_CHANNEL, PUMP_DEVICE_ID, PUMP_RESOURCE, StateSpec
from _px_field_states_scope_common import StudyContext


# ---------------------------------------------------------------- 泵浦与主磁场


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


# ---------------------------------------------------------------- 状态切换


def _disable_rf(ctx: StudyContext) -> dict[str, Any]:
    """本实验全程 RF OFF：只关 MFLI Signal Output 1，保留载波与相位设置，逐项回读。"""
    lockin = ctx.devices["hf2"]
    dev = lockin.device_id
    if int(lockin.get_int(f"/{dev}/sigouts/0/on")) != 0:
        lockin.set_int(f"/{dev}/sigouts/0/on", 0)
        lockin.sync()
    actual = int(lockin.get_int(f"/{dev}/sigouts/0/on"))
    if actual != 0:
        raise SafetyAbort(f"MFLI Out1 未回读为 OFF：{actual}")
    return dict(output_on=False)


def _apply_state(ctx: StudyContext, pump_dev: Any, spec: StateSpec, *, settle_s: float) -> dict[str, Any]:
    z_dev, z_ch = preparation._route(ctx, "z")
    z_dg_on = preparation.dg_output(z_dev, z_ch)
    amp_on = bool(ctx.state.get("amp_output_on"))
    # 先关脉冲链再改 GS200，避免切场时仍有脉冲叠加。
    if not spec.z_on:
        if amp_on:
            z_prep.set_amp_output(ctx, False)
            amp_on = False
        if z_dg_on:
            z_dev.set_output(False, channel=z_ch)
            z_dev.wait_for_operation_complete()
            if preparation.dg_output(z_dev, z_ch):
                raise SafetyAbort("Z 信号源输出未回读为 OFF")

    target_ma = float(spec.const_field_ma) if spec.const_field_ma is not None else float(ctx.params.main_field_current_ma)
    gs200_readback = _set_main_field_ma(ctx, target_ma)

    if spec.z_on:
        if not z_dg_on:
            z_dev.set_output(True, channel=z_ch)
            z_dev.wait_for_operation_complete()
            if not preparation.dg_output(z_dev, z_ch):
                raise SafetyAbort("Z 信号源输出未回读为 ON，拒绝开启 1200B")
        if not amp_on:
            z_prep.set_amp_output(ctx, True)

    pump_now = bool(pump_dev.get_output(channel=PUMP_CHANNEL))
    if pump_now != spec.pump_on:
        _set_pump_output(pump_dev, spec.pump_on)

    if settle_s > 0:
        sleep(settle_s)

    z_verified = bool(preparation.dg_output(z_dev, z_ch)) and bool(ctx.state.get("amp_output_on"))
    pump_verified = bool(pump_dev.get_output(channel=PUMP_CHANNEL))
    gs200_verified = _set_main_field_ma(ctx, target_ma)
    if z_verified is not spec.z_on:
        raise SafetyAbort(f"{spec.state_id} 采集前 Z 控制状态回读不符：expected={spec.z_on}, actual={z_verified}")
    if pump_verified is not spec.pump_on:
        raise SafetyAbort(f"{spec.state_id} 采集前 Pump 状态回读不符：expected={spec.pump_on}, actual={pump_verified}")
    return dict(
        z_dg_on=preparation.dg_output(z_dev, z_ch),
        amp_output_on=bool(ctx.state.get("amp_output_on")),
        pump_output_on=pump_verified,
        gs200_output_on=bool(gs200_verified["output_on"]),
        gs200_current_ma=float(gs200_verified["current_ma"]),
        gs200_target_ma=float(gs200_readback["current_ma"]),
    )
