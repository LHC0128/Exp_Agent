"""Mx 正弦控制场最优幅度扫描的设备预检、连接、初始条件、逐频率切换与安全收尾。

链路：GS200 常量主场 + MFLI Signal Output 1 的 连续载波（全程不开启 PM 边带）
+ Z 通道 DG4000/DG900 直驱的连续正弦控制场 + 所选解调器 静态读出。
逐频率切换只走共享主磁场、载波与正弦控制步骤，实验包不复制回读判据。

DG 路由/开关回读/可取消等待、温控开关、读出解调器、X 偏置、共同触发、主磁场、载波会话与
park 安全收尾复用 z_chain_common.mx_prep / mx_carrier；本模块只保留实验特有的预检参数校验、
设备连接入口与逐频点编排，公开函数名与签名保持不变。
"""
from __future__ import annotations

import math

from ...common import load_safety_limits, validate_safety_limit
from ...experiment_runtime import check_cancelled
from ...steps.coil_drive_chain import SafetyAbort
from ...steps.temperature import require_programmable_tec
from ..z_chain_common import basic_carrier, mx_carrier, mx_prep, sine_control
from ..z_chain_common.keys import (
    MAIN_FIELD_KEY, SOURCE_KEY, TEC_KEY, TEMP_SWITCH_KEY, TRIGGER_KEY, X_KEY,
)
from ..z_chain_common.drives import y_needs, y_preflight
from ..z_chain_common.rf_phase import select_mfli_output_range
from . import run_format
from .models import MOD_CARRIER_OSC_IDX, READOUT_OSC_IDX

# 保留原有模块常量名，取值统一来自共享准备步骤。
PHASE_READBACK_TOLERANCE_DEG = mx_prep.PHASE_READBACK_TOLERANCE_DEG
TEMP_SWITCH_ON_V = mx_prep.TEMP_SWITCH_ON_V
# 载波回读不符时的错误信息前缀。
_CARRIER_VERIFY_ERROR = "MFLI 载波回读不符"


def installed_lockin_options(capabilities: dict | None) -> set[str]:
    """规范化锁相选件名称集合（移除 MF- 前缀）。"""
    return mx_prep.installed_lockin_options(capabilities)


def require_mfli_capabilities(capabilities: dict | None, *, demod_idx: int) -> None:
    """按使用的读出路径检查选件。"""
    mx_prep.require_mfli_capabilities(capabilities, demod_idx=demod_idx)


def preflight(params, root):
    """无硬件预检：参数、映射、设备类型、MFLI 选件与逐频率的输出电平。"""
    if errors := params.validate(root):
        raise ValueError("；".join(errors))
    mapping = mx_prep.validate_mapping(root, run_format.REQUIRED_MAPPING_KEYS, demod_idx=params.demod_idx)
    if params.set_tec_target:
        require_programmable_tec(mapping)
    limits = load_safety_limits(root)
    checked = [*mx_prep.DG_ROLES, MAIN_FIELD_KEY, *((TEC_KEY,) if params.set_tec_target else ())]
    mx_prep.validate_limit_bounds(limits, checked)
    # Y 按当前映射端点核对能力与全部限值键；本实验不开 PM 边带，包络即未调制载波。
    y_preflight(mapping, limits, params, params.demod_idx)
    select_mfli_output_range(params)
    for key, values in (
        (X_KEY, (0.0, params.x_bias_v)),
        (TRIGGER_KEY, (0.0, mx_prep.TRIGGER_OFFSET_V - mx_prep.TRIGGER_VPP / 2.0,
                       mx_prep.TRIGGER_OFFSET_V + mx_prep.TRIGGER_VPP / 2.0)),
        (TEMP_SWITCH_KEY, (0.0, TEMP_SWITCH_ON_V)),
        (TEC_KEY, (params.target_temperature_c,) if params.set_tec_target else ()),
    ):
        mx_prep.validate_levels(limits, key, values)
    # 逐频率的主场电流与整条幅度网格：峰值按 ±Vpp/2 计入 Z_magnetic_field。
    for frequency, current_ma in zip(params.frequencies_hz, params.main_field_currents_ma):
        try:
            validate_safety_limit(MAIN_FIELD_KEY, current_ma, limits)
        except ValueError as exc:
            raise ValueError(f"{frequency:g} Hz 的主场电流预检未通过：{exc}") from exc
        for vpp in params.amplitude_grid(frequency):
            try:
                validate_safety_limit(SOURCE_KEY, 0.0, limits)
                for level in sine_control.sine_levels(vpp):
                    validate_safety_limit(SOURCE_KEY, level, limits)
            except ValueError as exc:
                raise ValueError(f"{frequency:g} Hz、{vpp:g} Vpp 的正弦控制场预检未通过：{exc}") from exc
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


def configure_lockin(ctx, *, frequency_hz: float, phase_deg: float = 0.0):
    """配置并严格回读 MFLI 输入与所选解调器。

    frequency_hz 是当前频点的载波频率：逐频率切换时读出参考与载波一起改，读出不变。
    """
    p = ctx.params
    return mx_prep.configure_readout_demodulator(
        ctx, rate_sa_s=p.demod_rate_sa_s, time_constant_s=p.demod_tc_s, phase_deg=float(phase_deg),
        state_key="lockin", actual_rate_key=f"demod{p.demod_idx + 1}_Sa_s", configure_input=True,
        stage_tag="窄带静态读出", readout_osc_idx=p.demod_idx, frequency_hz=float(frequency_hz))


def configure_x_bias(ctx) -> None:
    """按 X_BIAS_V 在 X 通道写 DC 偏置并回读；0 V 时明确关输出。"""
    mx_prep.configure_x_bias(ctx)


def configure_trigger(ctx) -> dict:
    """共同触发：与首频点载波同频方波，输出与 SYNC 打开；失败不启动正弦控制场。

    本实验的载波频率逐点切换；后续频点由 configure_trigger_frequency 跟随切换。
    """
    return mx_prep.configure_trigger(ctx, frequency_hz=float(ctx.params.frequencies_hz[0]))


def configure_trigger_frequency(ctx, frequency_hz: float) -> dict:
    """逐频率把共同触发改到与载波同频，并回读频率。"""
    return mx_prep.configure_trigger_frequency(ctx, frequency_hz)


def configure_z_control(ctx, *, frequency_hz: float, vpp: float) -> dict:
    """写入 Z 通道连续正弦控制场（频率 = 载波、幅度 = Vpp）并回读确认。

    波形重绘、输出开关与严格回读都由共享 sine_control.configure 完成：输出先关闭再重绘，
    避免带输出改波形时出现未定义电平。
    """
    limits = load_safety_limits(ctx.root)
    validate_safety_limit(SOURCE_KEY, 0.0, limits)
    for level in sine_control.sine_levels(vpp):
        validate_safety_limit(SOURCE_KEY, level, limits)
    device, channel = _route(ctx, "z")
    readback = sine_control.configure(device, channel, frequency_hz=float(frequency_hz), vpp=float(vpp))
    record = dict(mode="sine", frequency_hz=float(frequency_hz), vpp=float(vpp),
                  peak_v=float(vpp) / 2.0, channel=int(channel), readback=readback)
    ctx.state["z_control"] = record
    ctx.state["z_pulse_chain"] = dict(mode="sine", frequency_hz=float(frequency_hz), vpp=float(vpp),
                                      source_output=True)
    ctx.outputs["Z 通道"] = (f"正弦控制场 {float(frequency_hz):g} Hz、{float(vpp):g} Vpp"
                             f"（峰值 ±{float(vpp) / 2:g} V，已回读）")
    return record


def set_z_control_amplitude(ctx, *, frequency_hz: float, vpp: float) -> dict:
    """幅度扫描用：保持已写入的波形与频率，只改幅度并回读。"""
    limits = load_safety_limits(ctx.root)
    for level in sine_control.sine_levels(vpp):
        validate_safety_limit(SOURCE_KEY, level, limits)
    device, channel = _route(ctx, "z")
    readback = sine_control.adjust_amplitude(device, channel, frequency_hz=float(frequency_hz), vpp=float(vpp))
    record = dict(ctx.state.get("z_control") or {}, mode="sine", frequency_hz=float(frequency_hz),
                  vpp=float(vpp), peak_v=float(vpp) / 2.0, channel=int(channel), readback=readback)
    ctx.state["z_control"] = record
    ctx.outputs["Z 通道"] = (f"正弦控制场 {float(frequency_hz):g} Hz、{float(vpp):g} Vpp"
                             f"（峰值 ±{float(vpp) / 2:g} V，已回读）")
    return record


def set_main_field(ctx, current_ma: float) -> dict:
    """按主场模式设置电流，使用共享限值和安全恢复。

    首次调用快照运行前状态供收尾恢复；之后同一轮只改写电流，不覆盖快照。
    """
    p = ctx.params
    value = float(current_ma)
    record = mx_prep.set_main_field(ctx, value, reuse_snapshot=True)
    record.update(current_ma=value, mode=p.main_field_mode, current_after_ma=value,
                  formula=dict(k_hz_per_ma=p.cal_k_hz_per_ma, b_hz=p.cal_b_hz))
    ctx.state["main_field"] = record
    ctx.outputs["主磁场"] = f"GS200 {value:+.4f} mA（{p.main_field_mode}，已回读）"
    return record


def _carrier(ctx) -> basic_carrier.BasicCarrier | mx_carrier.MfModCarrier:
    """按显式索引选择共享载波；不自动换路。"""
    if ctx.params.demod_idx == 0:
        return basic_carrier.BasicCarrier(ctx)
    return mx_carrier.MfModCarrier(
        ctx, carrier_osc_idx=MOD_CARRIER_OSC_IDX, sideband_osc_idxs=(),
        readout_osc_idx=READOUT_OSC_IDX, pm_supported=False, pm_depth_rad=0.0,
        frequency_hz=float(ctx.params.frequencies_hz[0]), verify_error=_CARRIER_VERIFY_ERROR)


def carrier_verify(ctx, *, output: bool) -> dict:
    """回读载波、外时钟、量程、偏置与读出参考，并与当前载波状态逐项比对。"""
    return _carrier(ctx).verify(output=output)


def carrier_begin(ctx, *, frequency_hz: float) -> dict:
    """配置连续载波，回读确认后返回载波会话状态。"""
    p = ctx.params
    _carrier(ctx).begin(frequency_hz=float(frequency_hz))
    ctx.outputs["Y 射频"] = (f"MFLI Out1 连续载波（无 PM 边带），{p.y_carrier_vpk:g} Vpk，"
                             f"偏置 {p.y_bias_v:+g} V，{float(frequency_hz):g} Hz，指令相位 0°")
    return ctx.carrier


def carrier_set_frequency(ctx, frequency_hz: float) -> dict:
    """逐频率切换：载波振荡器与读出振荡器一起改到该频率，相移与幅度保持不变。"""
    got = _carrier(ctx).set_rf_frequency(frequency_hz)
    ctx.outputs["Y 射频"] = (f"MFLI Out1 连续载波（无 PM 边带），{ctx.params.y_carrier_vpk:g} Vpk，"
                             f"{float(frequency_hz):g} Hz，指令相位 {ctx.carrier['command_deg']:g}°")
    return got


def carrier_set_phase(ctx, phase_deg: float) -> float:
    """输出开启状态下连续改写 载波相移并回读确认。"""
    command = _carrier(ctx).set_phase(phase_deg)
    ctx.outputs["Y 射频"] = (f"MFLI Out1 载波（无 PM 边带），{ctx.carrier['frequency_hz']:g} Hz，"
                             f"指令相位 {command:g}°")
    return command


def stop_carrier(ctx) -> None:
    """安全关闭并清零 MFLI Signal Output 1 与所选载波，全部节点逐项回读验证。"""
    mx_prep.shutdown_carrier(ctx)


def prepare(ctx):
    """A02：温控、X 偏置、共同触发、首频点正弦控制场、解调器 读出、载波与主场。"""
    check_cancelled()
    ctx.active = True
    p = ctx.params
    frequency = float(p.frequencies_hz[0])
    configure_temperature(ctx)
    configure_x_bias(ctx)
    configure_trigger(ctx)
    configure_lockin(ctx, frequency_hz=frequency)
    carrier_begin(ctx, frequency_hz=frequency)
    configure_z_control(ctx, frequency_hz=frequency, vpp=p.predicted_vpp(frequency))
    set_main_field(ctx, p.main_field_current_ma_for(frequency))
    ctx.state["main_field_current_ma"] = p.main_field_current_ma_for(frequency)
    ctx.save()
    check_cancelled()
    return ctx


def switch_frequency(ctx, index: int) -> dict:
    """把本轮初始条件切到第 index 个频点：主场电流、载波/读出频率、共同触发与正弦控制场。"""
    check_cancelled()
    p = ctx.params
    frequencies = list(p.frequencies_hz)
    if not 0 <= index < len(frequencies):
        raise SafetyAbort(f"频点索引越界：{index}")
    frequency = float(frequencies[index])
    current_ma = p.main_field_current_ma_for(frequency)
    if p.main_field_mode == "calibrated":
        set_main_field(ctx, current_ma)
    else:
        gs200 = ctx.devices["gs200"]
        if bool(gs200.get_output()) != (current_ma != 0.0):
            raise SafetyAbort("固定主场输出状态回读不符")
        if current_ma != 0.0:
            actual_ma = float(gs200.get_current()) * 1000.0
            if not math.isclose(actual_ma, current_ma, rel_tol=0.01, abs_tol=0.001):
                raise SafetyAbort(f"固定主场回读不符：设定 {current_ma:g} mA，回读 {actual_ma:g} mA")
    ctx.state["main_field_current_ma"] = current_ma
    carrier_set_frequency(ctx, frequency)
    configure_trigger_frequency(ctx, frequency)
    configure_z_control(ctx, frequency_hz=frequency, vpp=p.predicted_vpp(frequency))
    ctx.state["current_frequency"] = dict(index=int(index), frequency_hz=frequency,
                                          main_field_mode=p.main_field_mode, main_field_current_ma=current_ma,
                                          sine_vpp_target=p.predicted_vpp(frequency))
    ctx.save()
    return ctx.state["current_frequency"]


def park(ctx) -> list[str]:
    """以共享安全编排逐项恢复：正弦控制场、载波、Z/X 归零、温控与主场。单项失败不跳过其他项。

    设备断开由工作流在拿到本函数结果后统一执行，避免同一物理设备被断开两次。
    """
    return mx_prep.park(ctx, close_z_sine=True)
