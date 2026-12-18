"""零偏/I-V 核对、正弦扫频、脉冲阶跃三段测量；每帧采集后立即保存到 raw/。

纯电学工具，不连接 TEC、不操作温控开关，因此不适用普通气室的关温控采集窗口。
"""
from __future__ import annotations

import json
import time
from typing import TYPE_CHECKING, cast

import numpy as np

from ...common import load_safety_limits, validate_safety_limit
from ...experiment_runtime import check_cancelled, report_runtime_progress
from ...steps import arm_sync_output
from . import processing
from .preparation import (VERTICAL_HALF_DIVISIONS, SafetyAbort, capture_config, current_limit, plan,
                          pulse_window_s, scale_for, set_dc, sleep)
from .run_format import SOURCE_KEY
from ...experiments.coil_drive_preparation import coil_devices

if TYPE_CHECKING:
    from signal_generator import DG4000Instrument

# DG4000 同步为 0→3.5 V TTL，真机（DG4162 固件 00.01.14）只在「输出 OFF→ON 边沿、且边沿时
# 同步已使能」的情况下让同步发生器起振：输出已开启时写同步使能只更新状态位，CH3 无输出；
# APPLy 重绘波形既不产生也不破坏已锁存的同步（真机 10 Hz→500 kHz 换频 5 点一直保持）。
# 锁存动作由 lab_workflows.steps.arm_sync_output 统一实现（含真机证据与判据说明）。
# 该锁存本身偶发失败（真机多次 4/6、5/6、4/4 波动），因此每个扫描段只在首帧锁存一次，
# 缺同步时重采本帧。NORMal 触发帧的同帧同步峰峰值低于此值即判同步缺失；阈值远低于
# 3.5 V、远高于噪声。
SYNC_MIN_PEAK_V = 1.0
SYNC_ARM_ATTEMPTS = 4
# DG4000 会把小于边沿下限的脉宽静默钳位（边沿约为周期的 1/512，最小脉宽约为边沿的 1.6 倍）。
PULSE_WIDTH_RTOL = 1e-3


def _guard_current(ctx, current_a):
    low, high = current_limit(load_safety_limits(ctx.root))
    peak_high, peak_low = float(np.max(current_a)), float(np.min(current_a))
    if peak_high > high or peak_low < low:
        raise SafetyAbort(f"实测线圈电流 [{peak_low:.4g}, {peak_high:.4g}] A 越过限值 [{low}, {high}] A")


class MissingSync(SafetyAbort):
    """NORMal 帧取到的同步峰峰值不足；该帧须整帧丢弃，重新锁存同步后重采。"""

    def __init__(self, name, peak_v):
        self.name, self.peak_v = name, peak_v
        super().__init__(f"{name}: 同步信号缺失（同帧峰峰值 {peak_v:.3f} V < {SYNC_MIN_PEAK_V} V）；"
                         "DG4000 同步仅在非 DC 波形且输出边沿锁存成功时输出，请确认信号源波形与同步接线")


def capture(ctx, name, config, meta):
    """采集一帧并保存；缺少同步时重新锁存后重采本帧，削顶时逐级放大量程。返回 (t, sense_v)。"""
    attempt = 0
    while True:
        try:
            return _capture_frame(ctx, name, config, meta)
        except MissingSync:
            if attempt == SYNC_ARM_ATTEMPTS - 1:
                raise
            arm_sync_output(coil_devices(ctx)["sg"])
        attempt += 1


def _capture_frame(ctx, name, config, meta):
    """采一帧；削顶时逐级放大电流通道量程直到最大档，削顶读数看不到真实电流。"""
    p = ctx.params
    for _ in range(12):
        check_cancelled()
        results = {result.channel: result for result in coil_devices(ctx)["acquirer"].acquire_all(config)}
        sense = results[p.scope_current_channel]
        # 直流帧（零偏、增益核对）只开采样电阻通道；同步通道只在波形帧（NORMal 触发）里存在。
        sync_v = results[p.scope_sync_channel].voltage if config.trigger.mode == "NORMal" else np.array([])
        channel = next(c for c in config.channels if c.number == p.scope_current_channel)
        _guard_current(ctx, sense.voltage / p.sense_resistor_ohm)
        # NORMal 触发依赖同步信号；DG4000 同步只在输出边沿锁存成功时输出，状态位不可靠，
        # 用同帧实测同步幅度判定。缺失即丢帧重采，避免把无同步触发的帧当有效数据。
        if config.trigger.mode == "NORMal":
            sync_peak = float(np.max(sync_v) - np.min(sync_v))
            if sync_peak < SYNC_MIN_PEAK_V:
                raise MissingSync(name, sync_peak)
        if float(np.max(np.abs(sense.voltage - channel.offset))) < 0.98 * VERTICAL_HALF_DIVISIONS * channel.scale:
            break
        if channel.scale >= 10.0:
            raise SafetyAbort(f"{name}: 采样电阻电压在最大量程仍削顶")
        channel.scale = scale_for(channel.scale * VERTICAL_HALF_DIVISIONS * 2.0)
        ctx.current_scale = channel.scale
    else:
        raise SafetyAbort(f"{name}: 量程调整后仍削顶")
    path = ctx.directory.root / "raw" / f"{name}.npz"
    path.parent.mkdir(exist_ok=True)
    # preamble 是时间轴来源（XORigin/XINCrement）与读取窗口起点的原始依据，随帧保存以便事后审计。
    np.savez(path, time=sense.time, sense_v=sense.voltage, sync_v=sync_v,
             meta=json.dumps({**meta, "scope": sense.config_snapshot, "preamble": sense.preamble_dict},
                             default=str, ensure_ascii=False))
    ctx.state["data_files"].append(f"raw/{path.name}")
    return sense.time, sense.voltage


def _progress(stage, label, index, total, started):
    elapsed = time.monotonic() - started
    report_runtime_progress(stage, f"{label} {index}/{total}", 100.0 * index / total,
                            estimated_remaining_seconds=elapsed / index * (total - index) if index else None)


def measure_zero_and_gain(ctx):
    """DG 输出关/开两态、DC 0 V 下的平均采样电压之差为零偏；再用小直流核对回路 I/V。

    DG 直驱：输出 OFF 时回路断开，给出示波器读数基线；输出 ON 且 DC 0 V 时读到信号源零偏。
    帧名 ``zero_off``/``zero_on`` 沿用历史格式。
    """
    p, sg = ctx.params, coil_devices(ctx)["sg"]
    set_dc(ctx, 0.0)
    sg.set_sync_state(True)
    sg.set_output(False)
    ctx.outputs["Z 通道"] = "DC 0 V + OFF，同步 ON"
    sleep(p.settle_s)
    config = capture_config(p, p.zero_window_s, 0.01)
    means = {"zero_off": [], "zero_on": []}
    noise = []
    total, started = 2 * p.zero_frames + 1, time.monotonic()
    for kind in ("zero_off", "zero_on"):
        if kind == "zero_on":
            sg.set_output(True)
            ctx.outputs["Z 通道"] = "DC 0 V + ON，同步 ON"
            sleep(p.settle_s)
        for index in range(p.zero_frames):
            _, sense = capture(ctx, f"{kind}_{index:02d}", config, {"kind": kind})
            means[kind].append(float(np.mean(sense)))
            if kind == "zero_on":
                noise.append(float(np.std(sense)))
            _progress("A03", "零偏帧", len(means["zero_off"]) + len(means["zero_on"]), total, started)
    baseline, on = float(np.mean(means["zero_off"])), float(np.mean(means["zero_on"]))
    offset_a = (on - baseline) / p.sense_resistor_ohm
    drive = plan(p)["gain_check_drive_v"]
    set_dc(ctx, drive)
    sleep(p.settle_s)
    gain_config = capture_config(p, p.zero_window_s, scale_for(p.gain_check_current_ma * 1e-3 * p.sense_resistor_ohm))
    try:
        _, sense = capture(ctx, "gain_check", gain_config, {"kind": "gain_check", "drive_v": drive})
    finally:
        set_dc(ctx, 0.0)
    measured = ((float(np.mean(sense)) - baseline) / p.sense_resistor_ohm - offset_a) / drive
    ctx.state["zero_offset"] = dict(scope_baseline_v=baseline, offset_current_a=offset_a,
        offset_current_frame_std_a=float(np.std(means["zero_on"]) / p.sense_resistor_ohm),
        noise_rms_a=float(np.mean(noise) / p.sense_resistor_ohm))
    ctx.state["gain_check"] = dict(drive_v=drive, measured_amps_per_volt=measured,
                                   predicted_amps_per_volt=p.amps_per_drive_volt,
                                   ratio=measured / p.amps_per_drive_volt)
    _progress("A03", "I/V 核对", total, total, started)
    if measured > p.gain_tolerance * p.amps_per_drive_volt:
        raise SafetyAbort(f"实测 I/V={measured:.4g} A/V 超过按 {p.loop_resistance_ohm:g} Ω 回路（含 DG 源阻抗 "
                          f"{p.z_drive_source_impedance_ohm:g} Ω）预测的 {p.amps_per_drive_volt:.4g} A/V 的 "
                          f"{p.gain_tolerance:g} 倍；核对 DG 负载档位（应为高阻）与回路是否短路")
    if measured < p.gain_lower_ratio * p.amps_per_drive_volt:
        raise SafetyAbort(f"实测 I/V={measured:.4g} A/V 低于同一预测值 {p.amps_per_drive_volt:.4g} A/V 的 "
                          f"{p.gain_lower_ratio:g} 倍；核对回路接线、阻尼/采样电阻与 DG 输出是否打开")


def measure_transfer(ctx):
    p, sg = ctx.params, coil_devices(ctx)["sg"]
    drive = plan(p)["sine_drive_peak_v"]
    limits = load_safety_limits(ctx.root)
    validate_safety_limit(SOURCE_KEY, drive, limits)
    validate_safety_limit(SOURCE_KEY, -drive, limits)
    ctx.current_scale = scale_for(p.sine_peak_current_ma * 1e-3 * p.sense_resistor_ohm)
    frequencies, started = p.frequencies(), time.monotonic()
    points = []
    try:
        for index, frequency in enumerate(frequencies):
            check_cancelled()
            sg.setup_sine(frequency, 2.0 * drive, 0.0)
            if index == 0:
                arm_sync_output(sg)  # 每段只锁存一次；换频 APPLy 不破坏已锁存的同步
            ctx.outputs["Z 通道"] = f"正弦 {frequency:.6g} Hz，{2 * drive:.4g} Vpp"
            sleep(p.settle_s)
            config = capture_config(p, p.sine_cycles / frequency, ctx.current_scale, sync=True)
            t, sense = capture(ctx, f"sine_{index:02d}", config,
                               {"kind": "sine", "frequency_hz": frequency, "drive_peak_v": drive})
            point = processing.transfer_point(frequency, drive, t, sense, p.sense_resistor_ohm)
            points.append(point)
            _progress("A04", f"{frequency:.4g} Hz |I/V|={point.admittance_a_per_v * 1e3:.4g} mA/V",
                      index + 1, len(frequencies), started)
    finally:
        set_dc(ctx, 0.0)
        ctx.outputs["Z 通道"] = "DC 0 V + ON，同步 ON"
    ctx.state["transfer_preview"] = dict(points=len(points), bandwidth_3db_hz=processing.bandwidth_3db(points)
                                         if len(points) > 1 else None)


def measure_steps(ctx):
    # 脉冲边沿回读是 DG4000 专有命令：preflight 已限定 Z 信号源为 DG4000（SOURCE_DG4000_METHODS）。
    p, sg = ctx.params, cast("DG4000Instrument", coil_devices(ctx)["sg"])
    drive = plan(p)["pulse_drive_v"]
    validate_safety_limit(SOURCE_KEY, drive, load_safety_limits(ctx.root))
    ctx.current_scale = scale_for(p.pulse_current_ma * 1e-3 * p.sense_resistor_ohm)
    widths, started = p.pulse_widths_s, time.monotonic()
    try:
        for index, width in enumerate(widths):
            check_cancelled()
            sg.setup_pulse(p.pulse_repetition_hz, drive, drive / 2.0, width=width)
            # DG4000 会把小于下限的脉宽静默钳位（边沿≈周期/512、最小脉宽≈1.6×边沿），
            # 只有回读能发现；钳位后波形与设定不符，任何脉冲指标都失去意义。
            actual_width = sg.get_pulse_width()
            if abs(actual_width - width) > PULSE_WIDTH_RTOL * width:
                raise SafetyAbort(f"脉宽 {width * 1e6:g} µs 未生效，信号源实际输出 {actual_width * 1e6:g} µs"
                                  f"（{p.pulse_repetition_hz:g} Hz 下边沿约 {sg.get_pulse_leading() * 1e6:.3g} µs、"
                                  f"最小脉宽约 1.6 倍边沿；要更短的脉宽需提高重复频率）")
            if index == 0:
                arm_sync_output(sg)  # 每段只锁存一次；换脉宽 APPLy 不破坏已锁存的同步
            ctx.outputs["Z 通道"] = f"脉冲 0→{drive:.4g} V，宽 {actual_width * 1e6:g} µs"
            sleep(p.settle_s)
            # 记录窗只按倍数算会放不下短脉冲的 RL 衰减拖尾（1 µs 脉宽 τ≈0.7 µs），长尾被截断后
            # 分析既拿不到下降沿也算不准含拖尾面积，因此再加一个绝对下限。
            window = pulse_window_s(p, width)
            config = capture_config(p, window, ctx.current_scale, sync=True)
            capture(ctx, f"pulse_{index:02d}", config,
                    {"kind": "pulse", "width_s": width, "actual_width_s": actual_width, "drive_v": drive,
                     "leading_edge_s": sg.get_pulse_leading(), "trailing_edge_s": sg.get_pulse_trailing()})
            _progress("A05", f"脉宽 {width * 1e6:g} µs", index + 1, len(widths), started)
    finally:
        set_dc(ctx, 0.0)
        ctx.outputs["Z 通道"] = "DC 0 V + ON，同步 ON"
