"""静磁场预检、设备准备、温度设定与安全恢复。"""

from typing import Any
import os
from datetime import datetime

from gs200 import GS200Instrument
from tec_controller import TECInstrument

from ...common import load_mapping, load_safety_limits, validate_safety_limit, validate_safety_limits
from ...devices import create_lockin
from ...instrument_config import validate_mapping_usage
from ...lockin_compatibility import require_lockin_compatibility
from ...experiments.requirements import STATIC_SENSITIVITY
from ...steps import (
    DisconnectTarget, ShutdownAction, STANDARD_PRESERVED_OUTPUTS,
    TemperatureSwitchRestore, configure_temperature_control,
    wait_for_temperature_stable,
    connect_signal_generator_routes, initialize_lockin_inputs, run_safety_shutdown,
    synchronize_connected_clocks,
)
from ...steps.field_drive import drive_limit_keys, drive_requirement_errors, mapping_entry, resolve_drive
from ...steps.temperature import tec_channel, tec_mapping
from .acquisition import RuntimeCancellation, disable_z_sync, set_temp_switch, wait_for_settle, z_shutdown_actions
from .phase import demod_config
from lockin_amplifier import demod
from ...steps.temperature import TemperatureControlStatus
from .run_format import DRIVE_REQUIREMENTS, FIELD_KEYS, RAW_FORMAT_VERSION

EXPERIMENT_ID = "static-sensitivity"
DATA_TYPE = "Static_Magnetic_Field_Sensitivity"
# X/Y/Z 由 resolve_field_drives 按映射解析；时序 2 只参与连接与时钟同步，不写入任何状态。
DG_ROUTES = {
    "dg_sweep": ("Time_sequence_2",),
    "dg_laser": ("Pump_laser_power", "Probe_laser_power"),
    "dg_mod": ("Pump_modulation", "Time_sequence"),
    "dg_temp": ("Temp_Switch",),
}
# 场驱动设备的时钟记录名：同一物理设备只同步一次，Z 与时序 2 同台记在 dg_sweep、X/Y 同台记在 dg_comp（同迁移前）；
# Y 在读出 MFLI 上时记在 hf2，只有端点落在其他设备上才出现 z_field / y_field。
FIELD_CLOCK_NAMES = {"z_field": "Z_magnetic_field", "dg_comp": "X_magnetic_field", "y_field": "Y_magnetic_field"}


def initial_state() -> dict[str, Any]:
    return dict(experiment_id=EXPERIMENT_ID, execution_mode="typed_workflow", acquisition_method="dc_step",
                raw_format_version=RAW_FORMAT_VERSION,
                completion_status="running", analysis_status="not_started",
                started_at=datetime.now().astimezone().isoformat(), failure_reason="",
                temperature_switch_off_mode="zero_dc_output_on", noise_z_condition="zero_dc_output_off",
                purpose="dispersion_and_sensitivity", data_files=[], actual_rates={})


def preflight(params, root):
    if any(key in os.environ for key in ("LAB_STATIC_CONFIG", "LAB_STATIC_ACQUISITION_ONLY")):
        raise ValueError("旧 LAB_STATIC_* 桥接已移除，请清除这些环境变量，使用 params/experiments/static-sensitivity.yaml")
    validate_mapping_usage(STATIC_SENSITIVITY, root)
    mapping = load_mapping(root)
    require_lockin_compatibility(EXPERIMENT_ID, params.to_external(), mapping=mapping)
    errors = params.validate(root)
    if errors:
        raise ValueError("；".join(errors))
    if errors := drive_requirement_errors(DRIVE_REQUIREMENTS, mapping):
        raise ValueError("；".join(errors))
    # Z 扫描端点与 X/Y 补偿按当前端点的全部限值键（MFLI 另含端口键）核对。
    limits = load_safety_limits(root)
    for key, values in (("Z_magnetic_field", (0.0, params.dispersion_start_v, params.dispersion_stop_v)),
                        ("X_magnetic_field", (params.x_magnetic_field,)), ("Y_magnetic_field", (params.y_magnetic_field,))):
        for value in values:
            validate_safety_limits(drive_limit_keys(key, mapping_entry(mapping, key)), value, limits)
    return params, mapping


def connect_devices(session, mapping):
    devices, channels = {}, {}
    for name, keys in DG_ROUTES.items():
        devices[name], routed = connect_signal_generator_routes(
            session, name, {key: (key, mapping[key]) for key in keys})
        channels.update(routed)
    config = mapping["main_magnetic_field"]
    devices["gs200"] = session.connect("gs200", config["resource"], lambda: GS200Instrument(config["resource"]))
    config = mapping["lockin_demod0"]
    devices["hf2"] = session.connect(
        "hf2", f"hf2://{config.get('host', '127.0.0.1')}/{config['device_id']}", lambda: create_lockin(config))
    initialize_lockin_inputs(devices["hf2"])
    config = tec_mapping(mapping)
    devices["tec"] = None if config is None else session.connect_optional(
        "tec", config["resource"], lambda: TECInstrument(port=config["resource"]), device_label="TEC103")
    return devices, channels


def resolve_field_drives(session, mapping, root):
    """按映射解析 X/Y/Z 驱动；与已连接的信号源同台时复用会话连接。"""
    return {key: resolve_drive(key, session=session, mapping=mapping, needs=DRIVE_REQUIREMENTS[key], root=root)
            for key in FIELD_KEYS}


def record_drives(ctx):
    """把 X/Y/Z 驱动快照（后端、端点、线圈/回路、最后状态）写入运行状态。"""
    ctx.state["drives"] = {key: drive.snapshot() for key, drive in ctx.drives.items()}


def synchronize_clocks(ctx):
    field_devices = {name: ctx.drives[key].device for name, key in FIELD_CLOCK_NAMES.items()}
    ctx.state["clock_sources"] = synchronize_connected_clocks(
        ctx.devices | field_devices, ctx.mapping,
        {**{name: keys[0] for name, keys in DG_ROUTES.items()}, "hf2": "lockin_demod0", **FIELD_CLOCK_NAMES},
        settle_wait=wait_for_settle)


def configure_initial_outputs(ctx):
    params, devices, channels = ctx.params, ctx.devices, ctx.channels
    # 时序 2 只参与连接路由，不写入该通道的任何状态。Z 归零关闭并关同步（DG）；X/Y 非零开输出、严格零关输出。
    ctx.drives["Z_magnetic_field"].safe_off()
    disable_z_sync(ctx.drives["Z_magnetic_field"])
    ctx.drives["X_magnetic_field"].set_dc(params.x_magnetic_field)
    ctx.drives["Y_magnetic_field"].set_dc(params.y_magnetic_field)
    record_drives(ctx)
    for key, voltage in (("Pump_laser_power", params.pump_laser_power), ("Probe_laser_power", params.probe_laser_power)):
        validate_safety_limit(key, voltage)
        devices["dg_laser"].setup_dc(voltage, channel=channels[key])
    gs = devices["gs200"]
    validate_safety_limit("main_magnetic_field", params.main_magnetic_field)
    gs.set_source_function(ctx.mapping["main_magnetic_field"]["source_function"])
    gs.set_current_limit(load_safety_limits(ctx.root)["main_magnetic_field"]["max"] / 1000)
    gs.set_current(params.main_magnetic_field / 1000)
    gs.set_output(True)
    set_temp_switch(devices["dg_temp"], channels["Temp_Switch"], True)
    channel = tec_channel(ctx.mapping)
    ctx.state["temperature_control"] = configure_temperature_control(
        devices["tec"], params.temperature, channel=channel).to_dict()


def safe_shutdown(params, devices, channels, restore_phase, *, drives=None, disconnect_tec=True):
    # Z 按映射端点归零关闭（DG 另关同步）排在最前；X/Y 补偿保持不动。
    z = (drives or {}).get("Z_magnetic_field")
    actions = [] if z is None else list(z_shutdown_actions(z))
    if restore_phase is not None and "hf2" in devices:
        actions.append(ShutdownAction(
            "恢复锁相色散配置失败", lambda: demod.configure_demodulator(devices["hf2"], demod_config(params, restore_phase))))
    return run_safety_shutdown(
        temperature_switch=TemperatureSwitchRestore(devices.get("dg_temp"), channels.get("Temp_Switch", 1)),
        extra_actions=actions,
        disconnect_targets=(DisconnectTarget("TEC", devices.get("tec")),) if disconnect_tec else (),
        preserved_outputs=(*STANDARD_PRESERVED_OUTPUTS, "Time_sequence", "Time_sequence_2", "X_magnetic_field", "Y_magnetic_field"))
