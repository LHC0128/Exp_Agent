"""两个构型的射频幅度扫描对照：同一天的强度序列下，标准 Mx 与脉冲 Mx 并排。

用法（离线，不连接仪器）：
    python scripts/_shared/rf_amplitude_compare_configurations.py
    python scripts/_shared/rf_amplitude_compare_configurations.py --data-root D:/Code/exp_agent_run/data

左图：3–50 Hz 与 10–100 Hz 相位灵敏度；右图：工作点斜率 K0。两构型工作点不同
（标准 Y 偏置 0、主磁场 +0.426 mA；脉冲默认 Y 偏置 +105 mV、主磁场 −0.028 mA），
所以对照的是幅度标度行为，不是同工作点的绝对值。
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

_SCRIPT_DIR = Path(__file__).resolve().parent
_REPO_ROOT = _SCRIPT_DIR.parents[2]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

import rf_amplitude_scan_common as common  # noqa: E402
from rf_amplitude_compare import resolve_data_root  # noqa: E402
from lab_workflows.plotting import (  # noqa: E402
    COLOR_GRAY,
    new_figure,
    plot_style_context,
    save_figure,
    style_legend,
)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="标准 vs 脉冲构型的射频幅度扫描对照")
    parser.add_argument("--data-root", default=None, help="运行目录 data/；缺省按 data_root() 或 LAB_DATA_ROOT")
    parser.add_argument("--tag-prefix", default="vpp_", help="只收该前缀的 RUN_TAG（默认 vpp_）")
    parser.add_argument("--out", default=str(_SCRIPT_DIR / "results"), help="图输出目录")
    args = parser.parse_args(argv)

    data_root = resolve_data_root(args.data_root)
    tables = {}
    for configuration in ("standard", "pulsed"):
        table = common.build_table(data_root, configuration, args.tag_prefix,
                                   common.spec(configuration)["default_cal_b_hz"])
        if not table:
            raise SystemExit(f"缺少 {configuration} 构型的完整运行目录")
        tables[configuration] = table

    by_vpp = {configuration: {round(row["vpp_v"], 6): row for row in table}
              for configuration, table in tables.items()}
    shared = sorted(set(by_vpp["standard"]) & set(by_vpp["pulsed"]))
    print(f"{'Vpp/mV':>7s} | {'标准 K0':>8s} {'脉冲 K0':>8s} | {'标准 3–50':>9s} {'脉冲 3–50':>9s} "
          f"| {'标准 ASD·K0':>11s} {'脉冲 ASD·K0':>11s}")
    for vpp in shared:
        standard = by_vpp["standard"][vpp]
        pulsed = by_vpp["pulsed"][vpp]
        print(f"{standard['vpp_mv']:7.0f} | {standard['k0_mv_per_rad']:8.1f} {pulsed['k0_mv_per_rad']:8.1f} | "
              f"{standard['bands']['3_50_hz']:9.1f} {pulsed['bands']['3_50_hz']:9.1f} | "
              f"{standard['asd_x_k0']:11.1f} {pulsed['asd_x_k0']:11.1f}")
    print(f"共同强度 {len(shared)} 点；两构型工作点不同，对照的是幅度标度行为。", flush=True)

    out_dir = Path(args.out)
    out_dir.mkdir(parents=True, exist_ok=True)
    with plot_style_context():
        fig, (left, right) = new_figure(nrows=1, ncols=2, kind="wide")
        markers = {"standard": "o", "pulsed": "s"}
        for configuration, table in tables.items():
            label = common.spec(configuration)["label"]
            xs = [row["vpp_mv"] for row in table]
            left.plot(xs, [row["bands"]["3_50_hz"] for row in table], marker=markers[configuration],
                      linestyle="-", label=f"{label} 3–50 Hz")
            left.plot(xs, [row["bands"]["10_100_hz"] for row in table], marker=markers[configuration],
                      linestyle="--", color=COLOR_GRAY, label=f"{label} 10–100 Hz")
            right.plot(xs, [row["k0_mv_per_rad"] for row in table], marker=markers[configuration],
                       linestyle="-", label=label)
        left.set_xlabel("RF amplitude (mVpp)")
        left.set_ylabel("Phase sensitivity (µrad/√Hz)")
        left.set_yscale("log")
        style_legend(left, loc="best")
        right.set_xlabel("RF amplitude (mVpp)")
        right.set_ylabel("K0 (mV/rad)")
        right.set_yscale("log")
        style_legend(right, loc="best")
        save_figure(fig, out_dir / "vpp_compare_configurations.png")
    print("图：", out_dir / "vpp_compare_configurations.png", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
