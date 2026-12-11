"""纯函数：双脉冲任意波、逐脉冲分割与积分、I–V 拟合、脉冲角与稳定度统计。

不连接仪器、不读写文件，便于假仪器与离线分析共用。
"""
from __future__ import annotations

import math

import numpy as np

from ..z_chain_common.pulse_shapes import pulse_waveform as pulse_waveform  # 再导出：原导入路径保持可用


def segment_pulses(time_s, current_a, *, period_s: float, width_s: float, tail_s: float,
                   threshold_fraction: float = 0.1) -> list[dict]:
    """把一段实测电流切成一个个脉冲，返回符号、起点、积分面积与基线。

    门限取 |I − base| 最大值的 threshold_fraction；连续超门限的样本归为一个脉冲。
    积分从脉冲起点到 起点+tail_s（覆盖退出沿与 RL 拖尾），基线取所有脉冲窗外样本的中位数。
    """
    t = np.asarray(time_s, dtype=float)
    i = np.asarray(current_a, dtype=float)
    if t.size != i.size or t.size < 8:
        return []
    base = float(np.median(i))
    peak = float(np.max(np.abs(i - base))) if i.size else 0.0
    if not math.isfinite(peak) or peak <= 0:
        return []
    active = np.abs(i - base) > threshold_fraction * peak
    pulses: list[dict] = []
    index = 0
    while index < active.size:
        if not active[index]:
            index += 1
            continue
        start = index
        while index < active.size and active[index]:
            index += 1
        # 帧首/帧尾被截断的脉冲只含半个波形；峰值为全帧最大值的极小部分时同理，都不计入。
        if start == 0 or index >= active.size:
            continue
        onset = float(t[start])
        stop = onset + min(tail_s, period_s)
        window = (t >= onset) & (t < stop)
        if not np.any(window):
            continue
        segment_peak = float(np.max(np.abs(i[window] - base)))
        if segment_peak < 0.5 * peak:
            continue
        q = float(np.trapezoid(i[window] - base, t[window]))
        pulses.append(dict(onset_s=onset, q_a_s=q, i_base_a=base, peak_a=segment_peak))
    return pulses


def pulse_angle_pi(q_a_s: float, coil_constant_hz_per_ma: float) -> float:
    """θ/π = 2·K[Hz/mA]·1000·Q[A·s]。"""
    return 2.0 * coil_constant_hz_per_ma * 1000.0 * float(q_a_s)


def allan_deviation(values, dt_s: float) -> tuple[list[float], list[float]]:
    """重叠 Allan 偏差；返回 (平均时间, 偏差)。

    重叠估计用累加和一次算出全部 m 点滑动均值：非重叠分组在长 τ 端只剩一两个差分，
    会给出纯统计噪声的点。τ 截到 n/4 个样本，并至少要求 10 个差分。
    非均匀时间戳请先重采样。
    """
    x = np.asarray(values, dtype=float)
    if x.size < 4 or dt_s <= 0:
        return [], []
    cumulative = np.concatenate(([0.0], np.cumsum(x)))
    taus, devs = [], []
    m = 1
    limit = max(2, x.size // 4)
    while m <= limit:
        means = (cumulative[m:] - cumulative[:-m]) / m
        diffs = means[m:] - means[:-m]
        if diffs.size < 10:
            break
        taus.append(m * dt_s)
        devs.append(float(np.sqrt(0.5 * np.mean(diffs ** 2))))
        m *= 2
    return taus, devs


def drift_rate(values, elapsed_s) -> float:
    """线性漂移率（单位/秒）；不足两点返回 0。"""
    y = np.asarray(values, dtype=float)
    x = np.asarray(elapsed_s, dtype=float)
    if y.size < 2 or x.size != y.size:
        return 0.0
    return float(np.polyfit(x - x[0], y, 1)[0])
