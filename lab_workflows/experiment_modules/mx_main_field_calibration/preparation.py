"""Mx 主磁场标定的预检、设备连接、状态回读与安全恢复。

连接顺序、初态回读、时钟同步与标准收尾复用 Mx 系列共享准备骨架；本模块保留预检、
射频源校验与初始输出。X/Y/Z 线圈经驱动路径按映射解析，Y 射频源（DG 通道或 MFLI 信号输出）
的归零收尾由共享收尾按驱动执行。
"""
from __future__ import annotations
from dataclasses import asdict
from typing import Any
from gs200 import GS200Instrument
from tec_controller import TECInstrument
from ...common import load_mapping, validate_safety_limit
from ...devices import create_signal_generator, create_lockin
from ...instrument_config import validate_mapping_usage
from ...lockin_compatibility import require_lockin_compatibility
from ...steps import (initialize_lockin_inputs, synchronize_connected_clocks,
    MainFieldState, DGChannelShutdown, TemperatureSwitchRestore,
    DisconnectTarget, STANDARD_PRESERVED_OUTPUTS, SafetyShutdownReport, run_safety_shutdown,
    set_temperature_switch, configure_temperature_control)
from ...steps.state import StateGuard
from ...experiments import mx_preparation
from .models import (
    MFLI_OUTPUT_MIXER_IDX,
    MFLI_READOUT_CHOICES,
    MFLI_READOUT_DEMOD_IDX,
    MFLI_READOUT_RULE,
    MxMainFieldCalibrationParams,
    RF_SOURCE_AUTO,
    RF_SOURCE_MFLI,
)
from .rf_source import (
    Y_FIELD_KEY,
    create_rf_source,
    require_mfli_connected_capabilities,
    require_mfli_declared_capabilities,
    resolve_rf_kind,
)
from .run_format import DRIVE_REQUIREMENTS, EXPERIMENT_ID, REQUIRED_MAPPING_KEYS
from .excitation import _set_pump_gate_on, configure_pump, configure_response
from ._helpers import _sleep


def _readout_on_y_mfli(mapping) -> bool:
    """Y 的 MFLI 信号输出与原子读出是否在同一台锁相上。"""
    return mapping[Y_FIELD_KEY].get("device_id") == mapping["lockin_demod0"].get("device_id")


def _validate_rf_source(params, mapping, root) -> str:
    """射频源与映射一致性、驱动能力、Y 全部电压点（映射键与端口限值）及 MFLI 读出约定；返回实际射频源。"""
    kind = resolve_rf_kind(params.rf_source, mapping)
    mx_preparation.check_field_drives(DRIVE_REQUIREMENTS, mapping, root,
                                      sine=((Y_FIELD_KEY, params.y_rf_amplitude_vpp, 0.0),))
    if kind == RF_SOURCE_MFLI:
        if params.demod_idx not in MFLI_READOUT_CHOICES or params.demod_osc_idx != params.demod_idx:
            raise ValueError(MFLI_READOUT_RULE)
        if _readout_on_y_mfli(mapping) and params.demod_idx == MFLI_READOUT_DEMOD_IDX:
            require_mfli_declared_capabilities(mapping["lockin_demod0"].get("capabilities"))
        mx_preparation.check_y_output_mixer(mapping, params.demod_idx, MFLI_OUTPUT_MIXER_IDX)
    return kind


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
    rf_source: str = RF_SOURCE_AUTO,
    readout_demod_idx: int = MFLI_READOUT_DEMOD_IDX,
) -> tuple[dict[str, Any], dict[str, int]]:
    """连接设备并按映射解析 X/Y/Z 线圈驱动；Y 与读出同在一台 MFLI 且读出用 Demod 4 时按实机核对 MF-MD。"""
    kind = resolve_rf_kind(rf_source, mapping)
    devices, channels = mx_preparation.connect_devices(
        mapping, session,
        factories={"signal_generator": create_signal_generator, "lockin": create_lockin,
                   "gs200": GS200Instrument, "tec": TECInstrument},
        drives=DRIVE_REQUIREMENTS)
    if kind == RF_SOURCE_MFLI and _readout_on_y_mfli(mapping) and readout_demod_idx == MFLI_READOUT_DEMOD_IDX:
        require_mfli_connected_capabilities(devices["hf2"].capabilities)
    return devices, channels


def safe_shutdown(
    devices: dict[str, Any],
    channels: dict[str, int],
    params: MxMainFieldCalibrationParams,
    main_field_guard: StateGuard | None = None,
    *,
    disconnect_tec: bool = True,
) -> SafetyShutdownReport:
    """Z、X、Y 驱动依次 safe_off（Y 在 MFLI 上时关输出、混频幅度与偏置归零并回读），再恢复温控与 GS200。"""
    report = mx_preparation.safe_shutdown(
        devices, channels, params,
        z_label="Z 辅助场",
        pump_gate_on=lambda device, channel: _set_pump_gate_on(
            device, channel, params.pump_gate_voltage_v),
        disconnect_tec=disconnect_tec,
        preserved_outputs=(*STANDARD_PRESERVED_OUTPUTS, "Time_sequence"))
    guard_errors = tuple(main_field_guard.restore()) if main_field_guard else ()
    return SafetyShutdownReport(
        action_errors=(*report.action_errors, *guard_errors),
        disconnect_errors=report.disconnect_errors,
        preserved_outputs=report.preserved_outputs,
    )


def configure_initial_outputs(params, devices, channels, mapping, rf_source=None):
    # Z/X 写 0 V DC 并关输出（驱动关 Burst/调制并按映射键与端口限值校验）；Y 关输出归零。
    mx_preparation.field_drive(devices, "Z_magnetic_field").set_dc(0.0)
    mx_preparation.field_drive(devices, "X_magnetic_field").set_dc(0.0)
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
