"""合并历史六幅度与 2026-12-08/09 高偏置复核，画最优 Y 偏置随射频幅度的变化。"""
from __future__ import annotations

import argparse
import csv
import json
import math
from pathlib import Path

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.ticker import FixedLocator, NullLocator
import numpy as np

HERE = Path(__file__).resolve().parent
OUTPUT = HERE / "figures" / "optimal_y_vs_rf_amplitude.png"


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--manifest-1500", default=str(HERE / "manifest_1500.json"))
    parser.add_argument("--manifest-2000", default=str(HERE / "manifest_2000.json"))
    parser.add_argument("--manifest-3000", default=str(HERE / "manifest_3000.json"))
    parser.add_argument("--manifest-4000", default=str(HERE / "manifest_4000.json"))
    parser.add_argument("--include-4000", action="store_true",
                        help="将 4 Vpp 异常点并入总关系图；默认剔除")
    parser.add_argument("--output", default=str(OUTPUT))
    args = parser.parse_args()

    # 历史值取自 2026-12-16 期工作总结的六幅度表；10/150/1000 mVpp 用报告中给出的宽区域。
    old_amplitude = np.array([10, 50, 150, 300, 600, 1000], dtype=float)
    old_y = np.array([105, 115, 123, 140, 140, 115], dtype=float)
    old_y_span = np.array([[100, 110], [115, 115], [120, 125], [138, 142], [138, 142], [115, 125]], dtype=float)
    old_floor = np.array([285.8, 60.8, 15.5, 9.7, 5.1, 3.1])

    with (HERE / "figures" / "current_runs.csv").open(encoding="utf-8", newline="") as stream:
        rows = list(csv.DictReader(stream))
    current = []
    for vpp in (300, 600, 1000):
        subset = [r for r in rows if int(r["vpp_mv"]) == vpp]
        best = min(subset, key=lambda r: float(r["floor_urad"]))
        current.append((vpp, float(best["y_mv"]), float(best["floor_urad"])))
    new_amplitude = np.array([r[0] for r in current], dtype=float)
    new_y = np.array([r[1] for r in current], dtype=float)
    new_floor = np.array([r[2] for r in current])
    # 近最优区域来自本轮实测：300 为 140–150，600 为 160–165，1000 为 180–185 mV。
    new_y_span = np.array([[140, 150], [160, 165], [180, 185]], dtype=float)

    amplitude = np.concatenate((old_amplitude[:3], new_amplitude))
    y_opt = np.concatenate((old_y[:3], new_y))
    y_span = np.vstack((old_y_span[:3], new_y_span))
    floor = np.concatenate((old_floor[:3], new_floor))

    # 1500/2000 mVpp 验证点存在时并入图中；近最优区取底噪不高于最低值 5% 的测点。
    validation_manifests = [(1500, Path(args.manifest_1500)),
                            (2000, Path(args.manifest_2000)),
                            (3000, Path(args.manifest_3000))]
    if args.include_4000:
        validation_manifests.append((4000, Path(args.manifest_4000)))
    for vpp, manifest_path in validation_manifests:
        if not manifest_path.exists():
            continue
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        runs = [r for r in manifest.get("runs", [])
                if r.get("ok") and r.get("vpp_mv") == vpp
                and isinstance((r.get("metrics") or {}).get("floor_urad"), (int, float))
                and math.isfinite(r["metrics"]["floor_urad"])]
        if not runs:
            continue
        best = min(runs, key=lambda r: r["metrics"]["floor_urad"])
        near = [r for r in runs
                if r["metrics"]["floor_urad"] <= best["metrics"]["floor_urad"] * 1.05]
        amplitude = np.append(amplitude, float(vpp))
        y_opt = np.append(y_opt, float(best["y_mv"]))
        floor = np.append(floor, float(best["metrics"]["floor_urad"]))
        y_span = np.vstack((y_span, [min(r["y_mv"] for r in near),
                                     max(r["y_mv"] for r in near)]))

    fig, axes = plt.subplots(1, 2, figsize=(12, 5.2), constrained_layout=True)
    ax = axes[0]
    ax.errorbar(amplitude, y_opt,
                yerr=np.vstack((y_opt - y_span[:, 0], y_span[:, 1] - y_opt)),
                fmt="o-", color="#1f5a85", capsize=4, lw=2, ms=7,
                label="best points")
    for x, y in zip(amplitude, y_opt):
        ax.annotate(f"+{y:.0f}", (x, y), xytext=(0, 9), textcoords="offset points", ha="center", fontsize=9)
    ax.set_xscale("linear")
    ax.set_xlim(0, amplitude.max() * 1.04)
    ax.set_xticks(np.arange(0, amplitude.max() + 1, 1000))
    ax.set(xlabel="RF amplitude (mVpp)", ylabel="Optimal Y bias (mV)",
           title="Optimal Y bias vs RF amplitude")
    # 用全部代表点做线性拟合，直观检验“固定偏置 + 射频幅度项”的图像。
    slope, intercept = np.polyfit(amplitude, y_opt, 1)
    fitted = intercept + slope * amplitude
    r2 = 1.0 - np.sum((y_opt - fitted) ** 2) / np.sum((y_opt - np.mean(y_opt)) ** 2)
    fit_amplitude = np.linspace(amplitude.min(), amplitude.max(), 300)
    ax.plot(fit_amplitude, intercept + slope * fit_amplitude, "--", color="#c45a2a", lw=1.8,
            label=f"linear fit: Y = {intercept:.1f} + {slope:.3f} A")
    ax.text(0.98, 0.05,
            f"$Y_{{opt}} = {intercept:.1f} + {slope:.3f}\\,A_{{RF}}$\n$R^2 = {r2:.3f}$",
            transform=ax.transAxes, ha="right", va="bottom", fontsize=9,
            bbox=dict(boxstyle="round,pad=0.3", facecolor="white", edgecolor="#cccccc", alpha=0.9))
    ax.grid(alpha=0.25)
    ax.legend(loc="upper left", fontsize=8)

    ax = axes[1]
    ax.semilogx(amplitude, floor, "o-", color="#1f5a85", lw=2, ms=7)
    ax.set_yscale("log")
    ax.set_xscale("log")
    ax.set_xlim(8, amplitude.max() * 1.12)
    right_ticks = [10, 50, 150, 300, 600, 1000, 3000]
    if args.include_4000:
        right_ticks = [10, 50, 150, 300, 600, 1000, 4000]
    ax.xaxis.set_major_locator(FixedLocator(right_ticks))
    ax.xaxis.set_minor_locator(NullLocator())
    ax.set_xticklabels([f"{x:g}" for x in right_ticks])
    for x, y in zip(amplitude, floor):
        if x == 1500:
            xytext, ha = (-8, 8), "right"
        elif x == 2000:
            xytext, ha = (0, -14), "center"
        elif x == 3000:
            xytext, ha = (-8, 8), "right"
        elif x >= 4000:
            xytext, ha = (8, 8), "left"
        else:
            xytext, ha = (0, 8), "center"
        ax.annotate(f"{y:g}", (x, y), xytext=xytext, textcoords="offset points", ha=ha, fontsize=9)
    reference = floor[0] * amplitude[0] / fit_amplitude
    ax.plot(fit_amplitude, reference, "--", color="#777777", lw=1.5,
            label="slope = -1 reference")
    ax.legend(fontsize=8, loc="upper right")
    ax.set(xlabel="RF amplitude (mVpp)", ylabel="Minimum phase floor (urad/sqrtHz)",
           title="Sensitivity at the selected Y")
    ax.grid(alpha=0.25, which="both")

    output = Path(args.output)
    output.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(output, dpi=180)
    plt.close(fig)
    print(output)


if __name__ == "__main__":
    main()
