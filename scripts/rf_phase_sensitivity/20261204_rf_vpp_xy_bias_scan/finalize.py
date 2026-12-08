"""全部扫完后的汇总：最优偏置 vs 射频幅度，并输出表格与图。

用法（开发目录）：
    python scripts/rf_phase_sensitivity/20261204_rf_vpp_xy_bias_scan/finalize.py
"""
from __future__ import annotations

import argparse
import json
import statistics
import sys
from pathlib import Path

import numpy as np

_SCRIPT_DIR = Path(__file__).resolve().parent
_REPO_ROOT = _SCRIPT_DIR.parents[2]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from lab_workflows.plotting import new_figure, plot_style_context, save_figure, style_legend  # noqa: E402

AMPLITUDES = (10, 50, 150, 300, 600, 1000)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="汇总最优偏置与射频幅度的关系")
    parser.add_argument("--manifest", default=str(_SCRIPT_DIR / "manifest.json"))
    parser.add_argument("--out", default=str(_SCRIPT_DIR / "figures"))
    args = parser.parse_args(argv)
    manifest = json.loads(Path(args.manifest).read_text(encoding="utf-8"))

    by_vpp: dict[int, list[dict]] = {}
    for record in manifest.get("runs", []):
        metrics = record.get("metrics") or {}
        floor = metrics.get("floor_urad")
        if floor != floor or floor is None:
            continue
        by_vpp.setdefault(int(record["vpp_mv"]), []).append(record)

    table = []
    for vpp in AMPLITUDES:
        records = by_vpp.get(vpp, [])
        if not records:
            continue
        best = min(records, key=lambda r: r["metrics"]["floor_urad"])
        k0_best = max(records, key=lambda r: r["metrics"]["k0_mv_per_rad"])
        floors = [r["metrics"]["floor_urad"] for r in records]
        table.append(dict(
            vpp=vpp, n=len(records),
            floor_min=best["metrics"]["floor_urad"], x_min=int(best["x_mv"]), y_min=int(best["y_mv"]),
            k0_at_min=best["metrics"]["k0_mv_per_rad"],
            k0_max=k0_best["metrics"]["k0_mv_per_rad"], x_k0=int(k0_best["x_mv"]),
            y_k0=int(k0_best["y_mv"]),
            floor_median=statistics.median(floors),
        ))
        print(f"{vpp:4d} mVpp  n={len(records):2d}  min floor {best['metrics']['floor_urad']:7.1f} @ "
              f"({int(best['x_mv']):+d},{int(best['y_mv']):d})  K0 {best['metrics']['k0_mv_per_rad']:7.1f}  "
              f"| max K0 {k0_best['metrics']['k0_mv_per_rad']:7.1f} @ ({int(k0_best['x_mv']):+d},{int(k0_best['y_mv']):d})")

    out_dir = Path(args.out)
    out_dir.mkdir(parents=True, exist_ok=True)
    with plot_style_context():
        fig, (left, right) = new_figure(nrows=1, ncols=2, kind="wide")
        vpps = [row["vpp"] for row in table]
        left.plot(vpps, [row["floor_min"] for row in table], "o-")
        left.set_xscale("log")
        left.set_yscale("log")
        left.set_xlabel("RF amplitude (mVpp)")
        left.set_ylabel("min floor (µrad/√Hz)")
        for row in table:
            left.annotate(f"({row['x_min']:+d},{row['y_min']})", (row["vpp"], row["floor_min"]),
                          textcoords="offset points", xytext=(4, 4), fontsize=7)
        right.plot(vpps, [row["y_min"] for row in table], "o-", label="Y at min floor")
        right.plot(vpps, [row["y_k0"] for row in table], "s--", label="Y at max K0")
        right.plot(vpps, [row["x_min"] for row in table], "^-", label="X at min floor")
        right.set_xscale("log")
        right.set_xlabel("RF amplitude (mVpp)")
        right.set_ylabel("bias (mV)")
        style_legend(right)
        save_figure(fig, out_dir / "optimum_vs_amplitude.png")
    Path(out_dir / "summary.json").write_text(json.dumps(table, ensure_ascii=False, indent=2), encoding="utf-8")
    print("图：", out_dir / "optimum_vs_amplitude.png")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
