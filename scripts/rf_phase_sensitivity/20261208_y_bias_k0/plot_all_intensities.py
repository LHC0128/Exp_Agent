"""统一绘制 10–4000 mVpp 各强度的 K0 与相位底噪 Y 偏置响应。"""
from __future__ import annotations

import argparse
import csv
import json
import statistics
from collections import defaultdict
from pathlib import Path

import numpy as np

from lab_workflows.plotting import ChartSeries, ChartSpec, MarkerSpec, PanelSpec, write_chart

HERE = Path(__file__).resolve().parent
HISTORY = HERE.parent / "20261204_rf_vpp_xy_bias_scan" / "runs_index.csv"
CURRENT = HERE / "figures" / "current_runs.csv"
AMPLITUDES = (10, 50, 150, 300, 600, 1000, 1500, 2000, 3000, 4000)


def _load_history(path: Path, amplitudes: tuple[int, ...]) -> list[dict]:
    with path.open(encoding="utf-8-sig", newline="") as stream:
        rows = [row for row in csv.DictReader(stream) if row.get("status") == "completed"]
    return [{
        "vpp_mv": int(row["vpp_mv"]),
        "y_mv": float(row["y_mv"]),
        "k0_mv_per_rad": float(row["k0_mv_per_rad"]),
        "floor_urad": float(row["floor_urad"]),
        "run_dir": row["run"],
        "source": "history",
    } for row in rows if int(row["vpp_mv"]) in amplitudes]


def _load_current(path: Path, amplitudes: tuple[int, ...]) -> list[dict]:
    with path.open(encoding="utf-8", newline="") as stream:
        rows = list(csv.DictReader(stream))
    return [{
        "vpp_mv": int(row["vpp_mv"]),
        "y_mv": float(row["y_mv"]),
        "k0_mv_per_rad": float(row["k0_mv_per_rad"]),
        "floor_urad": float(row["floor_urad"]),
        "run_dir": row["run_dir"],
        "source": "current",
    } for row in rows if int(row["vpp_mv"]) in amplitudes]


def _load_validation(vpp: int, path: Path) -> list[dict]:
    payload = json.loads(path.read_text(encoding="utf-8"))
    return [{
        "vpp_mv": int(payload["vpp_mv"]),
        "y_mv": float(row["y_mv"]),
        "k0_mv_per_rad": float(row["k0_mv_per_rad"]),
        "floor_urad": float(row["floor_urad"]),
        "run_dir": row["run_dir"],
        "source": f"validation_{vpp}",
    } for row in payload.get("runs", [])]


def _aggregate(rows: list[dict]) -> list[dict]:
    grouped: dict[tuple[int, float], list[dict]] = defaultdict(list)
    for row in rows:
        grouped[(int(row["vpp_mv"]), float(row["y_mv"]))].append(row)
    records: list[dict] = []
    for vpp_mv, y_mv in sorted(grouped):
        points = grouped[(vpp_mv, y_mv)]
        k0 = [float(point["k0_mv_per_rad"]) for point in points]
        floor = [float(point["floor_urad"]) for point in points]
        records.append({
            "vpp_mv": vpp_mv,
            "y_mv": y_mv,
            "k0_median_mv_per_rad": float(statistics.median(k0)),
            "k0_low_mv_per_rad": min(k0),
            "k0_high_mv_per_rad": max(k0),
            "floor_min_urad": min(floor),
            "floor_max_urad": max(floor),
            "n_runs": len(points),
            "run_dirs": ";".join(sorted({str(point["run_dir"]) for point in points})),
            "source": str(points[0]["source"]),
        })
    return records


def _write_summary(records: list[dict], output: Path) -> None:
    fields = [
        "vpp_mv", "y_mv", "k0_median_mv_per_rad", "k0_low_mv_per_rad",
        "k0_high_mv_per_rad", "floor_min_urad", "floor_max_urad",
        "n_runs", "run_dirs", "source",
    ]
    output.parent.mkdir(parents=True, exist_ok=True)
    with output.open("w", encoding="utf-8", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=fields)
        writer.writeheader()
        writer.writerows(records)


def _panels(records: list[dict]) -> tuple[PanelSpec, ...]:
    panels: list[PanelSpec] = []
    for vpp in AMPLITUDES:
        subset = [row for row in records if row["vpp_mv"] == vpp]
        if not subset:
            raise ValueError(f"缺少 {vpp} mVpp 数据")
        y = np.array([row["y_mv"] for row in subset])
        k0 = np.array([row["k0_median_mv_per_rad"] for row in subset])
        k0_low = np.array([row["k0_low_mv_per_rad"] for row in subset])
        k0_high = np.array([row["k0_high_mv_per_rad"] for row in subset])
        floor = np.array([row["floor_min_urad"] for row in subset])
        floor_max = np.array([row["floor_max_urad"] for row in subset])
        customdata = [[row["n_runs"], row["source"]] for row in subset]
        best_k0 = int(np.argmax(k0))
        best_floor = int(np.argmin(floor))
        panels.append(PanelSpec(
            title=f"{vpp} mVpp: K0",
            xaxis_title="Y bias (mV)",
            yaxis_title="K0 (mV/rad)",
            showlegend=False,
            series=(ChartSeries(
                "K0 median", y, k0,
                customdata=customdata,
                hovertemplate=(
                    "Y=%{x:.0f} mV<br>K0=%{y:.1f} mV/rad<br>"
                    "n=%{customdata[0]}<extra>%{customdata[1]}</extra>"
                ),
            ),),
            markers=(MarkerSpec(
                "vline", float(y[best_k0]), color="#777777", dash="dash",
                label=f"max K0: {y[best_k0]:.0f} mV",
            ),),
        ))
        panels.append(PanelSpec(
            title=f"{vpp} mVpp: phase floor",
            xaxis_title="Y bias (mV)",
            yaxis_title="Phase floor (urad/sqrtHz)",
            showlegend=False,
            series=(ChartSeries(
                "minimum floor", y, floor,
                customdata=customdata,
                hovertemplate=(
                    "Y=%{x:.0f} mV<br>Floor=%{y:.4g} urad/sqrtHz<br>"
                    "n=%{customdata[0]}<extra>%{customdata[1]}</extra>"
                ),
            ),),
            markers=(MarkerSpec(
                "vline", float(y[best_floor]), color="#777777", dash="dash",
                label=f"min floor: {y[best_floor]:.0f} mV",
            ),),
        ))
    return tuple(panels)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--history", default=str(HISTORY))
    parser.add_argument("--current", default=str(CURRENT))
    parser.add_argument("--output-dir", default=str(HERE / "figures"))
    args = parser.parse_args()

    history_path = Path(args.history)
    current_path = Path(args.current)
    validation_paths = {vpp: HERE / "figures" / f"validation_{vpp}_summary.json" for vpp in (1500, 2000, 3000, 4000)}
    rows = _load_history(history_path, (10, 50, 150)) + _load_current(current_path, (300, 600, 1000))
    for vpp, path in validation_paths.items():
        rows.extend(_load_validation(vpp, path))
    records = _aggregate(rows)
    output = Path(args.output_dir)
    summary_path = output / "all_intensities_summary.csv"
    _write_summary(records, summary_path)

    sources = [history_path, current_path, *validation_paths.values()]
    artifacts = write_chart(ChartSpec(
        output=output / "all_intensities_k0_floor.png",
        rows=5,
        cols=4,
        title="",
        height=1100,
        source_script=str(Path(__file__).resolve()),
        data_sources=tuple(str(path.resolve()) for path in sources),
        panels=_panels(records),
    ))
    print(summary_path)
    print(artifacts.static_path)
    print(artifacts.sidecar_path)


if __name__ == "__main__":
    main()
