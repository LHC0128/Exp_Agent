"""三次重复（1130_131718/132824/133916）的 A05 复振幅对比：看现象是否稳定复刻。

读三次运行目录的 summary 与 A05 原始帧，逐点拟合 x、y 复振幅，画 |Y|/K0、|X|/K0、
相对相位与 83 Hz 椭圆，并打印峰位、K0、H0、fc 等指标。只读运行目录。
"""
from __future__ import annotations

import csv
import sys
from pathlib import Path

import numpy as np

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parents[2]))

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402

import complex_transfer as ct  # noqa: E402

DATA = Path(r"D:\Code\exp_agent_run\data\mx_standard_rf_phase_sensitivity")
RUNS = (
    ("rep1", "1130_131718_pm_rep1", "#1f77b4"),
    ("rep2", "1130_132824_pm_rep2", "#ff7f0e"),
    ("rep3", "1130_133916_pm_rep3", "#2ca02c"),
)


def summarize(label, summary, k0, h0, fc, rows):
    peak_y = max(rows, key=lambda row: row["y_over_k0"])
    peak_x = max(rows, key=lambda row: row["x_over_k0"])
    low = [row["y_over_k0"] for row in rows if row["frequency_hz"] <= 23.0]
    sensitivity = summary["band_3_50_hz"]["y_over_slope_rad_per_sqrt_hz"] * 1e6
    return dict(
        label=label,
        radius_mV=summary["circle_fit"]["radius_v"] * 1e3,
        rms_uV=summary["circle_fit"]["rms_residual_v"] * 1e6,
        k0_mV=k0 * 1e3,
        h0_mV=h0 * 1e3,
        fc_hz=fc,
        h0_over_k0=h0 / k0,
        peak_y=peak_y["y_over_k0"],
        peak_y_hz=peak_y["frequency_hz"],
        peak_x=peak_x["x_over_k0"],
        peak_x_hz=peak_x["frequency_hz"],
        low_y=float(np.mean(low)),
        clean=summary["clean_primary_points"],
        sensitivity_urad=sensitivity,
        closure=summary["k0_closure"]["normalized_gain"],
        accepted=summary["diagram"]["accepted_count"],
    )


def main() -> None:
    metrics = []
    curves = {}
    for label, name, color in RUNS:
        summary, k0, h0, fc, rows = ct.load_run(DATA / name)
        metrics.append(summarize(label, summary, k0, h0, fc, rows))
        curves[label] = rows

    header = ("label", "R_mV", "rms_uV", "K0_mV", "H0_mV", "fc_Hz", "H0/K0",
              "peakY_K0", "peakY_Hz", "peakX_K0", "peakX_Hz", "lowY_K0",
              "clean", "sens_urad", "closure", "accepted")
    print(" | ".join(header))
    for item in metrics:
        print(" | ".join([
            item["label"], f"{item['radius_mV']:.3f}", f"{item['rms_uV']:.1f}",
            f"{item['k0_mV']:.3f}", f"{item['h0_mV']:.3f}", f"{item['fc_hz']:.2f}",
            f"{item['h0_over_k0']:.4f}", f"{item['peak_y']:.3f}", f"{item['peak_y_hz']:.0f}",
            f"{item['peak_x']:.3f}", f"{item['peak_x_hz']:.0f}", f"{item['low_y']:.3f}",
            f"{item['clean']}", f"{item['sensitivity_urad']:.1f}",
            f"{item['closure']:.4f}", f"{item['accepted']}",
        ]))

    out_dir = HERE / "tables"
    out_dir.mkdir(parents=True, exist_ok=True)
    with (out_dir / "repeat_compare.csv").open("w", encoding="utf-8", newline="") as stream:
        writer = csv.writer(stream)
        writer.writerow(header)
        for item in metrics:
            writer.writerow([item[key] for key in (
                "label", "radius_mV", "rms_uV", "k0_mV", "h0_mV", "fc_hz", "h0_over_k0",
                "peak_y", "peak_y_hz", "peak_x", "peak_x_hz", "low_y", "clean",
                "sensitivity_urad", "closure", "accepted")])
        writer.writerow([])
        writer.writerow(["run", "f_Hz", "y_over_K0", "x_over_K0", "phase_deg", "snr"])
        for label, rows in curves.items():
            for row in rows:
                writer.writerow([label, row["frequency_hz"], f"{row['y_over_k0']:.6f}",
                                 f"{row['x_over_k0']:.6f}", f"{row['phase_diff_deg']:.3f}",
                                 f"{row['y_snr_clean']:.2f}"])

    fig, axes = plt.subplots(2, 2, figsize=(12.8, 8.6), constrained_layout=True)
    colors = {label: color for label, _, color in RUNS}

    for label, rows in curves.items():
        f = [row["frequency_hz"] for row in rows]
        axes[0, 0].semilogx(f, [row["y_over_k0"] for row in rows], "o-", ms=2.8, lw=0.9,
                            color=colors[label], label=label)
        axes[0, 1].semilogx(f, [row["x_over_k0"] for row in rows], "o-", ms=2.8, lw=0.9,
                            color=colors[label], label=label)
        reliable = [row for row in rows if row["x_over_k0"] > 0.15]
        phase = [((row["phase_diff_deg"] + 180.0) % 360.0) - 180.0 for row in reliable]
        axes[1, 0].semilogx([row["frequency_hz"] for row in reliable], phase, "o-", ms=2.8, lw=0.9,
                            color=colors[label], label=label)

    for ax, ylabel, title in (
        (axes[0, 0], r"|Y|/K0 (published)", "(a) tangential response |Y|/K0"),
        (axes[0, 1], r"|X|/K0 (radial)", "(b) radial response |X|/K0"),
        (axes[1, 0], "arg(Y) - arg(X) (deg)", "(c) relative phase"),
    ):
        ax.set_xlim(1, 1000)
        ax.set_xlabel("Frequency (Hz)")
        ax.set_ylabel(ylabel)
        ax.set_title(title, fontsize=9.5)
        ax.grid(True, which="both", alpha=0.18)
        ax.legend(fontsize=7.5)
    axes[0, 0].axhline(1.0, color="0.6", ls="--", lw=0.8)
    axes[0, 1].axhline(1.0, color="0.6", ls="--", lw=0.8)

    ax = axes[1, 1]
    phase_theta = np.linspace(0, 2 * np.pi, 300)
    for label, rows in curves.items():
        row = min(rows, key=lambda item: abs(item["frequency_hz"] - 83.0))
        delta = np.deg2rad(row["phase_diff_deg"])
        ax.plot(row["x_over_k0"] * np.cos(phase_theta),
                row["y_over_k0"] * np.cos(phase_theta + delta),
                color=colors[label], lw=1.2, label=f"{label}: |Y|={row['y_over_k0']:.2f} K0")
    ax.axvline(0.0, ls="--", color="0.5", lw=0.8)
    ax.set_aspect("equal")
    ax.set_xlabel(r"$\delta x/(\beta K_0)$")
    ax.set_ylabel(r"$\delta y/(\beta K_0)$")
    ax.set_title("(d) ellipse at 83 Hz", fontsize=9.5)
    ax.grid(True, alpha=0.2)
    ax.legend(fontsize=7.5, loc="upper right")

    fig.suptitle("A05 repeatability at 0.15 Vpp: three runs, phase-folded complex response", fontsize=11)
    out = HERE / "figures" / "repeat_compare.png"
    out.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(out, dpi=150)
    print("saved", out)


if __name__ == "__main__":
    main()
