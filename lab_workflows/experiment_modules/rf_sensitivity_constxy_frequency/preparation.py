"""无硬件预检、设备路由、时钟和统一安全收尾。"""
from __future__ import annotations
import math
from gs200 import GS200Instrument
from tec_controller import TECInstrument
from lockin_amplifier import SignalInputConfig, OscillatorConfig, DemodulatorConfig, demod
from ...common import load_mapping, load_safety_limits, validate_safety_limit
from ...devices import create_lockin, require_signal_generator_model
from ...instrument_config import validate_mapping_usage
from ...lockin_compatibility import require_lockin_compatibility
from ...lockin_control import apply_settings
from ...steps import (RoutedSignalGenerator, connect_signal_generator_routes, initialize_lockin_inputs,
    synchronize_connected_clocks, configure_temperature_control, set_temperature_switch,
    DGChannelShutdown, TemperatureSwitchRestore, DisconnectTarget, run_safety_shutdown)
from ...steps.field_drive import AM, INFINITE_BURST, drive_requirement_errors, resolve_drive
from ...steps.temperature import tec_channel, tec_mapping
from . import run_format
from typing import TYPE_CHECKING, Any, TypedDict


if TYPE_CHECKING:
    from ...device_types import Lockin
    from ...steps.routed_signal_generator import RoutedSignalGenerator


class ConstXyDevices(TypedDict):
    """``connect`` 写入 ``ctx.devices`` 的设备表。"""

    gs: GS200Instrument
    sg: RoutedSignalGenerator
    tec: TECInstrument | None
    lockin: Lockin


def constxy_devices(ctx) -> ConstXyDevices:
    """``ctx.devices`` 的类型化视图，返回同一个字典。"""
    return ctx.devices


SIGNALS = ("Z_magnetic_field", "Time_sequence_2", "X_magnetic_field", "Y_magnetic_field",
           "X_magnetic_field_AM", "Y_magnetic_field_AM", "Pump_laser_power", "Probe_laser_power",
           "Pump_modulation", "Time_sequence", "Temp_Switch")
# 线圈经驱动解析后以 DG 句柄并入 sg 路由：X/Y 取 AM 句柄，Z 取外触发无限 Burst 句柄。
COIL_ROUTE_CAPABILITY = {"Z_magnetic_field": INFINITE_BURST, "X_magnetic_field": AM, "Y_magnetic_field": AM}


def checked(ctx, key, *values):
    limits = load_safety_limits(ctx.root)
    for value in values:
        validate_safety_limit(key, value, limits)


# X/Y 载波通道用到的 DG4000 专有命令（AM 外部调制源）。
CARRIER_DG4000_METHODS = ("set_mod_am_source",)


def preflight(params, root):
    if errors := params.validate(root):
        raise ValueError("；".join(errors))
    mapping = load_mapping(root)
    # 线圈端点能力先于通道冲突与型号检查：报错写明需要什么、当前接在哪、怎么改。
    if errors := drive_requirement_errors(run_format.DRIVE_REQUIREMENTS, mapping):
        raise ValueError("；".join(errors))
    validate_mapping_usage(run_format.REQUIRED_MAPPING_KEYS, root)
    require_signal_generator_model(mapping, ("X_magnetic_field", "Y_magnetic_field"), "DG4000",
                                   methods=CARRIER_DG4000_METHODS)
    require_lockin_compatibility(run_format.EXPERIMENT_ID, params.to_external(), mapping=mapping)
    limits = load_safety_limits(root)
    spans = {
        "main_magnetic_field": (params.main_magnetic_field,), "temperature": (params.temperature,),
        "Pump_laser_power": (params.pump_laser_power,), "Probe_laser_power": (params.probe_laser_power,),
        "Temp_Switch": (0, 5), "Z_magnetic_field": (-params.z_rf_amplitude/2, params.z_rf_amplitude/2),
        "X_magnetic_field": (-params.x_carrier_amplitude/2, params.x_carrier_amplitude/2),
        "Y_magnetic_field": (-params.y_carrier_amplitude/2, params.y_carrier_amplitude/2),
        "X_magnetic_field_AM": (0, params.xy_dc_voltage), "Y_magnetic_field_AM": (0, params.xy_dc_voltage),
        "Pump_modulation": (-params.pump_mod_amplitude, params.pump_mod_amplitude),
        "PUMP_MOD_DUTY": (params.pump_mod_duty,),
        "Time_sequence": (params.rf_gate_offset-params.rf_gate_amplitude/2, params.rf_gate_offset+params.rf_gate_amplitude/2),
        "Time_sequence_2": (0, 5),
    }
    # HF2 无硬件输出限幅，依据主输入量程保守检查 Aux 的整个包络。
    aux_key = f'{mapping["lockin_demod0"]["device_library_id"]}_aux_output_{params.auxout_index}'
    swing = abs(params.auxout_scale) * math.sqrt(2) * params.hf2_demod0_signal_range
    spans[aux_key] = (params.auxout_offset-swing, params.auxout_offset+swing)
    for key, values in spans.items():
        if any(limits.get(key, {}).get(bound) is None for bound in ("min", "max")):
            raise ValueError(f"{key} 缺少明确安全上下限")
        for value in values:
            validate_safety_limit(key, value, limits)
    if abs(params.xy_dc_voltage) > 2.5:
        raise ValueError("XY DC 包络超出外部 AM 输入 ±2.5 V")
    if mapping["main_magnetic_field"].get("source_function", "").upper() not in ("CURR", "CURRENT"):
        raise ValueError("本实验主场必须为电流源模式")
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


def record_drives(ctx) -> None:
    """线圈驱动快照（后端、端点、线圈/回路、限值键、最后命令状态）写入运行状态。"""
    ctx.state["drives"] = {key: drive.snapshot() for key, drive in ctx.drives.items()}


def connect(ctx):
    cfg, session = ctx.mapping, ctx.device_session
    gs = cfg["main_magnetic_field"]
    constxy_devices(ctx)["gs"] = session.connect("gs", gs["resource"], lambda: GS200Instrument(gs["resource"]))
    # X/Y/Z 线圈按映射经 resolve_drive 解析；设备与实际通道取自驱动句柄。
    for key in COIL_ROUTE_CAPABILITY:
        ctx.drives[key] = resolve_drive(key, mapping=cfg, needs=run_format.DRIVE_REQUIREMENTS[key],
                                        session=session, root=ctx.root)
    router, ctx.channels = connect_signal_generator_routes(session, "constxy",
        {key: (key, cfg[key]) for key in SIGNALS if key not in COIL_ROUTE_CAPABILITY})
    constxy_devices(ctx)["sg"], ctx.channels = _merge_routes(router, ctx.channels, {
        key: ctx.drives[key].require(capability) for key, capability in COIL_ROUTE_CAPABILITY.items()})
    session.bind("constxy", constxy_devices(ctx)["sg"])
    record_drives(ctx)
    tec = tec_mapping(cfg)
    constxy_devices(ctx)["tec"] = None if tec is None else session.connect_optional("tec", tec["resource"], lambda: TECInstrument(port=tec["resource"]), device_label="TEC103")
    lockin = cfg["lockin_demod0"]
    constxy_devices(ctx)["lockin"] = session.connect("lockin", f'{lockin["model"]}://{lockin["device_id"]}', lambda: create_lockin(lockin))
    initialize_lockin_inputs(constxy_devices(ctx)["lockin"])


def clocks(ctx):
    physical: dict[str, Any] = {route.mapping_key: route.device
                                for route in constxy_devices(ctx)["sg"].iter_physical_routes()}
    physical["lockin_demod0"] = constxy_devices(ctx)["lockin"]
    # 线圈驱动所在设备一并同步；与路由同台时按物理设备去重，不重复写入。
    for key, drive in ctx.drives.items():
        if all(device is not drive.device for device in physical.values()):
            physical[key] = drive.device
    return synchronize_connected_clocks(physical, ctx.mapping, {key: key for key in physical})


def switch(ctx, enabled):
    set_temperature_switch(constxy_devices(ctx)["sg"], enabled, channel=ctx.channels["Temp_Switch"])
    ctx.outputs["温控"] = "5 V DC + ON" if enabled else "0 V DC + ON"


def initial_outputs(ctx):
    p, sg, ch = ctx.params, constxy_devices(ctx)["sg"], ctx.channels
    for key in ("Z_magnetic_field", "X_magnetic_field", "Y_magnetic_field", "X_magnetic_field_AM", "Y_magnetic_field_AM"):
        checked(ctx, key, 0)
        sg.set_burst_state(False, channel=ch[key]); sg.set_mod_state(False, channel=ch[key])
        sg.setup_dc(0, channel=ch[key]); sg.set_output(False, channel=ch[key])
    for key, value in (("Pump_laser_power", p.pump_laser_power), ("Probe_laser_power", p.probe_laser_power)):
        checked(ctx, key, value)
        sg.setup_dc(value, channel=ch[key]); sg.set_output(True, channel=ch[key])
    checked(ctx, "main_magnetic_field", p.main_magnetic_field)
    gs = constxy_devices(ctx)["gs"]
    gs.set_source_function(ctx.mapping["main_magnetic_field"]["source_function"])
    gs.set_current_limit(load_safety_limits(ctx.root)["main_magnetic_field"]["max"] / 1000)
    gs.set_current(p.main_magnetic_field / 1000); gs.set_output(True)
    switch(ctx, True)
    status = configure_temperature_control(constxy_devices(ctx).get("tec"), p.temperature,
        channel=tec_channel(ctx.mapping))
    ctx.state.update(temperature_control=status.to_dict(), initial_temperature_c=status.actual_temperature_c)


def prepare_lockin(ctx):
    p, h = ctx.params, constxy_devices(ctx)["lockin"]
    demod.configure_signal_input(h, SignalInputConfig(input_index=0, range=p.hf2_demod0_signal_range, diff=False))
    demod.configure_signal_input(h, SignalInputConfig(input_index=p.sigin2_index, range=p.sigin2_range, diff=False))
    demod.configure_oscillator(h, OscillatorConfig(osc_index=p.hf2_demod0_osc_idx, frequency=p.hf2_demod0_osc_freq))
    demod.configure_oscillator(h, OscillatorConfig(osc_index=p.demod3_osc_idx, frequency=1000))
    ctx.stream_rate = configure_main(ctx, calibration=True)
    if p.configure_auxout2_to_demod0_y:
        apply_settings(h, ctx.mapping["lockin_demod0"]["device_library_id"], p.hf2_demod0_idx,
            {"aux_output": dict(index=p.auxout_index, demod_index=p.auxout_source_demod_idx,
                output_select=p.auxout_source_select, scale=p.auxout_scale, offset_v=p.auxout_offset)}, project_root=ctx.root)
    demod.configure_demodulator(h, DemodulatorConfig(demod_index=p.demod3_idx, enable=True,
        rate=p.demod3_rate, input_channel=p.sigin2_index, osc_select=p.demod3_osc_idx,
        harmonic=1, time_constant=max(p.demod3_tc_min_s, p.demod3_tc_period_fraction/1000), order=p.demod3_order, phase=0))
    ctx.state["lockin_ready"] = lockin_snapshot(ctx)
    verify_routing(ctx)


def configure_main(ctx, *, calibration=False):
    p, h = ctx.params, constxy_devices(ctx)["lockin"]
    return demod.configure_demodulator(h, DemodulatorConfig(demod_index=p.hf2_demod0_idx,
        enable=True, rate=p.hf2_demod0_rate, input_channel=0, osc_select=p.hf2_demod0_osc_idx, harmonic=1,
        time_constant=p.hf2_demod0_tc_calib if calibration else p.hf2_demod0_tc,
        order=p.hf2_demod0_order, phase=ctx.state.get("demod_phase_deg", 0)), for_acquisition=not calibration)


def lockin_snapshot(ctx):
    h, p = constxy_devices(ctx)["lockin"], ctx.params
    paths = {"main": h.demod_path(p.hf2_demod0_idx), "rf": h.demod_path(p.demod3_idx)}
    value: dict[str, Any] = {name: {key: h.get_int(path+"/"+key) for key in ("adcselect", "oscselect", "order", "enable")} |
        {key: h.get_double(path+"/"+key) for key in ("rate", "timeconstant", "phaseshift")} for name, path in paths.items()}
    value["inputs"] = [{key: h.get_int(h.sig_in_path(i)+"/"+key) for key in ("ac", "imp50", "diff")} |
        {"range": h.get_double(h.sig_in_path(i)+"/range")} for i in (0, p.sigin2_index)]
    path = h.aux_out_path(p.auxout_index)
    value["aux"] = {"demodselect": h.get_int(path+"/demodselect"), "outputselect": h.get_int(path+"/outputselect"),
                    "scale": h.get_double(path+"/scale"), "offset": h.get_double(path+"/offset")}
    value["main_frequency"] = h.get_double(h.osc_path(p.hf2_demod0_osc_idx)+"/freq")
    return value


def verify_routing(ctx):
    p, value = ctx.params, lockin_snapshot(ctx)
    if value["main"]["adcselect"] != 0 or value["rf"]["adcselect"] != p.sigin2_index:
        raise ValueError("锁相输入模式已改变，必须使用双主电压物理回环")
    if any(item["ac"] or item["imp50"] or item["diff"] for item in value["inputs"]):
        raise ValueError("锁相输入必须为高阻、DC、单端")
    expected = dict(demodselect=p.auxout_source_demod_idx, outputselect=1, scale=p.auxout_scale, offset=p.auxout_offset)
    if any(not math.isclose(value["aux"][key], val, rel_tol=1e-9, abs_tol=1e-12) for key, val in expected.items()):
        raise ValueError("Aux 物理回环配置回读不一致")
    if value["main"]["oscselect"] != p.hf2_demod0_osc_idx or value["rf"]["oscselect"] != p.demod3_osc_idx:
        raise ValueError("锁相参考振荡器已改变")
    return value


def shutdown(ctx, *, disconnect_tec=True):
    sg = constxy_devices(ctx).get("sg")
    channels = [DGChannelShutdown(sg, ctx.channels[key], key, key) for key in (
        "Z_magnetic_field", "X_magnetic_field", "Y_magnetic_field", "X_magnetic_field_AM", "Y_magnetic_field_AM") if key in ctx.channels]
    return run_safety_shutdown(dg_channels=channels,
        temperature_switch=TemperatureSwitchRestore(sg, ctx.channels["Temp_Switch"]) if sg else None,
        disconnect_targets=(DisconnectTarget("TEC103", constxy_devices(ctx).get("tec")),) if disconnect_tec else ())
