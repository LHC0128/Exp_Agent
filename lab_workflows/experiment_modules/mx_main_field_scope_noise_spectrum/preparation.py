"""无硬件预检、连接、初始条件、SDS 配置与显式安全恢复。

X/Y/Z 经 ``steps.field_drive.resolve_drive`` 按映射取 DG 通道或 MFLI 信号输出（只用直流）；
其余设备的连接与收尾沿用 ``steps.mx_continuous_pump`` 的设备族约定。
"""
from __future__ import annotations
from dataclasses import asdict
from pathlib import Path
import time
from typing import Any
import numpy as np
from gs200 import GS200Instrument
from sds_acquisition import AcquisitionConfig, SDSAcquisition, SDSInstrument
from tec_controller import TECInstrument
from ...common import find_project_root, load_mapping, load_safety_limits, validate_safety_limit, validate_safety_limits
from ...devices import create_signal_generator
from ...instrument_config import validate_mapping_usage
from ...experiment_runtime import check_cancelled
from ...steps import (
    ScopeCaptureSettings, configure_fixed_rate_scope,
    configure_temperature_control, create_run_directory, next_auto_offset, next_auto_range_scale,
    set_temperature_switch, synchronize_connected_clocks,
)
from ...steps import mx_continuous_pump
from ...steps.field_drive import (BACKEND_DG, FieldDrive, drive_limit_keys, drive_requirement_errors, mapping_entry,
    resolve_drive)
from ...steps.routed_signal_generator import connect_signal_generator_routes
from ...steps.safety_shutdown import SafetyShutdownReport, ShutdownAction, run_safety_shutdown
from ...steps.session import DeviceSession
from ...steps.state import StateGuard
from ...steps.temperature import tec_mapping
from ..mx_z_field_calibration.preparation import _initial_state_snapshot
from ..mx_main_field_calibration.excitation import _set_pump_gate_on
from .models import MxMainFieldScopeNoiseSpectrumParams
from .run_format import (EXPERIMENT_ID, DATA_TYPE, DRIVE_REQUIREMENTS, FIELD_KEYS, RAW_FORMAT_VERSION,
    REQUIRED_MAPPING_KEYS)
from .scan import build_scan_axes

EXECUTION_MODE = "typed_workflow"
SCOPE_MEMORY_MANAGEMENT = "FSRate"
SCOPE_RECORD_MAX_ATTEMPTS = 3


def preflight(params, root):
    root = Path(root)
    validate_mapping_usage(REQUIRED_MAPPING_KEYS, root)
    if errors := params.validate(root):
        raise ValueError("；".join(errors))
    mapping = load_mapping(root)
    if errors := drive_requirement_errors(DRIVE_REQUIREMENTS, mapping):
        raise ValueError("；".join(errors))
    # X/Y 直流补偿按当前端点的全部限值键（MFLI 另含端口键）核对。
    limits = load_safety_limits(root)
    for key, value in (("X_magnetic_field", params.x_dc_field_v), ("Y_magnetic_field", params.y_dc_field_v)):
        validate_safety_limits(drive_limit_keys(key, mapping_entry(mapping, key)), value, limits)
    return params, mapping


def _sleep(seconds: float) -> None:
    """支持 GUI 取消的短间隔等待。"""
    deadline = time.monotonic() + max(0.0, float(seconds))
    while time.monotonic() < deadline:
        check_cancelled()
        time.sleep(min(0.1, max(0.0, deadline - time.monotonic())))


def _validate_main_field_current(current_ma: float) -> float:
    """只执行全局安全校验；主场标定允许按实验约定外推。"""
    return float(validate_safety_limit("main_magnetic_field", float(current_ma)))


def _scope_settings(
    params: MxMainFieldScopeNoiseSpectrumParams,
) -> ScopeCaptureSettings:
    """将实验参数转换为共享 SDS 采集设置。"""
    return ScopeCaptureSettings(
        sample_rate_sa_s=params.scope_sample_rate_sa_s,
        duration_s=params.scope_duration_s,
        pd_channel=params.scope_pd_channel,
        trigger_mode=params.scope_trigger_mode,
        initial_scale_v_div=params.scope_initial_scale_v_div,
        offset_v=params.scope_offset_v,
        vertical_divisions=params.scope_vertical_divisions,
        scale_min_v_div=params.scope_scale_min_v_div,
        scale_max_v_div=params.scope_scale_max_v_div,
        auto_range_low_fraction=params.scope_auto_range_low_fraction,
        auto_range_high_fraction=params.scope_auto_range_high_fraction,
        auto_offset_tolerance_fraction=(
            params.scope_auto_offset_tolerance_fraction
        ),
        auto_range_max_attempts=params.scope_auto_range_max_attempts,
        welch_nperseg=params.welch_nperseg,
        maximum_frequency_hz=params.control_frequency_stop_hz,
        coupling="AC" if params.scope_ac_coupling else "DC",
        record_max_attempts=SCOPE_RECORD_MAX_ATTEMPTS,
        memory_management=SCOPE_MEMORY_MANAGEMENT,
    )


def _next_auto_range_scale(
    params: MxMainFieldScopeNoiseSpectrumParams,
    current_scale_v_div: float,
    peak_deviation_v: float,
) -> float:
    """根据波形相对中心的峰值偏差返回下一次采集使用的量程。"""
    return next_auto_range_scale(
        _scope_settings(params), current_scale_v_div, peak_deviation_v
    )


def _next_auto_offset(
    params: MxMainFieldScopeNoiseSpectrumParams,
    current_scale_v_div: float,
    current_offset_v: float,
    waveform_min_v: float,
    waveform_max_v: float,
) -> float:
    """按 SDS 符号约定返回使波形上下边界居中的通道偏置。"""
    return next_auto_offset(
        _scope_settings(params),
        current_scale_v_div,
        current_offset_v,
        waveform_min_v,
        waveform_max_v,
    )


def _connect_devices(
    mapping: dict[str, dict[str, Any]],
    session: DeviceSession,
) -> tuple[dict[str, Any], dict[str, int]]:
    """连接除 X/Y/Z 场与 HF2 外的设备；语义名与 ``mx_continuous_pump`` 一致，场由 ``resolve_field_drives`` 解析。"""
    devices: dict[str, Any] = {}
    channels: dict[str, int] = {}
    gs_cfg = mapping["main_magnetic_field"]
    devices["gs200"] = session.connect("gs200", gs_cfg["resource"], lambda: GS200Instrument(gs_cfg["resource"]))
    for name, routes in (
        ("laser", {"pump_laser": ("Pump_laser_power", mapping["Pump_laser_power"]),
                   "probe_laser": ("Probe_laser_power", mapping["Probe_laser_power"])}),
        ("pump_rf", {"pump_carrier": ("Pump_modulation", mapping["Pump_modulation"]),
                     "pump_gate": ("Time_sequence", mapping["Time_sequence"])}),
    ):
        devices[name], routed_channels = connect_signal_generator_routes(session, name, routes)
        channels.update(routed_channels)
    temp_cfg = mapping["Temp_Switch"]
    devices["temp_switch"] = session.connect("temp_switch", temp_cfg["resource"], lambda: create_signal_generator(temp_cfg))
    channels["temp_switch"] = int(temp_cfg["channel"])
    scope_cfg = mapping["scope_waveform"]
    devices["scope"] = session.connect("scope", scope_cfg["resource"], lambda: SDSInstrument(scope_cfg["resource"]))
    devices["acquirer"] = session.bind("acquirer", SDSAcquisition(devices["scope"]))
    tec_cfg = tec_mapping(mapping)
    devices["tec"] = None if tec_cfg is None else session.connect_optional(
        "tec", tec_cfg["resource"], lambda: TECInstrument(port=tec_cfg["resource"]), device_label="TEC103")
    return devices, channels


def resolve_field_drives(mapping, session, root) -> dict[str, FieldDrive]:
    """按映射解析 X/Y/Z 驱动；与已连接的信号源同台时复用会话连接。"""
    return {key: resolve_drive(key, session=session, mapping=mapping, needs=DRIVE_REQUIREMENTS[key], root=root)
            for key in FIELD_KEYS}


# 场在旧设备族里的语义名：(设备名, 通道名, 映射键)；时钟记录与初态回读沿用。
_FIELD_NAMES = (("z_field", "z_field", "Z_magnetic_field"), ("xy_field", "x_field", "X_magnetic_field"),
                ("xy_field", "y_rf", "Y_magnetic_field"))


def _field_view(drives: dict[str, FieldDrive]) -> tuple[dict[str, Any], dict[str, int]]:
    """DG 后端的场按旧语义名列出设备与通道，供初态输出回读；MFLI 后端由驱动写后回读。"""
    devices: dict[str, Any] = {}
    channels: dict[str, int] = {}
    for name, channel_name, key in _FIELD_NAMES:
        drive = drives.get(key)
        if drive is not None and drive.backend == BACKEND_DG and devices.setdefault(name, drive.device) is drive.device:
            channels[channel_name] = drive.channel
    return devices, channels


def _device_snapshot(
    mapping: dict[str, dict[str, Any]],
    devices: dict[str, Any],
    channels: dict[str, int],
    drives: dict[str, FieldDrive] | None = None,
) -> dict[str, Any]:
    field_devices, field_channels = _field_view(drives or {})
    snapshot = _initial_state_snapshot(field_devices | devices, field_channels | channels)
    keys = (
        "main_magnetic_field",
        "X_magnetic_field",
        "Y_magnetic_field",
        "Z_magnetic_field",
        "Pump_laser_power",
        "Probe_laser_power",
        "Pump_modulation",
        "Time_sequence",
        "Temp_Switch",
        "scope_waveform",
        "temperature",
    )
    snapshot["mapping"] = {key: mapping[key] for key in keys if key in mapping}
    return snapshot


def configure_clocks(devices, mapping, drives):
    # 场驱动设备沿用 z_field/xy_field 记录名；X 与 Y 不同台时另记 x_field。按设备去重。
    field_devices = {"z_field": drives["Z_magnetic_field"].device, "xy_field": drives["Y_magnetic_field"].device,
                     "x_field": drives["X_magnetic_field"].device}
    return synchronize_connected_clocks(
        field_devices | devices,
        mapping,
        {
            "z_field": "Z_magnetic_field",
            "xy_field": "Y_magnetic_field",
            "x_field": "X_magnetic_field",
            "laser": "Pump_laser_power",
            "pump_rf": "Pump_modulation",
            "temp_switch": "Temp_Switch",
        },
        settle_wait=_sleep,
    )


def configure_initial_outputs(params, devices, channels, mapping, drives):
    # Z 归零关闭；X/Y 直流补偿非零开输出、严格零关输出（驱动内按映射键与端口键校验）。
    drives["Z_magnetic_field"].safe_off()
    drives["X_magnetic_field"].set_dc(params.x_dc_field_v)
    drives["Y_magnetic_field"].set_dc(params.y_dc_field_v)

    laser = devices["laser"]
    validate_safety_limit("Pump_laser_power", params.pump_laser_power_v)
    laser.setup_dc(params.pump_laser_power_v, channel=channels["pump_laser"])
    laser.set_output(True, channel=channels["pump_laser"])
    validate_safety_limit("Probe_laser_power", params.probe_laser_power_v)
    laser.setup_dc(params.probe_laser_power_v, channel=channels["probe_laser"])
    laser.set_output(True, channel=channels["probe_laser"])

    axes = build_scan_axes(params)
    initial_current_ma = _validate_main_field_current(
        float(axes["main_field_current_ma"][0])
    )
    gs200 = devices["gs200"]
    gs_cfg = mapping["main_magnetic_field"]
    if gs_cfg.get("source_function"):
        gs200.set_source_function(gs_cfg["source_function"])
    limits = load_safety_limits()
    gs200.set_current_limit(float(limits["main_magnetic_field"]["max"]) / 1000.0)
    gs200.set_current(initial_current_ma / 1000.0)
    gs200.set_output(True)

    set_temperature_switch(devices["temp_switch"], True, channel=channels["temp_switch"])


def configure_pump(params, devices, channels):
    pump_rf = devices["pump_rf"]
    validate_safety_limit("Pump_modulation", params.pump_carrier_amplitude_vpp)
    pump_rf.setup_sine(
        params.pump_carrier_frequency_hz,
        params.pump_carrier_amplitude_vpp,
        offset=0.0,
        phase=0.0,
        channel=channels["pump_carrier"],
    )
    pump_rf.set_output(True, channel=channels["pump_carrier"])
    _set_pump_gate_on(
        pump_rf,
        channels["pump_gate"],
        params.pump_gate_voltage_v,
    )



def safe_shutdown(
    devices: dict[str, Any],
    channels: dict[str, int],
    params: Any,
    main_field_guard: StateGuard | None = None,
    *, drives: dict[str, FieldDrive] | None = None, disconnect_tec: bool = True, configure_pump: bool = True,
    scope_channel: int | None = None,
) -> SafetyShutdownReport:
    """先按映射端点归零关闭 Z/X/Y，再按设备族约定停 SDS、恢复耦合、Pump、温控与 GS200。"""
    fields = run_safety_shutdown(
        extra_actions=[ShutdownAction(f"{key} 归零关闭失败", drives[key].safe_off) for key in FIELD_KEYS
                       if key in (drives or {})],
        preserved_outputs=())
    report = mx_continuous_pump.safe_shutdown(devices, channels, params, main_field_guard,
        disconnect_tec=disconnect_tec, configure_pump=configure_pump, scope_channel=scope_channel)
    return SafetyShutdownReport(action_errors=(*fields.action_errors, *report.action_errors),
        disconnect_errors=report.disconnect_errors, preserved_outputs=report.preserved_outputs)


def _configure_scope(
    params: MxMainFieldScopeNoiseSpectrumParams,
    devices: dict[str, Any],
) -> tuple[AcquisitionConfig, dict[str, Any]]:
    """以固定采样率模式配置 SDS CH1 AUTO 采集并验证真实 Nyquist。"""
    return configure_fixed_rate_scope(
        _scope_settings(params), devices, sleep=_sleep
    )


def initial_state(params) -> dict[str, Any]:
    axes = build_scan_axes(params)
    state: dict[str, Any] = dict(
        experiment_id=EXPERIMENT_ID,
        data_type=DATA_TYPE,
        execution_mode=EXECUTION_MODE,
        geometry={
            "main_field": "Z scanned by GS200",
            "pump": "Z",
            "probe": "X",
            "pd_detection": "SDS CH1 raw waveform",
            "z_auxiliary_field": "0 V output OFF",
            "x_dc_field": {
                "voltage_v": params.x_dc_field_v,
                "output_on": params.x_dc_field_v != 0.0,
            },
            "y_dc_field": {
                "voltage_v": params.y_dc_field_v,
                "output_on": params.y_dc_field_v != 0.0,
            },
        },
        analysis_during_acquisition=False,
        acquisition_signals=["SDS CH1 PD voltage"],
        control_axis={
            "definition": "control_Hz = Larmor_Hz = K_f_Hz_per_mA * current_mA + f_0mA_Hz",
            "start_hz": params.control_frequency_start_hz,
            "stop_hz": params.control_frequency_stop_hz,
            "points": params.control_frequency_points,
            "main_field_current_start_ma": float(axes["main_field_current_ma"][0]),
            "main_field_current_stop_ma": float(axes["main_field_current_ma"][-1]),
        },
        main_field_calibration={
            "source_run": params.main_field_calibration_source_run,
            "slope_hz_per_ma": params.main_field_calibration_hz_per_ma,
            "intercept_hz": params.main_field_calibration_intercept_hz,
            "extrapolation_enabled": True,
        },
        scope_request={
            "pd_channel": params.scope_pd_channel,
            "trigger_mode": params.scope_trigger_mode,
            "frame_trigger_action": "FTRIG",
            "requires_input_trigger_edge": False,
            "coupling": "AC" if params.scope_ac_coupling else "DC",
            "memory_management": SCOPE_MEMORY_MANAGEMENT,
            "sample_rate_sa_s": params.scope_sample_rate_sa_s,
            "duration_s": params.scope_duration_s,
            "requested_points": params.scope_requested_points,
        },
        auto_range={
            "initial_scale_v_div": params.scope_initial_scale_v_div,
            "scale_min_v_div": params.scope_scale_min_v_div,
            "scale_max_v_div": params.scope_scale_max_v_div,
            "vertical_divisions": params.scope_vertical_divisions,
            "low_fraction": params.scope_auto_range_low_fraction,
            "high_fraction": params.scope_auto_range_high_fraction,
            "offset_tolerance_fraction": (
                params.scope_auto_offset_tolerance_fraction
            ),
            "max_attempts": params.scope_auto_range_max_attempts,
            "persists_across_points": True,
        },
        temperature_gating={
            "scope": "every_scope_attempt",
            "off_voltage_v": 0.0,
            "on_voltage_v": 5.0,
            "off_settle_s": params.system_settle_s,
            "post_acquisition_wait_s": params.temp_switch_on_settle_s,
        },
        estimated_scan_duration_s=params.control_frequency_points
        * (
            params.system_settle_s
            + _scope_settings(params).capture_wait_s
            + params.temp_switch_on_settle_s
        ),
    )
    state.update(raw_format_version=RAW_FORMAT_VERSION, completion_status="running")
    return state
