"""px_field_states_scope 的阶段子模块：泵浦/主磁场/RF 关断与状态应用。"""
from __future__ import annotations
from typing import Any
from pyvisa.errors import VisaIOError
from lab_workflows.experiment_modules.rf_phase_sensitivity import preparation
from lab_workflows.experiment_modules.z_chain_common import prep as z_prep
from lab_workflows.steps.coil_drive_chain import SafetyAbort, sleep
from _px_field_states_scope_common import PUMP_CHANNEL, StateSpec
from _px_field_states_scope_common import StudyContext
from _rf_scope_devices import _connect_or_reuse_pump, _resolve_pump_config, _set_main_field_ma
from _rf_scope_devices import switch_pump_output


# ---------------------------------------------------------------- 泵浦与主磁场


def _set_pump_output(pump_dev: Any, enabled: bool) -> bool:
    return switch_pump_output(
        pump_dev, enabled, wait_complete=False, retry_errors=(VisaIOError,),
        retry_failure=lambda _exc: SafetyAbort("王湾pump 输出切换失败"),
    )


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
