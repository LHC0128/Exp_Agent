"""扫描进度图：底噪热图 + K0 热图 + 趋势（只读 manifest，可反复刷新）。

用法（开发目录）：
    python scripts/rf_phase_sensitivity/20261204_rf_vpp_xy_bias_scan/plot_progress.py
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import numpy as np
from matplotlib.colors import LogNorm

_SCRIPT_DIR = Path(__file__).resolve().parent
_REPO_ROOT = _SCRIPT_DIR.parents[2]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from lab_workflows.plotting import new_figure, plot_style_context, save_figure, style_legend  # noqa: E402

DEFAULT_MANIFEST = _SCRIPT_DIR / "manifest.json"
AMPLITUDES = (10, 50, 150, 300, 600, 1000)
XS = (-10, -5, 0, 5, 10)
YS = (95, 100, 105, 110, 115)


def load(manifest: Path) -> list[dict]:
    try:
        data = json.loads(manifest.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return []
    rows = []
    for record in data.get("runs", []):
        metrics = record.get("metrics") or {}
        floor = metrics.get("floor_urad")
        k0 = metrics.get("k0_mv_per_rad")
        if not isinstance(floor, (int, float)) or not np.isfinite(floor):
            continue
        rows.append(dict(vpp=int(record["vpp_mv"]), x=int(record["x_mv"]), y=int(record["y_mv"]),
                         floor=float(floor),
                         k0=float(k0) if isinstance(k0, (int, float)) else float("nan"),
                         run=Path(record.get("run_dir") or "").name))
    return rows


def grid_of(rows: list[dict], vpp: int, field: str,
            xs: tuple[int, ...] = XS, ys: tuple[int, ...] = YS) -> np.ndarray:
    image = np.full((len(ys), len(xs)), np.nan)
    for row in rows:
        if row["vpp"] != vpp or row["x"] not in xs or row["y"] not in ys:
            continue
        image[ys.index(row["y"]), xs.index(row["x"])] = row[field]
    return image


def panel(ax, image, vpp, field: str, cmap: str,
          xs: tuple[int, ...] = XS, ys: tuple[int, ...] = YS) -> tuple | None:
    finite = image[np.isfinite(image)]
    if finite.size:
        low, high = np.percentile(finite, [5, 95]) if (field == "k0" and finite.size > 4) else (finite.min(), finite.max())
        if not np.isfinite(low) or not np.isfinite(high) or high <= low:
            low, high = float(np.nanmin(finite)), float(np.nanmax(finite))
        norm = LogNorm(vmin=max(float(low), 1e-9), vmax=max(float(high), float(low) * 1.01))
    else:
        norm = None
    mesh = ax.imshow(image, origin="lower", cmap=cmap, aspect="auto", norm=norm)
    ax.set_xticks(range(len(xs)), [f"{x:+d}" for x in xs], fontsize=6)
    ax.set_yticks(range(len(ys)), [f"{y:d}" for y in ys], fontsize=6)
    if field == "k0" and finite.size:
        for iy, y in enumerate(ys):
            for ix, x in enumerate(xs):
                value = image[iy, ix]
                if np.isfinite(value):
                    ax.text(ix, iy, f"{value:.0f}", ha="center", va="center", fontsize=5, color="w")
                    if value > 1.5 * float(np.median(finite)):
                        ax.plot(ix, iy, "x", color="r", ms=9, mew=1.6)
    if finite.size:
        bar = ax.figure.colorbar(mesh, ax=ax, fraction=0.046, pad=0.03)
        bar.ax.tick_params(labelsize=6)
    ax.set_title(f"{vpp} mVpp  n={finite.size}/25", fontsize=8)
    if not finite.size:
        return None
    pick = np.nanargmin(image) if field == "floor" else np.nanargmax(image)
    iy, ix = np.unravel_index(pick, image.shape)
    ax.plot(ix, iy, "o", mfc="none", mec="w", ms=10, mew=1.2)
    return xs[ix], ys[iy], float(image[iy, ix])


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="扫描进度图（离线，只读 manifest）")
    parser.add_argument("--manifest", default=str(DEFAULT_MANIFEST))
    parser.add_argument("--out", default=str(_SCRIPT_DIR / "figures"))
    args = parser.parse_args(argv)
    rows = load(Path(args.manifest))
    out_dir = Path(args.out)
    out_dir.mkdir(parents=True, exist_ok=True)
    if not rows:
        print("还没有可用数据")
        return 0

    xs = tuple(sorted({row["x"] for row in rows}))
    ys = tuple(sorted({row["y"] for row in rows}))
    summary = []
    with plot_style_context():
        for field, cmap, name in (("floor", "viridis", "progress_heatmaps"),
                                  ("k0", "magma", "progress_k0")):
            fig, axes = new_figure(nrows=2, ncols=3, kind="wide")
            for ax, vpp in zip(axes.ravel(), AMPLITUDES):
                image = grid_of(rows, vpp, field, xs, ys)
                result = panel(ax, image, vpp, field, cmap, xs, ys)
                if result:
                    x, y, value = result
                    unit = "µrad/√Hz" if field == "floor" else "mV/rad"
                    label = "min" if field == "floor" else "max"
                    ax.set_title(f"{vpp} mVpp  n={int(np.isfinite(image).sum())}/{len(xs) * len(ys)}\n"
                                 f"{label} {value:.1f} {unit} @ ({x:+d},{y:d})", fontsize=7)
                    if field == "floor":
                        summary.append((vpp, x, y, value))
            save_figure(fig, out_dir / f"{name}.png")

        fig2, ax2 = new_figure(nrows=1, ncols=1, kind="standard")
        if summary:
            vpps = [s[0] for s in summary]
            ax2.plot(vpps, [s[3] for s in summary], "o-", label="min floor")
            for vpp, x, y, floor in summary:
                ax2.annotate(f"({x:+d},{y:d})", (vpp, floor), textcoords="offset points",
                             xytext=(4, 4), fontsize=6)
            ax2.set_xlabel("RF amplitude (mVpp)")
            ax2.set_ylabel("min floor (µrad/√Hz)")
            ax2.set_xscale("log")
            ax2.set_yscale("log")
            style_legend(ax2)
        save_figure(fig2, out_dir / "progress_trend.png")

    print(f"points={len(rows)} amplitudes={sorted({r['vpp'] for r in rows})}")
    for vpp, x, y, floor in summary:
        k0_map = grid_of(rows, vpp, "k0", xs, ys)
        k0_i = np.nanargmax(k0_map)
        iy_k, ix_k = np.unravel_index(k0_i, k0_map.shape)
        print(f"{vpp:5d} mVpp: min floor {floor:7.1f} @ ({x:+d},{y:+d}) | "
              f"max K0 {k0_map[iy_k, ix_k]:7.1f} @ ({xs[ix_k]:+d},{ys[iy_k]:+d})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
