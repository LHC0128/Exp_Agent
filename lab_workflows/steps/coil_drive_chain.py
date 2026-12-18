"""线圈驱动链路的共享步骤：信号源 DC、DG 高阻档直驱配置与电平上限、DHO900 帧配置。

Z 线圈由 DG4000/DG900 高阻档直驱（Aigtek 1200B 已永久拆除）：信号源 → 阻尼电阻 → Z 线圈 →
采样电阻 → 信号源返回端。由线圈驱动链与线圈常数标定等实验共用，只含无实验语义的
器件操作与波形配置；实验的预检、计划电平与收尾仍留在各实验模块。导入不连接仪器。
"""
from __future__ import annotations

import math
import time
from typing import Any

from oscilloscope import AcquisitionConfig, ChannelConfig, TriggerConfig

from ..common import load_safety_limits, validate_safety_limit
from ..experiment_runtime import check_cancelled

# 垂直方向半屏格数；1-2-5 档位按峰值留 25% 余量后覆盖该格数。
VERTICAL_HALF_DIVISIONS = 4.0
# Z 线圈由 DG4000/DG900 高阻档直驱：开路电动势上限 ±10 V（20 Vpp），源阻抗固定 50 Ω。
DG_HIGH_Z_MAX_VPP = 20.0
DEFAULT_DRIVE_SOURCE_IMPEDANCE_OHM = 50.0
# Aigtek 1200B 已永久拆除；旧参数快照里的功放设置键在迁移时丢弃，原始 YAML 保持不动。
LEGACY_AMPLIFIER_KEYS = ("AMPLIFIER_GAIN_DB", "AMPLIFIER_INPUT_IMPEDANCE_OHM", "AMPLIFIER_OUTPUT_IMPEDANCE_OHM",
                         "AMPLIFIER_WRITE_SETTINGS")


class SafetyAbort(RuntimeError):
    """实测量越过安全判据；立即中止并执行安全收尾。"""


def sleep(seconds, *, cancellable=True):
    """协作式等待；取消检查以 50 ms 为粒度。"""
    deadline = time.monotonic() + seconds
    while (remaining := deadline - time.monotonic()) > 0:
        if cancellable:
            check_cancelled()
        time.sleep(min(0.05, remaining))


def current_limit(limits):
    """线圈电流规则必须存在且上下界均为有限数（单位 A），否则拒绝驱动 Z 线圈。"""
    rule = limits.get("z_pulse_coil_current") or {}
    low, high = rule.get("min"), rule.get("max")
    if low is None or high is None or not (math.isfinite(low) and math.isfinite(high)):
        raise ValueError("params/safety_limits.yaml 缺少 z_pulse_coil_current 的有限上下界（单位 A），拒绝驱动 Z 线圈")
    return float(low), float(high)


def require_dg_high_z(volts, what="Z 通道电平"):
    """高阻档下 DG 的开路电动势上限为 ±10 V（20 Vpp）；计划电平超出时拒绝。"""
    limit = DG_HIGH_Z_MAX_VPP / 2.0
    for value in volts:
        if not math.isfinite(value) or abs(value) > limit + 1e-9:
            raise ValueError(f"{what} {value:+.4g} V 超过 DG 高阻档 ±{limit:g} V（{DG_HIGH_Z_MAX_VPP:g} Vpp）上限")


def nice_up(value):
    """不小于 value 的 1-2-5 序列值。"""
    exponent = math.floor(math.log10(value))
    for mantissa in (1.0, 2.0, 5.0, 10.0):
        candidate = mantissa * 10.0 ** exponent
        if candidate >= value * (1 - 1e-12):
            return candidate
    raise AssertionError("unreachable")


def scale_for(peak_v):
    return min(10.0, max(0.0005, nice_up(max(peak_v, 1e-4) * 1.25 / VERTICAL_HALF_DIVISIONS)))


def capture_config(p, window_s, current_scale, *, sync=False):
    """十格主时基取 1-2-5 序列；存储深度 AUTO，由示波器给出采样率，点数不超过 max_memory_depth。

    直流帧 ``sync=False``：只开采样电阻通道、AUTO 触发，不需要同步通道；
    波形帧 ``sync=True``：再开同步通道并按同步沿 NORMal 触发。
    """
    duration = nice_up(window_s / 10.0) * 10.0
    channels = [ChannelConfig(p.scope_current_channel, enabled=True, scale=current_scale, coupling="DC",
                              impedance="ONEMeg", probe=1)]
    if sync:
        channels.append(ChannelConfig(p.scope_sync_channel, enabled=True, scale=p.sync_scale_v_div,
                                      coupling="DC", impedance="ONEMeg", probe=1))
        trigger = TriggerConfig(mode="NORMal", source=f"C{p.scope_sync_channel}", slope="RISing",
                                level=p.sync_trigger_level_v)
    else:
        trigger = TriggerConfig(mode="AUTO", source=f"C{p.scope_current_channel}", slope="RISing", level=0.0)
    return AcquisitionConfig(
        sampling_rate=p.max_memory_depth / duration,  # AUTO 深度下仅作占位，实际采样率由示波器回读
        sampling_time=duration, memory_management=None, acquire_delay=p.scope_acquire_delay_s,
        channels=channels, trigger=trigger)


def configure_direct_drive(ctx):
    """Z 通道停输出并配成高阻档：写入幅度即开路电动势，线圈电流由回路电阻（含 DG 源阻抗）决定。

    回路电阻与预测 I/V 记入 ``ctx.state["amplifier"]``：键名沿用历史运行格式，
    ``enabled=False`` 表示链路里没有功放。
    """
    p, sg = ctx.params, ctx.devices["sg"]
    sg.set_output(False)
    load = "INF"
    sg.set_output_load(load)
    ctx.state["amplifier"] = dict(enabled=False, gain_db=0.0, source_output_load=load,
                                  source_impedance_ohm=p.z_drive_source_impedance_ohm,
                                  loop_resistance_ohm=p.loop_resistance_ohm,
                                  predicted_amps_per_volt=p.amps_per_drive_volt)
    ctx.outputs["Z 驱动"] = f"DG 高阻档直驱（无功放），回路 {p.loop_resistance_ohm:g} Ω"
    ctx.outputs["Z 通道"] = f"输出 OFF，负载 {load}"


def set_dc(ctx, volts, safety_key):
    """把信号源通道写成 DC 电平；先过安全限值再停 Burst/调制。"""
    sg = ctx.devices["sg"]
    validate_safety_limit(safety_key, volts, load_safety_limits(ctx.root))
    sg.set_burst_state(False)
    sg.set_mod_state(False)
    sg.setup_dc(volts)
