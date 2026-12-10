"""measure 的阶段子模块：泵浦/主磁场/Z 链连接与安全输出（拆分自 measure.py）。"""
from __future__ import annotations
from typing import Any
from pyvisa.errors import VisaIOError
from lab_workflows.experiment_modules.rf_phase_sensitivity import preparation
from lab_workflows.experiment_modules.z_chain_common import prep as z_prep
from lab_workflows.steps.coil_drive_chain import SafetyAbort
from measure_common import PUMP_CHANNEL, StudyContext
from _rf_scope_devices import _connect_or_reuse_pump, _resolve_pump_config, _set_main_field_ma
from _rf_scope_devices import switch_pump_output


def _set_pump_output(pump_dev: Any, enabled: bool) -> bool:
    return switch_pump_output(
        pump_dev, enabled, wait_complete=False, retry_errors=(VisaIOError,),
        mismatch=lambda actual, expected: f"王湾pump CH{PUMP_CHANNEL} 回读不符：期望 {expected}，实际 {actual}",
        retry_failure=lambda exc: SafetyAbort(f"王湾pump CH{PUMP_CHANNEL} 设置失败：{exc}"),
        continue_on_reconnect_error=True,
    )


def _disable_z(ctx: StudyContext) -> dict[str, Any]:
    """关闭 Z 双脉冲链：先关 1200B、再关 Z 信号源输出，并逐项回读。"""
    z_dev, z_ch = preparation._route(ctx, "z")
    if bool(ctx.state.get("amp_output_on")):
        z_prep.set_amp_output(ctx, False)
        if bool(ctx.state.get("amp_output_on")):
            raise SafetyAbort("1200B 功放输出未回读为 OFF")
    if preparation.dg_output(z_dev, z_ch):
        z_dev.set_output(False, channel=z_ch)
        z_dev.wait_for_operation_complete()
        if preparation.dg_output(z_dev, z_ch):
            raise SafetyAbort("Z 信号源输出未回读为 OFF")
    record = dict(amp_output_on=bool(ctx.state.get("amp_output_on")),
                  z_source_output=preparation.dg_output(z_dev, z_ch))
    ctx.state["z_pulse_chain"] = record
    ctx.outputs["Z 通道"] = "脉冲链关闭（标准 Mx：不打脉冲）"
    return record
