"""Mx 正弦控制射频相位灵敏度的设备预检、连接、初始条件、载波控制与安全收尾。

链路：GS200 常量主场 + MFLI Signal Output 1 的 普通正弦或 MF-MOD 连续载波（只开载波，PM 边带在
A05 前保持关闭）+ Z 通道 DG4000/DG900 直驱的连续正弦控制场（频率恒等于 Y_RF_FREQ_HZ、
偏置 0、相位 0、幅度以 Vpp 写入）+ 同频解调器 静态读出。

跳过基带频响（SKIP_FREQUENCY_RESPONSE）只跳过 A05 的 PM 扫频：载波与相位扫描路径不变，
A05 仍把所选解调器 切到宽带档供 A06 使用，分析按默认 √Lorentzian（fc 取参数、H0 = K0）回补。

DG 路由/开关回读/可取消等待、温控开关、读出解调器、X 偏置、共同触发、主磁场、载波会话与
park 安全收尾复用 z_chain_common.mx_prep / mx_carrier；Z 正弦控制场的写入与严格回读复用
z_chain_common.sine_control。本模块只保留实验特有的预检参数校验、设备连接入口、Z 正弦控制
与分步编排，公开函数名与签名保持不变。
"""

from __future__ import annotations

from ...common import load_safety_limits, validate_safety_limit
from ...experiment_runtime import check_cancelled
from ...steps.temperature import require_programmable_tec
from ..z_chain_common import basic_carrier, mx_carrier, mx_prep, sine_control
from ..z_chain_common.keys import (
    MAIN_FIELD_KEY, SOURCE_KEY, TEC_KEY, TEMP_SWITCH_KEY, TRIGGER_KEY, X_KEY,
)
from ..z_chain_common.drives import y_needs, y_preflight
from ..z_chain_common.rf_phase import select_mfli_output_range
from . import run_format
from .models import MOD_CARRIER_OSC_IDX, MOD_SIDEBAND_OSC_IDXS, READOUT_OSC_IDX

# 保留原有模块常量名，取值统一来自共享准备步骤。
PHASE_READBACK_TOLERANCE_DEG = mx_prep.PHASE_READBACK_TOLERANCE_DEG
TEMP_SWITCH_ON_V = mx_prep.TEMP_SWITCH_ON_V
# 载波回读不符时的错误信息前缀。
_CARRIER_VERIFY_ERROR = "MFLI 正弦控制射频相位灵敏度载波回读不符"


def installed_lockin_options(capabilities: dict | None) -> set[str]:
    """规范化锁相选件名称集合（移除 MF- 前缀）。"""
    return mx_prep.installed_lockin_options(capabilities)


def require_mfli_capabilities(capabilities: dict | None, *, demod_idx: int = 3) -> None:
    """检查所选载波与读出模式的硬件能力。"""
    mx_prep.require_mfli_capabilities(capabilities, demod_idx=demod_idx)


def preflight(params, root):
    """无硬件预检：参数、映射、设备类型、MFLI 选件与全部输出电平。"""
    if errors := params.validate(root):
        raise ValueError("；".join(errors))
    mapping = mx_prep.validate_mapping(root, run_format.REQUIRED_MAPPING_KEYS, demod_idx=params.demod_idx)
    if params.set_tec_target:
        require_programmable_tec(mapping)
    limits = load_safety_limits(root)
    checked = [*mx_prep.DG_ROLES, MAIN_FIELD_KEY, *((TEC_KEY,) if params.set_tec_target else ())]
    mx_prep.validate_limit_bounds(limits, checked)
    # Y 按当前映射端点核对能力（普通正弦 sine、MF-MOD 载波 mfmod）与全部限值键（含 PM 边带包络）。
    y_preflight(mapping, limits, params, params.demod_idx)
    select_mfli_output_range(params)
    # Z 通道始终写连续正弦控制场：按 0 V 与峰值 ±Vpp/2 校验。
    z_levels = (0.0, *sine_control.sine_levels(params.z_ctrl_sine_vpp))
    for key, values in (
        (X_KEY, (0.0, params.x_bias_v)),
        (SOURCE_KEY, z_levels),
        (TRIGGER_KEY, (0.0, mx_prep.TRIGGER_OFFSET_V - mx_prep.TRIGGER_VPP / 2.0,
                       mx_prep.TRIGGER_OFFSET_V + mx_prep.TRIGGER_VPP / 2.0)),
        (TEMP_SWITCH_KEY, (0.0, TEMP_SWITCH_ON_V)),
        (MAIN_FIELD_KEY, (params.main_field_current_ma,)),
        (TEC_KEY, (params.target_temperature_c,) if params.set_tec_target else ()),
    ):
        mx_prep.validate_levels(limits, key, values)
    return params, mapping


def _connect_devices(ctx):
    """连接本实验全部仪器；不连接 1200B（已从实验系统拆除）与示波器（本实验不使用）。"""
    mx_prep.connect_devices(ctx, experiment_id=run_format.EXPERIMENT_ID)


def clocks(ctx):
    """DG4000 / DG900 与 MFLI 的公共 10 MHz 参考时钟严格回读。"""
    return mx_prep.clocks(ctx)


def connect_and_synchronize(ctx):
    """A02 的第一步：连接（已连接则复用）并写入时钟同步回读结果。"""
    mx_prep.connect_and_synchronize(ctx, connect_devices=_connect_devices, clocks=clocks,
                                    drive_requirements=run_format.DRIVE_REQUIREMENTS,
                                    y_needs=y_needs(ctx.params.demod_idx))


_route = mx_prep.route
_dg_state = mx_prep.dg_state
dg_output = mx_prep.dg_output


def wait(seconds: float) -> None:
    """可取消的整段等待：切成 0.1 s 片段，收到取消立即抛出。"""
    mx_prep.wait(seconds)


def write_temperature(ctx, enabled: bool) -> dict:
    """关 0 V ON、开 5 V ON；写入与回读通过后才进入稳定等待或写盘。DG900 瞬时超时重连重试。"""
    return mx_prep.write_temperature(ctx, enabled)


def configure_temperature(ctx) -> None:
    """温控开关 ON 并回读；TEC 只下发目标温度，不启停不判稳。"""
    mx_prep.configure_temperature(ctx)


def configure_readout_demodulator(ctx, *, rate_sa_s: float, time_constant_s: float, phase_deg: float,
                                  state_key: str, actual_rate_key: str, configure_input: bool,
                                  stage_tag: str):
    """配置并严格回读 MFLI Signal Input 1 / 所选振荡器与解调器（窄带或宽带档）。"""
    return mx_prep.configure_readout_demodulator(
        ctx, rate_sa_s=rate_sa_s, time_constant_s=time_constant_s, phase_deg=phase_deg,
        state_key=state_key, actual_rate_key=actual_rate_key, configure_input=configure_input,
        stage_tag=stage_tag, readout_osc_idx=ctx.params.readout_osc_idx, frequency_hz=ctx.params.y_rf_freq_hz)


def configure_lockin(ctx):
    """A02–A04：按参数配置窄带静态读出（输入量程、参考频率、时间常数与传输率）。"""
    p = ctx.params
    return configure_readout_demodulator(
        ctx, rate_sa_s=p.demod_rate_sa_s, time_constant_s=p.demod_tc_s, phase_deg=0.0,
        state_key="lockin", actual_rate_key=f"demod{p.demod_idx + 1}_Sa_s", configure_input=True, stage_tag="A02–A04")


def configure_dynamic_lockin(ctx, *, phase_deg: float):
    """仅 A05/A06：把所选解调器 切到高带宽档并保持当前解调相位，不重写输入与振荡器。"""
    p = ctx.params
    return configure_readout_demodulator(
        ctx, rate_sa_s=p.demod_dynamic_rate_sa_s, time_constant_s=p.demod_dynamic_tc_s,
        phase_deg=float(phase_deg), state_key="dynamic_lockin", actual_rate_key=f"demod{p.demod_idx + 1}_dynamic_Sa_s",
        configure_input=False, stage_tag="A05/A06")


def configure_x_bias(ctx) -> None:
    """按 X_BIAS_V 在 X 通道写 DC 偏置并回读；0 V 时明确关输出。"""
    mx_prep.configure_x_bias(ctx)


def configure_trigger(ctx) -> dict:
    """共同触发：与载波同频方波，输出与 SYNC 打开；失败不启动正弦控制场。"""
    return mx_prep.configure_trigger(ctx, announce=True)


def configure_z_control(ctx) -> dict:
    """A02：在 Z 通道写连续正弦控制场（频率 = Y_RF_FREQ_HZ、幅度 = Z_CTRL_SINE_VPP）并回读。

    频率恒等于载波、偏置 0、相位 0；写入与严格回读由共享 z_chain_common.sine_control 完成，
    本函数只做安全限值校验与状态登记。限值直接从 params/safety_limits.yaml 读；
    Z_magnetic_field 缺失或上下限不完整即报错，不依赖 A01 预检是否已经跑过，
    也不把「查不到规则」解释为放行。
    """
    p = ctx.params
    limits = load_safety_limits(ctx.root)
    mx_prep.require_finite_limit_bounds(limits, SOURCE_KEY)
    validate_safety_limit(SOURCE_KEY, 0.0, limits)
    for value in sine_control.sine_levels(p.z_ctrl_sine_vpp):
        validate_safety_limit(SOURCE_KEY, value, limits)
    device, channel = _route(ctx, "z")
    readback = sine_control.configure(device, channel, frequency_hz=p.y_rf_freq_hz, vpp=p.z_ctrl_sine_vpp)
    record = dict(mode="sine", frequency_hz=float(p.y_rf_freq_hz), vpp=float(p.z_ctrl_sine_vpp),
                  peak_v=float(p.z_ctrl_sine_vpp) / 2.0, channel=int(channel), readback=readback)
    ctx.state["z_control"] = record
    ctx.state["z_pulse_chain"] = dict(record)
    ctx.outputs["Z 通道"] = (f"正弦控制场 {p.y_rf_freq_hz:g} Hz、{p.z_ctrl_sine_vpp:g} Vpp"
                             "（频点等于载波、偏置 0、相位 0，已回读）")
    return record


def set_main_field(ctx) -> dict:
    """两种主场模式共用限值校验、写入、回读与恢复。"""
    p = ctx.params
    current_ma = p.main_field_current_ma
    record = mx_prep.set_main_field(ctx, current_ma)
    record["mode"] = p.main_field_mode
    if p.main_field_mode == "calibrated":
        record["formula"] = dict(k_hz_per_ma=p.cal_k_hz_per_ma, b_hz=p.cal_b_hz,
                                 rf_frequency_hz=p.y_rf_freq_hz)
    ctx.state["main_field"] = record
    source = "固定电流" if p.main_field_mode == "fixed" else f"按 {p.y_rf_freq_hz:g} Hz 反算"
    ctx.outputs["主磁场"] = f"GS200 {current_ma:+.4f} mA（{source}，已回读）"
    return record


def _carrier(ctx) -> basic_carrier.BasicCarrier | mx_carrier.MfModCarrier:
    """按显式解调索引选择普通正弦或相干调制载波。"""
    if ctx.params.demod_idx == 0:
        return basic_carrier.BasicCarrier(ctx)
    return _mod_carrier(ctx)


def _mod_carrier(ctx) -> mx_carrier.MfModCarrier:
    if ctx.params.demod_idx != 3:
        raise ValueError("基础版不支持 PM 边带")
    p = ctx.params
    return mx_carrier.MfModCarrier(
        ctx, carrier_osc_idx=MOD_CARRIER_OSC_IDX, sideband_osc_idxs=MOD_SIDEBAND_OSC_IDXS,
        readout_osc_idx=READOUT_OSC_IDX, pm_supported=True, pm_depth_rad=float(p.y_pm_depth_rad),
        frequency_hz=float(p.y_rf_freq_hz), verify_error=_CARRIER_VERIFY_ERROR)


def carrier_verify(ctx, *, output: bool) -> dict:
    """回读载波、外时钟、量程、偏置与读出参考，并与当前 PM 边带状态逐项比对。"""
    return _carrier(ctx).verify(output=output)


def carrier_begin(ctx) -> dict:
    """写 Out1 与所选载波节点（不启用 PM 边带），回读确认后返回载波会话状态。"""
    p = ctx.params
    carrier = _carrier(ctx)
    session = (carrier.begin() if isinstance(carrier, basic_carrier.BasicCarrier) else
               carrier.begin(initial_pm_frequency_hz=float(p.sweep_order_hz[0])))
    ctx.outputs["Y 射频"] = (f"MFLI Out1 连续载波（Mx 正弦控制，无 PM 边带），{p.y_carrier_vpk:g} Vpk，"
                             f"偏置 {p.y_bias_v:+g} V，指令相位 0°")
    return session


def carrier_set_phase(ctx, phase_deg: float) -> float:
    """输出开启状态下连续改写射频载波相移并回读确认。"""
    command = _carrier(ctx).set_phase(phase_deg)
    session = ctx.carrier or {}
    tag = f"PM {session.get('fm_hz', 0.0):g} Hz" if session.get("pm_enabled") else "无 PM 边带"
    ctx.outputs["Y 射频"] = f"MFLI Out1 载波（Mx 正弦控制，{tag}），指令相位 {command:g}°"
    return command


def carrier_begin_pm(ctx) -> dict:
    """保持载波与相移不变，使能 2° 峰值相干边带 PM 并回读；先按含边带包络校验限值。"""
    p = ctx.params
    got = _mod_carrier(ctx).begin_pm(pm_frequency_hz=float(p.sweep_order_hz[0]))
    ctx.outputs["Y 射频"] = (f"MFLI Out1 载波 + 2° 峰值相干边带 PM {ctx.carrier['fm_hz']:g} Hz，"
                             f"指令相位 {ctx.carrier['command_deg']:g}°")
    return got


def carrier_set_pm_frequency(ctx, frequency_hz: float) -> dict:
    """切换上下边带振荡器频率并回读，载波频率与相移保持不变。"""
    got = _mod_carrier(ctx).set_pm_frequency(frequency_hz)
    ctx.outputs["Y 射频"] = (f"MFLI Out1 载波 + 2° 峰值相干边带 PM {ctx.carrier['fm_hz']:g} Hz，"
                             f"指令相位 {ctx.carrier['command_deg']:g}°")
    return got


def carrier_stop_pm(ctx) -> dict:
    """关闭上下边带回到无调制连续载波，载波幅值与相移保持不变。"""
    got = _mod_carrier(ctx).stop_pm()
    ctx.outputs["Y 射频"] = (f"MFLI Out1 连续载波（Mx 正弦控制，无 PM 边带），"
                             f"指令相位 {ctx.carrier['command_deg']:g}°")
    return got


def stop_carrier(ctx) -> None:
    """安全关闭并清零 MFLI Signal Output 1 与载波，全部节点逐项回读验证。"""
    mx_prep.shutdown_carrier(ctx)


def prepare(ctx):
    """A02：温控、X 偏置、共同触发、Z 正弦控制场、同频读出、载波与主场。"""
    check_cancelled()
    ctx.active = True
    configure_temperature(ctx)
    configure_x_bias(ctx)
    configure_trigger(ctx)
    configure_z_control(ctx)
    configure_lockin(ctx)
    carrier_begin(ctx)
    set_main_field(ctx)
    ctx.state["main_field_current_ma"] = float(ctx.params.main_field_current_ma)
    ctx.save()
    check_cancelled()
    return ctx


def park(ctx) -> list[str]:
    """以共享安全编排逐项恢复：先停 Z 正弦控制场，再关载波、Z/X 归零、温控与主场。

    单项失败不跳过其他项；设备断开由工作流在拿到本函数结果后统一执行，
    避免同一物理设备被断开两次。
    """
    return mx_prep.park(ctx, close_z_sine=True)
