"""Mx 主磁场标定的预检、设备连接、状态回读与安全恢复。

连接顺序、初态回读、时钟同步与标准收尾复用 Mx 系列共享准备骨架；本模块保留预检、
射频源校验、初始输出与 MFLI 专属收尾动作。
"""
from __future__ import annotations
from dataclasses import asdict
from typing import Any
from gs200 import GS200Instrument
from tec_controller import TECInstrument
from ...common import load_mapping, load_safety_limits, validate_safety_limit
from ...devices import create_signal_generator, create_lockin
from ...instrument_config import validate_mapping_usage
from ...lockin_compatibility import require_lockin_compatibility
from ...steps import (initialize_lockin_inputs, synchronize_connected_clocks,
    MainFieldState, DGChannelShutdown, ShutdownAction, TemperatureSwitchRestore,
    DisconnectTarget, STANDARD_PRESERVED_OUTPUTS, SafetyShutdownReport, run_safety_shutdown,
    set_temperature_switch, configure_temperature_control)
from ...steps.state import StateGuard
from ...experiments import mx_preparation
from .models import (
    MFLI_READOUT_DEMOD_IDX,
    MFLI_READOUT_OSC_IDX,
    MxMainFieldCalibrationParams,
    RF_SOURCE_DG4000,
    RF_SOURCE_MFLI,
)
from .rf_source import (
    create_rf_source,
    mfli_signal_output_key,
    require_mfli_connected_capabilities,
    require_mfli_declared_capabilities,
    select_mfli_output_range,
)
from .run_format import EXPERIMENT_ID, REQUIRED_MAPPING_KEYS
from .excitation import _set_pump_gate_on, configure_pump, configure_response
from ._helpers import _sleep


def _validate_rf_source(params, mapping, root) -> None:
    """射频源相关的映射、能力与安全限值检查；MFLI 的 MF-MOD 连接后按实机核对。"""
    limits = load_safety_limits(root)
    if params.rf_source == RF_SOURCE_MFLI:
        lockin_cfg = mapping.get("lockin_demod0") or {}
        if str(lockin_cfg.get("model", "")).upper() != "MFLI":
            raise ValueError("RF_SOURCE=MFLI 时 lockin_demod0 必须映射 MFLI")
        require_mfli_declared_capabilities(lockin_cfg.get("capabilities"))
        if params.demod_idx != MFLI_READOUT_DEMOD_IDX or params.demod_osc_idx != MFLI_READOUT_OSC_IDX:
            raise ValueError("MFLI 射频源下原子读出固定 Demod 4 / Osc 4（DEMOD_IDX=DEMOD_OSC_IDX=3）")
        key = mfli_signal_output_key(mapping)
        rule = limits.get(key) or {}
        if any(rule.get(bound) is None for bound in ("min", "max")):
            raise ValueError(f"尚未确认 {key} 的安全电压范围，禁止写入 MFLI 射频输出")
        vpk = params.y_rf_amplitude_vpk
        select_mfli_output_range(vpk)
        for value in (0.0, vpk, -vpk):
            validate_safety_limit(key, value, limits)
        return
    validate_safety_limit("rf_coil", params.y_rf_amplitude_vpp, limits)


def preflight(params, root):
    validate_mapping_usage(REQUIRED_MAPPING_KEYS, root)
    if errors := params.validate(root):
        raise ValueError("；".join(errors))
    mapping = load_mapping(root)
    require_lockin_compatibility(EXPERIMENT_ID, params.to_external(), mapping=mapping)
    _validate_rf_source(params, mapping, root)
    return params, mapping


_identity = mx_preparation.identity


def _initial_state_snapshot(
    devices: dict[str, Any],
    channels: dict[str, int],
    main_field_state: MainFieldState,
) -> dict[str, Any]:
    return mx_preparation.initial_state_snapshot(
        devices, channels,
        extra={"main_field_before_configuration": asdict(main_field_state)})


def _configure_reference_clocks(
    devices: dict[str, Any], mapping: dict[str, dict[str, Any]]
) -> dict[str, dict[str, str]]:
    return mx_preparation.configure_reference_clocks(devices, mapping, settle_wait=_sleep)


def _connect_devices(
    mapping: dict[str, dict[str, Any]],
    session,
    rf_source: str = RF_SOURCE_DG4000,
) -> tuple[dict[str, Any], dict[str, int]]:
    devices, channels = mx_preparation.connect_devices(
        mapping, session,
        factories={"signal_generator": create_signal_generator, "lockin": create_lockin,
                   "gs200": GS200Instrument, "tec": TECInstrument},
        include_y_rf=rf_source == RF_SOURCE_DG4000)
    if rf_source == RF_SOURCE_MFLI:
        lockin = devices["hf2"]
        if str(getattr(lockin, "model", "")).upper() != "MFLI":
            raise ValueError("RF_SOURCE=MFLI 时 lockin_demod0 必须映射 MFLI")
        require_mfli_connected_capabilities(lockin.capabilities)
    return devices, channels


def safe_shutdown(
    devices: dict[str, Any],
    channels: dict[str, int],
    params: MxMainFieldCalibrationParams,
    main_field_guard: StateGuard | None = None,
    *,
    rf_source: Any | None = None,
    disconnect_tec: bool = True,
) -> SafetyShutdownReport:
    extra_actions: list[ShutdownAction] = []
    if rf_source is not None and params.rf_source == RF_SOURCE_MFLI:
        extra_actions.append(ShutdownAction("关闭 MFLI Y 射频输出", rf_source.shutdown))
    report = mx_preparation.safe_shutdown(
        devices, channels, params,
        z_label="Z 辅助场",
        pump_gate_on=lambda device, channel: _set_pump_gate_on(
            device, channel, params.pump_gate_voltage_v),
        disconnect_tec=disconnect_tec,
        extra_actions=tuple(extra_actions),
        preserved_outputs=(*STANDARD_PRESERVED_OUTPUTS, "Time_sequence"))
    guard_errors = tuple(main_field_guard.restore()) if main_field_guard else ()
    return SafetyShutdownReport(
        action_errors=(*report.action_errors, *guard_errors),
        disconnect_errors=report.disconnect_errors,
        preserved_outputs=report.preserved_outputs,
    )


def configure_initial_outputs(params, devices, channels, mapping, rf_source=None):
    z_field = devices["z_field"]
    validate_safety_limit("Z_magnetic_field", 0.0)
    z_field.set_burst_state(False, channel=channels["z_field"])
    z_field.set_mod_state(False, channel=channels["z_field"])
    z_field.setup_dc(0.0, channel=channels["z_field"])
    z_field.set_output(False, channel=channels["z_field"])

    xy_field = devices["xy_field"]
    validate_safety_limit("X_magnetic_field", 0.0)
    xy_field.set_burst_state(False, channel=channels["x_field"])
    xy_field.set_mod_state(False, channel=channels["x_field"])
    xy_field.setup_dc(0.0, channel=channels["x_field"])
    xy_field.set_output(False, channel=channels["x_field"])
    if rf_source is not None:
        rf_source.initialize_safe_state()
    laser = devices["laser"]
    validate_safety_limit("Pump_laser_power", params.pump_laser_power_v)
    laser.setup_dc(params.pump_laser_power_v, channel=channels["pump_laser"])
    laser.set_output(True, channel=channels["pump_laser"])
    validate_safety_limit("Probe_laser_power", params.probe_laser_power_v)
    laser.setup_dc(params.probe_laser_power_v, channel=channels["probe_laser"])
    laser.set_output(True, channel=channels["probe_laser"])

    gs200 = devices["gs200"]
    gs_cfg = mapping["main_magnetic_field"]
    if gs_cfg.get("source_function"):
        gs200.set_source_function(gs_cfg["source_function"])
    validate_safety_limit("main_magnetic_field", 10.0)
    gs200.set_current_limit(0.01)

    set_temperature_switch(devices["temp_switch"], True, channel=channels["temp_switch"])


def _configure_outputs(params, devices, channels, mapping, rf_source=None):
    clocks = _configure_reference_clocks(devices, mapping)
    configure_initial_outputs(params, devices, channels, mapping, rf_source)
    temperature = configure_temperature_control(devices.get("tec"), params.temperature_c, channel=1)
    configure_pump(params, devices, channels)
    rate, _ = configure_response(params, devices, channels, rf_source)
    return rate, temperature.actual_temperature_c, clocks
