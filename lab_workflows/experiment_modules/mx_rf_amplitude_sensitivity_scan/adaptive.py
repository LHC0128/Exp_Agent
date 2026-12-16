"""同一套确定性取点规则供在线采集与离线原始帧回放。"""
import numpy as np


def _fit(z, j, step, n):
    x = np.deg2rad(np.arange(-n, n + 1) * step)
    y = z[j-n:j+n+1]
    y = y - y.mean()
    k = (x @ y) / (x @ x)
    rms = np.sqrt(np.mean(abs(y - k*x)**2))
    return k, float(rms)


def _window(z, j, step, n):
    k, rms = _fit(z, j, step, n)
    inner, _ = _fit(z, j, step, n//2)
    if abs(k) <= 0 or not np.isfinite(abs(k)):
        raise ValueError("斜率无效")
    return k, rms, float(abs(inner-k)/abs(k)), float(rms/(abs(k)*np.deg2rad(n*step)))


def locate(center, sample, *, method="adaptive-v4"):
    """sample 接受相对粗扫中心的有符号度数。返回最终等距网格和标定。"""
    if method not in ("adaptive-v1", "adaptive-v2", "adaptive-v3", "adaptive-v4"):
        raise ValueError("未知自适应方法")
    step = .5
    grid = np.arange(-30, 31) * step
    z = np.array([sample(float(x)) for x in grid], complex)
    extensions = 0
    while True:
        if not np.isfinite(z).all():
            raise ValueError("相量含非有限值")
        scores = np.array([abs(_fit(z, j, step, 4)[0]) for j in range(4, len(z)-4)])
        j = 4 + int(scores.argmax())
        if j <= 5 or j >= len(z)-6:
            if extensions >= 4:
                raise ValueError("补扫后斜率峰仍未被包围")
            left = j <= 5
            extra = (grid[0] if left else grid[-1]) + step * (-1 if left else 1) * np.arange(1, 21)
            values = np.array([sample(float(x)) for x in extra])
            grid = np.r_[extra[::-1], grid] if left else np.r_[grid, extra]
            z = np.r_[values[::-1], z] if left else np.r_[z, values]
            extensions += 1
            continue
        n = 4
        k, rms, change, residual = _window(z, j, step, n)
        needs_wider = residual > .03 or (method == "adaptive-v4" and change > .03)
        if method != "adaptive-v1" and step == .5 and needs_wider:
            # 固定九点峰中心。只有宽窗与九点差异可由散布解释时才采用，避免抹平窄峰。
            lever = np.linalg.norm(np.deg2rad(step*np.arange(-4, 5)))
            widths = (6, 8, 10, 12, 16)
            if method in ("adaptive-v3", "adaptive-v4"):
                widths += (20,)  # 首轮每步 0.5°，最后复核 ±10°。
            for width in widths:
                if j < width or j + width >= len(z):
                    break
                wide, error, delta, ratio = _window(z, j, step, width)
                if delta <= .03 and ratio <= .03 and abs(wide-k)*lever <= 3*error:
                    n = width
                    k, rms, change, residual = wide, error, delta, ratio
                    break
        if change <= .03 and residual <= .03:
            point = dict(best_index=j, command_deg=float((center+grid[j]) % 360),
                         coarse_command_deg=float(center), kx_v_per_rad=float(k.real),
                         ky_v_per_rad=float(k.imag), slope_v_per_rad=float(abs(k)), residual_v=rms,
                         half_width_deg=n*step, step_deg=step, window_change=change,
                         relative_rms=residual, extensions=extensions)
            return point, grid, z
        if step <= .0625:
            raise ValueError(f"局部斜率未收敛：半窗差 {change:.2%}，相对残差 {residual:.2%}")
        step /= 2
        grid = grid[j] + step * np.arange(-12, 13)
        z = np.array([sample(float(x)) for x in grid], complex)
