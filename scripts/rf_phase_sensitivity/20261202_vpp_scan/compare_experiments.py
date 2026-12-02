"""两个 Mx 构型的射频场强度扫描对照：标准（不打脉冲）与脉冲，同日同幅度序列。

数据来源：两份研究目录各自已经产出的 tables/vpp_bands.csv
  - 标准：scripts/mx_standard_rf_phase_sensitivity/20261202_rf_vpp_scan/tables/vpp_bands.csv
  - 脉冲：scripts/rf_phase_sensitivity/20261202_vpp_scan/tables/vpp_bands.csv
两个 CSV 由各自的 compare.py 生成（同列名：rf_vpp_v / k0_v_per_rad / 四个分频段 / asd_x_k0）。

用法（离线，不连接仪器）：
    python scripts/rf_phase_sensitivity/20261202_vpp_scan/compare_experiments.py
"""
from __future__ import annotations

import argparse
import csv
import sys
from pathlib import Path
from typing import Any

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

STANDARD_TABLE = (_REPO_ROOT / "scripts" / "mx_standard_rf_phase_sensitivity" / "20261202_rf_vpp_scan"
                  / "tables" / "vpp_bands.csv")
PULSED_TABLE = _SCRIPT_DIR / "tables" / "vpp_bands.csv"
BANDS = ("3_50_hz", "10_100_hz", "3_203_hz", "100_203_hz")
BAND_LABELS = {"3_50_hz": "3–50 Hz", "10_100_hz": "10–100 Hz",
               "3_203_hz": "3–203 Hz", "100_203_hz": "100–203 Hz"}


def _read(path: Path) -> list[dict[str, Any]]:
    if not path.is_file():
        raise SystemExit(f"缺少对照表：{path}")
    rows = []
    for raw in csv.DictReader(path.open(encoding="utf-8")):
        rows.append(dict(
            vpp_mv=float(raw["rf_vpp_v"]) * 1e3,
            k0_mv=float(raw["k0_v_per_rad"]) * 1e3,
            bands={name: float(raw[name]) for name in BANDS},
            asd_x_k0=float(raw["asd_x_k0"]),
            quality=raw["quality_passed"],
        ))
    return sorted(rows, key=lambda row: row["vpp_mv"])


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="标准 vs 脉冲 Mx 的射频强度扫描对照")
    parser.add_argument("--out", default=str(_SCRIPT_DIR / "figures"))
    args = parser.parse_args(argv)

    standard = _read(STANDARD_TABLE)
    pulsed = _read(PULSED_TABLE)
    by_std = {row["vpp_mv"]: row for row in standard}
    by_pls = {row["vpp_mv"]: row for row in pulsed}
    print(f"{'Vpp/mV':>7s} | {'标准 K0':>9s} {'脉冲 K0':>9s} | {'标准 3–50':>10s} {'脉冲 3–50':>10s} "
          f"| {'标准 ASD·K0':>12s} {'脉冲 ASD·K0':>12s}")
    for vpp in sorted(set(by_std) | set(by_pls)):
        std, pls = by_std.get(vpp), by_pls.get(vpp)

        def cell(row, key, spec):
            return format(row[key], spec) if row else "-".rjust(int(spec.split(".")[0]))

        k0_std = f"{std['k0_mv']:9.1f}" if std else " " * 9
        k0_pls = f"{pls['k0_mv']:9.1f}" if pls else " " * 9
        s_std = f"{std['bands']['3_50_hz']:10.1f}" if std else " " * 10
        s_pls = f"{pls['bands']['3_50_hz']:10.1f}" if pls else " " * 10
        n_std = f"{std['asd_x_k0']:12.1f}" if std else " " * 12
        n_pls = f"{pls['asd_x_k0']:12.1f}" if pls else " " * 12
        print(f"{vpp:7.0f} | {k0_std} {k0_pls} | {s_std} {s_pls} | {n_std} {n_pls}")

    out_dir = Path(args.out)
    out_dir.mkdir(parents=True, exist_ok=True)
    with plot_style_context():
        fig, (left, right) = new_figure(nrows=1, ncols=2, kind="wide")
        for rows, marker, name in ((standard, "o", "Standard Mx (no pulse)"), (pulsed, "s", "Pulsed Mx")):
            xs = [row["vpp_mv"] for row in rows]
            left.plot(xs, [row["bands"]["3_50_hz"] for row in rows], marker=marker, linestyle="-",
                      label=f"{name} 3–50 Hz")
            left.plot(xs, [row["bands"]["10_100_hz"] for row in rows], marker=marker, linestyle="--",
                      color=COLOR_GRAY, label=f"{name} 10–100 Hz")
            right.plot(xs, [row["k0_mv"] for row in rows], marker=marker, linestyle="-", label=name)
        left.set_xlabel("RF amplitude (mVpp)")
        left.set_ylabel("Phase sensitivity (µrad/√Hz)")
        left.set_yscale("log")
        style_legend(left, loc="best")
        right.set_xlabel("RF amplitude (mVpp)")
        right.set_ylabel("K0 (mV/rad)")
        right.set_yscale("log")
        style_legend(right, loc="best")
        save_figure(fig, out_dir / "vpp_compare_experiments.png")
    print("图：", out_dir / "vpp_compare_experiments.png", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
