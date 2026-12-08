"""补测异常点：按幅度检查 K0 与底噪偏离，重跑可疑点并写回 manifest。

用法（开发目录，离线检查用 --dry-run）：
    python scripts/rf_phase_sensitivity/20261204_rf_vpp_xy_bias_scan/heal_points.py --dry-run
    python scripts/rf_phase_sensitivity/20261204_rf_vpp_xy_bias_scan/heal_points.py --apply
"""
from __future__ import annotations

import argparse
import json
import statistics
import sys
import time
from pathlib import Path

_SCRIPT_DIR = Path(__file__).resolve().parent
_REPO_ROOT = _SCRIPT_DIR.parents[2]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))
if str(_SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(_SCRIPT_DIR))

import driver  # noqa: E402

MANIFEST = _SCRIPT_DIR / "manifest.json"


def detect(manifest: dict, k0_ratio: float, floor_ratio: float) -> list[tuple[int, int, int, str]]:
    by_vpp: dict[int, list[dict]] = {}
    for record in manifest.get("runs", []):
        by_vpp.setdefault(int(record["vpp_mv"]), []).append(record)
    flagged = []
    for vpp, records in sorted(by_vpp.items()):
        if len(records) < 5:
            continue
        k0s = [r["metrics"]["k0_mv_per_rad"] for r in records if r.get("metrics")]
        floors = [r["metrics"]["floor_urad"] for r in records
                  if r.get("metrics") and r["metrics"]["floor_urad"] == r["metrics"]["floor_urad"]]
        if not k0s or not floors:
            continue
        med_k0 = statistics.median(k0s)
        med_floor = statistics.median(floors)
        for record in records:
            metrics = record.get("metrics") or {}
            k0 = metrics.get("k0_mv_per_rad", float("nan"))
            floor = metrics.get("floor_urad", float("nan"))
            reason = None
            if k0 != k0:
                reason = "K0 缺失"
            elif k0 > k0_ratio * med_k0 or k0 < med_k0 / k0_ratio:
                reason = f"K0 {k0:.1f} 偏离中位 {med_k0:.1f}"
            elif floor != floor:
                reason = "底噪 NaN"
            elif floor > floor_ratio * med_floor:
                reason = f"底噪 {floor:.1f} 偏离中位 {med_floor:.1f}"
            if reason:
                flagged.append((vpp, int(record["x_mv"]), int(record["y_mv"]), reason))
    return flagged


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="补测异常点")
    parser.add_argument("--manifest", default=str(MANIFEST))
    parser.add_argument("--k0-ratio", type=float, default=1.5)
    parser.add_argument("--floor-ratio", type=float, default=2.5)
    parser.add_argument("--timeout", type=int, default=1500)
    parser.add_argument("--apply", action="store_true", help="实际重跑（默认只报告）")
    args = parser.parse_args(argv)

    path = Path(args.manifest)
    manifest = json.loads(path.read_text(encoding="utf-8"))
    flagged = detect(manifest, args.k0_ratio, args.floor_ratio)
    print(f"异常点 {len(flagged)} 个:")
    for vpp, x, y, reason in flagged:
        print(f"  {vpp:4d} mVpp  X={x:+3d} Y={y:+3d}  {reason}")
    if not args.apply or not flagged:
        return 0

    import shutil
    shutil.copy2(path, path.with_name(f"manifest_preheal_{time.strftime('%Y%m%d_%H%M')}.json"))
    index = {(int(r["vpp_mv"]), int(r["x_mv"]), int(r["y_mv"])): r for r in manifest["runs"]}
    for vpp, x, y, reason in flagged:
        print(f"--- 重测 {vpp} mVpp X={x:+d} Y={y:+d}（{reason}）", flush=True)
        record = driver._run_point(vpp, x, y, args.timeout)
        record["attempts"] = 1
        record["healed"] = reason
        if driver._point_ok(record):
            record["analysis"] = driver._analyze(record["run_dir"])
            if record["analysis"]["exit_code"] == 0:
                try:
                    record["metrics"] = driver._metrics(record["run_dir"])
                except Exception as exc:  # noqa: BLE001
                    record["metrics_error"] = str(exc)
        key = (vpp, x, y)
        if key in index:
            manifest["runs"][manifest["runs"].index(index[key])] = record
        else:
            manifest["runs"].append(record)
        path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
        metrics = record.get("metrics") or {}
        print(f"    exit={record['exit_code']} k0={metrics.get('k0_mv_per_rad')}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
