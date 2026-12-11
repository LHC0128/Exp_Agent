"""分析 1500/2000 mVpp 的 Y 偏置扫描，检验最优 Y 的线性预测。"""
from __future__ import annotations

import argparse
import csv
import json
import math
from pathlib import Path

import numpy as np

from lab_workflows.plotting import (
    ChartSeries,
    ChartSpec,
    MarkerSpec,
    PanelSpec,
    write_chart,
)

HERE = Path(__file__).resolve().parent
BASE_AMPLITUDE = np.array([10, 50, 150, 300, 600, 1000], dtype=float)
BASE_Y = np.array([105, 115, 123, 140, 160, 180], dtype=float)
EXPECTED_Y = {1500: set(range(180, 261, 10)), 2000: set(range(220, 301, 10)),
               3000: set(range(320, 451, 10)),
               4000: (set(range(460, 651, 10)) | set(range(660, 801, 20))
                      | {730, 750, 770, 790})}


def load_runs(path: Path, vpp_mv: int) -> list[dict]:
    payload = json.loads(path.read_text(encoding="utf-8"))
    runs = [r for r in payload.get("runs", [])
            if r.get("ok") and r.get("vpp_mv") == vpp_mv
            and isinstance((r.get("metrics") or {}).get("floor_urad"), (int, float))
            and math.isfinite(r["metrics"]["floor_urad"])
            and isinstance((r.get("metrics") or {}).get("k0_mv_per_rad"), (int, float))
            and math.isfinite(r["metrics"]["k0_mv_per_rad"])]
    return sorted(runs, key=lambda r: r["y_mv"])


def parabolic_optimum(x: np.ndarray, y: np.ndarray) -> tuple[float, float] | None:
    """用最低点及左右邻点做二次拟合；非凸或测点不足时返回 None。"""
    if len(x) < 3:
        return None
    index = int(np.argmin(y))
    if index == 0 or index == len(x) - 1:
        return None
    xx = x[index - 1:index + 2]
    yy = y[index - 1:index + 2]
    coefficients = np.polyfit(xx, yy, 2)
    if coefficients[0] <= 0:
        return None
    vertex = -coefficients[1] / (2.0 * coefficients[0])
    if not (xx[0] <= vertex <= xx[-1]):
        return None
    return float(vertex), float(np.polyval(coefficients, vertex))


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--vpp", type=int, choices=(1500, 2000, 3000, 4000), default=1500)
    parser.add_argument("--manifest", default=None)
    parser.add_argument("--output-dir", default=str(HERE / "figures"))
    parser.add_argument("--require-complete", action="store_true",
                        help="要求该幅度的 9 个计划点全部成功，否则拒绝输出最终结论")
    args = parser.parse_args()
    vpp_mv = args.vpp
    predicted_y_mv = 111.3 + 0.073 * vpp_mv
    manifest_path = Path(args.manifest) if args.manifest else HERE / f"manifest_{vpp_mv}.json"
    runs = load_runs(manifest_path, vpp_mv)
    if not runs:
        raise SystemExit(f"manifest 中没有成功的 {vpp_mv} mVpp 测点")
    actual_y = {int(r["y_mv"]) for r in runs}
    missing_y = sorted(EXPECTED_Y[vpp_mv] - actual_y)
    if args.require_complete and missing_y:
        raise SystemExit(f"{vpp_mv} mVpp 扫描缺少成功测点：{missing_y}")

    output = Path(args.output_dir)
    output.mkdir(parents=True, exist_ok=True)
    y = np.array([r["y_mv"] for r in runs], dtype=float)
    k0 = np.array([r["metrics"]["k0_mv_per_rad"] for r in runs], dtype=float)
    floor = np.array([r["metrics"]["floor_urad"] for r in runs], dtype=float)
    voltage_noise = floor * k0 / 1000.0

    best_index = int(np.argmin(floor))
    near = floor <= floor[best_index] * 1.05
    parabola = parabolic_optimum(y, floor)
    if vpp_mv == 2000:
        base_amplitude = np.append(BASE_AMPLITUDE, 1500.0)
        base_y = np.append(BASE_Y, 220.0)
    elif vpp_mv == 3000:
        base_amplitude = np.append(BASE_AMPLITUDE, [1500.0, 2000.0])
        base_y = np.append(BASE_Y, [220.0, 290.0])
    elif vpp_mv == 4000:
        base_amplitude = np.append(BASE_AMPLITUDE, [1500.0, 2000.0, 3000.0])
        base_y = np.append(BASE_Y, [220.0, 290.0, 410.0])
    else:
        base_amplitude, base_y = BASE_AMPLITUDE, BASE_Y
    updated_amplitude = np.append(base_amplitude, float(vpp_mv))
    updated_y = np.append(base_y, y[best_index])
    updated_slope, updated_intercept = np.polyfit(updated_amplitude, updated_y, 1)
    updated_fit = updated_intercept + updated_slope * updated_amplitude
    updated_r2 = 1.0 - np.sum((updated_y - updated_fit) ** 2) / np.sum((updated_y - np.mean(updated_y)) ** 2)

    summary = {
        "vpp_mv": vpp_mv,
        "n_points": len(runs),
        "missing_y_mv": missing_y,
        "predicted_y_mv": predicted_y_mv,
        "best_y_mv": float(y[best_index]),
        "best_floor_urad": float(floor[best_index]),
        "best_k0_mv_per_rad": float(k0[best_index]),
        "best_voltage_noise_uv": float(voltage_noise[best_index]),
        "near_optimal_y_mv": [float(y[near].min()), float(y[near].max())],
        "parabolic_y_mv": None if parabola is None else parabola[0],
        "parabolic_floor_urad": None if parabola is None else parabola[1],
        "residual_vs_prediction_mv": float(y[best_index] - predicted_y_mv),
        "updated_linear_fit": {
            "intercept_mv": float(updated_intercept),
            "slope_mv_per_mvpp": float(updated_slope),
            "r2": float(updated_r2),
        },
        "runs": [{
            "y_mv": float(r["y_mv"]),
            "k0_mv_per_rad": float(r["metrics"]["k0_mv_per_rad"]),
            "floor_urad": float(r["metrics"]["floor_urad"]),
            "voltage_noise_uv": float(r["metrics"]["floor_urad"] * r["metrics"]["k0_mv_per_rad"] / 1000.0),
            "run_dir": r.get("run_dir"),
        } for r in runs],
    }
    (output / f"validation_{vpp_mv}_summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    with (output / f"validation_{vpp_mv}_runs.csv").open("w", encoding="utf-8", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=["y_mv", "k0_mv_per_rad", "floor_urad", "voltage_noise_uv", "run_dir"])
        writer.writeheader()
        writer.writerows(summary["runs"])

    customdata = [[r.get("run_dir")] for r in runs]
    chart = ChartSpec(
        output=output / f"validation_{vpp_mv}_k0_floor.png",
        rows=1,
        cols=2,
        title=f"{vpp_mv} mVpp: K0 and phase floor vs Y bias",
        height=520,
        source_script=str(Path(__file__).resolve()),
        data_sources=(str(manifest_path.resolve()),),
        panels=(
            PanelSpec(
                title=f"{vpp_mv} mVpp: K0 vs Y bias",
                xaxis_title="Y bias (mV)",
                yaxis_title="K0 (mV/rad)",
                series=(ChartSeries(
                    "K0", y, k0, customdata=customdata,
                    hovertemplate="Y=%{x:.0f} mV<br>K0=%{y:.1f} mV/rad<extra>%{customdata[0]}</extra>",
                ),),
            ),
            PanelSpec(
                title=f"{vpp_mv} mVpp: phase floor vs Y bias",
                xaxis_title="Y bias (mV)",
                yaxis_title="Phase floor (urad/sqrtHz)",
                series=(ChartSeries(
                    "phase floor", y, floor, customdata=customdata,
                    hovertemplate="Y=%{x:.0f} mV<br>Floor=%{y:.4g} urad/sqrtHz<extra>%{customdata[0]}</extra>",
                ),),
                markers=(
                    MarkerSpec("vspan", float(y[near].min()), float(y[near].max()), color="#1f5a85", label="within 5% of minimum"),
                    MarkerSpec("vline", float(predicted_y_mv), color="#c45a2a", dash="dash", label=f"linear prediction: {predicted_y_mv:.1f} mV"),
                    MarkerSpec("vline", float(y[best_index]), color="#777777", dash="dot", label=f"measured best: {y[best_index]:.0f} mV"),
                ),
            ),
        ),
    )
    write_chart(chart)
    print(json.dumps(summary, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
