"""分析 1500 mVpp 的 Y 偏置扫描，检验线性预测 Y≈221 mV。"""
from __future__ import annotations

import argparse
import csv
import json
from pathlib import Path

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np

HERE = Path(__file__).resolve().parent
PREDICTED_Y_MV = 111.3 + 0.073 * 1500.0
BASE_AMPLITUDE = np.array([10, 50, 150, 300, 600, 1000], dtype=float)
BASE_Y = np.array([105, 115, 123, 140, 160, 180], dtype=float)


def load_runs(path: Path) -> list[dict]:
    payload = json.loads(path.read_text(encoding="utf-8"))
    runs = [r for r in payload.get("runs", [])
            if r.get("ok") and r.get("vpp_mv") == 1500
            and isinstance((r.get("metrics") or {}).get("floor_urad"), (int, float))
            and isinstance((r.get("metrics") or {}).get("k0_mv_per_rad"), (int, float))]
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
    parser.add_argument("--manifest", default=str(HERE / "manifest_1500.json"))
    parser.add_argument("--output-dir", default=str(HERE / "figures"))
    parser.add_argument("--require-complete", action="store_true",
                        help="要求 180–260 mV 的 9 个计划点全部成功，否则拒绝输出最终结论")
    args = parser.parse_args()
    runs = load_runs(Path(args.manifest))
    if not runs:
        raise SystemExit("manifest 中没有成功的 1500 mVpp 测点")
    expected_y = set(range(180, 261, 10))
    actual_y = {int(r["y_mv"]) for r in runs}
    missing_y = sorted(expected_y - actual_y)
    if args.require_complete and missing_y:
        raise SystemExit(f"1500 mVpp 扫描缺少成功测点：{missing_y}")

    output = Path(args.output_dir)
    output.mkdir(parents=True, exist_ok=True)
    y = np.array([r["y_mv"] for r in runs], dtype=float)
    k0 = np.array([r["metrics"]["k0_mv_per_rad"] for r in runs], dtype=float)
    floor = np.array([r["metrics"]["floor_urad"] for r in runs], dtype=float)
    voltage_noise = floor * k0 / 1000.0

    best_index = int(np.argmin(floor))
    near = floor <= floor[best_index] * 1.05
    parabola = parabolic_optimum(y, floor)
    updated_amplitude = np.append(BASE_AMPLITUDE, 1500.0)
    updated_y = np.append(BASE_Y, y[best_index])
    updated_slope, updated_intercept = np.polyfit(updated_amplitude, updated_y, 1)
    updated_fit = updated_intercept + updated_slope * updated_amplitude
    updated_r2 = 1.0 - np.sum((updated_y - updated_fit) ** 2) / np.sum((updated_y - np.mean(updated_y)) ** 2)

    summary = {
        "vpp_mv": 1500,
        "n_points": len(runs),
        "missing_y_mv": missing_y,
        "predicted_y_mv": PREDICTED_Y_MV,
        "best_y_mv": float(y[best_index]),
        "best_floor_urad": float(floor[best_index]),
        "best_k0_mv_per_rad": float(k0[best_index]),
        "best_voltage_noise_uv": float(voltage_noise[best_index]),
        "near_optimal_y_mv": [float(y[near].min()), float(y[near].max())],
        "parabolic_y_mv": None if parabola is None else parabola[0],
        "parabolic_floor_urad": None if parabola is None else parabola[1],
        "residual_vs_prediction_mv": float(y[best_index] - PREDICTED_Y_MV),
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
    (output / "validation_1500_summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    with (output / "validation_1500_runs.csv").open("w", encoding="utf-8", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=["y_mv", "k0_mv_per_rad", "floor_urad", "voltage_noise_uv", "run_dir"])
        writer.writeheader()
        writer.writerows(summary["runs"])

    fig, axes = plt.subplots(1, 2, figsize=(11, 4.4), constrained_layout=True)
    axes[0].plot(y, k0, "o-", color="#1f5a85")
    axes[0].set(xlabel="Y bias (mV)", ylabel="K0 (mV/rad)", title="1500 mVpp: K0 vs Y bias")
    axes[1].plot(y, floor, "o-", color="#1f5a85", label="phase floor")
    axes[1].axvspan(y[near].min(), y[near].max(), color="#1f5a85", alpha=0.10, label="within 5% of minimum")
    axes[1].axvline(PREDICTED_Y_MV, color="#c45a2a", ls="--", label=f"linear prediction: {PREDICTED_Y_MV:.1f} mV")
    axes[1].axvline(y[best_index], color="grey", ls=":", label=f"measured best: {y[best_index]:.0f} mV")
    axes[1].set(xlabel="Y bias (mV)", ylabel="Phase floor (urad/sqrtHz)", title="1500 mVpp: phase floor vs Y bias")
    axes[1].legend(fontsize=8)
    for ax in axes:
        ax.grid(alpha=0.25)
    fig.savefig(output / "validation_1500_k0_floor.png", dpi=180)
    plt.close(fig)
    print(json.dumps(summary, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
