"""Mx Z 最优控制实验共享步骤。"""

from __future__ import annotations

import shutil
from pathlib import Path
from typing import Any, Callable

import numpy as np
import yaml
from lockin_amplifier import (
    DemodulatorConfig,
    OscillatorConfig,
    SignalInputConfig,
    demod,
)

from ..common import validate_safety_limit
from .magnetic_field import configure_fixed_dc_field
from .temperature import configure_temperature_control, set_temperature_switch


OPTIMAL_CONTROL_BURST_TRIGGER_SLOPE = "NEGative"


def validate_y_rf_envelope(offset_v: float, amplitude_vpp: float) -> None:
    """校验 Y RF 幅度及叠加 DC 偏置后的完整输出包络；幅度与驱动层 DG 后端一致按 Y_magnetic_field 限值核对。"""
    amplitude = abs(float(amplitude_vpp))
    offset = float(validate_safety_limit("Y_magnetic_field", float(offset_v)))
    validate_safety_limit("Y_magnetic_field", amplitude)
    validate_safety_limit("Y_magnetic_field", offset - amplitude / 2.0)
    validate_safety_limit("Y_magnetic_field", offset + amplitude / 2.0)


def restore_y_rf_burst_sine(
    device: Any,
    channel: int,
    *,
    frequency_hz: float,
    amplitude_vpp: float,
    offset_v: float,
    phase_deg: float,
) -> None:
    """从纯 DC 零点恢复带偏置的外触发 Burst 正弦。"""
    validate_y_rf_envelope(offset_v, amplitude_vpp)
    device.set_output(False, channel=channel)
    device.set_burst_state(False, channel=channel)
    device.set_mod_state(False, channel=channel)
    device.setup_sine(
        float(frequency_hz),
        abs(float(amplitude_vpp)),
        offset=float(offset_v),
        phase=0.0,
        channel=channel,
    )
    device.set_burst_state(True, channel=channel)
    device.set_burst_mode("INFinity", channel=channel)
    device.set_burst_trigger_source("EXTernal", channel=channel)
    device.set_burst_trigger_slope(
        OPTIMAL_CONTROL_BURST_TRIGGER_SLOPE,
        channel=channel,
    )
    device.set_burst_phase(float(phase_deg) % 360.0, channel=channel)
    device.set_output(False, channel=channel)


def rearm_y_rf(
    device: Any,
    channel: int,
    *,
    amplitude_vpp: float,
    phase_deg: float,
    frequency_hz: float | None = None,
    offset_v: float = 0.0,
    waveform_state: dict[str, str] | None = None,
) -> dict[str, Any]:
    """设置 Y RF；零幅度切为纯 DC，非零点用 OFF→ON 等待触发。"""
    amplitude = abs(float(amplitude_vpp))
    phase = float(phase_deg) % 360.0
    validate_y_rf_envelope(offset_v, amplitude)
    device.set_output(False, channel=channel)
    if amplitude == 0.0:
        configure_fixed_dc_field(
            device,
            channel,
            "Y_magnetic_field",
            offset_v,
        )
        if waveform_state is not None:
            waveform_state["mode"] = "dc"
        return {
            "hardware_amplitude_vpp": 0.0,
            "hardware_phase_deg": phase,
            "dc_offset_v": float(offset_v),
            "waveform_mode": "dc",
            "output_on": bool(offset_v != 0.0),
        }
    if waveform_state is not None and waveform_state.get("mode") == "dc":
        if frequency_hz is None:
            raise ValueError("从 Y RF 纯 DC 恢复正弦时必须提供 frequency_hz")
        restore_y_rf_burst_sine(
            device,
            channel,
            frequency_hz=frequency_hz,
            amplitude_vpp=amplitude,
            offset_v=offset_v,
            phase_deg=phase,
        )
    else:
        device.set_burst_phase(phase, channel=channel)
        device.set_amplitude(amplitude, channel=channel)
    device.set_output(True, channel=channel)
    if waveform_state is not None:
        waveform_state["mode"] = "burst_sine"
    return {
        "hardware_amplitude_vpp": amplitude,
        "hardware_phase_deg": phase,
        "dc_offset_v": float(offset_v),
        "waveform_mode": "burst_sine",
        "output_on": True,
    }


def validate_z_trigger_mapping(
    mapping: dict[str, dict[str, Any]],
) -> int:
    """确认共同触发与 Z 控制同机，并返回触发通道。"""
    z_cfg = mapping["Z_magnetic_field"]
    trigger_cfg = mapping["Time_sequence_2"]
    if z_cfg["resource"] != trigger_cfg["resource"]:
        raise ValueError(
            "Z_magnetic_field 与 Time_sequence_2 必须位于同一台 DG4000"
        )
    return int(trigger_cfg["channel"])


def save_optimal_control_source_snapshot(
    raw_dir: Path,
    theory: Any,
    calibration: Any,
    applied: Any,
) -> list[str]:
    """复制外部控制输入，并保存实际下发的 Z 波形。"""
    waveform_copy = raw_dir / "source_optimal_control_waveform.csv"
    parameter_copy = raw_dir / "source_optimal_control_params.csv"
    calibration_copy = raw_dir / "source_z_calibration_analysis.yaml"
    shutil.copy2(theory.waveform_path, waveform_copy)
    shutil.copy2(theory.parameter_path, parameter_copy)
    shutil.copy2(calibration.analysis_path, calibration_copy)
    source_manifest = {
        "control_version": theory.version,
        "files": {
            waveform_copy.name: {
                "source": str(theory.waveform_path),
                "sha256": theory.waveform_sha256,
            },
            parameter_copy.name: {
                "source": str(theory.parameter_path),
                "sha256": theory.parameter_sha256,
            },
            calibration_copy.name: {
                "source": str(calibration.analysis_path),
                "sha256": calibration.analysis_sha256,
            },
        },
        "control_conversion": {
            "formula": (
                "V_Z(t) = CONTROL_SCALE * Omega_ctrl_Hz(t) "
                "/ K_Z_Hz_per_V"
            ),
            "calibration_slope_hz_per_v": calibration.slope_hz_per_v,
            "calibration_intercept_hz": calibration.intercept_hz,
            "amplitude_vpp": applied.amplitude_vpp,
            "offset_v": applied.offset_v,
            "minimum_v": applied.minimum_v,
            "maximum_v": applied.maximum_v,
            "output_minimum_v": applied.output_minimum_v,
            "output_maximum_v": applied.output_maximum_v,
            "max_abs_normalized": applied.max_abs_normalized,
        },
    }
    (raw_dir / "source_manifest.yaml").write_text(
        yaml.safe_dump(source_manifest, allow_unicode=True, sort_keys=False),
        encoding="utf-8",
    )
    np.savez(
        raw_dir / "applied_control_waveform.npz",
        time_s=theory.time_s,
        omega_ctrl_hz=theory.omega_ctrl_hz,
        voltage_v=applied.voltage_v,
        normalized=applied.normalized,
        repeat_frequency_hz=np.float64(theory.repeat_frequency_hz),
        calibration_slope_hz_per_v=np.float64(
            calibration.slope_hz_per_v
        ),
        calibration_intercept_hz=np.float64(
            calibration.intercept_hz
        ),
        amplitude_vpp=np.float64(applied.amplitude_vpp),
        offset_v=np.float64(applied.offset_v),
        output_minimum_v=np.float64(applied.output_minimum_v),
        output_maximum_v=np.float64(applied.output_maximum_v),
        max_abs_normalized=np.float64(applied.max_abs_normalized),
    )
    return [
        "raw/source_optimal_control_waveform.csv",
        "raw/source_optimal_control_params.csv",
        "raw/source_z_calibration_analysis.yaml",
        "raw/source_manifest.yaml",
        "raw/applied_control_waveform.npz",
    ]


def save_corrected_control_source_snapshot(
    raw_dir: Path,
    control: Any,
    applied: Any,
) -> list[str]:
    """保存闭环冻结波形、来源标定信息和实际下发波形。"""
    waveform_copy = raw_dir / "source_corrected_control_waveform.npz"
    shutil.copy2(control.waveform_path, waveform_copy)
    manifest = {
        "control_waveform_source": "corrected_run",
        "corrected_run": control.run_name,
        "waveform_sha256": control.waveform_sha256,
        "current_coupling_calibration": {
            "source_run": control.coupling_calibration_run,
            "analysis_sha256": control.coupling_calibration_sha256,
        },
        "current_frequency_response": {
            "source_run": control.frequency_response_run,
            "frequency_response_sha256": control.frequency_response_sha256,
        },
        "applied_control": {
            "repeat_frequency_hz": control.repeat_frequency_hz,
            "amplitude_vpp": applied.amplitude_vpp,
            "offset_v": applied.offset_v,
            "minimum_v": applied.minimum_v,
            "maximum_v": applied.maximum_v,
            "points": int(control.time_s.size),
        },
    }
    (raw_dir / "source_manifest.yaml").write_text(
        yaml.safe_dump(manifest, allow_unicode=True, sort_keys=False),
        encoding="utf-8",
    )
    np.savez(
        raw_dir / "applied_control_waveform.npz",
        time_s=control.time_s,
        omega_ctrl_hz=control.omega_ctrl_hz,
        voltage_v=applied.voltage_v,
        normalized=applied.normalized,
        repeat_frequency_hz=np.float64(control.repeat_frequency_hz),
        amplitude_vpp=np.float64(applied.amplitude_vpp),
        offset_v=np.float64(applied.offset_v),
    )
    return [
        "raw/source_corrected_control_waveform.npz",
        "raw/source_manifest.yaml",
        "raw/applied_control_waveform.npz",
    ]


def configure_optimal_control_trigger(
    params: Any,
    device: Any,
    channel: int,
    *,
    output: bool,
) -> None:
    """兼容入口：复用独立任意波模块的共同触发配置。"""
    from ..z_arbitrary_control import configure_optimal_control_trigger as configure

    configure(params, device, channel, output=output)


def configure_z_optimal_control_output(
    params: Any,
    device: Any,
    channel: int,
    theory: Any,
    applied: Any,
) -> None:
    """兼容入口：保持既有实验的配置并开启输出行为。"""
    from ..z_arbitrary_control import configure_z_optimal_control_output as configure

    configure(params, device, channel, theory, applied)


def configure_main_field(
    params: Any,
    gs200: Any,
    main_field_mapping: dict[str, Any],
) -> None:
    """按配置设置 GS200；零电流时保持输出关闭。"""
    current_ma = float(params.main_magnetic_field_ma)
    validate_safety_limit("main_magnetic_field", current_ma)
    gs200.set_output(False)
    source_function = main_field_mapping.get("source_function")
    if source_function:
        gs200.set_source_function(source_function)
    gs200.set_current_limit(0.01)
    gs200.set_current(current_ma / 1000.0)
    gs200.set_output(current_ma != 0.0)


def _configure_workpoint_common_outputs(
    params: Any,
    devices: dict[str, Any],
    channels: dict[str, int],
    mapping: dict[str, dict[str, Any]],
    *,
    xy_output_configurator: Callable[[], None],
    configure_main_field_output: bool,
) -> None:
    """配置共同触发、XY 输出与可选主磁场。"""
    configure_optimal_control_trigger(
        params,
        devices["z_field"],
        channels["trigger"],
        output=False,
    )
    xy_output_configurator()
    if configure_main_field_output:
        configure_main_field(
            params,
            devices["gs200"],
            mapping["main_magnetic_field"],
        )


def _configure_pump_and_probe_lasers(
    params: Any,
    devices: dict[str, Any],
    channels: dict[str, int],
) -> None:
    """按安全限值设置泵浦与探测激光功率并打开输出。"""
    laser = devices["laser"]
    validate_safety_limit("Pump_laser_power", params.pump_laser_power_v)
    laser.setup_dc(params.pump_laser_power_v, channel=channels["pump_laser"])
    laser.set_output(True, channel=channels["pump_laser"])
    validate_safety_limit("Probe_laser_power", params.probe_laser_power_v)
    laser.setup_dc(
        params.probe_laser_power_v,
        channel=channels["probe_laser"],
    )
    laser.set_output(True, channel=channels["probe_laser"])


def _configure_pump_rf_output(
    params: Any,
    devices: dict[str, Any],
    channels: dict[str, int],
    *,
    pump_gate_setter: Callable[[Any, int, float], None],
) -> None:
    """设置泵浦载波正弦并打开输出与泵浦门控。"""
    pump_rf = devices["pump_rf"]
    validate_safety_limit(
        "Pump_modulation",
        params.pump_carrier_amplitude_vpp,
    )
    pump_rf.setup_sine(
        params.pump_carrier_frequency_hz,
        params.pump_carrier_amplitude_vpp,
        offset=0.0,
        phase=0.0,
        channel=channels["pump_carrier"],
    )
    pump_rf.set_output(True, channel=channels["pump_carrier"])
    pump_gate_setter(
        pump_rf,
        channels["pump_gate"],
        params.pump_gate_voltage_v,
    )


def _configure_workpoint_temperature(
    params: Any,
    devices: dict[str, Any],
    channels: dict[str, int],
    *,
    cancellation: Any,
    temperature_stability_waiter: Callable[..., float],
) -> float | None:
    """打开温控开关并下发目标温度，返回实际温度。"""
    set_temperature_switch(
        devices["temp_switch"],
        True,
        channel=channels["temp_switch"],
    )
    temperature_status = configure_temperature_control(
        devices.get("tec"),
        params.temperature_c,
        channel=1,
        cancellation=cancellation,
        stability_waiter=temperature_stability_waiter,
    )
    return temperature_status.actual_temperature_c


def _configure_workpoint_demodulator(
    params: Any,
    devices: dict[str, Any],
    *,
    demod_frequency_hz: float,
) -> tuple[float, float]:
    """配置 HF2 输入、振荡器与解调器，返回实际速率与相位回读。"""
    hf2 = devices["hf2"]
    demod.configure_signal_input(
        hf2,
        SignalInputConfig(
            input_index=0,
            range=params.hf2_signal_range_v,
            diff=False,
        ),
    )
    demod.configure_oscillator(
        hf2,
        OscillatorConfig(
            osc_index=params.demod_osc_idx,
            frequency=demod_frequency_hz,
        ),
    )
    phase_shift_deg = float(
        hf2.get_double(f"{hf2.demod_path(params.demod_idx)}/phaseshift")
    )
    actual_rate = float(
        demod.configure_demodulator(
            hf2,
            DemodulatorConfig(
                demod_index=params.demod_idx,
                enable=True,
                rate=params.response_rate_sa_s,
                input_channel=0,
                osc_select=params.demod_osc_idx,
                harmonic=1,
                time_constant=params.response_time_constant_s,
                order=params.response_demod_order,
                phase=phase_shift_deg,
            ),
            for_acquisition=True,
        )
    )
    return actual_rate, phase_shift_deg


def _workpoint_metadata(
    params: Any,
    *,
    demod_frequency_hz: float,
    actual_rate: float,
    phase_shift_deg: float,
) -> dict[str, Any]:
    """汇总解调器索引、频率与响应参数元数据。"""
    return {
        "demod_idx": params.demod_idx,
        "oscillator_idx": params.demod_osc_idx,
        "oscillator_frequency_hz": demod_frequency_hz,
        "requested_response_rate_sa_s": params.response_rate_sa_s,
        "actual_response_rate_sa_s": actual_rate,
        "response_time_constant_s": params.response_time_constant_s,
        "response_order": params.response_demod_order,
        "phase_shift_deg": phase_shift_deg,
    }


def configure_mx_z_optimal_control_workpoint(
    params: Any,
    devices: dict[str, Any],
    channels: dict[str, int],
    mapping: dict[str, dict[str, Any]],
    theory: Any,
    applied: Any,
    *,
    demod_frequency_hz: float,
    cancellation: Any,
    xy_output_configurator: Callable[[], None],
    reference_clock_configurator: Callable[
        [dict[str, Any], dict[str, dict[str, Any]]],
        dict[str, dict[str, str]],
    ],
    pump_gate_setter: Callable[[Any, int, float], None],
    temperature_stability_waiter: Callable[..., float],
    configure_main_field_output: bool = True,
) -> tuple[float, float | None, dict[str, dict[str, str]], dict[str, Any]]:
    """配置 Z 最优控制实验共用的 Mx 工作点。

    ``configure_main_field_output=False`` 用于 GS200 物理断开、由 DG4000
    同一 Z 线圈提供偏置的实验；默认值保持原有 GS200 工作流行为。
    """
    clock_sources = reference_clock_configurator(devices, mapping)
    _configure_workpoint_common_outputs(
        params,
        devices,
        channels,
        mapping,
        xy_output_configurator=xy_output_configurator,
        configure_main_field_output=configure_main_field_output,
    )
    _configure_pump_and_probe_lasers(params, devices, channels)
    _configure_pump_rf_output(
        params,
        devices,
        channels,
        pump_gate_setter=pump_gate_setter,
    )
    actual_temperature_c = _configure_workpoint_temperature(
        params,
        devices,
        channels,
        cancellation=cancellation,
        temperature_stability_waiter=temperature_stability_waiter,
    )
    actual_rate, phase_shift_deg = _configure_workpoint_demodulator(
        params,
        devices,
        demod_frequency_hz=demod_frequency_hz,
    )

    configure_z_optimal_control_output(
        params,
        devices["z_field"],
        channels["z_field"],
        theory,
        applied,
    )
    devices["z_field"].set_output(True, channel=channels["trigger"])
    return (
        actual_rate,
        actual_temperature_c,
        clock_sources,
        _workpoint_metadata(
            params,
            demod_frequency_hz=demod_frequency_hz,
            actual_rate=actual_rate,
            phase_shift_deg=phase_shift_deg,
        ),
    )
