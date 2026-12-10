"""Mx Y RF 无硬件预检、设备连接、初始条件与安全收尾。

连接顺序、初态回读、时钟同步与标准收尾复用 Mx 系列共享准备骨架；本模块保留预检、
光功率与 TEC 控制差异。
"""
from __future__ import annotations
from typing import Any
from gs200 import GS200Instrument
from tec_controller import TECInstrument
from ...common import load_mapping, validate_safety_limit
from ...devices import create_signal_generator, create_lockin
from ...lockin_compatibility import require_lockin_compatibility
from ...instrument_config import validate_mapping_usage
from ...steps import (initialize_lockin_inputs, synchronize_connected_clocks,
    set_temperature_switch, configure_temperature_control, DGChannelShutdown, ShutdownAction,
    TemperatureSwitchRestore, DisconnectTarget, STANDARD_PRESERVED_OUTPUTS, SafetyShutdownReport,
    run_safety_shutdown)
from ...experiments import mx_preparation
from .excitation import _set_pump_gate_on, _set_y_rf_zero_off, configure_pump, configure_response
from ._helpers import _sleep
from .run_format import REQUIRED_MAPPING_KEYS


def preflight(params, root):
    validate_mapping_usage(REQUIRED_MAPPING_KEYS, root)
    errors = params.validate(root)
    if errors:
        raise ValueError("；".join(errors))
    mapping = load_mapping(root)
    require_lockin_compatibility("mx-y-rf-sensitivity", params.to_external(), mapping=mapping)
    return params, mapping


_identity = mx_preparation.identity


def _initial_state_snapshot(devices: dict[str, Any], channels: dict[str, int]) -> dict[str, Any]:
    return mx_preparation.initial_state_snapshot(devices, channels)


def _configure_reference_clocks(
    devices: dict[str, Any],
    mapping: dict[str, dict[str, Any]],
    *,
    profile: dict[str, str] | None = None,
) -> dict[str, dict[str, str]]:
    """同步本工作流使用的全部信号源和 HF2，并强制回读验证。"""
    return mx_preparation.configure_reference_clocks(devices, mapping, profile=profile, settle_wait=_sleep)


def _connect_devices(
    mapping: dict[str, dict[str, Any]],
    session,
    *,
    connect_tec: bool = True,
) -> tuple[dict[str, Any], dict[str, int]]:
    return mx_preparation.connect_devices(
        mapping, session,
        factories={"signal_generator": create_signal_generator, "lockin": create_lockin,
                   "gs200": GS200Instrument, "tec": TECInstrument},
        connect_tec=connect_tec)


def safe_shutdown(
    devices: dict[str, Any], channels: dict[str, int], params,
    *, disconnect_tec: bool = True,
) -> SafetyShutdownReport:
    """关闭 Z/XY 磁场，按调用方提供的已执行配置保持 Pump 连续常开。"""
    return mx_preparation.safe_shutdown(
        devices, channels, params,
        z_label="Z 辅助场",
        pump_gate_on=lambda device, channel: _set_pump_gate_on(
            device, channel, params.pump_gate_voltage_v),
        disconnect_tec=disconnect_tec,
        preserved_outputs=(*STANDARD_PRESERVED_OUTPUTS, "Time_sequence"))


def _configure_temperature_control(
    params,
    devices: dict[str, Any],
    channels: dict[str, int],
    *,
    control_tec: bool,
) -> float | None:
    """开启温控开关，并按实验选择是否连接和配置 TEC。"""
    set_temperature_switch(
        devices["temp_switch"],
        True,
        channel=channels["temp_switch"],
    )
    if not control_tec:
        print("温控开关已开启；当前实验不连接 TEC，也不等待温度稳定")
        return None

    status = configure_temperature_control(
        devices.get("tec"),
        params.temperature_c,
        channel=1,
    )
    return status.actual_temperature_c


def configure_initial_outputs(params, devices, channels, mapping):
    """归零辅助场并设置主场与光功率，保持温控开启。"""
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
    validate_safety_limit("rf_coil", 0.0)
    _set_y_rf_zero_off(xy_field, channels['y_rf'])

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
    gs200.set_current_limit(0.01)
    validate_safety_limit("main_magnetic_field", params.main_magnetic_field_ma)
    gs200.set_current(params.main_magnetic_field_ma / 1000.0)
    gs200.set_output(True)

    set_temperature_switch(devices["temp_switch"], True, channel=channels["temp_switch"])


def _configure_outputs(params, devices, channels, mapping, *, control_tec=True):
    """保留旧工作点配置入口；完整与分步使用相同职责函数。"""
    clocks = _configure_reference_clocks(devices, mapping)
    configure_initial_outputs(params, devices, channels, mapping)
    configure_pump(params, devices, channels)
    _configure_temperature_control(params, devices, channels, control_tec=control_tec)
    return configure_response(params, devices, channels), clocks
