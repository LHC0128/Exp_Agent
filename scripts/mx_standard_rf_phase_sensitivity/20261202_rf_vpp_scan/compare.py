"""不同射频场强度下的 Mx 标准射频相位灵敏度对照：读多轮完整 A01–A06 运行并给出 K0 与分频段中位。

数据来源：运行目录 data/mx_standard_rf_phase_sensitivity/<MMDD_HHMMSS>_vpp_* 下的
experiment_config.yaml（取 Y_RF_VPP）与 results/summary.json（取圆半径 K0、asd 谱、
频响拟合与质量标记）。

用法（离线，不连接仪器）：
    python scripts/mx_standard_rf_phase_sensitivity/20261202_rf_vpp_scan/compare.py
    python scripts/mx_standard_rf_phase_sensitivity/20261202_rf_vpp_scan/compare.py --data-root D:/Code/exp_agent_run/data
"""
from __future__ import annotations

import argparse
import csv
import json
import os
import sys
from pathlib import Path
from typing import Any

import numpy as np

_SCRIPT_DIR = Path(__file__).resolve().parent
_REPO_ROOT = _SCRIPT_DIR.parents[2]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from lab_workflows.plotting import (  # noqa: E402
    COLOR_GRAY,
    COLOR_OPTIMAL,
    new_figure,
    plot_style_context,
    save_figure,
    style_legend,
)

DATA_TYPE = "mx_standard_rf_phase_sensitivity"
BANDS_HZ = {"3_50_hz": (3.0, 50.0), "10_100_hz": (10.0, 100.0),
            "3_203_hz": (3.0, 203.0), "100_203_hz": (100.0, 203.0)}
BAND_ORDER = ("3_50_hz", "10_100_hz", "3_203_hz", "100_203_hz")
BAND_LABELS = {"3_50_hz": "3–50 Hz", "10_100_hz": "10–100 Hz",
               "3_203_hz": "3–203 Hz", "100_203_hz": "100–203 Hz"}


def _read_yaml(path: Path) -> dict[str, Any]:
    import yaml

    try:
        return yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    except Exception:  # noqa: BLE001 - 历史目录可能缺字段，读不到就跳过
        return {}


def _vpp_v(config: dict[str, Any]) -> float | None:
    try:
        return float((config.get("parameters") or {})["Y_RF_VPP"])
    except (KeyError, TypeError, ValueError):
        return None


def _discover_runs(base: Path, tag_prefix: str, cal_b_hz: float) -> dict[float, Path]:
    """按 Y_RF_VPP 分组，每个强度取最新一轮已完成且产出 summary 的运行。

    只收 RUN_TAG 以 tag_prefix 开头、且 CAL_B_HZ 等于 cal_b_hz 的目录：避免把同数据目录里
    其他研究（Y 偏置扫描、历史强度点）的运行混进来。
    """
    if not base.is_dir():
        raise FileNotFoundError(f"找不到数据目录：{base}")
    latest: dict[float, Path] = {}
    for run_dir in sorted(base.iterdir()):
        if not run_dir.is_dir() or not (run_dir / "results" / "summary.json").is_file():
            continue
        config = _read_yaml(run_dir / "experiment_config.yaml")
        if config.get("completion_status") != "completed":
            continue
        if not str(config.get("run_tag", "")).startswith(tag_prefix):
            continue
        try:
            run_cal_b = float((config.get("parameters") or {})["CAL_B_HZ"])
        except (KeyError, TypeError, ValueError):
            continue
        if abs(run_cal_b - cal_b_hz) > 1e-6:
            continue
        vpp = _vpp_v(config)
        if vpp is None:
            continue
        key = round(vpp, 4)
        if key not in latest or run_dir.stat().st_mtime > latest[key].stat().st_mtime:
            latest[key] = run_dir
    return latest


def _band_median(frequency: np.ndarray, asd: np.ndarray, low: float, high: float) -> float:
    mask = (frequency >= low) & (frequency <= high)
    return float(np.nanmedian(asd[mask])) if mask.any() else float("nan")


def _load(run_dir: Path) -> dict[str, Any]:
    summary = json.loads((run_dir / "results" / "summary.json").read_text(encoding="utf-8"))
    asd = summary.get("asd") or {}
    frequency = np.asarray(asd.get("frequency_hz") or [], dtype=float)
    spectrum = np.asarray(asd.get("y_over_slope_rad_per_sqrt_hz") or [], dtype=float) * 1e6
    fit = summary.get("transfer_lorentzian_fit") or {}
    circle = summary.get("circle_fit") or {}
    radius_v = float(circle.get("radius_v", float("nan")))
    h0_v = float(fit.get("h0_v_per_rad", float("nan")))
    bands = {name: _band_median(frequency, spectrum, *limits) for name, limits in BANDS_HZ.items()}
    return dict(
        run_dir=run_dir,
        frequency_hz=frequency,
        spectrum_urad=spectrum,
        bands=bands,
        k0_v_per_rad=radius_v,
        k0_mv_per_rad=radius_v * 1e3,
        # 诊断：若 AM 噪声 ∝ 信号，则相位 ASD × K0 在强度扫描中近似不变。
        asd_x_k0=bands["3_50_hz"] * radius_v,
        h0_v_per_rad=h0_v,
        h0_over_k0=(h0_v / radius_v) if radius_v else float("nan"),
        fc_hz=float(fit.get("fc_hz", float("nan"))),
        chi2_red=float(fit.get("chi2_red", float("nan"))),
        closure=float((summary.get("k0_closure") or {}).get("normalized_gain", float("nan"))),
        quality=summary.get("quality_passed"),
        referral_quality=summary.get("referral_quality"),
        accepted_points=summary.get("accepted_primary_points"),
        clean_points=summary.get("clean_primary_points"),
        warnings=len(summary.get("referral_warnings") or []),
        measured_current_ma=summary.get("gs200_target_ma"),
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="射频场强度扫描对照")
    parser.add_argument("--data-root", default=None,
                        help="运行目录 data/；缺省按 data_root() 或 LAB_DATA_ROOT")
    parser.add_argument("--out", default=str(_SCRIPT_DIR / "figures"))
    parser.add_argument("--tag-prefix", default="vpp_", help="只收该前缀的 RUN_TAG（默认 vpp_）")
    parser.add_argument("--cal-b", type=float, default=279.7,
                        help="只收该 CAL_B_HZ 工作点的运行（默认 279.7，即 −60 Hz 失谐）")
    args = parser.parse_args(argv)

    if args.data_root:
        data_root = Path(args.data_root)
    else:
        from lab_workflows.common import data_root as resolve_data_root

        try:
            data_root = resolve_data_root()
        except Exception:  # noqa: BLE001 - 未配置数据根时退回环境变量
            configured = os.environ.get("LAB_DATA_ROOT", "").strip()
            if not configured:
                raise SystemExit("未配置数据根：用 --data-root 指定运行目录 data/") from None
            data_root = Path(configured)

    runs = _discover_runs(Path(data_root) / DATA_TYPE, args.tag_prefix, args.cal_b)
    if not runs:
        print("没有找到射频强度扫描的完整运行目录", flush=True)
        return 1

    table = []
    for vpp in sorted(runs):
        row = _load(runs[vpp])
        row["vpp_v"] = vpp
        row["vpp_mv"] = vpp * 1e3
        table.append(row)

    print(f"{'Vpp/mV':>7s} {'K0/mV·rad⁻¹':>12s} {'3–50':>8s} {'10–100':>8s} {'3–203':>8s} "
          f"{'100–203':>8s} {'ASD·K0':>8s} {'H0/K0':>7s} {'chi2':>7s} {'qual':>6s}")
    for row in table:
        print(f"{row['vpp_mv']:7.0f} {row['k0_mv_per_rad']:12.2f} "
              f"{row['bands']['3_50_hz']:8.1f} {row['bands']['10_100_hz']:8.1f} "
              f"{row['bands']['3_203_hz']:8.1f} {row['bands']['100_203_hz']:8.1f} "
              f"{row['asd_x_k0']:8.3f} {row['h0_over_k0']:7.3f} {row['chi2_red']:7.1f} "
              f"{str(row['quality']):>6s}")

    table_dir = _SCRIPT_DIR / "tables"
    table_dir.mkdir(parents=True, exist_ok=True)
    out_dir = Path(args.out)
    out_dir.mkdir(parents=True, exist_ok=True)
    with (table_dir / "vpp_bands.csv").open("w", encoding="utf-8", newline="") as stream:
        writer = csv.writer(stream)
        writer.writerow(["rf_vpp_v", "k0_v_per_rad", "h0_v_per_rad", "h0_over_k0", "fc_hz", "chi2_red",
                         *BAND_ORDER, "asd_x_k0", "quality_passed", "referral_quality",
                         "accepted_points", "clean_points", "advisory_warnings", "run_dir"])
        for row in table:
            writer.writerow([f"{row['vpp_v']:g}", f"{row['k0_v_per_rad']:.6g}",
                             f"{row['h0_v_per_rad']:.6g}", f"{row['h0_over_k0']:.4g}",
                             f"{row['fc_hz']:.4g}", f"{row['chi2_red']:.4g}",
                             *(f"{row['bands'][name]:.4g}" for name in BAND_ORDER),
                             f"{row['asd_x_k0']:.4g}", row["quality"], row["referral_quality"],
                             row["accepted_points"], row["clean_points"], row["warnings"],
                             row["run_dir"].name])

    vpps_mv = np.array([row["vpp_mv"] for row in table])
    k0 = np.array([row["k0_mv_per_rad"] for row in table])
    # 过原点线性拟合 K0 = a · Vpp：斜率即每 mV 射频幅度的相位斜率增益。
    slope = float(np.sum(vpps_mv * k0) / np.sum(vpps_mv ** 2))
    residual = k0 - slope * vpps_mv
    print(f"K0 ≈ {slope:.4f} mV/rad per mV Vpp；残差 rms {float(np.sqrt(np.mean(residual ** 2))):.2f} mV/rad", flush=True)

    with plot_style_context():
        fig, axes = new_figure(nrows=1, ncols=2, kind="wide")
        left, right = axes
        left.plot(vpps_mv, k0, "o", color=COLOR_OPTIMAL, label="Measured K0")
        left.plot(vpps_mv, slope * vpps_mv, "-", color=COLOR_GRAY,
                  label=f"Fit through origin: {slope:.2f} mV/rad per mV")
        left.set_xlabel("RF amplitude (mVpp)")
        left.set_ylabel("K0 (mV/rad)")
        style_legend(left, loc="upper left")

        styles = [("-", "o"), ("--", "s"), ("-.", "^"), (":", "d")]
        for (linestyle, marker), name in zip(styles, BAND_ORDER):
            values = [row["bands"][name] for row in table]
            right.plot(vpps_mv, values, marker=marker, linestyle=linestyle, label=BAND_LABELS[name])
        right.set_yscale("log")
        right.set_xlabel("RF amplitude (mVpp)")
        right.set_ylabel("Phase sensitivity (µrad/√Hz)")
        style_legend(right, loc="best")
        save_figure(fig, out_dir / "vpp_scaling.png")

        fig2, ax = new_figure(nrows=1, ncols=1, kind="standard")
        colors = [plt_color(index, len(table)) for index in range(len(table))]
        for row, color in zip(table, colors):
            ax.loglog(row["frequency_hz"], row["spectrum_urad"], color=color, linewidth=0.9,
                      label=f"{row['vpp_mv']:.0f} mVpp")
        ax.set_xlim(1.0, 1000.0)
        ax.set_xlabel("Frequency (Hz)")
        ax.set_ylabel("Phase sensitivity (µrad/√Hz)")
        style_legend(ax, loc="upper right", ncol=2)
        save_figure(fig2, out_dir / "vpp_spectra.png")

    print(f"表：{table_dir / 'vpp_bands.csv'}", flush=True)
    print(f"图：{out_dir / 'vpp_scaling.png'}、{out_dir / 'vpp_spectra.png'}", flush=True)
    return 0


def plt_color(index: int, total: int) -> Any:
    """按序取色：与仓库其他研究目录一致的 viridis 渐变。"""
    import matplotlib

    if total <= 1:
        return matplotlib.colormaps["viridis"](0.5)
    return matplotlib.colormaps["viridis"](index / (total - 1))


if __name__ == "__main__":
    raise SystemExit(main())
