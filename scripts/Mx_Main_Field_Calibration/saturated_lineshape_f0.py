"""主场双向标定里，射频饱和使峰顶凹陷时，共振中心、K 与截距 f0 是多少？

正式分析用单峰平方根洛伦兹；Y RF 较强时峰顶有饱和凹陷，单峰中心在正负两支上同向偏约 100 Hz。
这里改用 Bloch 稳态线形 R = |A(γ + iδ)/(δ² + w²) + 本底| 重新定中心，再对带符号中心做直线拟合，
并列出 ±I 配对的 f0。只读运行目录，先要跑过正式分析（用其 curve_fits.json）。
Y RF 0.1 Vpp 时峰顶没有凹陷，饱和线形的参数互相简并，改用 --single-peak；--min-current 排除偏离直线的
大负电流点，被排除的点仍列出它偏离直线多少。

用法：python scripts/Mx_Main_Field_Calibration/saturated_lineshape_f0.py 1219_155720_main_field_bipolar
      python scripts/Mx_Main_Field_Calibration/saturated_lineshape_f0.py 1219_191504_main_field_bipolar_lowrf --single-peak --min-current -6
"""
import argparse
import json

import numpy as np
from scipy.optimize import curve_fit, least_squares

from lab_workflows.common import data_root


def fit_center(frequency, response, guess):
    def model(q):
        amplitude, gamma, width, shift, bg_x, bg_y = q
        detuning = frequency - guess - shift
        scale = amplitude * 1e3 / (detuning**2 + width**2)
        return np.hypot(scale * gamma + bg_x, scale * detuning + bg_y)

    fits = [least_squares(lambda q: model(q) - response, [0.28, gamma, 700, shift, 0, 0],
                          x_scale=[0.1, 100, 300, 100, 0.01, 0.01], loss="soft_l1", f_scale=0.004)
            for shift in (-300, -100, 0, 100, 300) for gamma in (100, 300)]
    best = min(fits, key=lambda fit: fit.cost)
    covariance = np.linalg.inv(best.jac.T @ best.jac) * 2 * best.cost / (len(frequency) - 6)
    return guess + best.x[3], float(np.sqrt(covariance[3, 3])), float(np.std(model(best.x) - response))


def fit_single_peak(frequency, response, start):
    def model(f, amplitude, gamma, center, background):
        return background + amplitude * gamma / np.hypot(f - center, gamma)

    best, covariance = curve_fit(model, frequency, response, start)
    return best[2], float(np.sqrt(covariance[2, 2])), float(np.std(model(frequency, *best) - response))


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("run_id")
    parser.add_argument("--drop", type=int, default=2, help="每条曲线去掉的起始频点数（换主场后的头两点偏离）")
    parser.add_argument("--single-peak", action="store_true", help="用单峰平方根洛伦兹（低射频、无凹陷）")
    parser.add_argument("--min-current", type=float, default=-np.inf, help="直线拟合用的最小主场电流（mA）")
    args = parser.parse_args()
    path = data_root() / "Mx_Main_Field_Calibration" / args.run_id / "results" / "curve_fits.json"
    rows = []
    for curve in json.loads(path.read_text(encoding="utf-8")):
        frequency, response = (np.asarray(curve[key], dtype=float)[args.drop:] for key in ("frequency_hz", "r_mean_v"))
        start = curve["fit"]["parameters"]
        center, sigma, rms = (fit_single_peak(frequency, response, start) if args.single_peak
                              else fit_center(frequency, response, start[2]))
        rows.append((curve["main_field_current_ma"], curve.get("field_sign", 1) * center, sigma))
        print(f"{rows[-1][0]:+7.2f} mA  center {rows[-1][1]:+11.1f} ± {sigma:4.1f} Hz  rms {rms * 1e3:.1f} mV")
    current, center, sigma = np.array(rows).T
    used = current >= args.min_current
    design = np.column_stack([current, np.ones_like(current)])[used] / sigma[used, None]
    covariance = np.linalg.inv(design.T @ design)
    slope, intercept = covariance @ design.T @ (center[used] / sigma[used])
    residual = center - slope * current - intercept
    chi2 = float(np.sum((residual[used] / sigma[used]) ** 2) / (used.sum() - 2))
    errors = np.sqrt(np.diag(covariance) * max(1.0, chi2))
    print(f"K = {slope:.1f} ± {errors[0]:.1f} Hz/mA, f0 = {intercept:.1f} ± {errors[1]:.1f} Hz, chi2_red = {chi2:.2f}")
    for value, offset in zip(current[~used], residual[~used]):
        print(f"未参与拟合 {value:+g} mA：偏离直线 {offset:+.1f} Hz")
    for value in current[current > 0]:
        match = np.flatnonzero(np.isclose(current, -value))
        if match.size:
            positive, negative = int(np.flatnonzero(current == value)[0]), int(match[0])
            print(f"±{value:g} mA: f0 = {(center[positive] + center[negative]) / 2:.1f} ± "
                  f"{np.hypot(sigma[positive], sigma[negative]) / 2:.1f} Hz")


if __name__ == "__main__":
    main()
