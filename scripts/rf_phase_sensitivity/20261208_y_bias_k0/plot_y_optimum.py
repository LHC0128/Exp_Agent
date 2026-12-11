"""合并历史扫描、本轮汇总与高幅度验证，输出静态图和同源 Plotly Sidecar。"""
from __future__ import annotations

import argparse
import csv
import json
import math
from pathlib import Path

import numpy as np

from lab_workflows.plotting import ChartSeries, ChartSpec, PanelSpec, write_chart

HERE = Path(__file__).resolve().parent
OUTPUT = HERE / "figures" / "optimal_y_vs_rf_amplitude.png"
HISTORY = HERE.parent / "20261204_rf_vpp_xy_bias_scan" / "runs_index.csv"
CURRENT = HERE / "figures" / "current_runs.csv"
# 历史宽区域沿用研究记录中的判读；代表点与底噪仍从原始 runs_index.csv 计算。
HISTORICAL_REGIONS = {10: (100.0, 110.0), 50: (115.0, 115.0), 150: (120.0, 125.0)}


def _best_record(records: list[dict], floor_key: str = "floor_urad", *, region: tuple[float, float] | None = None) -> dict:
    best = min(records, key=lambda row: float(row[floor_key]))
    if region is None:
        near = [row for row in records if float(row[floor_key]) <= float(best[floor_key]) * 1.05]
        ys = [float(row["y_mv"]) for row in near]
        region = (min(ys), max(ys))
    return {
        "vpp_mv": float(best["vpp_mv"]),
        "y_mv": float(best["y_mv"]),
        "floor_urad": float(best[floor_key]),
        "y_low_mv": region[0],
        "y_high_mv": region[1],
    }


def load_history(path: Path, amplitudes: tuple[int, ...]) -> list[dict]:
    with path.open(encoding="utf-8-sig", newline="") as stream:
        rows = [row for row in csv.DictReader(stream) if row.get("status") == "completed"]
    return [
        _best_record([row for row in rows if int(row["vpp_mv"]) == vpp], region=HISTORICAL_REGIONS[vpp])
        for vpp in amplitudes
    ]


def load_current(path: Path, amplitudes: tuple[int, ...]) -> list[dict]:
    with path.open(encoding="utf-8", newline="") as stream:
        rows = list(csv.DictReader(stream))
    return [_best_record([row for row in rows if int(row["vpp_mv"]) == vpp]) for vpp in amplitudes]


def _manifest_best(manifest_path: Path, vpp: int) -> dict | None:
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    runs = [row for row in manifest.get("runs", [])
            if row.get("ok") and row.get("vpp_mv") == vpp
            and isinstance((row.get("metrics") or {}).get("floor_urad"), (int, float))
            and math.isfinite(row["metrics"]["floor_urad"])]
    if not runs:
        return None
    best = min(runs, key=lambda row: row["metrics"]["floor_urad"])
    near = [row for row in runs if row["metrics"]["floor_urad"] <= best["metrics"]["floor_urad"] * 1.05]
    ys = [float(row["y_mv"]) for row in near]
    return {
        "vpp_mv": float(vpp),
        "y_mv": float(best["y_mv"]),
        "floor_urad": float(best["metrics"]["floor_urad"]),
        "y_low_mv": min(ys),
        "y_high_mv": max(ys),
    }


def load_validation(vpp: int, manifest_path: Path, summary_path: Path) -> dict | None:
    if summary_path.is_file():
        summary = json.loads(summary_path.read_text(encoding="utf-8"))
        low, high = summary["near_optimal_y_mv"]
        return {
            "vpp_mv": float(summary["vpp_mv"]),
            "y_mv": float(summary["best_y_mv"]),
            "floor_urad": float(summary["best_floor_urad"]),
            "y_low_mv": float(low),
            "y_high_mv": float(high),
        }
    return _manifest_best(manifest_path, vpp) if manifest_path.is_file() else None


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--history", default=str(HISTORY))
    parser.add_argument("--current", default=str(CURRENT))
    parser.add_argument("--manifest-1500", default=str(HERE / "manifest_1500.json"))
    parser.add_argument("--manifest-2000", default=str(HERE / "manifest_2000.json"))
    parser.add_argument("--manifest-3000", default=str(HERE / "manifest_3000.json"))
    parser.add_argument("--manifest-4000", default=str(HERE / "manifest_4000.json"))
    parser.add_argument("--include-4000", action="store_true", help="将 4 Vpp 异常点并入总关系图；默认剔除")
    parser.add_argument("--output", default=str(OUTPUT))
    args = parser.parse_args()

    history_path = Path(args.history)
    current_path = Path(args.current)
    records = load_history(history_path, (10, 50, 150)) + load_current(current_path, (300, 600, 1000))
    sources = [history_path, current_path]
    validation = [(1500, Path(args.manifest_1500)), (2000, Path(args.manifest_2000)), (3000, Path(args.manifest_3000))]
    if args.include_4000:
        validation.append((4000, Path(args.manifest_4000)))
    for vpp, manifest_path in validation:
        summary_path = HERE / "figures" / f"validation_{vpp}_summary.json"
        record = load_validation(vpp, manifest_path, summary_path)
        if record is not None:
            records.append(record)
            sources.append(summary_path if summary_path.is_file() else manifest_path)

    amplitude = np.array([row["vpp_mv"] for row in records])
    y_opt = np.array([row["y_mv"] for row in records])
    y_span = np.array([[row["y_low_mv"], row["y_high_mv"]] for row in records])
    floor = np.array([row["floor_urad"] for row in records])
    slope, intercept = np.polyfit(amplitude, y_opt, 1)
    fitted = intercept + slope * amplitude
    r2 = 1.0 - np.sum((y_opt - fitted) ** 2) / np.sum((y_opt - np.mean(y_opt)) ** 2)
    fit_amplitude = np.linspace(amplitude.min(), amplitude.max(), 300)

    lower = y_opt - y_span[:, 0]
    upper = y_span[:, 1] - y_opt
    reference = floor[0] * amplitude[0] / fit_amplitude
    output = Path(args.output)
    chart = ChartSpec(
        output=output,
        rows=2,
        cols=1,
        title="",
        height=900,
        source_script=str(Path(__file__).resolve()),
        data_sources=tuple(str(path.resolve()) for path in sources),
        panels=(
            PanelSpec(
                title="Optimal Y bias vs RF amplitude",
                xaxis_title="RF amplitude (mVpp)",
                yaxis_title="Optimal Y bias (mV)",
                series=(
                    ChartSeries(
                        "Best points", amplitude, y_opt,
                        error_y={"type": "data", "array": upper, "arrayminus": lower, "visible": True},
                        customdata=y_span,
                        hovertemplate="RF=%{x:g} mVpp<br>Y=%{y:g} mV<br>Near-optimal=%{customdata[0]:g}–%{customdata[1]:g} mV<extra></extra>",
                    ),
                    ChartSeries(
                        f"Linear fit: Y = {intercept:.1f} + {slope:.3f} A",
                        fit_amplitude, intercept + slope * fit_amplitude,
                        color="#c45a2a", mode="lines", line_dash="dash",
                    ),
                ),
            ),
            PanelSpec(
                title="Sensitivity at the selected Y",
                xaxis_title="RF amplitude (mVpp)",
                yaxis_title="Minimum phase floor (urad/sqrtHz)",
                x_log=True,
                y_log=True,
                series=(
                    ChartSeries(
                        "Minimum floor", amplitude, floor,
                        hovertemplate="RF=%{x:g} mVpp<br>Floor=%{y:.4g} urad/sqrtHz<extra></extra>",
                    ),
                    ChartSeries(
                        "Slope = -1 reference", fit_amplitude, reference,
                        color="#777777", mode="lines", line_dash="dash",
                    ),
                ),
            ),
        ),
    )
    artifacts = write_chart(chart)
    print(artifacts.static_path)
    print(artifacts.sidecar_path)


if __name__ == "__main__":
    main()
