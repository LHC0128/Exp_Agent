"""无硬件预检、连接复用、时钟回读、初始输出与标准收尾。

连接顺序、初态回读、时钟同步与标准收尾复用 Mx 系列共享准备骨架；本模块保留预检、
Z 偏置设置、可选示波器与 TEC 控制差异。本实验的 X/Y/Z 线圈经驱动路径按映射解析
（``_connect_devices(..., drives=DRIVE_REQUIREMENTS)``）；``drives`` 缺省为旧 DG 路由，
供尚未迁移的借用方（Z 最优控制族）继续使用。
"""
from __future__ import annotations
from typing import Any
from gs200 import GS200Instrument
from sds_acquisition import SDSAcquisition, SDSInstrument
from tec_controller import TECInstrument
from ...common import load_mapping, validate_safety_limit
from ...devices import create_lockin, create_signal_generator
from ...instrument_config import validate_mapping_usage
from ...lockin_compatibility import require_lockin_compatibility
from ...steps import (initialize_lockin_inputs, synchronize_connected_clocks,
    DGChannelShutdown, ShutdownAction, TemperatureSwitchRestore, DisconnectTarget,
    STANDARD_PRESERVED_OUTPUTS, SafetyShutdownReport, run_safety_shutdown,
    set_temperature_switch, configure_temperature_control)
from ...experiments import mx_preparation
from .models import MxZFieldCalibrationParams
from .run_format import DRIVE_REQUIREMENTS, EXPERIMENT_ID, REQUIRED_MAPPING_KEYS, Y_FIELD_KEY, Y_OUTPUT_MIXER
from .excitation import _set_z_dc_bias, _set_pump_gate_on, configure_pump, configure_response
from ._helpers import _sleep


def preflight(params, root):
    validate_mapping_usage(REQUIRED_MAPPING_KEYS, root)
    if errors := params.validate(root):
        raise ValueError("；".join(errors))
    mapping = load_mapping(root)
    # 按当前映射核对线圈驱动能力与全部电压点：Z 偏置两端、Y 扫频幅度（偏置 0）。
    mx_preparation.check_field_drives(
        DRIVE_REQUIREMENTS, mapping, root,
        sine=((Y_FIELD_KEY, params.y_rf_amplitude_vpp, 0.0),),
        dc=(("Z_magnetic_field", (params.z_bias_start_v, params.z_bias_stop_v)),))
    mx_preparation.check_y_output_mixer(mapping, params.demod_idx, Y_OUTPUT_MIXER)
    require_lockin_compatibility(EXPERIMENT_ID, params.to_external(), mapping=mapping)
    return params, mapping


_identity = mx_preparation.identity


def _connect_devices(
    mapping: dict[str, dict[str, Any]],
    session,
    *,
    include_main_field: bool = True,
    include_scope: bool = False,
    drives=None,
) -> tuple[dict[str, Any], dict[str, int]]:
    """连接设备；``drives`` 给出 ``{映射键: 能力}`` 时 X/Y/Z 经驱动路径解析，缺省为旧 DG 路由。"""
    return mx_preparation.connect_devices(
        mapping, session,
        factories={"signal_generator": create_signal_generator, "lockin": create_lockin,
                   "gs200": GS200Instrument, "tec": TECInstrument,
                   "scope": SDSInstrument,
                   "acquirer": lambda scope: SDSAcquisition(scope)},
        include_main_field=include_main_field,
        include_scope=include_scope, drives=drives)


def _initial_state_snapshot(
    devices: dict[str, Any], channels: dict[str, int]
) -> dict[str, Any]:
    return mx_preparation.initial_state_snapshot(devices, channels)


def _configure_reference_clocks(
    devices: dict[str, Any], mapping: dict[str, dict[str, Any]]
) -> dict[str, dict[str, str]]:
    return mx_preparation.configure_reference_clocks(devices, mapping, settle_wait=_sleep)


def safe_shutdown(
    devices: dict[str, Any],
    channels: dict[str, int],
    params: MxZFieldCalibrationParams,
    *, disconnect_tec: bool = True,
) -> SafetyShutdownReport:
    return mx_preparation.safe_shutdown(
        devices, channels, params,
        z_label="Z DC 偏置",
        pump_gate_on=lambda device, channel: _set_pump_gate_on(
            device, channel, params.pump_gate_voltage_v),
        disconnect_tec=disconnect_tec,
        preserved_outputs=(*STANDARD_PRESERVED_OUTPUTS, "Time_sequence"))


def configure_initial_outputs(params, devices, channels, mapping):
    # Z/X 写 0 V DC 并关输出（驱动关 Burst/调制并按映射键与端口限值校验）；Z 另回读波形与开关。
    _set_z_dc_bias(mx_preparation.field_drive(devices, "Z_magnetic_field"), 0.0, output=False)
    mx_preparation.field_drive(devices, "X_magnetic_field").set_dc(0.0)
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
    validate_safety_limit("main_magnetic_field", params.main_magnetic_field_ma)
    gs200.set_current(params.main_magnetic_field_ma / 1000.0)
    gs200.set_output(True)
    set_temperature_switch(
        devices["temp_switch"], True, channel=channels["temp_switch"]
    )


def _configure_outputs(params, devices, channels, mapping):
    clocks = _configure_reference_clocks(devices, mapping)
    configure_initial_outputs(params, devices, channels, mapping)
    temperature = configure_temperature_control(devices.get("tec"), params.temperature_c, channel=1)
    configure_pump(params, devices, channels)
    rate = configure_response(params, devices, channels)
    return rate, temperature.actual_temperature_c, clocks
