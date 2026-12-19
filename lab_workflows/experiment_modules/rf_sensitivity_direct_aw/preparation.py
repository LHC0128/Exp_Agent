"""无硬件预检、设备连接、初始条件和安全收尾。"""
from typing import Any
from lab_workflows.steps import initialize_lockin_inputs
from lab_workflows.steps import direct_aw_state
from lockin_amplifier import HF2Instrument, MFLIInstrument
from . import run_format
import math
from gs200 import GS200Instrument
from tec_controller import TECInstrument
from ...common import load_mapping, load_safety_limits, validate_safety_limit
from ...devices import create_lockin, signal_generator_max_arb_points
from ...instrument_config import validate_mapping_usage
from ...lockin_compatibility import require_lockin_compatibility
from ...lockin_control import _bounded_rule
from ...experiments.requirements import RF_SENSITIVITY_DIRECT_AW
from ...steps import (DeviceSession, RoutedSignalGenerator, connect_signal_generator_routes, configure_temperature_control,
    set_temperature_switch, DGChannelShutdown, TemperatureSwitchRestore, DisconnectTarget,
    STANDARD_PRESERVED_OUTPUTS, run_safety_shutdown)
from ...steps.field_drive import ARBITRARY, BURST, INFINITE_BURST, drive_requirement_errors, resolve_drive
from ...steps.temperature import tec_channel, tec_mapping
from ._helpers import wait
from .waveform import load_envelope
from .run_format import EXPERIMENT_ID
from ...steps.direct_aw_control import aw_devices

# X/Y/Z 线圈经驱动层解析；并入 signals 路由的句柄按声明里的 DG 专有能力取（任意波 > 外触发无限 Burst > Burst）。
COILS = (("x", "X_magnetic_field"), ("y", "Y_magnetic_field"), ("z", "Z_magnetic_field"))
_ROUTE_CAPABILITIES = (ARBITRARY, INFINITE_BURST, BURST)


def check_rf_aux_voltage(params, root, device_id, input_range):
    if not math.isfinite(input_range) or input_range <= 0:
        raise ValueError("Demod0 输入量程无效，无法检查 RF 辅助输出的电压边界")
    key, rule = _bounded_rule(device_id, "aux_output", params.rf_aux_output_idx, project_root=root)
    swing = abs(params.loopback_aux_scale) * math.sqrt(2) * input_range
    for level in (params.loopback_aux_offset_v - swing, params.loopback_aux_offset_v + swing):
        validate_safety_limit(key, level, {key: rule})


def preflight(params, root, *, experiment_id=EXPERIMENT_ID, drive_requirements=None):
    """``drive_requirements`` 缺省为本实验声明；派生实验传自己的 ``run_format.DRIVE_REQUIREMENTS``。"""
    mapping = load_mapping(root)
    # 线圈端点能力先于通道冲突检查：报错写明需要什么、当前接在哪、怎么改。
    needs = run_format.DRIVE_REQUIREMENTS if drive_requirements is None else drive_requirements
    if errors := drive_requirement_errors(needs, mapping):
        raise ValueError("；".join(errors))
    validate_mapping_usage(RF_SENSITIVITY_DIRECT_AW, root)
    require_lockin_compatibility(experiment_id, params.to_external(), mapping=mapping)
    errors = params.validate(root)
    if errors:
        raise ValueError("；".join(errors))
    model = mapping["lockin_demod0"].get("model", "HF2").upper()
    driver = HF2Instrument if model == "HF2" else MFLIInstrument
    params.demod3_adc_select = driver.demod_input_sources[params.rf_input_source]
    check_rf_aux_voltage(params, root, mapping["lockin_demod0"]["device_library_id"], params.demod0_signal_range)
    envelope = load_envelope(params, min(signal_generator_max_arb_points(mapping[key])
        for key in ("X_magnetic_field", "Y_magnetic_field")))
    return params, mapping, envelope

def _coil_first_routes(coil_routes, router, channels):
    """驱动句柄排在其余输出之前组成 signals 路由。

    顺序与逻辑通道编号同 ``connect_signal_generator_routes``（实际通道号空闲即沿用，否则取 1000 起的合成号，
    同一端点共用一个逻辑通道），与迁移前 X/Y/Z 在前的编号一致，时钟同步记录的键名不变。
    """
    ordered = [*coil_routes.items(), *((name, router.routes[logical]) for name, logical in channels.items())]
    routes, logical_of, endpoints, synthetic = {}, {}, {}, 1000
    for name, route in ordered:
        endpoint = (id(route.device), route.actual_channel)
        if endpoint not in endpoints:
            logical = route.actual_channel
            if logical in routes:
                while synthetic in routes:
                    synthetic += 1
                logical, synthetic = synthetic, synthetic + 1
            endpoints[endpoint], routes[logical] = logical, route
        logical_of[name] = endpoints[endpoint]
    # 协议成员运行时由 __getattr__ 转发提供，类型检查按未实现的抽象成员处理。
    return RoutedSignalGenerator(routes), logical_of  # pyright: ignore[reportAbstractUsage]


def connect_devices(mapping: dict, *, params, experiment_id=EXPERIMENT_ID, connect_tec=True,
                    drive_requirements=None, root=None) -> dict:
    """``drive_requirements`` 缺省为本实验声明；``root`` 决定驱动写入时读取的安全限值文件。"""
    needs = run_format.DRIVE_REQUIREMENTS if drive_requirements is None else drive_requirements
    session = DeviceSession()
    try:
        drives = {key: resolve_drive(key, mapping=mapping, needs=needs[key], session=session, root=root)
                  for _, key in COILS}
        signals, channels = connect_signal_generator_routes(session, "signals", {
            name: (key, mapping[key]) for name, key in (
                ("trigger", "Time_sequence_2"),
                ("pump_power", "Pump_laser_power"), ("probe_power", "Probe_laser_power"),
                ("pump_rf", "Pump_modulation"), ("pump_gate", "Time_sequence"),
                ("temp", "Temp_Switch"),
            )
        })
        signals, channels = _coil_first_routes({
            name: drives[key].require(next(cap for cap in _ROUTE_CAPABILITIES if cap in needs[key]))
            for name, key in COILS}, signals, channels)
        session.bind("signals", signals)
        gs_config, hf_config = (mapping[key] for key in ("main_magnetic_field", "lockin_demod0"))
        # 没有 temperature 映射（温控为外部）时不连接 TEC。
        tec_config = tec_mapping(mapping) if connect_tec else None
        gs = session.connect("gs200", gs_config["resource"], lambda: GS200Instrument(gs_config["resource"]))
        hf2 = session.connect("hf2", f"hf2://{hf_config['host']}:{hf_config['port']}/{hf_config['device_id']}", lambda: create_lockin(hf_config))
        if hf2.model.upper() != hf_config.get("model", "HF2").upper():
            raise ValueError("已连接锁相型号与设备库不一致，禁止启动输出")
        # 设备库声明只用于无硬件预检，输出启动前必须检查已连接设备的真实选件。
        actual_mapping = mapping | {"lockin_demod0": hf_config | {"model": hf2.model, "capabilities": hf2.capabilities}}
        require_lockin_compatibility(experiment_id, params.to_external(), mapping=actual_mapping)
        initialize_lockin_inputs(hf2)
        tec = None if tec_config is None else session.connect_optional(
            "tec", tec_config["resource"], lambda: TECInstrument(tec_config["resource"]), device_label="TEC")
        return {"signals": signals, "channels": channels, "gs200": gs, "hf2": hf2, "tec": tec,
                "optional_connection_errors": session.optional_connection_errors(), "drives": drives}
    except BaseException:
        session.cleanup_connection_failure()
        raise

def configure_initial_outputs(ctx):
    params, devices, state, directory = ctx.params, aw_devices(ctx), ctx.state, ctx.directory
    signals, channels = devices["signals"], devices["channels"]
    gs, mapping = devices["gs200"], ctx.mapping
    # setup_dc 会顺带打开输出（DG900 的 :APPLy:DC 自动开启），先归 DC 再统一关闭，
    # 确保 Demod0 校相时 XY/Z 控制场是真正关闭而不是 DC 0 V 输出。
    for name, key in (("x", "X_magnetic_field"), ("y", "Y_magnetic_field"), ("z", "Z_magnetic_field"), ("trigger", "Time_sequence_2"), ("pump_gate", "Time_sequence")):
        validate_safety_limit(key, 0.0)
        signals.setup_dc(0.0, channel=channels[name])
        signals.set_burst_state(False, channel=channels[name])
        signals.set_mod_state(False, channel=channels[name])
        signals.set_output(False, channel=channels[name])
    for name, key, voltage in (("pump_power", "Pump_laser_power", params.pump_laser_power), ("probe_power", "Probe_laser_power", params.probe_laser_power)):
        validate_safety_limit(key, voltage)
        signals.set_burst_state(False, channel=channels[name])
        signals.set_mod_state(False, channel=channels[name])
        signals.setup_dc(voltage, channel=channels[name])
        signals.set_output(True, channel=channels[name])
    validate_safety_limit("main_magnetic_field", params.main_magnetic_field)
    gs.set_source_function(mapping["main_magnetic_field"]["source_function"])
    gs.set_current_limit(load_safety_limits(ctx.root)["main_magnetic_field"]["max"] / 1000)
    gs.set_current(params.main_magnetic_field / 1000)
    gs.set_output(True)
    validate_safety_limit("Temp_Switch", params.temp_switch)
    signals.set_burst_state(False, channel=channels["temp"])
    signals.set_mod_state(False, channel=channels["temp"])
    set_temperature_switch(signals, True, channel=channels["temp"])


def configure_temperature(ctx):
    ctx.state["temperature_control"] = configure_temperature_control(aw_devices(ctx)["tec"],
        ctx.params.temperature, channel=tec_channel(ctx.mapping),
        ).to_dict()
    ctx.state["optional_connection_errors"] = aw_devices(ctx)["optional_connection_errors"]


def shutdown(devices, *, disconnect_tec=True):
    signals, channels = devices.get("signals"), devices.get("channels", {})
    return run_safety_shutdown(
        dg_channels=[DGChannelShutdown(signals, channels[name], key, label)
            for name, key, label in (("x", "X_magnetic_field", "X DirectAW"),
                ("y", "Y_magnetic_field", "Y DirectAW"), ("z", "Z_magnetic_field", "Z RF"))
            if name in channels],
        temperature_switch=TemperatureSwitchRestore(signals, channels["temp"]) if "temp" in channels else None,
        disconnect_targets=(DisconnectTarget("TEC", devices.get("tec")),) if disconnect_tec else (),
        preserved_outputs=(*STANDARD_PRESERVED_OUTPUTS, "Time_sequence_2", "Time_sequence"))


def initial_state(params, *, identity=run_format) -> dict[str, Any]:
    """兼容入口：DirectAW 家族共用的运行目录初始元数据，identity 默认本实验。"""
    return direct_aw_state.initial_state(params, identity)


def restore_temperature(ctx):
    set_temperature_switch(aw_devices(ctx)["signals"], True, channel=aw_devices(ctx)["channels"]["temp"])
    ctx.outputs["温控"] = "ON"
    wait(ctx.params.temp_switch_on_lag_s)
