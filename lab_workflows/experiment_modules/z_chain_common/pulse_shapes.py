"""Z 双脉冲任意波的纯计算：±π 升余弦脉冲与屏蔽筒慢响应的拖尾补偿。

不连接仪器、不读写文件；z_chain_stability.processing 与 bperp_null.z_waveform 以原名再导出。
拖尾补偿模型与推导见 ``bperp_null.z_waveform`` 模块说明。
"""
from __future__ import annotations

import numpy as np


def pulse_waveform(period_us: float, width_us: float, edge_us: float, points: int = 16384) -> np.ndarray:
    """一个周期内的双极 ±π 波形，归一化到 [-1, +1]。

    周期起点为 +π 脉冲上升沿，半周期处为 −π 脉冲上升沿；两个脉冲都用升余弦沿，
    单脉冲等效面积 = (width − edge) × 峰值。返回的首尾都落在 0，便于连续输出。
    """
    if period_us <= 0 or width_us <= 0 or not 0 < edge_us <= width_us / 2:
        raise ValueError("脉冲周期/宽度/沿宽无效")
    t = np.arange(points, dtype=float) * (period_us / points)

    def one(start_us: float, sign: float) -> np.ndarray:
        x = t - start_us
        value = np.zeros(points)
        rising = (x >= 0) & (x < edge_us)
        value[rising] = 0.5 * (1.0 - np.cos(np.pi * x[rising] / edge_us))
        flat = (x >= edge_us) & (x < width_us - edge_us)
        value[flat] = 1.0
        falling = (x >= width_us - edge_us) & (x < width_us)
        value[falling] = 0.5 * (1.0 + np.cos(np.pi * (x[falling] - (width_us - edge_us)) / edge_us))
        return sign * value

    wave = one(0.0, 1.0) + one(period_us / 2.0, -1.0)
    return np.clip(wave, -1.0, 1.0)


def exact_tail(width_us: float, edge_us: float, s_f: float, tau_e_us: float, n: int = 20001) -> tuple[float, float]:
    """单时间常数屏蔽模型下使脉冲后 z 场为零的尾 (A, τc)；A 相对主脉冲平顶。"""
    if not 0 < s_f < 1 or tau_e_us <= 0:
        raise ValueError("s_f 须在 (0, 1) 内，τe 须为正")
    t = np.linspace(0.0, width_us, n)
    p = np.ones_like(t)
    rise, fall = t < edge_us, t > width_us - edge_us
    p[rise] = 0.5 * (1 - np.cos(np.pi * t[rise] / edge_us))
    p[fall] = 0.5 * (1 + np.cos(np.pi * (t[fall] - (width_us - edge_us)) / edge_us))
    u = float(np.trapezoid(p * np.exp(-(width_us - t) / tau_e_us), t) / tau_e_us)
    return (1 - s_f) / s_f * u, s_f * tau_e_us


def tail_compensated_waveform(period_us: float, width_us: float, edge_us: float, tail_a: float,
                              tau_c_us: float, points: int, n_wrap: int = 8) -> tuple[np.ndarray, float]:
    """±π 升余弦脉冲 + 各自的反号指数尾（周期延拓叠加），归一化到最大绝对值 1。

    返回 (波形, 归一化前的最大绝对值)；后者 > 1 时主脉冲平顶对应 Z_PEAK_CURRENT_MA / 该值。
    """
    if tail_a < 0 or tau_c_us <= 0:
        raise ValueError("尾幅须非负、τc 须为正")
    base = pulse_waveform(period_us, width_us, edge_us, points=points)
    t = np.arange(points, dtype=float) * (period_us / points)
    tail = np.zeros(points)
    for k in range(n_wrap):
        for sign, start in ((1.0, 0.0), (-1.0, period_us / 2.0)):
            x = (t - start) % period_us + k * period_us
            tail += sign * np.where(x >= width_us, -tail_a * np.exp(-(x - width_us) / tau_c_us), 0.0)
    wave = base + tail
    scale = float(np.max(np.abs(wave)))
    return wave / scale, scale
