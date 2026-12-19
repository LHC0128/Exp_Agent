"""Z 小线圈每单位电流在原子处产生的场随频率怎么变？换硬件前后的频响能否直接对比？

读一份或多份运行清单（runs_*.json），每份给出一条频响曲线。

- J₁ 零点处 β = 3.8317，零点电压 V₀（Vpp）给出 |H(f)| = 3.8317·2f/(V₀·g·K)：
  g 是同幅度正弦下采样电阻实测的回路 I/V，K 是直流线圈常数。V₀/f 不随频率变 = 没有频响，这一步不需要 K 和 g。
- |H(f)| 拟合“瞬时部分 s + 一阶延迟部分 (1−s)、时间常数 τ”；慢场消失时 |H| ≈ 1，s 与 τ 失去意义，只看 |H|。
- 零点取 |c₋₁| = A·J₁(β)²·(1 + 斜率项) + 底 的拟合值；|c₀| 的过零独立给一个值，两者之差计入误差。

用法（开发目录，先设 LAB_DATA_ROOT）：
    python z_field_response.py runs_20261219.json [runs_新.json ...] [--out 图.png]
"""
import argparse
import json
from pathlib import Path

import numpy as np
from scipy.optimize import curve_fit, least_squares
from scipy.special import j1, jn_zeros

from lab_workflows.common import data_root
from lab_workflows.experiment_modules.coil_drive_characterization.processing import transfer_point

J1_ZERO = float(jn_zeros(1, 1)[0])
SENSE_OHM = 10.0
WINDOW = 0.16             # 零点两侧参与拟合的相对范围
PI_PULSE = (0.544, 46.9)  # 2026-11-18 π 脉冲拟合的 (s, τ/µs)，只作对照


def load_scan(runs):
    """{频率: (vpp, |c₋₁|, |c₀|)}，同频率的多次运行合并。"""
    rows = []
    for run in runs:
        path = data_root() / "mx_sine_control_field_optimization" / run / "results" / "summary.json"
        rows += json.loads(path.read_text(encoding="utf-8"))["amplitudes"]
    scan = {}
    for frequency in sorted({row["frequency_hz"] for row in rows}):
        chosen = sorted((row for row in rows if row["frequency_hz"] == frequency), key=lambda row: row["vpp"])
        scan[frequency] = tuple(np.array([row[key] for row in chosen]) for key in ("vpp", "c_minus1_v", "c0_v"))
    return scan


def load_current_per_volt(runs):
    """各幅度档的 (驱动峰值 V, I/V 中位数 mA/V, 频率起伏的相对半幅)，按驱动峰值排序。"""
    table = []
    for run in runs:
        points = []
        for path in sorted((data_root() / "coil_drive_characterization" / run / "raw").glob("sine_*.npz")):
            with np.load(path) as frame:
                meta = json.loads(str(frame["meta"]))
                points.append(transfer_point(meta["frequency_hz"], meta["drive_peak_v"], frame["time"],
                                             frame["sense_v"], SENSE_OHM))
        gain = np.array([point.admittance_a_per_v for point in points]) * 1e3
        table.append((points[0].drive_peak_v, float(np.median(gain)), float(np.ptp(gain) / 2 / np.median(gain))))
    return np.array(sorted(table)).T


def zero_from_c_minus1(vpp, response):
    guess = vpp[np.argmin(response)]
    use = abs(vpp / guess - 1) <= WINDOW

    def model(v, zero, scale, skew, floor):
        return scale * j1(J1_ZERO * v / zero) ** 2 * (1 + skew * (v / zero - 1)) + floor

    best, covariance = curve_fit(model, vpp[use], response[use], [guess, response[use].max() * 10, 0, response.min()])
    return best[0], float(np.sqrt(covariance[0, 0]))


def zero_from_c0(vpp, response, near):
    """|c₀| 在零点呈 V 形：只在 c₋₁ 零点附近找谷，谷点与两邻点取反号后线性内插。"""
    candidates = np.flatnonzero(abs(vpp / near - 1) <= WINDOW / 2)
    k = int(candidates[np.argmin(response[candidates])])
    index = np.arange(max(k - 1, 0), min(k + 2, len(vpp)))
    fits = []
    for split in (k, k + 1):
        signed = np.where(index < split, response[index], -response[index])
        line = np.polyfit(vpp[index], signed, 1)
        fits.append((np.std(np.polyval(line, vpp[index]) - signed), -line[1] / line[0]))
    return min(fits)[1]


def transfer(frequency, instant, tau_us):
    return abs(instant + (1 - instant) / (1 + 2j * np.pi * frequency * tau_us * 1e-6))


def fit_response(frequency, ratio, sigma):
    fit = least_squares(lambda p: (transfer(frequency, *p) - ratio) / sigma, [0.6, 50], bounds=([0, 1], [1, 1000]))
    covariance = np.linalg.pinv(fit.jac.T @ fit.jac)
    return fit.x, np.sqrt(np.diag(covariance)), 2 * fit.cost / max(len(frequency) - 2, 1)


def straight_line(frequency, ratio):
    """|H|² = (1 + s²x²)/(1 + x²)、x = ωτ 可改写成 (1 − |H|²)/ω² = τ²·|H|² − s²τ²：斜率给 τ，横截距给 s²。"""
    return ratio**2, (1 - ratio**2) / (2 * np.pi * frequency) ** 2


def analyze(manifest):
    """返回 (频率, |H|, 误差, 拟合参数或 None)，并打印逐频率表。"""
    k_dc = manifest["k_dc_hz_per_ma"]
    drive, gain, gain_spread = load_current_per_volt(manifest["iv_runs"])
    print(f"== {manifest['label']}：{manifest.get('note', '')}")
    table = []
    for frequency, (vpp, c_minus1, c0) in load_scan(manifest["beta_runs"]).items():
        zero, statistical = zero_from_c_minus1(vpp, c_minus1)
        other = zero_from_c0(vpp, c0, zero)
        sigma = float(np.hypot(statistical, abs(zero - other) / 2))
        current_per_volt = np.interp(zero / 2, drive, gain)
        ratio = J1_ZERO * 2 * frequency / (zero * current_per_volt * k_dc)
        table.append((frequency, zero, ratio, ratio * np.hypot(sigma / zero, gain_spread.max())))
        edge = "" if vpp[0] * 1.03 < zero < vpp[-1] / 1.03 else "  [零点贴近扫描边缘，需扩大幅度范围]"
        print(f"{frequency / 1e3:5.1f} kHz: V0 = {zero:.3f} ± {sigma:.3f} Vpp（c0 给 {other:.3f}），"
              f"V0/f = {zero / frequency * 1e3:.3f} Vpp/kHz，I/V = {current_per_volt:.2f} mA/V，"
              f"|H| = {ratio:.3f}（旧装置 π 脉冲参数 {transfer(frequency, *PI_PULSE):.3f}）{edge}")
    frequency, zero, ratio, ratio_sigma = np.array(table).T
    print(f"V0/f 最大与最小之比 {np.max(zero / frequency) / np.min(zero / frequency):.3f}（没有频响时为 1）")
    fit = None
    if len(frequency) >= 3:
        fit, errors, chi2 = fit_response(frequency, ratio, ratio_sigma)
        print(f"拟合: s = {fit[0]:.3f} ± {errors[0]:.3f}, τ = {fit[1]:.1f} ± {errors[1]:.1f} µs, chi2_red = {chi2:.1f}")
    return frequency, ratio, ratio_sigma, fit


def plot(target, curves):
    import matplotlib
    matplotlib.use("Agg")
    from lab_workflows.plotting import format_axis, new_figure, plot_style_context, save_figure

    with plot_style_context("paper"):
        figure, (left, right) = new_figure(nrows=1, ncols=2, figsize=(7.0, 3.0))
        for index, (label, frequency, ratio, sigma, fit) in enumerate(curves):
            color = f"C{index}"
            left.errorbar(frequency / 1e3, ratio, sigma, fmt="o", color=color, label=label)
            x, y = straight_line(frequency, ratio)
            right.plot(x, y * 1e9, "o", color=color, label=label)
            if fit is not None:
                axis = np.linspace(0, frequency.max() * 1.1, 300)
                left.plot(axis / 1e3, transfer(axis, *fit), color=color,
                          label=f"s = {fit[0]:.2f}, τ = {fit[1]:.0f} µs")
                line = np.array([fit[0] ** 2, max(x.max(), 0.9)])
                right.plot(line, (line - fit[0] ** 2) * fit[1] ** 2 * 1e-3, color=color)
        axis = np.linspace(0, max(curve[1].max() for curve in curves) * 1.1, 300)
        left.plot(axis / 1e3, transfer(axis, *PI_PULSE), "--", color="0.5", label="π-pulse, 2026-11-18")
        left.axhline(1, color="0.7", lw=0.6)
        left.set_ylim(0.5, 1.2)
        left.legend(fontsize=6.5, loc="upper right")
        right.axhline(0, color="0.7", lw=0.6)
        right.legend(fontsize=6.5, loc="upper left")
        format_axis(left, xlabel="Frequency (kHz)", ylabel="Z field per current |H| (DC = 1)")
        format_axis(right, xlabel="|H|²", ylabel=r"$(1-|H|^2)/\omega^2$ ($10^{-9}$ s$^2$)")
        left.set_title("(a)", loc="left")
        right.set_title("(b) slope = τ², x-intercept = s²", loc="left")
        save_figure(figure, target)


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("manifests", nargs="+", type=Path, help="运行清单 runs_*.json，可给多份做对比")
    parser.add_argument("--out", help="保存对比图")
    args = parser.parse_args()
    curves = []
    for path in args.manifests:
        manifest = json.loads(path.read_text(encoding="utf-8"))
        curves.append((manifest["label"], *analyze(manifest)))
    if args.out:
        plot(args.out, curves)


if __name__ == "__main__":
    main()
