
"""Mx 脉冲射频相位灵敏度在 Y=+100 mV、不同 X 静态偏置下的对照。

数据来源：运行目录 data/rf_phase_sensitivity/<timestamp>_phase_sensitivity 下
results/phase_sensitivity_summary.json 与 results/phase_noise.csv
（Lorentzian 回补后的 phase_asd_lorentzian_urad_per_sqrt_hz 即“相位灵敏度谱”）。
只选 experiment_config.yaml 里 Y_BIAS_V≈0.1 的完整运行，按 X_BIAS_V 分组、每个偏置取最新一轮。

用法（离线，不连接仪器）：
    python scripts/rf_phase_sensitivity/20261201_y100_x_bias_phase_sensitivity/compare.py
    python .../compare.py --since "2026-12-01 22:00"
"""
from __future__ import annotations

import argparse
import csv
import json
import os
import sys
from datetime import datetime
from pathlib import Path
from typing import Any

import numpy as np

_SCRIPT_DIR = Path(__file__).resolve().parent
_REPO_ROOT = _SCRIPT_DIR.parents[2]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from lab_workflows.plotting import (  # noqa: E402
    COLOR_GRAY,
    new_figure,
    plot_style_context,
    style_legend,
)

DATA_TYPE = "rf_phase_sensitivity"
DEFAULT_DATA_ROOT = Path(os.environ.get("LAB_DATA_ROOT", r"D:/Code/exp_agent_run/data"))
FIXED_Y_BIAS_V = 0.1
BANDS_HZ = {"3_10_hz": (3.0, 10.0), "10_50_hz": (10.0, 50.0), "3_50_hz": (3.0, 50.0), "50_100_hz": (50.0, 100.0),
            "10_100_hz": (10.0, 100.0), "100_203_hz": (100.0, 203.0), "3_203_hz": (3.0, 203.0)}


def _read_yaml(path: Path) -> dict[str, Any]:
    import yaml

    try:
        return yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    except Exception:  # noqa: BLE001
        return {}


def _params(run_dir: Path) -> dict[str, Any]:
    return _read_yaml(run_dir / "experiment_config.yaml").get("parameters") or {}


def _run_x_bias_v(run_dir: Path) -> float | None:
    try:
        return float(_params(run_dir).get("X_BIAS_V"))
    except (TypeError, ValueError):
        return None


def _run_y_bias_v(run_dir: Path) -> float | None:
    try:
        return float(_params(run_dir).get("Y_BIAS_V"))
    except (TypeError, ValueError):
        return None


def _run_completed(run_dir: Path) -> bool:
    config = _read_yaml(run_dir / "experiment_config.yaml")
    return config.get("completion_status") == "completed" and (run_dir / "results" / "phase_noise.csv").is_file()


def _discover_runs(data_root: Path, since: datetime | None) -> dict[float, Path]:
    base = Path(data_root) / DATA_TYPE
    if not base.is_dir():
        raise FileNotFoundError(f"找不到数据目录：{base}")
    latest: dict[float, Path] = {}
    for run_dir in sorted(base.iterdir()):
        if not run_dir.is_dir() or not (run_dir / "results" / "phase_noise.csv").is_file():
            continue
        y_bias = _run_y_bias_v(run_dir)
        x_bias = _run_x_bias_v(run_dir)
        if y_bias is None or x_bias is None or abs(y_bias - FIXED_Y_BIAS_V) > 1e-9:
            continue
        if not _run_completed(run_dir):
            continue
        if since is not None and datetime.fromtimestamp(run_dir.stat().st_mtime) < since:
            continue
        key = round(x_bias, 6)
        if key not in latest or run_dir > latest[key]:
            latest[key] = run_dir
    return latest


def _load_spectrum(run_dir: Path) -> dict[str, Any]:
    summary_path = run_dir / "results" / "phase_sensitivity_summary.json"
    summary = json.loads(summary_path.read_text(encoding="utf-8")) if summary_path.is_file() else {}
    freq, asd = [], []
    with (run_dir / "results" / "phase_noise.csv").open(encoding="utf-8") as stream:
        reader = csv.DictReader(stream)
        for row in reader:
            try:
                f = float(row["frequency_hz"])
                value = row.get("phase_asd_lorentzian_urad_per_sqrt_hz") or ""
                if not value:
                    value = row.get("phase_asd_urad_per_sqrt_hz") or ""
                a = float(value)
            except (TypeError, ValueError):
                continue
            if np.isfinite(f) and np.isfinite(a) and a > 0:
                freq.append(f)
                asd.append(a)
    freq_arr = np.asarray(freq, float)
    asd_arr = np.asarray(asd, float)
    order = np.argsort(freq_arr)
    return dict(run_dir=run_dir, summary=summary, freq=freq_arr[order], asd=asd_arr[order],
                bias_v=_run_x_bias_v(run_dir))


def _band_median(freq: np.ndarray, asd: np.ndarray, f_lo: float, f_hi: float) -> float | None:
    mask = (freq >= f_lo) & (freq <= f_hi)
    if not mask.any():
        return None
    return float(np.median(asd[mask]))


def _bias_color(bias_v: float, scale_v: float = 0.05):
    import matplotlib.pyplot as plt

    if abs(bias_v) < 1e-9:
        return (0.2, 0.2, 0.2, 1.0)
    t = 0.5 + 0.5 * max(-1.0, min(1.0, bias_v / max(float(scale_v), 1e-6)))
    return plt.get_cmap("coolwarm")(t)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Y=+100 mV 下不同 X 偏置的 Mx 脉冲射频相位灵敏度谱对照")
    parser.add_argument("--data-root", type=Path, default=DEFAULT_DATA_ROOT)
    parser.add_argument("--since", type=str, default=None,
                        help="只选该时刻之后创建的运行（格式 'YYYY-MM-DD HH:MM'）")
    parser.add_argument("--out", type=Path, default=_SCRIPT_DIR / "figures")
    parser.add_argument("--runs", type=Path, nargs="*", default=None, help="直接指定运行目录")
    args = parser.parse_args(argv)

    since = datetime.strptime(args.since, "%Y-%m-%d %H:%M") if args.since else None
    if args.runs:
        run_dirs = sorted((Path(path) for path in args.runs), key=lambda path: (_run_x_bias_v(path) or 0.0))
    else:
        runs = _discover_runs(args.data_root, since)
        run_dirs = [runs[bias] for bias in sorted(runs)]
    if not run_dirs:
        raise SystemExit("没有找到符合条件的运行目录")

    spectra = [_load_spectrum(run_dir) for run_dir in run_dirs]
    print(f"{'run':44s} {'X_BIAS(mV)':>10s} {'K0(V/rad)':>10s} {'3-203':>9s} {'10-100':>9s}")
    rows: list[dict[str, Any]] = []
    for item in spectra:
        summary = item["summary"]
        k0 = (summary.get("calibration") or {}).get("k0_v_per_rad")
        row: dict[str, Any] = dict(run_dir=str(item["run_dir"]), x_bias_mv=item["bias_v"] * 1e3,
                                   y_bias_mv=FIXED_Y_BIAS_V * 1e3, k0_v_per_rad=k0,
                                   quality_passed=summary.get("quality_passed"),
                                   result_status=summary.get("result_status"))
        for name, (f_lo, f_hi) in BANDS_HZ.items():
            row[f"phase_asd_{name}_urad"] = _band_median(item["freq"], item["asd"], f_lo, f_hi)
        rows.append(row)
        print(f"{item['run_dir'].name:44s} {row['x_bias_mv']:10.1f} "
              f"{('%.4f' % k0) if k0 else '     -   ':>10s} "
              f"{row['phase_asd_3_203_hz_urad']:9.1f} {row['phase_asd_10_100_hz_urad']:9.1f}")

    args.out.mkdir(parents=True, exist_ok=True)
    csv_path = args.out / "x_bias_sensitivity_bands.csv"
    with csv_path.open("w", encoding="utf-8", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=list(rows[0]))
        writer.writeheader()
        for row in rows:
            writer.writerow({key: (f"{value:.6g}" if isinstance(value, float) else value)
                             for key, value in row.items()})
    (args.out / "x_bias_sensitivity_summary.json").write_text(
        json.dumps({str(row["x_bias_mv"]): row for row in rows}, ensure_ascii=False, indent=2), encoding="utf-8")

    with plot_style_context("paper"):
        fig, (ax_spec, ax_band) = new_figure(figsize=(7.6, 7.4), nrows=2, ncols=1, constrained_layout=True)
        color_scale = max(0.05, max(abs(item["bias_v"]) for item in spectra))
        for item in spectra:
            bias_mv = item["bias_v"] * 1e3
            color = _bias_color(item["bias_v"], color_scale)
            freq, asd = item["freq"], item["asd"]
            keep = (freq >= 1.5) & (freq <= 1000.0)
            ax_spec.loglog(freq[keep], asd[keep], "-", color=color, lw=1.2,
                           label=("X bias 0 mV" if abs(bias_mv) < 1e-9 else f"X bias {bias_mv:+.0f} mV"))
        ax_spec.axvspan(10.0, 100.0, color="#DDDDDD", alpha=0.4, lw=0)
        ax_spec.axvline(50.0, color=COLOR_GRAY, ls=":", lw=0.9)
        ax_spec.grid(True, which="both", alpha=0.22)
        ax_spec.set(xlim=(1.5, 1000.0), xlabel="Frequency (Hz)",
                    ylabel="Phase sensitivity ASD (urad/rtHz)",
                    title=f"Mx pulse RF phase sensitivity vs X static bias at Y = {FIXED_Y_BIAS_V*1e3:+.0f} mV")
        style_legend(ax_spec, loc="upper right", fontsize=6.8, framealpha=0.92)

        bias_mv = [item["bias_v"] * 1e3 for item in spectra]
        colors = [_bias_color(item["bias_v"], color_scale) for item in spectra]
        for key, label, marker in (("phase_asd_3_50_hz_urad", "3-50 Hz", "o"),
                                   ("phase_asd_10_100_hz_urad", "10-100 Hz", "s"),
                                   ("phase_asd_100_203_hz_urad", "100-203 Hz", "^")):
            values = [row[key] for row in rows]
            ax_band.plot(bias_mv, values, "-", lw=1.0, label=label)
            for x, y, c in zip(bias_mv, values, colors):
                ax_band.plot([x], [y], marker, ms=4.5, color=c)
        ax_band.set_yscale("log")
        ax_band.grid(True, which="both", alpha=0.22)
        ax_band.set(xlabel="X static bias (mV)", ylabel="Median phase ASD (urad/rtHz)",
                    title=f"Band medians vs X bias (Y = {FIXED_Y_BIAS_V*1e3:+.0f} mV)")
        style_legend(ax_band, loc="best", fontsize=6.4, framealpha=0.92)
        fig.suptitle("Mx pulse RF phase sensitivity vs X static bias (rf-phase-sensitivity A03-A06)",
                     fontsize=9.0)
        png_path = args.out / "x_bias_sensitivity_compare.png"
        fig.savefig(png_path, dpi=240)
    print(f"图：{png_path}")
    print(f"表：{csv_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
