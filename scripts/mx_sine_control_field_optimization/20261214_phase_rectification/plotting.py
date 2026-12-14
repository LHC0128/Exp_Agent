"""只读三分量汇总表，绘制相图阵列、分量/斜率曲线和相位热图。"""
import csv
import math
from collections import defaultdict

import matplotlib
import numpy as np

matplotlib.use("Agg")
from matplotlib import pyplot as plt


def read_rows(path):
    with path.open(encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))


def plot(out):
    rows = read_rows(out / "metrics.csv")
    traces = defaultdict(list)
    for p in read_rows(out / "points.csv"):
        traces[p["id"]].append([float(p[key]) * 1000 for key in ("x_v", "y_v", "k_v_per_rad")])
    data = [np.array(traces[r["id"]]) for r in rows]
    one_sweep = len({(r["frequency_hz"], r["run_dir"]) for r in rows}) == 1
    labels = [f"{float(r['z_vpp']):g}" if one_sweep else r["id"] for r in rows]
    xlabel = "Z control (Vpp)" if one_sweep else "Diagram ID (see metrics.csv)"
    x = np.array(labels, dtype=float)
    colors = ["#0072B2", "#D55E00", "#009E73", "#CC79A7"]
    for norm in (False, True):
        cols = min(4, math.ceil(math.sqrt(len(rows))))
        height = math.ceil(len(rows) / cols)
        fig, axes = plt.subplots(height, cols, figsize=(4 * cols, 4 * height), squeeze=False, layout="constrained")
        lim = 1.08 if norm else max(1e-12, max(np.max(np.abs(v[:, :2])) for v in data)) * 1.08
        for ax, r, values in zip(axes.flat, rows, data):
            xy = values[:, :2].copy()
            if norm:
                xy -= xy.mean(axis=0)
                xy /= np.max(np.linalg.norm(xy, axis=1)) or 1
            ax.plot(*np.vstack([xy, xy[0]]).T, ".-", color=colors[0], lw=1.3)
            ax.scatter(*xy[0], c=colors[1], zorder=4)
            ax.set(xlim=(-lim,lim), ylim=(-lim,lim), aspect="equal")
            ax.grid(alpha=.22)
            mode = {"coarse":"Pi", "mx_std_coarse":"Mx"}.get(r["prefix"], "Sine")
            eta = float(r["eta"] or "nan")
            ax.set_title(f"#{r['id']}  {mode}  {float(r['frequency_hz']):g} Hz  |  Z {float(r['z_vpp']):g} Vpp\n"
                         f"eta = {eta:.3f}    K = {float(r['kmax_v_per_rad'])*1e3:.1f} mV/rad", fontsize=10)
        for ax in list(axes.flat)[len(rows):]:
            ax.remove()
        unit = "normalized" if norm else "mV"
        fig.supxlabel(f"X ({unit})   |   orange: phase 0 deg")
        fig.supylabel(f"Y ({unit})")
        fig.savefig(out / ("normalized.png" if norm else "absolute.png"), dpi=160)
        plt.close(fig)

    panels = [("Amplitude (mV)", [("c0_v", "DC"), ("plus_v", "+1"), ("minus_v", "-1"), ("balanced_v", "Balanced")]),
              ("Ratio", [("eta", "Balance"), ("axis_ratio", "Minor / major")]),
              ("Peak XY (mV/rad)", [("kmax_v_per_rad", "Centered difference")])]
    fig, axes = plt.subplots(3, 1, figsize=(10, 8), sharex=True, layout="constrained")
    for ax, (label, fields) in zip(axes, panels):
        for color, (key, name) in zip(colors, fields):
            y = [float(r[key] or "nan") * (1 if label == "Ratio" else 1000) for r in rows]
            ax.plot(x, y, "o-" if one_sweep else "o", color=color, label=name)
        ax.legend(ncol=len(fields), fontsize=9)
        ax.set_ylabel(label)
        ax.grid(alpha=.2)
    axes[-1].set_xlabel(xlabel)
    fig.savefig(out / "components.png", dpi=160)
    plt.close(fig)

    fig, axes = plt.subplots(1, 3, figsize=(12, max(4, .32 * len(rows))), sharey=True, layout="constrained")
    for j, ax in enumerate(axes):
        limit = max(np.max(np.abs(v[:, j])) for v in data) or 1
        for i, values in enumerate(data):
            half = 180 / len(values)
            im = ax.imshow(np.r_[values[:, j], values[0, j]][None, :], aspect="auto", interpolation="nearest",
                           extent=(-half, 360 + half, i - .5, i + .5), vmin=0 if j == 2 else -limit,
                           vmax=limit, cmap="viridis" if j == 2 else "RdBu_r")
        ax.set(ylim=(-.5,len(rows)-.5), xlim=(0,360), xticks=range(0,361,90), xlabel="Phase (deg)")
        fig.colorbar(im, ax=ax, orientation="horizontal", label=["X (mV)", "Y (mV)", "XY slope (mV/rad)"][j])
    axes[0].set_yticks(range(len(labels)), labels)
    axes[0].set_ylabel(xlabel)
    fig.savefig(out / "phase_map.png", dpi=160)
    plt.close(fig)
