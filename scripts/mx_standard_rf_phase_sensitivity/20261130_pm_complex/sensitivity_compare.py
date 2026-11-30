"""标准洛伦兹工作点（−60 Hz，GS200≈0.425674 mA）下 0.05/0.15/0.5 Vpp 的相位灵敏度对比。

读三次运行的 summary 与 A05 帧：
(a) A05 的 |Y|/K0、|X|/K0 vs f；
(b) A06 的相位灵敏度谱（y 走线，µrad/√Hz）；
(c) 3–50 Hz 中位 vs 载波幅度。
只读运行目录。
"""
from __future__ import annotations

import json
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
    (0.05, "1130_161219_lz_vpp050", "#1f77b4"),
    (0.15, "1130_162325_lz_vpp150", "#ff7f0e"),
    (0.50, "1130_163421_lz_vpp500", "#2ca02c"),
)


def main() -> None:
    fig, axes = plt.subplots(1, 3, figsize=(16.5, 4.9), constrained_layout=True)
    sensitivity = []
    print("vpp | R_mV | K0_mV | H0_mV | fc_Hz | H0/K0 | chi2 | clean | 3-50 urad | theta urad | ratio")
    for vpp, name, color in RUNS:
        run_dir = DATA / name
        summary, k0, h0, fc, rows = ct.load_run(run_dir)
        label = f"{vpp:g} Vpp"
        f = [row["frequency_hz"] for row in rows]
        axes[0].semilogx(f, [row["y_over_k0"] for row in rows], "o-", ms=2.6, lw=1.0,
                         color=color, label=f"{label}: |Y|")
        axes[0].semilogx(f, [row["x_over_k0"] for row in rows], "s--", ms=2.4, lw=0.8,
                         color=color, alpha=0.7, label=f"{label}: |X|")

        asd = summary["asd"]
        freq = np.asarray(asd["frequency_hz"], dtype=float)
        y_route = np.asarray(asd["y_over_slope_rad_per_sqrt_hz"], dtype=float) * 1e6
        band = (freq >= 1.0) & (freq <= 1000.0) & np.isfinite(y_route) & (y_route > 0)
        axes[1].loglog(freq[band], y_route[band], lw=0.8, color=color, alpha=0.8, label=label)

        b = summary["band_3_50_hz"]
        sens = b["y_over_slope_rad_per_sqrt_hz"] * 1e6
        sensitivity.append((vpp, sens))
        lf = summary["transfer_lorentzian_fit"]
        print(f"{vpp:g} | {summary['circle_fit']['radius_v']*1e3:.3f} | {k0*1e3:.3f} | "
              f"{h0*1e3:.3f} | {fc:.2f} | {h0/k0:.4f} | {lf['chi2_red']:.2f} | "
              f"{summary['clean_primary_points']} | {sens:.1f} | "
              f"{b['theta_rad_per_sqrt_hz']*1e6:.1f} | {b['theta_over_y_route_ratio']:.4f}")

    axes[0].axhline(1.0, color="0.6", ls="--", lw=0.8)
    axes[0].set_xlim(1, 1000)
    axes[0].set_xlabel("Frequency (Hz)")
    axes[0].set_ylabel(r"|Y|/K0, |X|/K0")
    axes[0].set_title("(a) A05 response at -60 Hz working point", fontsize=9.5)
    axes[0].grid(True, which="both", alpha=0.18)
    axes[0].legend(fontsize=6.4, ncol=2)

    axes[1].set_xlim(1, 1000)
    axes[1].set_xlabel("Frequency (Hz)")
    axes[1].set_ylabel(r"phase sensitivity ASD ($\mu$rad/$\sqrt{\mathrm{Hz}}$)")
    axes[1].set_title("(b) A06 sensitivity spectrum (y route)", fontsize=9.5)
    axes[1].grid(True, which="both", alpha=0.18)
    axes[1].legend(fontsize=7.5)

    vpp = np.array([item[0] for item in sensitivity])
    sens = np.array([item[1] for item in sensitivity])
    axes[2].semilogx(vpp, sens, "o-", color="#444444")
    for value, y in zip(vpp, sens):
        axes[2].annotate(f"{y:.0f}", (value, y), textcoords="offset points", xytext=(6, 6), fontsize=8)
    axes[2].set_xlabel("Y_RF_VPP (Vpp)")
    axes[2].set_ylabel(r"3–50 Hz median ($\mu$rad/$\sqrt{\mathrm{Hz}}$)")
    axes[2].set_title("(c) 3–50 Hz sensitivity vs amplitude", fontsize=9.5)
    axes[2].grid(True, which="both", alpha=0.18)

    fig.suptitle("Phase sensitivity at the -60 Hz Lorentzian working point (GS200 0.425674 mA, 5 kHz, PM 2°)",
                 fontsize=11)
    out = HERE / "figures" / "sensitivity_vpp.png"
    out.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(out, dpi=150)
    print("saved", out)


if __name__ == "__main__":
    main()
