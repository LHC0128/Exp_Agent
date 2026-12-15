"""切向模式的相位标定：仅依赖同步 XY 复均值与相位指令，供采集与离线复算共用。"""

import numpy as np


def coarse_candidate(phasors) -> dict:
    """固定 15° 整周采样，按周期中心差分模取最陡候选。"""
    z = np.asarray(phasors, dtype=complex)
    if z.shape != (24,) or not np.isfinite(z).all():
        raise ValueError("切向粗扫需要 24 个有限 XY 相量")
    k = np.abs(np.roll(z, -1) - np.roll(z, 1)) / np.deg2rad(30.0)
    i = int(k.argmax())
    if not np.isfinite(k[i]) or k[i] <= 0:
        raise ValueError("切向粗扫无有效响应")
    return dict(index=i, command_deg=15.0 * i, slope_v_per_rad=float(k[i]))


def select_tangent(phasors, coarse_command_deg: float, *, fixed_center: bool = False) -> dict:
    """±15° 细扫，完整 ±2° 窗的复数一阶回归；标准圆形相图固定中心，避免挑中噪声伪峰。"""
    z = np.asarray(phasors, dtype=complex)
    if z.shape != (61,) or not np.isfinite(z).all() or coarse_command_deg not in range(0, 360, 15):
        raise ValueError("切向细扫需要有效粗扫中心及 61 个有限 XY 相量")
    x = np.deg2rad(np.arange(-4, 5) * 0.5)
    windows = np.lib.stride_tricks.sliding_window_view(z, len(x))
    centered = windows - windows.mean(axis=1, keepdims=True)
    slopes = (centered @ x) / (x @ x)
    j = len(slopes) // 2 if fixed_center else int(np.abs(slopes).argmax())
    if not np.isfinite(slopes).all() or abs(slopes[j]) <= 0:
        raise ValueError("切向细扫无有效响应")
    if j in (0, len(slopes) - 1):
        raise ValueError("切向最大斜率位于选点边界，拒绝噪声采集")
    best = j + 4
    command = (float(coarse_command_deg) + (best - 30) * 0.5) % 360
    rms = np.sqrt(np.mean(np.abs(centered[j] - slopes[j] * x) ** 2))
    return dict(best_index=best, command_deg=command, coarse_command_deg=float(coarse_command_deg),
                kx_v_per_rad=float(slopes[j].real), ky_v_per_rad=float(slopes[j].imag),
                slope_v_per_rad=float(abs(slopes[j])), residual_v=float(rms))
