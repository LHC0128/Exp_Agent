"""用 A05 原始帧与同轮音调拟合结果，画工作点轨迹随调制频率的变化。

(a) 静态相图（A03 的 24 点）与工作点；
(b) 83 Hz 的折叠波形 x(φ)、y(φ)——直接由原始帧按调制周期折叠，含二次谐波与噪声；
(c) 3–203 Hz 共 21 个频点的第一谐波椭圆（与 A05 同一条音调拟合），按频率着色；
    椭圆的竖直/水平半宽就是 (d) 里的 |Y|、|X|；
(d) 同一条 A05 频响：|Y|/K0（旧发布口径）与 |X|/K0 vs f，虚线标出 83 Hz。

折叠只是对同相位的原始采样取平均；椭圆来自拟合的第一谐波，不含正弦模型外推。
读运行目录原始帧与 tables/complex_transfer.csv，不连接仪器。图内文字用英文。
"""
from __future__ import annotations

import csv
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

RUN = "1127_183307_mx_std_v3_vpp015"
FAMILY_HZ = tuple(float(f) for f in range(3, 204, 10))
MAINS_HZ = (50.0, 100.0, 150.0, 200.0, 250.0)
CARRIER_HZ = (5000.0, 10000.0, 15000.0, 20000.0)
BINS = 120


def nuisance_design(t: np.ndarray, rate: float) -> np.ndarray:
    """只含寄生项的列：常数、线性漂移、工频、载波泄漏；不含目标音调。"""
    span = float(t[-1] - t[0])
    cols = [np.ones_like(t), (t - t[0]) / span - 0.5]
    for mains in MAINS_HZ:
        if mains + 1 / span >= rate / 2:
            break
        angle = 2 * np.pi * mains * (t - t[0])
        cols += [np.sin(angle), np.cos(angle)]
    for carrier in CARRIER_HZ:
        if carrier >= 0.45 * rate:
            continue
        angle = 2 * np.pi * carrier * (t - t[0])
        cols += [np.sin(angle), np.cos(angle)]
    return np.column_stack(cols)


def fold(phase_time: np.ndarray, *signals: np.ndarray):
    index = np.floor((phase_time % 1.0) * BINS).astype(int) % BINS
    centers = (np.arange(BINS) + 0.5) / BINS
    counts = np.bincount(index, minlength=BINS)
    means = [np.bincount(index, weights=signal, minlength=BINS) / counts for signal in signals]
    return centers, means, counts


def main() -> None:
    root = Path(r"D:\Code\exp_agent_run\data\mx_standard_rf_phase_sensitivity") / RUN
    summary = json.loads((root / "results" / "summary.json").read_text(encoding="utf-8"))
    config = yaml.safe_load((root / "experiment_config.yaml").read_text(encoding="utf-8"))
    attempts = {float(a["frequency_hz"]): a for a in config["transfer"]}
    circle = summary["circle_fit"]
    center = (float(circle["center_x_v"]), float(circle["center_y_v"]))
    radius = float(circle["radius_v"])
    phasors = np.array(summary["diagram"]["phasors"], dtype=float)
    working_angle = np.deg2rad(float(summary["working_point"]["noise_phasor_angle_deg"]))
    working_point = (center[0] + radius * np.cos(working_angle),
                     center[1] + radius * np.sin(working_angle))
    k0_mv = abs(float(summary["working_point"]["fine_scan"]["slope_v_per_rad"])) * 1e3
    pm_rad = float(attempts[83.0]["phase_pk_rad"])
    scale_mv = pm_rad * k0_mv

    # (b) folded waveform at 83 Hz, straight from raw frames
    attempt = attempts[83.0]
    with np.load(root / "raw" / f"{attempt['xy_label']}.npz", allow_pickle=False) as archive:
        meta = json.loads(archive["metadata"].item())
        t = np.asarray(archive["time_s"], float)
        x = archive["x_v"]
        y = archive["y_v"]
    design = nuisance_design(t, float(meta["rate_sa_s"]))
    coef, *_ = np.linalg.lstsq(design, np.column_stack((x, y)), rcond=None)
    xr = x - design @ coef[:, 0]
    yr = y - design @ coef[:, 1]
    centers, (mx, my), _ = fold((t - t[0]) * 83.0, xr, yr)

    rows = []
    with (HERE / "tables" / "complex_transfer.csv").open(encoding="utf-8") as stream:
        for row in csv.DictReader(stream):
            if row["vpp"].strip() == "0.15":
                rows.append(dict(f=float(row["frequency_hz"]), y=float(row["y_over_k0"]),
                                 x=float(row["x_over_k0"]), dphi=float(row["phase_diff_deg"])))
    rows.sort(key=lambda row: row["f"])

    fig = plt.figure(figsize=(19.0, 5.2), constrained_layout=True)
    grid = fig.add_gridspec(1, 4, width_ratios=(0.95, 1.1, 1.15, 1.15))
    norm = matplotlib.colors.Normalize(vmin=min(FAMILY_HZ), vmax=max(FAMILY_HZ))
    cmap = plt.get_cmap("viridis")

    # (a)
    ax = fig.add_subplot(grid[0, 0])
    theta = np.linspace(0, 2 * np.pi, 400)
    ax.plot(center[0] * 1e3 + radius * 1e3 * np.cos(theta),
            center[1] * 1e3 + radius * 1e3 * np.sin(theta), color="0.65", lw=1.0, ls="--")
    ax.plot(phasors[:, 0] * 1e3, phasors[:, 1] * 1e3, "o", ms=4, color="0.45", label="A03 points (24)")
    ax.plot(working_point[0] * 1e3, working_point[1] * 1e3, "o", ms=7, color="#c44e52",
            label="working point")
    ax.set_aspect("equal")
    ax.grid(True, alpha=0.2)
    ax.set_xlabel("X (mV)")
    ax.set_ylabel("Y (mV)")
    ax.set_title("(a) static phase diagram (A03)", fontsize=9.5)
    ax.legend(fontsize=7.0, loc="lower center")

    # (b)
    ax = fig.add_subplot(grid[0, 1])
    closed = np.append(centers, 1.0)
    ax.plot(closed, np.append(mx, mx[0]) * 1e3, color="#4c72b0", lw=1.3, label="x (radial)")
    ax.plot(closed, np.append(my, my[0]) * 1e3, color="#dd8452", lw=1.3, label="y (tangent)")
    ax.axhline(0.0, color="0.75", lw=0.6)
    ax.set_xlim(0, 1)
    ax.set_xlabel("modulation phase / 2π (83 Hz)")
    ax.set_ylabel("folded residual (mV)")
    ax.set_title("(b) measured x(phi), y(phi) at 83 Hz", fontsize=9.5)
    ax.grid(True, alpha=0.2)
    ax.legend(fontsize=7.5, loc="upper right")

    # (c) family of first-harmonic ellipses
    ax = fig.add_subplot(grid[0, 2])
    phase = np.linspace(0, 2 * np.pi, 200)
    for row in rows:
        if row["f"] not in FAMILY_HZ:
            continue
        x_amp = row["x"] * scale_mv
        y_amp = row["y"] * scale_mv
        dphi = np.deg2rad(row["dphi"])
        ax.plot(x_amp * np.cos(phase), y_amp * np.cos(phase + dphi),
                color=cmap(norm(row["f"])), lw=1.0, alpha=0.95)
    for highlight, width, label in ((83.0, 2.0, "83 Hz: max |Y|"), (103.0, 1.6, "103 Hz: max |X|")):
        row = next(item for item in rows if item["f"] == highlight)
        dphi = np.deg2rad(row["dphi"])
        ax.plot(row["x"] * scale_mv * np.cos(phase), row["y"] * scale_mv * np.cos(phase + dphi),
                color=cmap(norm(highlight)), lw=width, label=label, zorder=5)
    ax.axvline(0.0, ls="--", color="0.45", lw=0.9)
    ax.set_xlim(-1.7, 1.7)
    ax.set_ylim(-1.7, 1.7)
    ax.set_aspect("equal")
    ax.grid(True, alpha=0.2)
    ax.set_xlabel("radial displacement x (mV)")
    ax.set_ylabel("tangential displacement y (mV)")
    ax.set_title("(c) first-harmonic trajectory, 3–203 Hz", fontsize=9.5)
    ax.legend(fontsize=7.0, loc="upper right", framealpha=0.95)
    fig.colorbar(matplotlib.cm.ScalarMappable(norm=norm, cmap=cmap), ax=ax,
                 label="modulation frequency (Hz)", shrink=0.9)

    # (d)
    ax = fig.add_subplot(grid[0, 3])
    frequencies = [row["f"] for row in rows]
    ax.semilogx(frequencies, [row["y"] for row in rows], "o-", ms=3.2, lw=1.0, color="#1f77b4",
                label=r"|Y|/K0 (published)")
    ax.semilogx(frequencies, [row["x"] for row in rows], "s-", ms=3.0, lw=1.0, color="#d55e00",
                label=r"|X|/K0 (radial)")
    ax.axhline(1.0, color="#777777", ls="--", lw=0.8)
    ax.axvline(83.0, color="#55a868", ls=":", lw=1.0)
    ax.axvline(103.0, color="#d55e00", ls=":", lw=0.9)
    ax.set_xlim(1, 1000)
    ax.set_xlabel("Frequency (Hz)")
    ax.set_ylabel(r"|X|/K0, |Y|/K0")
    ax.set_title("(d) same run: response vs frequency", fontsize=9.5)
    ax.grid(True, which="both", alpha=0.18)
    ax.legend(fontsize=7.5, loc="upper right")

    fig.suptitle("A05 working-point motion vs modulation frequency, 0.15 Vpp", fontsize=11)
    out = HERE / "figures" / "raw_trajectory.png"
    out.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(out, dpi=150)
    print("saved", out)
    for row in rows:
        if row["f"] in (3.0, 43.0, 83.0, 103.0, 143.0, 203.0):
            print(f'{row["f"]:5.0f} Hz: |X|={row["x"]*scale_mv:.3f} mV, |Y|={row["y"]*scale_mv:.3f} mV, '
                  f'phase={row["dphi"]:.0f} deg')


if __name__ == "__main__":
    main()
