"""两个 Mx 实验共用的准备步骤：连接、温控、读出解调器、触发、主磁场与安全收尾。

标准 Mx 与正弦控制场寻优共用同一条硬件准备链：DG4000/DG900 四通道路由（Z 激励、X 偏置、
共同触发、温控开关）、MFLI 同频读出、GS200 常量主场与普通正弦或 MF-MOD 载波。
本模块集中这些重复步骤：

- 映射与选件校验（MFLI MF-MD/MF-MOD 选件、限值规则与逐电平安全限值检查）；
- 连接映射与公共 10 MHz 参考时钟严格回读；
- DG 路由、开关状态回读与可取消等待；
- 温控开关写入（0/5 V DC + 回读）与 TEC 目标温度下发；
- 读出解调器配置（窄带/宽带档、显式 frequency_hz）；
- X 静态偏置、共同触发（支持指定频率与逐频点改频）；
- 主磁场设置与运行前状态恢复、解调传输停止、park 安全收尾。

实验特有的 preflight 参数校验、设备连接入口、逐频点切换与 Z 正弦控制逻辑留在各自实验包；
本模块不导入任何具体实验包。
"""
from __future__ import annotations

import math
import time
from dataclasses import asdict
from typing import Any

from gs200 import GS200Instrument
from hardware_gate import HardwareAccessDenied
from lockin_amplifier import DemodulatorConfig, OscillatorConfig, SignalInputConfig, demod, lockin_capabilities
from pyvisa.errors import VisaIOError
from tec_controller import TECInstrument

from ...common import load_mapping, load_safety_limits, validate_safety_limit
from ...devices import create_lockin
from ...experiment_runtime import check_cancelled
from ...instrument_config import validate_mapping_usage
from ...lockin_compatibility import require_lockin_compatibility
from ...steps import (STANDARD_PRESERVED_OUTPUTS, DGChannelShutdown, ShutdownAction,
                      configure_temperature_control, connect_signal_generator_routes,
                      initialize_lockin_inputs, restore_main_field_state, run_safety_shutdown,
                      set_temperature_switch, snapshot_main_field_state, synchronize_connected_clocks)
from ...steps.coil_drive_chain import SafetyAbort
from ...steps.temperature import require_programmable_tec, tec_channel, tec_mapping
from . import basic_carrier, mx_carrier, prep, sine_control
from .keys import LOCKIN_KEY, MAIN_FIELD_KEY, RF_KEY, SOURCE_KEY, TEMP_SWITCH_KEY, TRIGGER_KEY, X_KEY

# 映射键必须落在这些设备类型上；型号取自设备库的实际配置。
EXPECTED_MAPPING = {
    SOURCE_KEY: ("signal_generator", {"DG4000", "DG900"}),
    X_KEY: ("signal_generator", {"DG4000", "DG900"}),
    TRIGGER_KEY: ("signal_generator", {"DG4000", "DG900"}),
    TEMP_SWITCH_KEY: ("signal_generator", {"DG4000", "DG900"}),
    LOCKIN_KEY: ("lockin_amplifier", {"MFLI"}),
    MAIN_FIELD_KEY: ("gs200", {"GS200"}),
}
# TEC（temperature）是可选映射：有映射时须为 TEC103；没有映射即温控为外部。
TEC_MODELS = {"TEC103"}
DG_ROLES = (SOURCE_KEY, X_KEY, TRIGGER_KEY, TEMP_SWITCH_KEY)
DG_CHANNEL_NAMES = (("z", SOURCE_KEY), ("x", X_KEY), ("trigger", TRIGGER_KEY), ("temp", TEMP_SWITCH_KEY))
# 解调相位回读容差（度）：设备按 1e-6 分辨率写，超过该差别即视为设定未生效。
PHASE_READBACK_TOLERANCE_DEG = prep.PHASE_READBACK_TOLERANCE_DEG
# 温度开关（Temp_Switch）开/关电平，与共享 set_temperature_switch 的默认值一致。
TEMP_SWITCH_ON_V = prep.TEMP_SWITCH_ON_V
# 共同触发的固定接线电平：5 Vpp 方波、2.5 V 偏置、50% 占空比，频率跟随载波。
TRIGGER_VPP = prep.TRIGGER_VPP
TRIGGER_OFFSET_V = prep.TRIGGER_OFFSET_V
TRIGGER_DUTY = prep.TRIGGER_DUTY


# ---- MFLI 选件与限值检查 ----------

def installed_lockin_options(capabilities: dict | None) -> set[str]:
    """规范化锁相选件名称集合（移除 MF- 前缀）。"""
    options = (capabilities or {}).get("options") or ()
    return {str(item).strip().upper().removeprefix("MF-") for item in options if str(item).strip()}


def require_mfli_capabilities(capabilities: dict | None, *, demod_idx: int = 3) -> None:
    """按选定的读出链检查能力；基础版使用唯一的解调器和振荡器。"""
    if demod_idx == 0:
        if "MD" in installed_lockin_options(capabilities):
            raise ValueError("基础版输出布局要求无 MF-MD 选件")
        if any((capabilities or {}).get(key, 0) < 1 for key in ("demodulators", "oscillators")):
            raise ValueError("基础版 MFLI 需要 Demod 1 / Osc 1")
        return
    if demod_idx != 3:
        raise ValueError("DEMOD_IDX 只允许 0 或 3")
    installed = installed_lockin_options(capabilities)
    if "MD" not in installed:
        raise ValueError("MFLI 缺少 MF-MD 选件，无法同时分配 MF-MOD 载波振荡器与 Demod 4 独立读出")
    if "MOD" not in installed:
        raise ValueError("MFLI 缺少必需的 MF-MOD 选件，无法由 Signal Output 1 输出相干载波")


def require_finite_limit_bounds(limits: dict, key: str) -> None:
    """限值规则必须给出有限的上下限，不把「查不到规则」解释为放行。"""
    rule = limits.get(key, {})
    if any(type(rule.get(bound)) not in (int, float) or not math.isfinite(rule[bound]) for bound in ("min", "max")):
        raise ValueError(f"{key} 缺少有限安全上下限")


def validate_limit_bounds(limits: dict, keys) -> None:
    """逐键确认安全限值规则完整。"""
    for key in keys:
        require_finite_limit_bounds(limits, key)


def validate_levels(limits: dict, key: str, values) -> None:
    """逐电平校验安全限值；错误信息保留实验预检的原有前缀。"""
    for value in values:
        try:
            validate_safety_limit(key, value, limits)
        except ValueError as exc:
            raise ValueError(f"{key} 预检未通过：{exc}") from exc


def validate_mapping(root, required_keys, *, demod_idx: int = 3) -> dict:
    """按设备库校验映射键、设备类型/型号、独立端点、共同外部时钟与 GS200 电流模式。"""
    mapping = load_mapping(root)
    validate_mapping_usage(required_keys, root)
    for key, (kind, models) in EXPECTED_MAPPING.items():
        device = mapping.get(key, {})
        if device.get("instrument") != kind or str(device.get("model", "")).upper() not in models:
            raise ValueError(f"{key} 必须映射到 {'/'.join(sorted(models))}")
    tec_mapping(mapping, TEC_MODELS)
    endpoints = {(mapping[key].get("resource"), mapping[key].get("channel")) for key in DG_ROLES}
    if len(endpoints) != len(DG_ROLES):
        raise ValueError("独立激励与温控量不能共用同一信号源端点")
    for key in (SOURCE_KEY, TRIGGER_KEY, LOCKIN_KEY):
        if str(mapping[key].get("reference_clock", "")).upper() not in {"EXT", "EXTERNAL"}:
            raise ValueError(f"{key} 须按设备库使用共同外部 10 MHz")
    if str(mapping[MAIN_FIELD_KEY].get("source_function", "")).upper() not in {"CURR", "CURRENT"}:
        raise ValueError("GS200 必须映射电流模式")
    lockin_cfg = mapping[LOCKIN_KEY]
    caps = lockin_capabilities(str(lockin_cfg.get("model", "MFLI")),
                               (lockin_cfg.get("capabilities") or {}).get("options", []))
    require_mfli_capabilities(caps, demod_idx=demod_idx)
    return mapping


# ---- 连接与时钟 ----------

def connect_devices(ctx, *, experiment_id: str) -> None:
    """连接两个 Mx 实验共用的仪器；失败时断开已连接设备，不留半开会话。

    不连接 1200B（已从实验系统拆除）与示波器（两实验均不使用）。
    """
    mapping, devices, session = ctx.mapping, ctx.devices, ctx.device_session
    try:
        signals, channels = connect_signal_generator_routes(
            session, "signals", {name: (key, mapping[key]) for name, key in DG_CHANNEL_NAMES})
        devices["signals"], devices["channels"] = signals, channels
        lockin_cfg = mapping[LOCKIN_KEY]
        devices["hf2"] = session.connect(
            "hf2", f"mfli://{lockin_cfg.get('host')}:{lockin_cfg.get('port')}/{lockin_cfg['device_id']}",
            lambda: create_lockin(lockin_cfg))
        mfli = devices["hf2"]
        if str(mfli.model).upper() != str(lockin_cfg.get("model", "MFLI")).upper():
            raise ValueError("已连接锁相型号与设备库不一致，禁止启动输出")
        require_mfli_capabilities(mfli.capabilities, demod_idx=ctx.params.demod_idx)
        actual_mapping = mapping | {LOCKIN_KEY: lockin_cfg | {"model": mfli.model,
                                                              "capabilities": mfli.capabilities}}
        require_lockin_compatibility(experiment_id, ctx.params.to_external(), mapping=actual_mapping)
        initialize_lockin_inputs(mfli)
        main_field = mapping[MAIN_FIELD_KEY]
        devices["gs200"] = session.connect(
            "gs200", str(main_field["resource"]), lambda: GS200Instrument(main_field["resource"]))
        devices["tec"] = None
        if ctx.params.set_tec_target:
            tec_cfg = require_programmable_tec(mapping)
            devices["tec"] = session.connect_optional(
                "tec", tec_cfg["resource"], lambda: TECInstrument(tec_cfg["resource"]), device_label="TEC")
        devices["optional_connection_errors"] = session.optional_connection_errors()
    except BaseException:
        session.cleanup_connection_failure()
        raise


def clocks(ctx) -> dict:
    """DG4000 / DG900 与 MFLI 的公共 10 MHz 参考时钟严格回读；Y 驱动所在设备一并同步（按实例去重）。"""
    devices = {"signals": ctx.devices["signals"], "hf2": ctx.devices["hf2"]}
    assignments = {"signals": SOURCE_KEY, "hf2": LOCKIN_KEY}
    y = (ctx.devices.get("drives") or {}).get(RF_KEY)
    if y is not None:
        devices["y_drive"], assignments["y_drive"] = y.device, RF_KEY
    return synchronize_connected_clocks(devices, ctx.mapping, assignments, settle_wait=prep.sleep)


def bind_drives(ctx, drive_requirements, y_needs: frozenset[str]) -> None:
    """连接后解析线圈驱动：Z/X 核对信号源路由端点，Y 按本轮载波路径的能力复用已连设备。

    解析失败按连接失败处理：清理会话后上抛，不留半开会话。
    """
    from .drives import bind_route_drives, resolve_y_drive

    try:
        ctx.devices["drives"] = bind_route_drives(
            ctx, ctx.devices["signals"], ctx.devices["channels"], {"z": SOURCE_KEY, "x": X_KEY}, drive_requirements)
        resolve_y_drive(ctx, y_needs)
    except BaseException:
        ctx.device_session.cleanup_connection_failure()
        raise


def connect_and_synchronize(ctx, *, connect_devices, clocks, drive_requirements, y_needs: frozenset[str]) -> None:
    """A02 的第一步：连接（已连接则复用）、解析线圈驱动并写入时钟同步回读结果。

    连接与时钟入口由实验模块传入，保持各自的测试替换点与模块级公开函数不变。
    """
    if not ctx.device_session.unique_devices():
        connect_devices(ctx)
    if RF_KEY not in (ctx.devices.get("drives") or {}):
        bind_drives(ctx, drive_requirements, y_needs)
    ctx.state["clock_sources"] = clocks(ctx)
    ctx.state["optional_connection_errors"] = ctx.device_session.optional_connection_errors()


# ---- DG 路由、开关回读与可取消等待 ----------

def route(ctx, name: str):
    """逻辑通道到物理信号源与真实通道号；代理的 query 不转发 channel，读回必须用真实设备。"""
    channel_route = ctx.devices["signals"].routes[ctx.devices["channels"][name]]
    return channel_route.device, channel_route.actual_channel


def dg_state(device, command: str) -> bool:
    """只接受明确的开关回读，不把未知响应解释为 OFF。"""
    value = device.query(command).strip().upper()
    if value not in {"0", "1", "OFF", "ON"}:
        raise SafetyAbort(f"信号源 {command} 状态不可判定：{value!r}")
    return value in {"1", "ON"}


def dg_output(device, channel: int) -> bool:
    return dg_state(device, f":OUTPut{channel}:STATe?")


def wait(seconds: float) -> None:
    """可取消的整段等待：切成 0.1 s 片段，收到取消立即抛出。"""
    if isinstance(seconds, bool) or not isinstance(seconds, (int, float)) or not math.isfinite(seconds) or seconds < 0:
        raise ValueError(f"等待时长必须是有限非负秒数：{seconds!r}")
    deadline = time.monotonic() + float(seconds)
    while True:
        check_cancelled()
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return
        time.sleep(min(0.1, remaining))


# ---- 温控开关 ----------

def _write_temperature_once(device, channel, enabled, volts):
    set_temperature_switch(device, enabled, channel=channel)
    if callable(getattr(device, "wait_for_operation_complete", None)):
        device.wait_for_operation_complete()
    readback = device.get_dc_voltage(channel=channel)
    if (not device.get_output(channel=channel) or device.get_shape(channel=channel).upper() != "DC"
            or not math.isclose(readback, volts, abs_tol=1e-4)):
        raise SafetyAbort(f"温控开关未回读为 DC {volts:g} V + 输出 ON")
    return dict(output=True, dc_setting_v=readback)


def write_temperature(ctx, enabled: bool) -> dict:
    """关 0 V ON、开 5 V ON；写入与回读通过后才进入稳定等待或写盘。DG900 瞬时超时重连重试。"""
    device, channel = route(ctx, "temp")
    volts = TEMP_SWITCH_ON_V if enabled else 0.0
    validate_safety_limit(TEMP_SWITCH_KEY, volts, load_safety_limits(ctx.root))
    can_reconnect = callable(getattr(device, "disconnect", None)) and callable(getattr(device, "connect", None))
    last_exc: Exception | None = None
    for attempt in range(3):
        if attempt > 0:
            print(f"[警告] Temp_Switch CH{channel} 通信超时，断开重连后重试（{attempt}/2）：{last_exc}", flush=True)
            try:
                device.disconnect()
            except Exception:
                pass
            time.sleep(0.3)
        try:
            if attempt > 0:
                device.connect()
            return _write_temperature_once(device, channel, enabled, volts)
        except VisaIOError as exc:
            last_exc = exc
            if attempt == 2 or not can_reconnect:
                raise
    raise SafetyAbort(f"温控开关写入失败：{last_exc}")


def configure_temperature(ctx) -> None:
    """温控开关 ON 并回读；TEC 只下发目标温度，不启停不判稳。"""
    record = write_temperature(ctx, True)
    ctx.state["temperature_switch"] = record
    ctx.outputs["温控"] = "ON（5 V DC + 输出 ON，已回读）"
    if not ctx.params.set_tec_target:
        return
    channel = tec_channel(ctx.mapping)
    try:
        status = configure_temperature_control(ctx.devices["tec"], ctx.params.target_temperature_c, channel=channel)
    except HardwareAccessDenied:
        raise
    except Exception as exc:
        ctx.state["temperature"]["setting_error"] = str(exc)
    else:
        ctx.state["temperature"] = asdict(status)


# ---- MFLI 读出解调器 ----------

def configure_readout_demodulator(ctx, *, rate_sa_s: float, time_constant_s: float, phase_deg: float,
                                  state_key: str, actual_rate_key: str, configure_input: bool,
                                  stage_tag: str, readout_osc_idx: int, frequency_hz: float | None = None):
    """配置并严格回读 MFLI Signal Input 1、参考振荡器与解调器（窄带或宽带档）。"""
    p = ctx.params
    mfli = ctx.devices["hf2"]
    frequency = float(p.y_rf_freq_hz) if frequency_hz is None else float(frequency_hz)
    if configure_input:
        demod.configure_signal_input(mfli, SignalInputConfig(input_index=0, range=p.demod_signal_range_v, diff=False))
        demod.configure_oscillator(mfli, OscillatorConfig(osc_index=readout_osc_idx, frequency=frequency))
    config = DemodulatorConfig(demod_index=p.demod_idx, rate=rate_sa_s, input_channel=0,
                               osc_select=readout_osc_idx, time_constant=time_constant_s, order=p.demod_order,
                               phase=phase_deg)
    actual_rate = float(demod.configure_demodulator(mfli, config, for_acquisition=True))
    if not math.isfinite(actual_rate) or actual_rate <= 0:
        raise RuntimeError(f"MFLI Demod {p.demod_idx + 1} 实际采样率无效")
    ctx.state["actual_rates"][actual_rate_key] = actual_rate
    readback_phase = float(mfli.get_double(f"{mfli.demod_path(p.demod_idx)}/phaseshift"))
    drift = prep.phase_drift_deg(readback_phase, phase_deg)
    if drift > PHASE_READBACK_TOLERANCE_DEG:
        raise RuntimeError(f"MFLI 解调相位回读 {readback_phase:g}° 与设定 {phase_deg:g}° 相差 {drift:.3g}°")
    record = dict(model=mfli.model, device_id=mfli.device_id, demod_idx=p.demod_idx,
                  osc_select=readout_osc_idx, requested_rate_Sa_s=rate_sa_s,
                  actual_rate_Sa_s=actual_rate, time_constant_s=time_constant_s,
                  order=p.demod_order, signal_range_v=p.demod_signal_range_v,
                  rf_frequency_Hz=frequency,
                  readback={node: float(mfli.get_double(f"{mfli.demod_path(p.demod_idx)}/{node}"))
                            for node in ("rate", "timeconstant", "phaseshift")},
                  phase_deg=readback_phase, phase_requested_deg=phase_deg,
                  capabilities=dict(mfli.capabilities))
    ctx.state[state_key] = record
    ctx.outputs["MFLI"] = (f"Demod {p.demod_idx + 1}（{stage_tag}，Osc {readout_osc_idx + 1}）"
                           f"请求 {rate_sa_s:g} Sa/s、TC {time_constant_s:g} s、参考 {frequency:g} Hz、"
                           f"相位 {readback_phase:g}°（传输率回读 {actual_rate:g} Sa/s）")
    return record


# ---- X 偏置、共同触发 ----------

def configure_x_bias(ctx) -> None:
    """按 X_BIAS_V 在 X 通道写 DC 偏置并回读；0 V 时明确关输出。"""
    p = ctx.params
    prep.configure_dc_bias(ctx, "x")
    device, channel = route(ctx, "x")
    bias = float(p.x_bias_v)
    readback = float(device.get_dc_voltage(channel=channel))
    output_on = dg_output(device, channel)
    if not math.isclose(readback, bias, abs_tol=1e-4) or output_on is not (bias != 0.0):
        raise SafetyAbort(
            f"X 偏置未回读为设定值：设定 {bias:+g} V，回读 {readback:+g} V（输出 {output_on}）；"
            "DG4162 在 DC 波形下会忽略 OFFSET 写入，需先切正弦再写")


def configure_trigger(ctx, *, frequency_hz: float | None = None, announce: bool = False) -> dict:
    """共同触发：与载波同频方波，输出与 SYNC 打开；失败不启动线圈驱动。

    frequency_hz 省略时取单频参数 Y_RF_FREQ_HZ，逐频点实验由调用方传入当前频点。
    """
    p = ctx.params
    frequency = float(p.y_rf_freq_hz if frequency_hz is None else frequency_hz)
    signals, channels = ctx.devices["signals"], ctx.devices["channels"]
    for value in (0.0, TRIGGER_OFFSET_V - TRIGGER_VPP / 2.0, TRIGGER_OFFSET_V + TRIGGER_VPP / 2.0):
        validate_safety_limit(TRIGGER_KEY, value, load_safety_limits(ctx.root))
    signals.setup_square(freq=frequency, amplitude=TRIGGER_VPP, offset=TRIGGER_OFFSET_V,
                         dcycle=TRIGGER_DUTY, phase=0.0, channel=channels["trigger"])
    signals.phase_init(channel=channels["trigger"])
    signals.set_output(True, channel=channels["trigger"])
    # 波形切回方波时通道 SYNC 不会自动恢复，需显式打开；主输出与 SYNC 持续到安全收尾之后。
    signals.set_sync_state(True, channel=channels["trigger"])
    if announce:
        ctx.outputs["共同触发"] = f"{frequency:g} Hz 方波（{TRIGGER_VPP:g} Vpp）"
    device, channel = route(ctx, "trigger")
    device.wait_for_operation_complete()
    device.raise_for_errors()
    readings: dict[str, Any] = dict(output=dg_output(device, channel), frequency_hz=device.get_frequency(channel=channel),
                    vpp=device.get_amplitude(channel=channel), offset_v=device.get_offset(channel=channel),
                    duty_cycle=device.get_square_dcycle(channel=channel), shape=device.get_shape(channel=channel),
                    burst=device.get_burst_state(channel=channel), modulation=device.get_mod_state(channel=channel),
                    sync_enabled=device.get_sync_state(channel=channel))
    if (not readings["output"] or readings["burst"] or readings["modulation"] or not readings["sync_enabled"]
            or readings["shape"].upper() not in {"SQU", "SQUARE"}
            or not math.isclose(readings["frequency_hz"], frequency, rel_tol=1e-6)
            or not math.isclose(readings["vpp"], TRIGGER_VPP, abs_tol=1e-3)
            or not math.isclose(readings["offset_v"], TRIGGER_OFFSET_V, abs_tol=1e-3)
            or not math.isclose(readings["duty_cycle"], TRIGGER_DUTY, abs_tol=0.1)):
        raise SafetyAbort(f"共同触发未通过仪器回读：{readings}")
    ctx.state["common_trigger"] = readings
    return readings


def configure_trigger_frequency(ctx, frequency_hz: float) -> dict:
    """逐频率把共同触发改到与载波同频，并回读频率。"""
    device, channel = route(ctx, "trigger")
    validate_safety_limit(TRIGGER_KEY, TRIGGER_OFFSET_V, load_safety_limits(ctx.root))
    device.set_frequency(float(frequency_hz), channel=channel)
    device.wait_for_operation_complete()
    device.raise_for_errors()
    readback = float(device.get_frequency(channel=channel))
    if not math.isclose(readback, float(frequency_hz), rel_tol=1e-6):
        raise SafetyAbort(f"共同触发频率未回读为 {float(frequency_hz):g} Hz：{readback:g} Hz")
    ctx.state["common_trigger"] = dict(ctx.state.get("common_trigger") or {}, frequency_hz=readback)
    ctx.outputs["共同触发"] = f"{readback:g} Hz 方波（{TRIGGER_VPP:g} Vpp）"
    return ctx.state["common_trigger"]


# ---- 主磁场 ----------

def set_main_field(ctx, current_ma: float, *, reuse_snapshot: bool = False) -> dict:
    """GS200 电流只由标定式反算：限值校验、写入与回读都由共享步骤完成。

    reuse_snapshot 为真时保留已记录的运行前状态快照，只改写电流（逐频点切换用）；
    否则重新快照运行前状态（首次设置用）。
    """
    value = float(current_ma)
    validate_safety_limit(MAIN_FIELD_KEY, value, load_safety_limits(ctx.root))
    if reuse_snapshot and ctx.main_field_state is not None:
        prep.write_main_field_current(ctx, value)
    else:
        prep.configure_main_field(ctx, value)
    record = dict(ctx.state.get("main_field") or {})
    ctx.state["main_field"] = record
    return record


# ---- 安全收尾 ----------

def restore_temperature(ctx) -> None:
    """恢复温控开关为开启电平并回读。"""
    ctx.state.setdefault("shutdown_readbacks", {})[TEMP_SWITCH_KEY] = write_temperature(ctx, True)
    ctx.outputs["温控"] = "ON（5 V DC + 输出 ON，已回读）"


def restore_main_field(ctx) -> None:
    """把 GS200 恢复成运行前快照并逐项回读核对。"""
    source, before = ctx.devices["gs200"], ctx.main_field_state
    if before is None:
        return
    restore_main_field_state(source, before)
    actual = snapshot_main_field_state(source)
    if (actual.output_on != before.output_on
            or not math.isclose(actual.current_a, before.current_a, abs_tol=1e-6)
            or not math.isclose(actual.current_range_a, before.current_range_a, rel_tol=1e-6)
            or not math.isclose(actual.current_limit_a, before.current_limit_a, rel_tol=1e-6)):
        raise SafetyAbort("GS200 主磁场未回读为运行前状态")
    ctx.state.setdefault("shutdown_readbacks", {})[MAIN_FIELD_KEY] = asdict(actual)
    ctx.outputs["主磁场"] = "已回读恢复原状态"


def stop_mfli_readout(ctx) -> None:
    """停止 MFLI 解调传输并回读确认。"""
    lockin = ctx.devices["hf2"]
    demod.set_demod_enable(lockin, ctx.params.demod_idx, False)
    if lockin.get_int(f"{lockin.demod_path(ctx.params.demod_idx)}/enable") != 0:
        raise SafetyAbort("MFLI 未回读为停止解调传输")
    ctx.outputs["MFLI"] = "已回读停止解调传输"


def shutdown_carrier(ctx) -> None:
    """按本轮显式选定的射频链安全归零，包括载波启动未完成的情况。"""
    shutdown = basic_carrier.shutdown if ctx.params.demod_idx == 0 else mx_carrier.shutdown
    shutdown(ctx)


def park(ctx, *, close_z_sine: bool = False) -> list[str]:
    """以共享安全编排逐项恢复：载波、Z/X 归零、温控与主场。单项失败不跳过其他项。

    close_z_sine 为真时先关闭 Z 正弦控制场（顺序与正弦控制场实验原行为一致）。
    设备断开由工作流在拿到本函数结果后统一执行，避免同一物理设备被断开两次。
    """
    if not ctx.devices:
        return []
    signals, channels = ctx.devices.get("signals"), ctx.devices.get("channels") or {}
    actions = [ShutdownAction("MFLI 载波关闭并归零", lambda: shutdown_carrier(ctx))]
    if ctx.devices.get("hf2"):
        actions.append(ShutdownAction("停 MFLI 解调传输", lambda: stop_mfli_readout(ctx)))
    actions.append(ShutdownAction("恢复温控并回读", lambda: restore_temperature(ctx)))
    if ctx.main_field_state is not None:
        actions.append(ShutdownAction("恢复 GS200 主磁场", lambda: restore_main_field(ctx)))
    dg_channels = []
    if signals is not None and "z" in channels:
        if close_z_sine:
            device, channel = route(ctx, "z")

            def stop_sine():
                sine_control.disable(device, channel)
                ctx.outputs["Z 通道"] = "正弦控制场关闭（输出已回读 OFF）"

            actions.insert(0, ShutdownAction("关闭 Z 正弦控制场", stop_sine))
        dg_channels.append(DGChannelShutdown(signals, channels["z"], SOURCE_KEY, "Z 线圈驱动", disable_sync=True))
    if signals is not None and "x" in channels:
        dg_channels.append(DGChannelShutdown(signals, channels["x"], X_KEY, "X 静态偏置"))
    for key in ("Z 通道", "Y 射频", "X 偏置", "温控", "MFLI"):
        ctx.outputs[key] = "收尾待回读"
    report = run_safety_shutdown(
        dg_channels=dg_channels,
        extra_actions=actions,
        preserved_outputs=(*STANDARD_PRESERVED_OUTPUTS, TRIGGER_KEY),
    )
    ctx.state["safety_shutdown"] = report.to_dict()
    if report.completed:
        ctx.active = False
        ctx.main_field_state = None
    return list(report.errors)
