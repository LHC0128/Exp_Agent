"""按用户方案补测：Y=+130/+135/+140 三排（150/300/600 mVpp）＋ 1000 mVpp 三个复查点。

只追加记录到主 manifest，不改已有数据；复用 driver.py 的单点执行/分析逻辑。
用法（开发目录）：
    python scripts/rf_phase_sensitivity/20261204_rf_vpp_xy_bias_scan/extend_scan.py --dry-run
    python scripts/rf_phase_sensitivity/20261204_rf_vpp_xy_bias_scan/extend_scan.py
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

_SCRIPT_DIR = Path(__file__).resolve().parent
if str(_SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(_SCRIPT_DIR))

import driver as D  # noqa: E402

XS = (-10, -5, 0, 5, 10)
EXTEND_YS = (130, 135, 140)
EXTEND_AMPLITUDES = (150, 300, 600)
RECHECK = ((1000, +10, 125), (1000, +0, 115), (1000, +5, 105))
MANIFEST = _SCRIPT_DIR / "manifest.json"


def _write(manifest: dict) -> None:
    tmp = MANIFEST.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    for _ in range(8):
        try:
            tmp.replace(MANIFEST)
            return
        except OSError:
            time.sleep(0.2)
    raise RuntimeError("manifest 写入失败")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="补测 Y 高端三排与 1000 mVpp 复查点")
    parser.add_argument("--timeout", type=int, default=1500)
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args(argv)

    manifest = json.loads(MANIFEST.read_text(encoding="utf-8"))
    done = {(r["vpp_mv"], r["x_mv"], r["y_mv"]) for r in manifest["runs"]
            if r.get("metrics") and r.get("run_status") == "completed"}
    targets = [(v, x, y) for v in EXTEND_AMPLITUDES for y in EXTEND_YS for x in XS]
    force = set(RECHECK)
    pending = [t for t in targets if t not in done] + list(RECHECK)
    if args.dry_run:
        print(f"待测 {len(pending)} 点：补排 {len([t for t in targets if t not in done])}，"
              f"复查 {len(RECHECK)}；预计 {len(pending) * 6.3 / 60:.1f} h")
        for v, x, y in pending:
            print(f"  {v:4d} mVpp  X={x:+3d}  Y={y:+4d}")
        return 0

    failures = 0
    for index, (vpp, x_mv, y_mv) in enumerate(pending, 1):
        print(f"--- [{index}/{len(pending)}] {vpp} mVpp X={x_mv:+d} Y={y_mv:+d} ---", flush=True)
        record = None
        for attempt in (1, 2):
            record = D._run_point(vpp, x_mv, y_mv, args.timeout)
            record["attempts"] = attempt
            if record.get("exit_code") in (2, 3):
                manifest["aborted"] = f"退出码 {record['exit_code']}：{record.get('message')}"
                _write(manifest)
                print("   退出码 2/3，停止", flush=True)
                return 1
            if D._point_ok(record):
                break
            if attempt == 1 and not D._recover_lockin():
                print("   设备未恢复", flush=True)
        if D._point_ok(record):
            record["analysis"] = D._analyze(record["run_dir"])
            if record["analysis"]["exit_code"] == 0:
                try:
                    record["metrics"] = D._metrics(record["run_dir"])
                except Exception as exc:  # noqa: BLE001
                    record["metrics_error"] = str(exc)
            failures = 0
        else:
            failures += 1
            record = record or {}
        manifest["runs"].append(record)
        manifest["updated_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
        _write(manifest)
        metrics = record.get("metrics") or {}
        print(f"    exit={record.get('exit_code')} "
              f"floor={metrics.get('floor_urad')} k0={metrics.get('k0_mv_per_rad')}", flush=True)
        if failures >= 2:
            manifest["aborted"] = "连续两次上机失败"
            _write(manifest)
            print("连续两次上机失败，停止", flush=True)
            return 1
    print("补测完成", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
