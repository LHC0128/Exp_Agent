"""离线预检、资源复用、初始条件和声明式安全收尾。"""
from __future__ import annotations
import math
from gs200 import GS200Instrument
from tec_controller import TECInstrument
from lockin_amplifier import lockin_capabilities
from ...common import load_mapping, load_safety_limits, validate_safety_limit
from ...devices import create_lockin
from ...instrument_config import validate_mapping_usage
from ...lockin_compatibility import require_lockin_compatibility
from ...steps import (
    RoutedSignalGenerator, connect_signal_generator_routes, initialize_lockin_inputs, synchronize_connected_clocks,
    DGChannelShutdown, TemperatureSwitchRestore, DisconnectTarget, ShutdownAction, run_safety_shutdown,
)
from ...steps.field_drive import ARBITRARY, drive_requirement_errors, resolve_drive
from ...steps.temperature import tec_mapping
from . import run_format

SIGNALS = tuple(key for key in run_format.REQUIRED_MAPPING_KEYS
                if key not in ("main_magnetic_field", "temperature", "lockin_demod0"))
# X/Y 以驱动的任意波句柄进 sg 路由；Z 只关断，经驱动 safe_off()，不进路由。
XY_KEYS = ("X_magnetic_field", "Y_magnetic_field")
Z_KEY = "Z_magnetic_field"
COIL_KEYS = (*XY_KEYS, Z_KEY)


def preflight(params, root):
    errors = params.validate(root)
    if errors:
        raise ValueError("；".join(errors))
    mapping = load_mapping(root)
    # 线圈端点能力先于通道冲突检查：报错写明需要什么、当前接在哪、怎么改。
    if errors := drive_requirement_errors(run_format.DRIVE_REQUIREMENTS, mapping):
        raise ValueError("；".join(errors))
    validate_mapping_usage(run_format.REQUIRED_MAPPING_KEYS, root)
    require_lockin_compatibility(run_format.EXPERIMENT_ID, params.to_external(), mapping=mapping)
    limits = load_safety_limits(root)
    cfg = mapping["lockin_demod0"]
    caps = lockin_capabilities(cfg["model"], cfg.get("capabilities", {}).get("options", []))
    if params.demod3_freq_stop_hz > caps["max_frequency_hz"]:
        raise ValueError("Demod3 扫描频率超过锁相能力")
    key = f'{cfg["device_library_id"]}_aux_output_{params.auxout_index}'
    rule = limits.get(key, {})
    if rule.get("min") is None or rule.get("max") is None:
        raise ValueError(f"{key} 缺少明确安全电压上下限")
    bound = 180.0 if params.auxout_source_select == 3 else math.sqrt(2) * params.demod0_signal_range_v
    for value in (params.auxout_offset_v - abs(params.auxout_scale) * bound,
                  params.auxout_offset_v + abs(params.auxout_scale) * bound):
        validate_safety_limit(key, value, limits)
    for key, offset, amplitude in (
            ("Time_sequence", params.rf_gate_offset, params.rf_gate_amplitude),
            ("X_magnetic_field_AM", params.xy_trigger_offset, params.xy_trigger_amplitude),
            ("Y_magnetic_field_AM", params.xy_trigger_offset, params.xy_trigger_amplitude)):
        for value in (offset - amplitude / 2, offset + amplitude / 2):
            validate_safety_limit(key, value, limits)
    for value in (params.xy_calib_envelope_v,
                  (params.control_freq_start_hz - params.xy_ctrl_b_hz) / params.xy_ctrl_k_hz_per_v,
                  (params.control_freq_stop_hz - params.xy_ctrl_b_hz) / params.xy_ctrl_k_hz_per_v):
        for key in ("X_magnetic_field", "Y_magnetic_field"):
            validate_safety_limit(key, value, limits)
            validate_safety_limit(key, -value, limits)
    validate_safety_limit("PUMP_MOD_DUTY", params.pump_mod_duty, limits)
    return params, mapping


def _merge_routes(router, channels, extra):
    """把驱动句柄并入同一路由：逻辑通道沿用实际通道号，已被占用时取 1000 起的合成号。"""
    routes = router.routes
    for key, route in extra.items():
        logical = route.actual_channel
        if logical in routes:
            logical = max(999, *routes) + 1
        routes[logical] = route
        channels[key] = logical
    # 协议成员运行时由 __getattr__ 转发提供，类型检查按未实现的抽象成员处理。
    return RoutedSignalGenerator(routes), channels  # pyright: ignore[reportAbstractUsage]


def connect(params, mapping, session, devices, drives=None, root=None):
    """连接设备；X/Y/Z 线圈按映射经 ``resolve_drive`` 解析并就地写入 ``drives``。"""
    drives = {} if drives is None else drives
    cfg = mapping["main_magnetic_field"]
    devices["gs"] = session.connect("gs", str(cfg["resource"]), lambda: GS200Instrument(cfg["resource"]))
    for key in COIL_KEYS:
        drives[key] = resolve_drive(key, mapping=mapping, needs=run_format.DRIVE_REQUIREMENTS[key],
                                    session=session, root=root)
    router, channels = connect_signal_generator_routes(session, "demod3",
        {key: (key, mapping[key]) for key in SIGNALS if key not in COIL_KEYS})
    devices["sg"], channels = _merge_routes(router, channels, {key: drives[key].require(ARBITRARY) for key in XY_KEYS})
    session.bind("demod3", devices["sg"])
    cfg = tec_mapping(mapping)
    devices["tec"] = None if cfg is None else session.connect_optional("tec", str(cfg["resource"]),
        lambda: TECInstrument(port=cfg["resource"]), device_label="TEC103")
    cfg = mapping["lockin_demod0"]
    devices["lockin"] = session.connect("lockin", f'{cfg["model"]}://{cfg["device_id"]}@{cfg.get("host")}:{cfg.get("port")}',
        lambda: create_lockin(cfg))
    initialize_lockin_inputs(devices["lockin"])
    return channels


def clocks(devices, mapping, drives=None):
    physical = {route.mapping_key: route.device for route in devices["sg"].iter_physical_routes()}
    physical["lockin_demod0"] = devices["lockin"]
    # 线圈驱动所在设备一并同步；与路由同台时按物理设备去重，不重复写入。
    for key, drive in (drives or {}).items():
        if all(device is not drive.device for device in physical.values()):
            physical[key] = drive.device
    return synchronize_connected_clocks(physical, mapping, {key: key for key in physical})


def initial_outputs(params, devices, channels, mapping, root, drives):
    limits = load_safety_limits(root)
    sg, gs = devices["sg"], devices["gs"]
    for key, value in (("Pump_laser_power", params.pump_laser_power), ("Probe_laser_power", params.probe_laser_power)):
        validate_safety_limit(key, value, limits)
        sg.setup_dc(value, channel=channels[key])
    validate_safety_limit("main_magnetic_field", params.main_magnetic_field, limits)
    gs.set_source_function(mapping["main_magnetic_field"]["source_function"])
    gs.set_current_limit(limits["main_magnetic_field"]["max"] / 1000)
    gs.set_current(params.main_magnetic_field / 1000)
    gs.set_output(True)
    for key in ("X_magnetic_field", "Y_magnetic_field", "X_magnetic_field_AM",
                "Y_magnetic_field_AM", "Time_sequence_2"):
        validate_safety_limit(key, 0, limits)
        sg.setup_dc(0, channel=channels[key])
        sg.set_output(False, channel=channels[key])
    validate_safety_limit(Z_KEY, 0, limits)
    drives[Z_KEY].safe_off()


def shutdown(devices, channels, *, drives=None, disconnect_tec=True):
    sg = devices.get("sg")
    z_drive = (drives or {}).get(Z_KEY)
    return run_safety_shutdown(
        dg_channels=tuple(DGChannelShutdown(sg, channels[key], key, key)
            for key in ("X_magnetic_field", "Y_magnetic_field", "X_magnetic_field_AM",
                        "Y_magnetic_field_AM") if key in channels),
        # Z 经驱动按映射端点归零关闭，排在温控恢复之前。
        extra_actions=() if z_drive is None else (ShutdownAction("Z 场归零关闭失败", z_drive.safe_off),),
        temperature_switch=TemperatureSwitchRestore(sg, channels["Temp_Switch"]) if sg else None,
        disconnect_targets=(DisconnectTarget("TEC", devices.get("tec")),) if disconnect_tec else (),
    )
