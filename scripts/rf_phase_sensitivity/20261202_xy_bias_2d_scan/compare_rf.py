
"""对比不同 Y_RF_VPP 下的 X/Y 二维偏置扫描热图（读 analyze.py 产出的 metrics CSV）。"""
from __future__ import annotations

import argparse
import csv
import json
import math
from pathlib import Path

import numpy as np

_SCRIPT_DIR = Path(__file__).resolve().parent
VARIANTS = (
    ("0.5 Vpp", _SCRIPT_DIR / "figures" / "xy2d_metrics.csv"),
    ("0.1 Vpp", _SCRIPT_DIR / "figures" / "xy2d_metrics_rf0p1.csv"),
    ("1.0 Vpp", _SCRIPT_DIR / "figures" / "xy2d_metrics_rf1p0.csv"),
)
KEYS = (("10_100", "10-100 Hz"), ("3_203", "3-203 Hz"))


def _load(path: Path) -> list[dict]:
    if not path.is_file():
        return []
    rows = []
    with path.open(encoding="utf-8") as stream:
        for row in csv.DictReader(stream):
            if not str(row.get("status") or "").startswith("ok"):
                continue
            item = dict(x_mv=float(row["x_mv"]), y_mv=float(row["y_mv"]), k0=row.get("k0"))
            for key, _ in KEYS:
                value = row.get(key) or ""
                item[key] = float(value) if value else None
            rows.append(item)
    return rows


def _grid(rows: list[dict], key: str, xs: list[float], ys: list[float]) -> np.ndarray:
    grid = np.full((len(ys), len(xs)), np.nan)
    for row in rows:
        if row.get(key) is None:
            continue
        if row["x_mv"] in xs and row["y_mv"] in ys:
            grid[ys.index(row["y_mv"]), xs.index(row["x_mv"])] = row[key]
    return grid


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="对比不同 Y_RF_VPP 的二维偏置热图")
    args = parser.parse_args(argv)

    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    plt.rcParams["font.family"] = ["DejaVu Sans"]
    data = [(label, _load(path)) for label, path in VARIANTS]
    data = [(label, rows) for label, rows in data if rows]
    if not data:
        print("没有可用的 metrics CSV；先跑 analyze.py")
        return 1
    xs = sorted({row["x_mv"] for _, rows in data for row in rows})
    ys = sorted({row["y_mv"] for _, rows in data for row in rows})

    fig, axes = plt.subplots(len(data), len(KEYS), figsize=(11.0, 4.6 * len(data)),
                             constrained_layout=True, squeeze=False)
    summary = {}
    for i, (label, rows) in enumerate(data):
        best = min(rows, key=lambda row: row["10_100"] if row["10_100"] is not None else math.inf)
        summary[label] = dict(best=dict(best), n=len(rows))
        for j, (key, title) in enumerate(KEYS):
            axis = axes[i][j]
            grid = _grid(rows, key, xs, ys)
            image = axis.imshow(grid, origin="lower", aspect="auto", cmap="viridis_r")
            axis.set_xticks(range(len(xs)), [f"{x:+g}" for x in xs])
            axis.set_yticks(range(len(ys)), [f"{y:+g}" for y in ys])
            axis.set_xlabel("X bias (mV)")
            axis.set_ylabel("Y bias (mV)")
            axis.set_title(f"Y_RF_VPP = {label} | {title}")
            for ii in range(len(ys)):
                for jj in range(len(xs)):
                    value = grid[ii, jj]
                    txt = "n/a" if math.isnan(value) else f"{value:.1f}"
                    axis.text(jj, ii, txt, ha="center", va="center", color="black", fontsize=7)
            fig.colorbar(image, ax=axis, shrink=0.85)
    fig.suptitle("X/Y static-bias scan at three RF amplitudes (proxy: A06 noise / A04 K0)")
    out = _SCRIPT_DIR / "figures" / "xy2d_rf_compare.png"
    fig.savefig(out, dpi=220)
    plt.close(fig)

    (_SCRIPT_DIR / "figures" / "xy2d_rf_compare.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print("图：", out)
    for label, item in summary.items():
        print(label, "best:", json.dumps(item["best"], ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
