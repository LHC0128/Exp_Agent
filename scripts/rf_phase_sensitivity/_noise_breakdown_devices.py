"""noise_breakdown_6states 的阶段子模块：泵浦/主磁场/Z 链/RF 连接与六态切换。"""
from __future__ import annotations
from typing import Any
from lab_workflows.experiment_modules.rf_phase_sensitivity import preparation
from lab_workflows.steps.coil_drive_chain import SafetyAbort, sleep
from _noise_breakdown_common import PUMP_CHANNEL, StateSpec
from _noise_breakdown_common import StudyContext
from _rf_scope_devices import _connect_or_reuse_pump, _resolve_pump_config, _set_main_field_ma
from _rf_scope_devices import switch_pump_output


def _set_pump_output(pump_dev: Any, enabled: bool) -> bool:
    return switch_pump_output(pump_dev, enabled, wait_complete=True, retry_errors=(Exception,))


def _set_z_control(ctx: StudyContext, enabled: bool) -> dict[str, Any]:
    """按需开/关 DG4000 直驱的 Z 脉冲控制场，并回读输出与波形配置。

    1200B 已物理旁路，没有功放可开关：DG 输出 OFF 即切断 Z 线圈电流。开输出前复核
    Z 通道仍停在外触发无限 burst 的任意波上，避免把误配置的 DC/正弦送上线圈。
    """
    source, channel = preparation._route(ctx, "z")
    actual = bool(preparation.dg_output(source, channel))
    if actual is not enabled:
        source.set_output(bool(enabled), channel=channel)
        source.wait_for_operation_complete()
        source.raise_for_errors()
        actual = bool(preparation.dg_output(source, channel))
    if actual is not enabled:
        raise SafetyAbort(f"Z 控制场输出未回读为 {'ON' if enabled else 'OFF'}（DG 直驱）")
    record = dict(
        output_on=actual,
        channel=int(channel),
        drive_mode="dg_direct",
        pulse_vpp=float(ctx.params.z_pulse_vpp),
        pulse_width_us=float(ctx.params.z_pulse_width_us),
        estimated_peak_current_ma=float(ctx.params.estimated_peak_current_ma),
        source_impedance_ohm=float(ctx.params.z_drive_source_impedance_ohm),
    )
    if enabled:
        shape = source.get_shape(channel=channel).strip().upper()
        burst = bool(source.get_burst_state(channel=channel))
        trigger = source.get_burst_trigger_source(channel=channel).strip().upper()
        if (shape not in {"USER", "ARB", "ARBITRARY", "CUSTOM"} or not burst
                or trigger not in {"EXT", "EXTERNAL"}):
            raise SafetyAbort(f"Z 通道未停在任意波 + 外触发 burst：shape={shape}, burst={burst}, trigger={trigger}")
        record.update(shape=shape, burst=burst, trigger=trigger)
    return record


def _set_rf_output(carrier: Any, enabled: bool) -> dict[str, Any]:
    """只切 MFLI Signal Output 1 的 on，保留 MF-MOD 载波相位/幅值与 Demod 4 相位。"""
    mfli = carrier.device
    dev = mfli.device_id
    now = bool(int(mfli.get_int(f"/{dev}/sigouts/0/on")))
    if now is not enabled:
        mfli.set_int(f"/{dev}/sigouts/0/on", 1 if enabled else 0)
        mfli.sync()
    got = carrier._verify(output=bool(enabled), sidebands=False)
    return dict(
        output_on=bool(got["output"]),
        command_deg=float(got["command_deg"]),
        carrier_osc=int(got["carrier_osc"]),
        carrier_hz=float(got["carrier_hz"]),
        carrier_vpk=float(got["carrier_vpk"]),
        output_range_v=float(got["range_v"]),
    )


def _apply_noise_state(
    ctx: StudyContext,
    pump_dev: Any,
    carrier: Any,
    spec: StateSpec,
    *,
    const_z_ma: float,
    settle_s: float,
) -> dict[str, Any]:
    # 1) 目标态关闭控制场时先断 Z 脉冲：DG 直驱无放大器，关输出即断线圈电流。
    if not spec.z_on:
        _set_z_control(ctx, False)

    # 2) 按状态设定 GS200 主磁场电流（不改写 ctx.main_field_state，收尾仍恢复运行前原状态）。
    target_ma = float(const_z_ma) if spec.main_field_mode == "const_z" else float(ctx.params.main_field_current_ma)
    gs200_readback = _set_main_field_ma(ctx, target_ma)

    # 3) 目标态开启控制场时，确认波形/触发配置仍在后再开 DG 输出并回读。
    z_readback = _set_z_control(ctx, True) if spec.z_on else _set_z_control(ctx, False)

    # 4) MFLI Y 射频：只切 Out1 开关，完整保留 carrier/phaseshift 与 Demod 4 相位。
    rf_readback = _set_rf_output(carrier, spec.rf_on)

    # 5) 王湾pump (192.168.124.32 CH1)
    pump_now = bool(pump_dev.get_output(channel=PUMP_CHANNEL))
    if pump_now != spec.pump_on:
        _set_pump_output(pump_dev, spec.pump_on)
    pump_verified = bool(pump_dev.get_output(channel=PUMP_CHANNEL))
    if pump_verified is not spec.pump_on:
        raise SafetyAbort(f"{spec.state_id} Pump 状态回读不符：expected={spec.pump_on}, actual={pump_verified}")

    if settle_s > 0:
        sleep(settle_s)

    # 再核对所有通道都处于目标稳态后才进 Temp_Switch 采集窗口。
    z_verified = _set_z_control(ctx, spec.z_on)
    gs200_verified = _set_main_field_ma(ctx, target_ma)
    rf_verified = _set_rf_output(carrier, spec.rf_on)
    pump_verified = bool(pump_dev.get_output(channel=PUMP_CHANNEL))
    if z_verified["output_on"] is not spec.z_on:
        raise SafetyAbort(f"{spec.state_id} 采集前 Z 控制状态回读不符：expected={spec.z_on}")
    if rf_verified["output_on"] is not spec.rf_on:
        raise SafetyAbort(f"{spec.state_id} 采集前 Y 射频状态回读不符：expected={spec.rf_on}")
    if pump_verified is not spec.pump_on:
        raise SafetyAbort(f"{spec.state_id} 采集前 Pump 状态回读不符：expected={spec.pump_on}")
    return dict(
        z_control_on=bool(z_verified["output_on"]),
        z_drive_mode="dg_direct",
        z_pulse_vpp=float(ctx.params.z_pulse_vpp),
        z_estimated_peak_current_ma=float(ctx.params.estimated_peak_current_ma),
        rf_output_on=bool(rf_verified["output_on"]),
        carrier_command_deg=float(rf_verified["command_deg"]),
        carrier_vpk=float(rf_verified["carrier_vpk"]),
        pump_output_on=pump_verified,
        gs200_output_on=bool(gs200_verified["output_on"]),
        gs200_current_ma=float(gs200_verified["current_ma"]),
        gs200_target_ma=float(target_ma),
        readbacks=dict(z=z_readback, rf=rf_readback, gs200=gs200_readback),
    )
