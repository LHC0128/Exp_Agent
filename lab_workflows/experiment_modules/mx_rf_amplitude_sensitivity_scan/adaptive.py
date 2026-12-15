"""同一套确定性取点规则供在线采集与离线原始帧回放。"""
import numpy as np


def _fit(z, j, step, n):
    x = np.deg2rad(np.arange(-n, n + 1) * step)
    y = z[j-n:j+n+1]
    y = y - y.mean()
    k = (x @ y) / (x @ x)
    rms = np.sqrt(np.mean(abs(y - k*x)**2))
    return k, float(rms)


def locate(center, sample):
    """sample 接受相对粗扫中心的有符号度数。返回最终等距网格和标定。"""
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
        k, rms = _fit(z, j, step, 4)
        inner, _ = _fit(z, j, step, 2)
        if abs(k) <= 0 or not np.isfinite(abs(k)):
            raise ValueError("斜率无效")
        change = float(abs(inner-k)/abs(k))
        residual = float(rms/(abs(k)*np.deg2rad(4*step)))
        if change <= .03 and residual <= .03:
            point = dict(best_index=j, command_deg=float((center+grid[j]) % 360),
                         coarse_command_deg=float(center), kx_v_per_rad=float(k.real),
                         ky_v_per_rad=float(k.imag), slope_v_per_rad=float(abs(k)), residual_v=rms,
                         half_width_deg=4*step, step_deg=step, window_change=change,
                         relative_rms=residual, extensions=extensions)
            return point, grid, z
        if step <= .0625:
            raise ValueError(f"局部斜率未收敛：半窗差 {change:.2%}，相对残差 {residual:.2%}")
        step /= 2
        grid = grid[j] + step * np.arange(-12, 13)
        z = np.array([sample(float(x)) for x in grid], complex)
