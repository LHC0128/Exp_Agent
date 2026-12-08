"""单个构型的射频幅度扫描对照：读多轮完整 A01–A06 运行，给出 K0 与分频段灵敏度。

用法（离线，不连接仪器）：
    python scripts/_shared/rf_amplitude_compare.py --configuration standard
    python scripts/_shared/rf_amplitude_compare.py --configuration pulsed --data-root D:/Code/exp_agent_run/data
    python scripts/_shared/rf_amplitude_compare.py --configuration standard \
        --table scripts/mx_standard_rf_phase_sensitivity/20261202_rf_vpp_scan/tables/vpp_bands.csv \
        --figures scripts/mx_standard_rf_phase_sensitivity/20261202_rf_vpp_scan/figures

两张图：`vpp_scaling`（K0 与四个分频段灵敏度随强度）、`vpp_spectra`（全部谱叠图）。
"""
from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

import numpy as np

_SCRIPT_DIR = Path(__file__).resolve().parent
# 脚本位于 scripts/_shared 两层之下：仓库根是 parents[1]（parents[2] 会落到 D:\Code）。
_REPO_ROOT = _SCRIPT_DIR.parents[1]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

import rf_amplitude_scan_common as common  # noqa: E402
from lab_workflows.plotting import (  # noqa: E402
    COLOR_GRAY,
    COLOR_OPTIMAL,
    new_figure,
    plot_style_context,
    save_figure,
    style_legend,
)


def resolve_data_root(value: str | None) -> Path:
    """数据根：显式参数 → data_root() → LAB_DATA_ROOT。"""
    if value:
        return Path(value)
    from lab_workflows.common import data_root as resolve

    try:
        return Path(resolve())
    except Exception:  # noqa: BLE001 - 未配置数据根时退回环境变量
        configured = os.environ.get("LAB_DATA_ROOT", "").strip()
        if not configured:
            raise SystemExit("未配置数据根：用 --data-root 指定运行目录 data/") from None
        return Path(configured)


def palette(count: int):
    """按序生成 count 个渐变色，便于叠图按强度排序。"""
    from matplotlib import colormaps

    colormap = colormaps["viridis"]
    return [colormap(index / max(count - 1, 1)) for index in range(count)]


def plot_scaling(table: list[dict], out_dir: Path) -> None:
    """K0 与分频段灵敏度随射频幅度（单构型）。"""
    vpps = np.array([row["vpp_mv"] for row in table])
    k0 = np.array([row["k0_mv_per_rad"] for row in table])
    with plot_style_context():
        fig, (left, right) = new_figure(nrows=1, ncols=2, kind="wide")
        left.plot(vpps, k0, "o-", color=COLOR_OPTIMAL, label="K0 (phase slope)")
        left.set_xlabel("RF amplitude (mVpp)")
        left.set_ylabel("K0 (mV/rad)")
        style_legend(left, loc="best")

        styles = [("-", "o"), ("--", "s"), ("-.", "^"), (":", "d")]
        for (linestyle, marker), name in zip(styles, common.BAND_ORDER):
            right.plot(vpps, [row["bands"][name] for row in table], marker=marker,
                       linestyle=linestyle, label=common.BAND_LABELS[name])
        right.set_yscale("log")
        right.set_xlabel("RF amplitude (mVpp)")
        right.set_ylabel("Phase sensitivity (µrad/√Hz)")
        style_legend(right, loc="best")
        save_figure(fig, out_dir / "vpp_scaling.png")


def plot_spectra(table: list[dict], out_dir: Path) -> None:
    """全部运行的相位灵敏度谱叠图。"""
    with plot_style_context():
        fig, ax = new_figure(nrows=1, ncols=1, kind="standard")
        for row, color in zip(table, palette(len(table))):
            ax.loglog(row["frequency_hz"], row["spectrum_urad"], color=color, linewidth=0.9,
                      label=f"{row['vpp_mv']:.0f} mVpp")
        ax.set_xlim(1.0, 1000.0)
        ax.set_xlabel("Frequency (Hz)")
        ax.set_ylabel("Phase sensitivity (µrad/√Hz)")
        style_legend(ax, loc="upper right", ncol=2)
        save_figure(fig, out_dir / "vpp_spectra.png")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="射频幅度扫描对照（单构型）")
    parser.add_argument("--configuration", required=True,
                        help="standard（不打脉冲）或 pulsed（脉冲），也接受实验 ID")
    parser.add_argument("--data-root", default=None, help="运行目录 data/；缺省按 data_root() 或 LAB_DATA_ROOT")
    parser.add_argument("--tag-prefix", default="vpp_", help="只收该前缀的 RUN_TAG（默认 vpp_）")
    parser.add_argument("--cal-b", type=float, default=None,
                        help="只收该 CAL_B_HZ 工作点（标准构型缺省 279.7，脉冲构型不过滤）")
    parser.add_argument("--table", default=None, help="对照表 CSV 路径")
    parser.add_argument("--figures", default=None, help="图输出目录")
    parser.add_argument("--no-figures", action="store_true", help="只出表不出图")
    args = parser.parse_args(argv)

    configuration_spec = common.spec(args.configuration)
    cal_b = args.cal_b if args.cal_b is not None else configuration_spec["default_cal_b_hz"]
    table = common.build_table(resolve_data_root(args.data_root), args.configuration,
                               args.tag_prefix, cal_b)
    if not table:
        print("没有找到该构型的完整运行目录", flush=True)
        return 1

    print(f"构型：{args.configuration}（{configuration_spec['experiment_id']}），"
          f"{len(table)} 点，CAL_B 过滤 = {cal_b}", flush=True)
    common.print_table(args.configuration, table)

    # 默认把表与图写到运行目录 data/<data_type>/_studies/ 下（中间产物不进 git）；
    # 要写进某一轮研究目录用 --table / --figures 显式指定。
    out_root = (resolve_data_root(args.data_root) / configuration_spec["data_type"]
                / "_studies" / "rf_amplitude_scan" / args.configuration)
    table_path = Path(args.table) if args.table else out_root / "vpp_bands.csv"
    common.write_table_csv(table_path, table)
    print("表：", table_path, flush=True)

    k0 = np.array([row["k0_mv_per_rad"] for row in table])
    vpps = np.array([row["vpp_mv"] for row in table])
    peak = int(np.argmax(k0))
    print(f"K0 峰值 {k0[peak]:.2f} mV/rad 出现在 {vpps[peak]:.0f} mVpp"
          + (f"；1 Vpp 为 {k0[-1]:.2f}（峰值占 {100 * k0[-1] / k0[peak]:.0f}%）" if vpps[-1] >= 1000 else ""),
          flush=True)

    if not args.no_figures:
        out_dir = Path(args.figures) if args.figures else out_root
        out_dir.mkdir(parents=True, exist_ok=True)
        plot_scaling(table, out_dir)
        plot_spectra(table, out_dir)
        print("图：", out_dir / "vpp_scaling.png、", out_dir / "vpp_spectra.png", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
