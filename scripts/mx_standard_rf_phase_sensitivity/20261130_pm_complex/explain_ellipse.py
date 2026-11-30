"""解释图：工作点的相位调制轨迹在 x-y 平面里是椭圆，不是沿切线的一条线段。

三块：
(a) 示意图：相图圆上的工作点、切线方向，以及（放大的）真实轨迹椭圆；
(b) 实测：0.15 Vpp 若干频点归一化后的轨迹，3 Hz 近似一条切线线段，鼓包附近张开成椭圆；
(c) 时域：83 Hz 的 x(t)、y(t)，两路不同相，所以点走椭圆。

读运行目录原始帧，不连接仪器。图内文字用英文。
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import numpy as np
import yaml

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parents[2]))

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402

import complex_transfer as ct  # noqa: E402

RUN = "1127_183307_mx_std_v3_vpp015"
SELECTED = (3.0, 43.0, 83.0, 143.0, 1000.0)
COLORS = ("#4c72b0", "#dd8452", "#55a868", "#c44e52", "#8172b3")


def main() -> None:
    root = Path(r"D:\Code\exp_agent_run\data\mx_standard_rf_phase_sensitivity") / RUN
    summary = json.loads((root / "results" / "summary.json").read_text(encoding="utf-8"))
    config = yaml.safe_load((root / "experiment_config.yaml").read_text(encoding="utf-8"))
    k0 = abs(float(summary["working_point"]["fine_scan"]["slope_v_per_rad"]))
    attempts = {float(a["frequency_hz"]): a for a in config["transfer"]}

    curves = {}
    for frequency in SELECTED:
        attempt = attempts[frequency]
        with np.load(root / "raw" / f"{attempt['xy_label']}.npz", allow_pickle=False) as archive:
            meta = json.loads(archive["metadata"].item())
            x_c, y_c = ct.complex_tone(archive["time_s"], archive["x_v"], archive["y_v"],
                                       frequency, meta["rate_sa_s"])
        scale = float(attempt["phase_pk_rad"]) * k0
        curves[frequency] = (x_c / scale, y_c / scale)

    fig = plt.figure(figsize=(14.6, 5.4), constrained_layout=True)
    grid = fig.add_gridspec(1, 3, width_ratios=(1.1, 1.15, 1.0))

    # (a) schematic
    ax = fig.add_subplot(grid[0, 0])
    theta = np.linspace(0, 2 * np.pi, 400)
    ax.plot(np.cos(theta), np.sin(theta), color="0.62", lw=1.2)
    ax.plot(-1.0, 0.0, "o", color="#c44e52", ms=7, zorder=5)
    ax.plot([-1.0, -1.0], [-0.58, 0.58], "--", color="#4c72b0", lw=1.1, zorder=3)
    tilt = np.deg2rad(72.0)
    ex = -1.0 + 0.32 * np.cos(theta) * np.cos(tilt) - 0.10 * np.sin(theta) * np.sin(tilt)
    ey = 0.0 + 0.32 * np.cos(theta) * np.sin(tilt) + 0.10 * np.sin(theta) * np.cos(tilt)
    ax.plot(ex, ey, color="#dd8452", lw=1.8, zorder=4)
    ax.annotate("working point", xy=(-1.03, 0.03), xytext=(-1.92, 0.42), fontsize=8,
                arrowprops=dict(arrowstyle="->", color="0.35", lw=0.8))
    ax.annotate("tangent: old analysis uses |Y| only", xy=(-1.0, 0.52), xytext=(-0.62, 1.16),
                fontsize=8, color="#4c72b0",
                arrowprops=dict(arrowstyle="->", color="#4c72b0", lw=0.8))
    ax.annotate("real motion: ellipse\n(scale exaggerated)", xy=(-0.86, -0.18), xytext=(-0.42, -1.04),
                fontsize=8, color="#dd8452",
                arrowprops=dict(arrowstyle="->", color="#dd8452", lw=0.8))
    ax.set_xlim(-2.05, 1.2)
    ax.set_ylim(-1.25, 1.35)
    ax.set_aspect("equal")
    ax.set_xlabel("X (radial)")
    ax.set_ylabel("Y (tangent)")
    ax.set_title("(a) schematic: working point on the phase circle", fontsize=9.5)

    # (b) measured trajectories
    ax = fig.add_subplot(grid[0, 1])
    phase = np.linspace(0, 2 * np.pi, 400)
    for frequency, color in zip(SELECTED, COLORS):
        x_c, y_c = curves[frequency]
        ax.plot(np.real(x_c * np.exp(1j * phase)), np.real(y_c * np.exp(1j * phase)),
                color=color, lw=1.1, alpha=0.9, label=f"{frequency:g} Hz")
    ax.axvline(0.0, ls="--", color="0.55", lw=0.9)
    ax.text(0.08, -1.42, "pure tangential line (x = 0)", fontsize=7.2, color="0.45")
    ax.set_xlim(-1.6, 1.6)
    ax.set_ylim(-1.65, 1.65)
    ax.set_aspect("equal")
    ax.grid(True, alpha=0.2)
    ax.set_xlabel(r"$\delta x\,/\,(\beta K_0)$  (radial)")
    ax.set_ylabel(r"$\delta y\,/\,(\beta K_0)$  (tangent)")
    ax.set_title("(b) measured trajectories, 0.15 Vpp: line at 3 Hz, ellipse near the bump", fontsize=9.5)
    ax.legend(fontsize=7.3, loc="upper right", framealpha=0.95)

    # (c) time traces at 83 Hz
    ax = fig.add_subplot(grid[0, 2])
    x_c, y_c = curves[83.0]
    phase = np.linspace(0, 2 * np.pi, 800)
    x_trace = np.real(x_c * np.exp(1j * phase))
    y_trace = np.real(y_c * np.exp(1j * phase))
    ax.plot(phase / (2 * np.pi), x_trace, color="#4c72b0", lw=1.2, label=r"$\delta x$ (radial)")
    ax.plot(phase / (2 * np.pi), y_trace, color="#dd8452", lw=1.2, label=r"$\delta y$ (tangent)")
    x_peak = phase[np.argmax(x_trace)] / (2 * np.pi)
    y_peak = phase[np.argmax(y_trace)] / (2 * np.pi)
    ax.axvline(x_peak, color="#4c72b0", ls=":", lw=0.8)
    ax.axvline(y_peak, color="#dd8452", ls=":", lw=0.8)
    ax.annotate("", xy=(x_peak, 1.18), xytext=(y_peak, 1.18),
                arrowprops=dict(arrowstyle="<->", color="0.35", lw=0.8))
    ax.text(0.5 * (x_peak + y_peak), 1.24, "≈ 0.3 cycle", ha="center", fontsize=7.5, color="0.3")
    ax.axhline(0.0, color="0.7", lw=0.7)
    ax.set_xlim(0, 1)
    ax.set_ylim(-1.55, 1.55)
    ax.set_xlabel("modulation phase / 2π")
    ax.set_ylabel(r"displacement / $(\beta K_0)$")
    ax.set_title("(c) time traces at 83 Hz: x and y are not in phase", fontsize=9.5)
    ax.grid(True, alpha=0.2)
    ax.legend(fontsize=7.5, loc="lower right")

    fig.suptitle("A05 working-point response is a 2-D motion (ellipse), not a pure tangential line", fontsize=11)
    out = HERE / "figures" / "working_point_ellipse.png"
    out.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(out, dpi=150)
    print("saved", out)


if __name__ == "__main__":
    main()
