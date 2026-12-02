
"""二维 X/Y 静态偏置扫描离线分析：逐点跑 A07 分析，读 phase_noise.csv 的 √Lorentzian 回补相位
灵敏度与 A04 K0，画热图并找最优点。

与单点 Y 偏置扫描一致：phase_asd_lorentzian_urad_per_sqrt_hz 在 10–100 Hz 的中位值作为排序指标；
最优点再用完整 A01–A06 复核（本脚本用的 A05 是缩到 3 个频点的快速口径，仅影响 A05 拟合，
10–100 Hz 结果与完整口径在 3–6% 内一致）。
"""
from __future__ import annotations

import argparse
import csv
import json
import math
import re
import sys
from pathlib import Path

import numpy as np

_SCRIPT_DIR = Path(__file__).resolve().parent
_RF_DIR = _SCRIPT_DIR.parent
_REPO_ROOT = _RF_DIR.parents[1]
for _path in (str(_REPO_ROOT), str(_RF_DIR)):
    if _path not in sys.path:
        sys.path.insert(0, _path)

from lab_workflows.experiment_modules.rf_phase_sensitivity import analysis  # noqa: E402

BANDS = {"3_203": (3.0, 203.0), "3_50": (3.0, 50.0), "10_100": (10.0, 100.0),
         "100_203": (100.0, 203.0)}
RUN_DIR_PATTERN = re.compile(r'"run_dir":\s*"([^"]+)"')


def _load_manifest(path: Path) -> dict:
    return json.loads(Path(path).read_text(encoding="utf-8"))


def _run_dir(entry: dict) -> Path | None:
    direct = entry.get("run_dir")
    if direct and Path(direct).is_dir():
        return Path(direct)
    dirs = RUN_DIR_PATTERN.findall(entry.get("raw_tail") or "")
    return Path(dirs[-1]) if dirs else None


def _phase_bands(csv_path: Path) -> dict[str, float | None]:
    freqs, asds = [], []
    with csv_path.open(encoding="utf-8") as stream:
        for row in csv.DictReader(stream):
            value = row.get("phase_asd_lorentzian_urad_per_sqrt_hz") or ""
            if not value:
                continue
            freqs.append(float(row["frequency_hz"]))
            asds.append(float(value))
    if not freqs:
        return {name: None for name in BANDS}
    f = np.asarray(freqs, float)
    a = np.asarray(asds, float)
    return {name: (float(np.median(a[(f >= lo) & (f <= hi)])) if ((f >= lo) & (f <= hi)).any() else None)
            for name, (lo, hi) in BANDS.items()}


def analyze_points(manifest_path: Path) -> tuple[dict, list[dict]]:
    manifest = _load_manifest(manifest_path)
    rows: list[dict] = []
    for entry in manifest["runs"]:
        run_dir = _run_dir(entry)
        if run_dir is None or not run_dir.is_dir():
            continue
        noise_count = len(list((run_dir / "raw").glob("noise_seg_*_xy.npz")))
        if noise_count == 0:
            rows.append(dict(x_mv=float(entry["x_mv"]), y_mv=float(entry["y_mv"]),
                             run_dir=run_dir.name, status="no_noise_frames", k0=None,
                             **{name: None for name in BANDS}))
            continue
        result = analysis.analyze(run_dir)
        k0 = (result.get("calibration") or {}).get("k0_v_per_rad")
        quality = (result.get("analysis") or {}).get("quality_passed")
        csv_path = run_dir / "results" / "phase_noise.csv"
        bands = _phase_bands(csv_path) if csv_path.is_file() else {n: None for n in BANDS}
        rows.append(dict(x_mv=float(entry["x_mv"]), y_mv=float(entry["y_mv"]),
                         run_dir=run_dir.name, status=f"ok({noise_count}seg)",
                         k0=k0, quality=quality, **bands))
    return manifest, rows


def write_outputs(script_dir: Path, manifest: dict, rows: list[dict], suffix: str = "") -> dict:
    fig_dir = script_dir / "figures"
    fig_dir.mkdir(exist_ok=True)
    xs = sorted({float(v) for v in manifest["x_mv"]})
    ys = sorted({float(v) for v in manifest["y_mv"]})
    metrics = ("3_203", "10_100", "3_50", "100_203")
    with (fig_dir / f"xy2d_metrics{suffix}.csv").open("w", encoding="utf-8", newline="") as stream:
        fields = ["x_mv", "y_mv", "run_dir", "status", "k0", "quality", *metrics]
        writer = csv.DictWriter(stream, fieldnames=fields, extrasaction="ignore")
        writer.writeheader()
        for row in sorted(rows, key=lambda r: (r["y_mv"], r["x_mv"])):
            writer.writerow({k: (f"{v:.6g}" if isinstance(v, float) else v) for k, v in row.items()})

    def _grid(key: str) -> np.ndarray:
        grid = np.full((len(ys), len(xs)), np.nan)
        for row in rows:
            value = row.get(key)
            if value is None:
                continue
            try:
                grid[ys.index(row["y_mv"]), xs.index(row["x_mv"])] = float(value)
            except ValueError:
                continue
        return grid

    valid = [row for row in rows if row.get("10_100") is not None]
    best = min(valid, key=lambda row: row["10_100"]) if valid else None

    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    plt.rcParams["font.family"] = ["DejaVu Sans"]
    fig, axes = plt.subplots(2, 2, figsize=(10.5, 9.0), constrained_layout=True)
    for axis, (key, title) in zip(axes.ravel(),
                                  (("3_203", "3-203 Hz"), ("10_100", "10-100 Hz"),
                                   ("3_50", "3-50 Hz"), ("100_203", "100-203 Hz"))):
        grid = _grid(key)
        finite = grid[~np.isnan(grid)]
        vmin = float(finite.min()) if finite.size else None
        vmax = float(finite.max()) if finite.size else None
        image = axis.imshow(grid, origin="lower", aspect="auto", cmap="viridis_r",
                            vmin=vmin, vmax=vmax)
        axis.set_xticks(range(len(xs)), [f"{x:+g}" for x in xs])
        axis.set_yticks(range(len(ys)), [f"{y:+g}" for y in ys])
        axis.set_xlabel("X bias (mV)")
        axis.set_ylabel("Y bias (mV)")
        axis.set_title(f"{title} phase ASD (urad/rtHz)")
        for i in range(len(ys)):
            for j in range(len(xs)):
                value = grid[i, j]
                axis.text(j, i, "n/a" if math.isnan(value) else f"{value:.1f}",
                          ha="center", va="center", fontsize=8,
                          color="white" if math.isnan(value) else "black")
        fig.colorbar(image, ax=axis, shrink=0.85)
    fig.suptitle("Mx pulse RF phase sensitivity vs static X/Y bias "
                 "(phase ASD from A06, median 10-100 Hz)")
    fig.savefig(fig_dir / f"xy2d_heatmap{suffix}.png", dpi=220)
    plt.close(fig)

    summary = dict(points=len(rows), valid=sum(1 for r in rows if r.get("10_100") is not None),
                   x_mv=xs, y_mv=ys,
                   best=(None if best is None else {k: best[k] for k in
                         ("x_mv", "y_mv", "run_dir", "k0", "3_203", "10_100", "3_50", "100_203")}))
    (fig_dir / f"xy2d_summary{suffix}.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2),
                                               encoding="utf-8")
    return summary


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="二维偏置扫描离线分析（A06 相位灵敏度 + A04 K0）")
    parser.add_argument("--manifest", default=str(_SCRIPT_DIR / "manifest.json"))
    parser.add_argument("--suffix", default="", help="输出文件名后缀，如 _rf0p1")
    args = parser.parse_args(argv)
    manifest, rows = analyze_points(Path(args.manifest))
    summary = write_outputs(_SCRIPT_DIR, manifest, rows, suffix=args.suffix)
    print(f"点数 {summary['points']}，有效 {summary['valid']}")
    for row in sorted(rows, key=lambda r: (r["y_mv"], r["x_mv"])):
        print(f"  X={row['x_mv']:+5.0f} Y={row['y_mv']:+5.0f} {row['status']:14s} "
              f"k0={row.get('k0')} 3-203={row.get('3_203')} 10-100={row.get('10_100')}")
    print("best:", json.dumps(summary.get("best"), ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
