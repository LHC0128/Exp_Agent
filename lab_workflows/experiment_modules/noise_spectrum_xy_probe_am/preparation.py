"""复用 XY 准备步骤，增加 Probe AM 信号源与噪声预检。"""
from gs200 import GS200Instrument
from lab_workflows.steps import initialize_lockin_inputs
from tec_controller import TECInstrument
from lab_workflows.devices import create_lockin
from ...common import load_mapping, load_safety_limits, validate_safety_limit
from ...instrument_config import validate_mapping_usage
from ...lockin_compatibility import require_lockin_compatibility
from ...experiments.requirements import PROBE_AM_NOISE_SPECTRUM_XY
from ...experiment_runtime import check_cancelled
from ...steps import DeviceSession, RoutedSignalGenerator, connect_signal_generator_routes, synchronize_connected_clocks
from ...steps.field_drive import ARBITRARY, INFINITE_BURST, drive_requirement_errors
from ...steps.temperature import tec_mapping
from ..noise_spectrum_xy.models import NoiseSpectrumXYParams
from ..noise_spectrum_xy.preparation import build_target_scan_axes, coil_route, resolve_coil_drive
from ..noise_spectrum_xy.phase import validate_sine_peak
from ..noise_spectrum_xy.excitation import validate_pump_levels, validate_trigger_square_levels
from .models import NoiseSpectrumXYProbeAMParams
from .excitation import Z_CHANNEL, generate_probe_am_waveforms
from .safety import safe_connection_outputs_off

# 驱动能力（definition.drive_requirements 与预检共用）：X/Y 是外触发无限 Burst 正弦，按 Burst 相位校准；
# Z 可控噪声与 Probe_AOM_AM 噪声都是任意波。四者都只能接 DG 通道。
DRIVE_REQUIREMENTS = {
    "X_magnetic_field": frozenset({"sine", "burst", "infinite_burst"}),
    "Y_magnetic_field": frozenset({"sine", "burst", "infinite_burst"}),
    "Z_magnetic_field": frozenset({"arbitrary"}),
    "Probe_AOM_AM": frozenset({"arbitrary"}),
}


def validate_noise_output_levels(params, limits):
    """噪声注入输出极值全部先过安全限值。"""
    for value in (params.noise_amplitude_vpp / 2.0, -params.noise_amplitude_vpp / 2.0):
        validate_safety_limit("Probe_AOM_AM", value, limits)
    if params.inject_controlled_noise:
        for value in (params.z_noise_amplitude_vpp, params.z_noise_amplitude_vpp / 2,
                      -params.z_noise_amplitude_vpp / 2):
            validate_safety_limit("Z_magnetic_field", value, limits)


def preflight(params, root):
    params = NoiseSpectrumXYProbeAMParams.from_external(params.to_external())
    errors = params.validate(root)
    if errors:
        raise ValueError("；".join(errors))
    mapping, limits = load_mapping(root), load_safety_limits(root)
    # 驱动端点能力先于通道冲突检查：报错写明需要什么、当前接在哪、怎么改。
    if errors := drive_requirement_errors(DRIVE_REQUIREMENTS, mapping):
        raise ValueError("；".join(errors))
    validate_mapping_usage(PROBE_AM_NOISE_SPECTRUM_XY, root)
    require_lockin_compatibility("noise-spectrum-xy-uncontrolled-probe-am", params.to_external(), mapping=mapping)
    axes = build_target_scan_axes(params, limits)
    validate_sine_peak(params.xy_calib_envelope_v, limits)
    validate_trigger_square_levels(params, limits)
    validate_pump_levels(params, limits)
    validate_noise_output_levels(params, limits)
    generate_probe_am_waveforms(params)
    check_cancelled()
    return params, mapping, limits, axes


def synchronize_devices(devices, mapping, drives=None):
    """连接与同步分开；失败由会话先安全关断再释放连接。线圈驱动所在设备按物理设备去重一并同步。"""
    clock_devices = dict(devices)
    assignments = {
        "dg_comp": "X_magnetic_field",
        "dg_sweep": "Z_magnetic_field",
        "dg_mod": "Pump_modulation",
        "dg_temp": "Temp_Switch",
        "dg_laser": "Pump_laser_power",
        "hf2": "lockin_demod0",
        "dg_probe_am": "Probe_AOM_Carrier",
    }
    for key, drive in (drives or {}).items():
        clock_devices[f"drive:{key}"] = drive.device
        assignments[f"drive:{key}"] = key
    return synchronize_connected_clocks(clock_devices, mapping, assignments)


def connect_instruments(ctx):
    """按既有路由连接设备；失败时先收尾已连接输出再释放连接。"""

    def shutdown_partial(session):
        report = safe_connection_outputs_off(session, ctx.mapping)
        ctx.shutdown = report.to_dict()
        if report.errors:
            print("连接安全收尾失败：" + "；".join(report.errors), flush=True)

    mapping = ctx.mapping
    devices = {}
    session = DeviceSession()
    try:
        # ---- GS200: 主磁场 ----
        gs_cfg = mapping["main_magnetic_field"]
        gs = session.connect("gs200", gs_cfg["resource"], lambda: GS200Instrument(gs_cfg["resource"]))
        print(f"GS200 已连接: {gs.idn()}")
        gs.set_source_function(gs_cfg["source_function"])
        # [经验] GS200 需硬件级电流保护
        gs.set_current_limit(ctx.limits["main_magnetic_field"]["max"] / 1000.0)
        devices["gs200"] = gs

        # ---- X/Y 补偿磁场：外触发无限 Burst 正弦，设备与通道取自驱动解析 ----
        xy_routes = {}
        for channel, key in ((1, "X_magnetic_field"), (2, "Y_magnetic_field")):
            drive = resolve_coil_drive(session, ctx.drives, key, mapping, DRIVE_REQUIREMENTS, ctx.root)
            xy_routes[channel] = coil_route(session, "dg_comp", drive, INFINITE_BURST)
        # 协议成员运行时由 __getattr__ 转发提供，类型检查按未实现的抽象成员处理。
        dg_comp = session.bind("dg_comp", RoutedSignalGenerator(xy_routes))  # pyright: ignore[reportAbstractUsage]
        print(f"补偿场 DG4000 已连接: {dg_comp.idn()}")
        devices["dg_comp"] = dg_comp

        # ---- Z 可控噪声（任意波，驱动句柄进逻辑通道 1）与 Time_sequence_2 共用外触发（逻辑通道 2） ----
        z_drive = resolve_coil_drive(session, ctx.drives, "Z_magnetic_field", mapping, DRIVE_REQUIREMENTS, ctx.root)
        sweep_routes = {Z_CHANNEL: coil_route(session, "dg_sweep", z_drive, ARBITRARY)}
        sequence, _ = connect_signal_generator_routes(
            session, "dg_sweep",
            {"sequence_2": ("Time_sequence_2", mapping["Time_sequence_2"])},
            logical_channels={"sequence_2": 2},
        )
        sweep_routes.update(sequence.routes)
        dg_sweep = session.bind("dg_sweep", RoutedSignalGenerator(sweep_routes))  # pyright: ignore[reportAbstractUsage]
        dg_sweep.set_output(False, channel=Z_CHANNEL)
        dg_sweep.set_voltage_unit("VPP", channel=Z_CHANNEL)
        print(f"XY 外触发 DG4000 已连接: {dg_sweep.idn()}")
        devices["dg_sweep"] = dg_sweep

        # ---- DG4000: Probe AOM 载波与外部 AM 噪声（独立信号源） ----
        dg_probe_cfg = mapping["Probe_AOM_Carrier"]
        dg_probe_noise_cfg = mapping["Probe_AOM_AM"]
        dg_probe_am, _ = connect_signal_generator_routes(
            session, "dg_probe_am",
            {"carrier": ("Probe_AOM_Carrier", dg_probe_cfg), "noise": ("Probe_AOM_AM", dg_probe_noise_cfg)},
            logical_channels={"carrier": 1, "noise": 2},
        )
        print(f"Probe AOM 信号源已连接: {dg_probe_am.idn()}")
        devices["dg_probe_am"] = dg_probe_am

        # ---- DG4000: Pump 调制 ----
        dg_mod_cfg = mapping["Pump_modulation"]
        dg_mod, _ = connect_signal_generator_routes(
            session, "dg_mod",
            {"carrier": ("Pump_modulation", dg_mod_cfg), "gate": ("Time_sequence", mapping["Time_sequence"])},
            logical_channels={"carrier": 1, "gate": 2},
        )
        print(f"调制 DG4000 已连接: {dg_mod.idn()}")
        devices["dg_mod"] = dg_mod

        # ---- DG900: 温度开关 ----
        dg_temp_cfg = mapping["Temp_Switch"]
        dg_temp, _ = connect_signal_generator_routes(
            session, "dg_temp", {"temp": ("Temp_Switch", dg_temp_cfg)}, logical_channels={"temp": 2},
        )
        print(f'温控设备已连接: {dg_temp.idn()}')
        devices["dg_temp"] = dg_temp

        # ---- TEC103: 温度控制器 ----
        tec_cfg = tec_mapping(mapping)
        tec = None if tec_cfg is None else session.connect_optional("tec", tec_cfg["resource"],
            lambda: TECInstrument(port=tec_cfg["resource"]), device_label="TEC103")
        devices["tec"] = tec

        # ---- DG900: Pump/Probe 光功率 ----
        dg_laser_cfg = mapping["Pump_laser_power"]
        dg_laser, _ = connect_signal_generator_routes(
            session, "dg_laser",
            {"pump": ("Pump_laser_power", dg_laser_cfg), "probe": ("Probe_laser_power", mapping["Probe_laser_power"])},
            logical_channels={"pump": 1, "probe": 2},
        )
        print(f'光功率 {dg_laser_cfg["model"]} 已连接: {dg_laser.idn()}')
        devices["dg_laser"] = dg_laser

        # ---- HF2: 锁相放大器 ----
        hf2_cfg = mapping["lockin_demod0"]
        hfi = session.connect("hf2", f"hf2://{hf2_cfg.get('host', '127.0.0.1')}/{hf2_cfg['device_id']}",
            lambda: create_lockin(hf2_cfg))
        initialize_lockin_inputs(hfi)
        print(f"HF2 已连接: {hfi.idn}")
        devices["hf2"] = hfi
    except BaseException as e:
        print(f"设备连接失败: {e}")
        try:
            shutdown_partial(session)
        except Exception as cleanup_error:
            print(f"连接安全收尾警告: {cleanup_error}")
        try:
            session.cleanup_connection_failure()
        except Exception as cleanup_error:
            print(f"连接清理警告: {cleanup_error}")
        raise

    print(f"\n所有设备连接完成，共 {len(devices)} 个设备")
    return devices, session
