"""只用正弦控制数据，原子处的 Z 场随频率怎么变？

J₁ 零点处 β = 3.8317，所以零点电压 V₀ 直接给出该频率下的有效线圈常数 K(f) = 3.8317·2f/(V₀·g)，
g 是同幅度正弦下用采样电阻实测的回路 I/V（100 Hz–10 kHz 内变化不到 1%）。V₀/f 不随频率变 = 没有频响；这一步不需要 K，也不需要 π 脉冲的任何参数。
再用直流 K 归一得到 |H(f)|，拟合“瞬时部分 s + 一阶延迟部分 (1−s)、时间常数 τ”。

零点取 |c₋₁| = A·J₁(β)²·(1 + 斜率项) + 底 的拟合值（整流与读出各带一个 J₁，所以是平方）；
|c₀| 过零独立给一个值，两者之差计入误差。只读 results/summary.json，不加载仪器。

用法：python scripts/mx_sine_control_field_optimization/z_field_response_from_j1zero.py [--out 图.png]
"""
import argparse
import json

import numpy as np
from scipy.optimize import curve_fit, least_squares
from scipy.special import j1, jn_zeros

from lab_workflows.common import data_root

J1_ZERO = float(jn_zeros(1, 1)[0])
K_DC = 650.3          # Hz/mA，z14 直流标定（research/current.yaml 的 z14_K_f）
# 正弦驱动峰值 (V) 与实测 I/V (mA/V)：coil_drive_characterization 的 1219_221912（10 mA）、
# 1219_224253（17.6 mA）、1219_222708（40 mA）、1219_223503（90 mA）。小幅度档低约 2%，按幅度内插。
DRIVE_PEAK_V = (0.720, 1.267, 2.880, 6.480)
I_PER_V = (13.42, 13.41, 13.72, 13.76)
I_PER_V_REL = 0.004   # 同一幅度内随频率的起伏（17.6 mA 档到 10 kHz 升 0.7%，其余在 ±0.3% 内）
RUNS = {
    1500: ["1219_215213_mx_sine_beta_1k5"],
    2500: ["1219_212616_mx_sine_beta_2k5"],
    5000: ["1218_135204_mx_sine_beta_j1zero", "1218_141427_mx_sine_beta_j1zero_r2"],
    7500: ["1219_213832_mx_sine_beta_7k5"],
    10000: ["1219_220418_mx_sine_beta_10k"],
}
WINDOW = 0.16         # 零点两侧参与拟合的相对范围
PI_PULSE = (0.544, 46.9)  # 2026-11-18 π 脉冲拟合的 (s, τ/µs)，只作对照


def load(frequency, runs):
    rows = []
    for run in runs:
        path = data_root() / "mx_sine_control_field_optimization" / run / "results" / "summary.json"
        if path.is_file():
            rows += json.loads(path.read_text(encoding="utf-8"))["amplitudes"]
    rows.sort(key=lambda row: row["vpp"])
    return tuple(np.array([row[key] for row in rows]) for key in ("vpp", "c_minus1_v", "c0_v"))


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


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--out", help="保存 |H(f)| 图")
    args = parser.parse_args()
    table = []
    for frequency, runs in RUNS.items():
        vpp, c_minus1, c0 = load(frequency, runs)
        if not vpp.size:
            continue
        zero, statistical = zero_from_c_minus1(vpp, c_minus1)
        other = zero_from_c0(vpp, c0, zero)
        sigma = float(np.hypot(statistical, abs(zero - other) / 2))
        ratio = J1_ZERO * 2 * frequency / (zero * np.interp(zero / 2, DRIVE_PEAK_V, I_PER_V) * K_DC)
        table.append((frequency, zero, sigma, ratio, ratio * np.hypot(sigma / zero, I_PER_V_REL)))
        print(f"{frequency / 1e3:5.1f} kHz: V0 = {zero:.3f} ± {sigma:.3f} Vpp（c0 给 {other:.3f}），"
              f"V0/f = {zero / frequency * 1e3:.3f} Vpp/kHz，K(f) = {ratio * K_DC:.0f} Hz/mA，"
              f"|H| = {ratio:.3f}，π 脉冲参数预言 {transfer(frequency, *PI_PULSE):.3f}")
    frequency, zero, sigma, ratio, ratio_sigma = np.array(table).T
    proportional = np.sum(zero * frequency / sigma**2) / np.sum(frequency**2 / sigma**2)
    print(f"V0 ∝ f：最大偏差 {np.max(abs(zero / (proportional * frequency) - 1)) * 100:.1f}%")
    (instant, tau), errors, chi2 = fit_response(frequency, ratio, ratio_sigma)
    print(f"拟合: s = {instant:.3f} ± {errors[0]:.3f}, τ = {tau:.1f} ± {errors[1]:.1f} µs, chi2_red = {chi2:.1f}, "
          f"|H| 残差 {np.round(ratio - transfer(frequency, instant, tau), 3)}")
    x, y = straight_line(frequency, ratio)
    print("直线化 |H|²:", np.round(x, 3), "(1−|H|²)/ω² (1e-9 s²):", np.round(y * 1e9, 3))
    if args.out:
        plot(args.out, frequency, ratio, ratio_sigma)


def straight_line(frequency, ratio):
    """|H|² = (1 + s²x²)/(1 + x²)、x = ωτ 可改写成 (1 − |H|²)/ω² = τ²·|H|² − s²τ²：斜率给 τ，横截距给 s²。"""
    return ratio**2, (1 - ratio**2) / (2 * np.pi * frequency) ** 2


def plot(target, frequency, ratio, ratio_sigma):
    import matplotlib
    matplotlib.use("Agg")
    from lab_workflows.plotting import format_axis, new_figure, plot_style_context, save_figure

    (instant, tau), _, _ = fit_response(frequency, ratio, ratio_sigma)
    axis = np.linspace(0, frequency.max() * 1.1, 300)
    with plot_style_context("paper"):
        figure, (left, right) = new_figure(nrows=1, ncols=2, figsize=(7.0, 3.0))
        left.plot(axis / 1e3, transfer(axis, instant, tau), label=f"Sine fit: s = {instant:.2f}, τ = {tau:.0f} µs")
        left.plot(axis / 1e3, transfer(axis, *PI_PULSE), "--", label="π-pulse: s = 0.54, τ = 47 µs")
        left.errorbar(frequency / 1e3, ratio, ratio_sigma, fmt="o", color="k", label=r"$J_1$ zero (sine data)")
        left.plot(0, 1, "s", color="0.45", label="DC calibration")
        left.set_ylim(0.5, 1.15)
        left.legend(fontsize=6.5, loc="upper right")
        format_axis(left, xlabel="Frequency (kHz)", ylabel="Z field per current |H| (DC = 1)")
        left.set_title("(a)", loc="left")
        x, y = straight_line(frequency, ratio)
        line = np.array([instant**2, 0.9])
        right.plot(line, (line - instant**2) * tau**2 * 1e-3, label="Same fit: slope = τ²")
        right.plot(x, y * 1e9, "o", color="k")
        right.plot(instant**2, 0, "v", color="C1", label=f"Intercept = s² = {instant**2:.2f}")
        right.axhline(0, color="0.7", lw=0.6)
        right.legend(fontsize=6.5, loc="upper left")
        format_axis(right, xlabel="|H|²", ylabel=r"$(1-|H|^2)/\omega^2$ ($10^{-9}$ s$^2$)")
        right.set_title("(b)", loc="left")
        save_figure(figure, target)


if __name__ == "__main__":
    main()
