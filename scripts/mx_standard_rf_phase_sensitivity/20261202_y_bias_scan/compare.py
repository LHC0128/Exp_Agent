"""不同 Y 静态偏置下的 Mx 标准射频相位灵敏度对照：读多轮完整 A01–A06 运行并给出分频段中位。

数据来源：运行目录 data/mx_standard_rf_phase_sensitivity/<MMDD_HHMMSS>_yb_* 下的
experiment_config.yaml（取 Y_BIAS_V）与 results/summary.json（取圆拟合半径 K0、
asd.y_over_slope_rad_per_sqrt_hz 相位灵敏度谱、频响拟合与质量标记）。

用法（离线，不连接仪器）：
    python scripts/mx_standard_rf_phase_sensitivity/20261202_y_bias_scan/compare.py
    python scripts/mx_standard_rf_phase_sensitivity/20261202_y_bias_scan/compare.py --data-root D:/Code/exp_agent_run/data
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
# 分频段相位灵敏度（Hz）：与 Mx 脉冲射频相位灵敏度研究目录的分段保持一致，便于两实验对照。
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


def _bias_mv(config: dict[str, Any]) -> float | None:
    try:
        return float((config.get("parameters") or {})["Y_BIAS_V"]) * 1e3
    except (KeyError, TypeError, ValueError):
        return None


def _discover_runs(base: Path, tag_prefix: str, cal_b_hz: float) -> dict[float, Path]:
    """按 Y_BIAS_V 分组，每个偏置取最新一轮已完成且产出 summary 的运行。

    只收 RUN_TAG 以 tag_prefix 开头、且 CAL_B_HZ 等于 cal_b_hz 的目录：前者避免把同数据
    目录里其他研究中 Y_BIAS_V=0 的历史运行混进来，后者把早期 219.7（零失谐）的试点运行
    排除在外——两种工作点的 A05 频响线型不同，不能混在一张图上。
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
        bias = _bias_mv(config)
        if bias is None:
            continue
        key = round(bias, 3)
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
    return dict(
        run_dir=run_dir,
        frequency_hz=frequency,
        spectrum_urad=spectrum,
        bands={name: _band_median(frequency, spectrum, *limits) for name, limits in BANDS_HZ.items()},
        k0_v_per_rad=float(circle.get("radius_v", float("nan"))),
        radius_mv=float(circle.get("radius_v", float("nan"))) * 1e3,
        h0_v_per_rad=float(fit.get("h0_v_per_rad", float("nan"))),
        fc_hz=float(fit.get("fc_hz", float("nan"))),
        h0_over_k0=(float(fit.get("h0_v_per_rad", float("nan")))
                    / float(circle.get("radius_v", float("nan")))),
        chi2_red=float(fit.get("chi2_red", float("nan"))),
        closure=float((summary.get("k0_closure") or {}).get("normalized_gain", float("nan"))),
        quality=summary.get("quality_passed"),
        referral_quality=summary.get("referral_quality"),
        accepted_points=summary.get("accepted_primary_points"),
        clean_points=summary.get("clean_primary_points"),
        warnings=len(summary.get("referral_warnings") or []),
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Y 静态偏置扫描对照")
    parser.add_argument("--data-root", default=None,
                        help="运行目录 data/；缺省按 data_root() 或 LAB_DATA_ROOT")
    parser.add_argument("--out", default=str(_SCRIPT_DIR / "figures"))
    parser.add_argument("--tag-prefix", default="yb_", help="只收该前缀的 RUN_TAG（默认 yb_）")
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
        print("没有找到带 Y 偏置标签的完整运行目录", flush=True)
        return 1

    table = []
    for bias in sorted(runs):
        row = _load(runs[bias])
        row["bias_mv"] = bias
        table.append(row)

    header = f"{'Y/mV':>7s} {'K0/mV·rad⁻¹':>12s} {'3–50':>8s} {'10–100':>8s} {'3–203':>8s} {'100–203':>8s} {'H0/K0':>7s} {'fc/Hz':>7s} {'quality':>8s}"
    print(header)
    for row in table:
        print(f"{row['bias_mv']:+7.1f} {row['radius_mv']:12.3f} "
              f"{row['bands']['3_50_hz']:8.1f} {row['bands']['10_100_hz']:8.1f} "
              f"{row['bands']['3_203_hz']:8.1f} {row['bands']['100_203_hz']:8.1f} "
              f"{row['h0_over_k0']:7.3f} {row['fc_hz']:7.1f} {str(row['quality']):>8s}")

    out_dir = Path(args.out)
    out_dir.mkdir(parents=True, exist_ok=True)
    table_dir = _SCRIPT_DIR / "tables"
    table_dir.mkdir(parents=True, exist_ok=True)
    with (table_dir / "y_bias_bands.csv").open("w", encoding="utf-8", newline="") as stream:
        writer = csv.writer(stream)
        writer.writerow(["y_bias_mv", "k0_v_per_rad", "h0_v_per_rad", "h0_over_k0", "fc_hz", "chi2_red",
                         *BAND_ORDER, "quality_passed", "referral_quality", "accepted_points",
                         "clean_points", "advisory_warnings", "run_dir"])
        for row in table:
            writer.writerow([f"{row['bias_mv']:g}", f"{row['k0_v_per_rad']:.6g}", f"{row['h0_v_per_rad']:.6g}",
                             f"{row['h0_over_k0']:.4g}", f"{row['fc_hz']:.4g}", f"{row['chi2_red']:.4g}",
                             *(f"{row['bands'][name]:.4g}" for name in BAND_ORDER),
                             row["quality"], row["referral_quality"], row["accepted_points"],
                             row["clean_points"], row["warnings"], row["run_dir"].name])

    biases = np.array([row["bias_mv"] for row in table])
    with plot_style_context():
        fig, axes = new_figure(nrows=1, ncols=2, kind="wide")
        left, right = axes
        styles = [("-", "o"), ("--", "s"), ("-.", "^"), (":", "d")]
        for (label, marker), name in zip(styles, BAND_ORDER):
            values = [row["bands"][name] for row in table]
            left.plot(biases, values, marker=marker, linestyle=label, label=BAND_LABELS[name])
        left.set_yscale("log")
        left.set_xlabel("Y bias (mV)")
        left.set_ylabel("Phase sensitivity (µrad/√Hz)")
        style_legend(left, loc="best")

        right.plot(biases, [row["radius_mv"] for row in table], "o-", color=COLOR_OPTIMAL, label="K0 (mV/rad)")
        right.set_xlabel("Y bias (mV)")
        right.set_ylabel("K0 (mV/rad)", color=COLOR_OPTIMAL)
        twin = right.twinx()
        twin.plot(biases, [row["h0_over_k0"] for row in table], "s--", color=COLOR_GRAY, label="H0/K0")
        twin.set_ylabel("H0/K0", color=COLOR_GRAY)
        twin.axhline(1.0, color=COLOR_GRAY, linewidth=0.8, linestyle=":")
        lines = [line for line in right.get_lines() + twin.get_lines()
                 if not line.get_label().startswith("_")]
        style_legend(right, loc="best", handles=lines, labels=[line.get_label() for line in lines])
        save_figure(fig, out_dir / "y_bias_sensitivity.png")

        fig2, ax = new_figure(nrows=1, ncols=1, kind="standard")
        colors = [plt_color(index, len(table)) for index in range(len(table))]
        for row, color in zip(table, colors):
            ax.loglog(row["frequency_hz"], row["spectrum_urad"], color=color, linewidth=0.9,
                      label=f"{row['bias_mv']:+g} mV")
        ax.set_xlim(1.0, 1000.0)
        ax.set_xlabel("Frequency (Hz)")
        ax.set_ylabel("Phase sensitivity (µrad/√Hz)")
        style_legend(ax, loc="upper right", ncol=2)
        save_figure(fig2, out_dir / "y_bias_spectra.png")

    print(f"\n表：{table_dir / 'y_bias_bands.csv'}", flush=True)
    print(f"图：{out_dir / 'y_bias_sensitivity.png'}、{out_dir / 'y_bias_spectra.png'}", flush=True)
    return 0


def plt_color(index: int, total: int) -> tuple[float, float, float]:
    """按偏置序号取连续色带颜色，避免 7 条谱线分不清。"""
    import matplotlib.cm as cm

    return cm.viridis(index / max(total - 1, 1))


if __name__ == "__main__":
    raise SystemExit(main())
