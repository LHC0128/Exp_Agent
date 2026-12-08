"""两个构型的射频幅度扫描对照：同一天的强度序列下，标准 Mx 与脉冲 Mx 并排。

左图：谱按 1 Hz 一格合并后，1–1000 Hz 内灵敏度最低的 100 个频点的中位数（即底噪水平），
误差取该中位数的标准误；右图：工作点斜率 K0，纵轴线性，误差取各自拟合的标准误（标准构型
对相图圆拟合做自助重采样得到半径标准差，脉冲构型取 calibration.k0_se_v_per_rad）。
另出一张单幅图，把同一个对照的指标换成 50–200 Hz 的相位灵敏度中位数（跨过 fc 的滚降段）。
两构型工作点不同（标准 Y 偏置 0、主磁场 +0.426 mA；脉冲默认 Y 偏置 +105 mV、主磁场
−0.028 mA），所以对照的是幅度标度行为，不是同工作点的绝对值。

用法（离线，不连接仪器）：
    python scripts/_shared/rf_amplitude_compare_configurations.py
    python scripts/_shared/rf_amplitude_compare_configurations.py --data-root D:/Code/exp_agent_run/data
    python scripts/_shared/rf_amplitude_compare_configurations.py --out scripts/rf_phase_sensitivity/20261202_vpp_scan/figures
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import numpy as np

_SCRIPT_DIR = Path(__file__).resolve().parent
# 脚本位于 scripts/_shared 两层之下：仓库根是 parents[1]（parents[2] 会落到 D:\Code）。
_REPO_ROOT = _SCRIPT_DIR.parents[1]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

import rf_amplitude_scan_common as common  # noqa: E402
from rf_amplitude_compare import resolve_data_root  # noqa: E402
from lab_workflows.experiment_modules.mx_standard_rf_phase_sensitivity.analysis_steps import (  # noqa: E402
    circle_fit,
)
from lab_workflows.plotting import (  # noqa: E402
    new_figure,
    plot_style_context,
    save_figure,
    style_legend,
)

# 第二张图的指标：50–200 Hz 的相位灵敏度中位数（跨过 fc 的滚降段，含 100 Hz 工频谐波）。
MID_BAND_HZ = (50.0, 200.0)
# 标准构型的 K0 是圆拟合半径，summary 只存半径本身：对相量点自助重采样 2000 次取半径标准差。
BOOTSTRAP_DRAWS = 2000
BOOTSTRAP_SEED = 20261203


def k0_standard_error(run_dir: Path, configuration: str, rng: np.random.Generator) -> float:
    """K0 的拟合标准误（V/rad）。"""
    spec = common.spec(configuration)
    summary = json.loads((run_dir / "results" / spec["summary_name"]).read_text(encoding="utf-8"))
    if spec["k0_path"][0] == "calibration":
        return float((summary.get("calibration") or {}).get("k0_se_v_per_rad", float("nan")))
    phasors = np.asarray((summary.get("diagram") or {}).get("phasors") or [], dtype=float)
    if phasors.ndim != 2 or phasors.shape[0] < 3:
        return float("nan")
    count = phasors.shape[0]
    radii = np.empty(BOOTSTRAP_DRAWS)
    for draw in range(BOOTSTRAP_DRAWS):
        picked = rng.integers(0, count, count)
        radii[draw] = circle_fit(phasors[picked, 0], phasors[picked, 1])["radius_v"]
    return float(np.std(radii, ddof=1))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="标准 vs 脉冲构型的射频幅度扫描对照")
    parser.add_argument("--data-root", default=None, help="运行目录 data/；缺省按 data_root() 或 LAB_DATA_ROOT")
    parser.add_argument("--tag-prefix", default="vpp_", help="只收该前缀的 RUN_TAG（默认 vpp_）")
    parser.add_argument("--out", default=str(_SCRIPT_DIR / "results"), help="图输出目录")
    args = parser.parse_args(argv)

    data_root = resolve_data_root(args.data_root)
    rng = np.random.default_rng(BOOTSTRAP_SEED)
    tables = {}
    for configuration in ("standard", "pulsed"):
        table = common.build_table(data_root, configuration, args.tag_prefix,
                                   common.spec(configuration)["default_cal_b_hz"])
        if not table:
            raise SystemExit(f"缺少 {configuration} 构型的完整运行目录")
        for row in table:
            row["k0_se_v_per_rad"] = k0_standard_error(row["run_dir"], configuration, rng)
            row["mid_band_median"], row["mid_band_se"] = common.band_median_with_se(
                row["frequency_hz"], row["spectrum_urad"], *MID_BAND_HZ)
        tables[configuration] = table

    by_vpp = {configuration: {round(row["vpp_v"], 6): row for row in table}
              for configuration, table in tables.items()}
    shared = sorted(set(by_vpp["standard"]) & set(by_vpp["pulsed"]))
    print(f"{'Vpp/mV':>7s} | {'标准 K0':>15s} {'脉冲 K0':>15s} | {'标准 底噪':>17s} "
          f"{'脉冲 底噪':>17s} | {'标准 50–200 Hz':>16s} {'脉冲 50–200 Hz':>16s}")
    for vpp in shared:
        standard = by_vpp["standard"][vpp]
        pulsed = by_vpp["pulsed"][vpp]
        print(f"{standard['vpp_mv']:7.0f} | "
              f"{standard['k0_mv_per_rad']:9.1f}±{standard['k0_se_v_per_rad'] * 1e3:5.1f} "
              f"{pulsed['k0_mv_per_rad']:9.1f}±{pulsed['k0_se_v_per_rad'] * 1e3:5.1f} | "
              f"{standard['floor_median']:10.1f}±{standard['floor_se']:5.1f} "
              f"{pulsed['floor_median']:10.1f}±{pulsed['floor_se']:5.1f} | "
              f"{standard['mid_band_median']:9.1f}±{standard['mid_band_se']:5.1f} "
              f"{pulsed['mid_band_median']:9.1f}±{pulsed['mid_band_se']:5.1f}")
    print(f"共同强度 {len(shared)} 点；两构型工作点不同，对照的是幅度标度行为。", flush=True)

    out_dir = Path(args.out)
    out_dir.mkdir(parents=True, exist_ok=True)
    with plot_style_context():
        fig, (left, right) = new_figure(nrows=1, ncols=2, kind="wide")
        markers = {"standard": "o", "pulsed": "s"}
        for configuration, table in tables.items():
            label = common.spec(configuration)["label"]
            xs = [row["vpp_mv"] for row in table]
            left.errorbar(xs, [row["floor_median"] for row in table],
                          yerr=[row["floor_se"] for row in table],
                          marker=markers[configuration], linestyle="-", capsize=2.5, label=label)
            right.errorbar(xs, [row["k0_mv_per_rad"] for row in table],
                           yerr=[row["k0_se_v_per_rad"] * 1e3 for row in table],
                           marker=markers[configuration], linestyle="-", capsize=2.5, label=label)
        left.set_xlabel("RF amplitude (mVpp)")
        left.set_ylabel("Phase sensitivity (µrad/√Hz)\n100 lowest 1 Hz bins")
        left.set_yscale("log")
        style_legend(left, loc="best")
        right.set_xlabel("RF amplitude (mVpp)")
        right.set_ylabel("K0 (mV/rad)")
        style_legend(right, loc="best")
        save_figure(fig, out_dir / "vpp_compare_configurations.png")

        fig_mid, mid = new_figure(nrows=1, ncols=1, kind="standard")
        for configuration, table in tables.items():
            label = common.spec(configuration)["label"]
            xs = [row["vpp_mv"] for row in table]
            mid.errorbar(xs, [row["mid_band_median"] for row in table],
                         yerr=[row["mid_band_se"] for row in table],
                         marker=markers[configuration], linestyle="-", capsize=2.5, label=label)
        mid.set_xlabel("RF amplitude (mVpp)")
        mid.set_ylabel("Phase sensitivity (µrad/√Hz)\n50–200 Hz median")
        mid.set_yscale("log")
        style_legend(mid, loc="best")
        save_figure(fig_mid, out_dir / "vpp_compare_configurations_50_200hz.png")
    print("图：", out_dir / "vpp_compare_configurations.png", flush=True)
    print("图：", out_dir / "vpp_compare_configurations_50_200hz.png", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
