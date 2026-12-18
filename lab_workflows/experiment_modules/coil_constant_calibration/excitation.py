"""Pump 连续载波与 Y RF/R 解调准备；导入不连接仪器。"""
from __future__ import annotations

from typing import Any

from lockin_amplifier import DemodulatorConfig, OscillatorConfig, SignalInputConfig, demod

from ...common import validate_safety_limit
from .preparation import record_drives
from .run_format import Y_FIELD_KEY, Y_OUTPUT_MIXER


def set_pump_gate_on(device: Any, channel: int, voltage_v: float) -> None:
    validate_safety_limit("Time_sequence", voltage_v)
    device.set_burst_state(False, channel=channel)
    device.set_mod_state(False, channel=channel)
    device.setup_dc(voltage_v, channel=channel)
    device.set_output(True, channel=channel)


def configure_pump(ctx) -> None:
    """连续 100 MHz 载波 + 常开门控。"""
    p, ch = ctx.params, ctx.channels
    pump_rf = ctx.devices["pump_rf"]
    validate_safety_limit("Pump_modulation", p.pump_carrier_amplitude_vpp)
    pump_rf.setup_sine(p.pump_carrier_frequency_hz, p.pump_carrier_amplitude_vpp,
                       offset=0.0, phase=0.0, channel=ch["pump_carrier"])
    pump_rf.set_output(True, channel=ch["pump_carrier"])
    set_pump_gate_on(pump_rf, ch["pump_gate"], p.pump_gate_voltage_v)
    ctx.outputs["Pump"] = "100 MHz 载波 ON，门控 5 V 常开"


def configure_response(ctx) -> float:
    """Y RF 正弦与锁相 R 解调准备；返回实际解调率。

    Y 驱动按映射落在 DG 通道或 MFLI 信号输出；MFLI 时载波与读出共用 ``DEMOD_OSC_IDX`` 振荡器。
    """
    p = ctx.params
    hf2 = ctx.devices["hf2"]
    initial = float(p.main_field_center_hz)
    _start_y_rf(ctx)
    demod.configure_signal_input(
        hf2, SignalInputConfig(input_index=0, range=p.hf2_signal_range_v, diff=False))
    demod.configure_oscillator(hf2, OscillatorConfig(osc_index=p.demod_osc_idx, frequency=initial))
    actual_rate = demod.configure_demodulator(
        hf2,
        DemodulatorConfig(
            demod_index=p.demod_idx, enable=True, rate=p.response_rate_sa_s, input_channel=0,
            osc_select=p.demod_osc_idx, harmonic=1, time_constant=p.response_time_constant_s,
            order=p.response_demod_order,
            phase=float(hf2.get_double(f"{hf2.demod_path(p.demod_idx)}/phaseshift")),
        ),
        for_acquisition=True)
    ctx.outputs["Y RF"] = f"正弦 {initial:.6g} Hz，{p.y_rf_amplitude_vpp:g} Vpp（输出 OFF，待扫描）"
    return float(actual_rate)


def _start_y_rf(ctx) -> None:
    """按主场中心频率起 Y RF 正弦，输出保持关闭（扫描逐点再开）。"""
    p = ctx.params
    ctx.drives[Y_FIELD_KEY].start_sine(float(p.main_field_center_hz), p.y_rf_amplitude_vpp, output=False,
                                       oscillator=p.demod_osc_idx, mixer=Y_OUTPUT_MIXER)
    record_drives(ctx)


def ensure_y_rf_sine(ctx) -> None:
    """A08 开头：Y 驱动不在正弦模式（如 A09 收尾后重跑 A08）时按 A07 的设置重新起正弦。"""
    if ctx.drives[Y_FIELD_KEY].commanded()["mode"] != "sine":
        _start_y_rf(ctx)


def set_y_rf_frequency(ctx, frequency_hz: float) -> None:
    """设置 Y RF 频率并同步锁相读出振荡器；每频点调用。"""
    p, hf2 = ctx.params, ctx.devices["hf2"]
    drive = ctx.drives[Y_FIELD_KEY]
    drive.set_frequency(float(frequency_hz))
    drive.set_amplitude(p.y_rf_amplitude_vpp)
    drive.set_output(True)
    demod.configure_oscillator(
        hf2, OscillatorConfig(osc_index=p.demod_osc_idx, frequency=float(frequency_hz)))


def stop_y_rf(ctx) -> None:
    drive = ctx.drives.get(Y_FIELD_KEY)
    if drive is not None:
        drive.set_output(False)
