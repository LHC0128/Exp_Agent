"""X/Y 二维静态偏置扫描驱动：在 X≈0、Y≈+100 mV 附近逐点跑 rf-phase-sensitivity 采集步骤。

快速口径：A05 缩到 10/103/203 Hz 三个频点（每点 1.2 s，仅作 A06 前置），A06 保持默认；
每点约 5–6 分钟。分析用 A04 的 K0 与 A06 噪声帧算 3–203/10–100 Hz 相位 ASD 代理值。
扫完用完整 A01–A06 复核最优点；--rf-vpp 可换射频幅度（默认 0.5 Vpp）。

用法（开发目录）：
    python scripts/rf_phase_sensitivity/20261202_xy_bias_2d_scan/driver.py
    python scripts/rf_phase_sensitivity/20261202_xy_bias_2d_scan/driver.py --dry-run
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
import time
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
PYTHON = REPO / "agent_exp_env" / "Scripts" / "python.exe"
LAB_CLIENT = REPO / "tools" / "lab_client.py"

X_MV = (-20, -10, 0, 10, 20)
Y_MV = (80, 90, 100, 110, 120)
EXPERIMENT = "rf-phase-sensitivity"
# 快速口径：A05 只保留 3 个频点、每点 1.2 s（原默认 37 点 × 4 s），A06 仍按默认 6 段 × 4 s。
# 灵敏度代理值只用 A04 的 K0 与 A06 噪声帧，A05 仅作为 A06 的前置步骤。
PM_FREQUENCIES = "[10,103,203]"
PM_TONE_DURATION_S = "1.2"


def _run_point(x_mv: float, y_mv: float, timeout_s: int, rf_vpp: float) -> dict:
    args = [
        str(PYTHON), str(LAB_CLIENT), "run",
        "--allow", EXPERIMENT,
        "--allow-param", "X_BIAS_V=-0.025:0.025",
        "--allow-param", "Y_BIAS_V=0.075:0.125",
        "--allow-param", "Y_RF_VPP=0.05:0.55",
        "--param", f"X_BIAS_V={x_mv / 1000.0}",
        "--param", f"Y_BIAS_V={y_mv / 1000.0}",
        "--param", f"Y_RF_VPP={rf_vpp:g}",
        "--allow-param", "PM_FREQUENCIES_HZ=" + PM_FREQUENCIES,
        "--allow-param", "PM_TONE_DURATION_S=0.5:12",
        "--param", "PM_FREQUENCIES_HZ=" + PM_FREQUENCIES,
        "--param", "PM_TONE_DURATION_S=" + PM_TONE_DURATION_S,
        "--timeout", str(timeout_s),
        EXPERIMENT,
    ]
    proc = subprocess.run(args, cwd=str(REPO), capture_output=True, text=True, encoding="utf-8")
    text = (proc.stdout or "") + "\n" + (proc.stderr or "")
    record = dict(x_mv=float(x_mv), y_mv=float(y_mv), exit_code=proc.returncode,
                  run_dir=None, message=None, attempts=[])
    # lab_client 结束时打印一个 JSON 结果；从后往前找第一个可解析的对象。
    for line in reversed((proc.stdout or "").splitlines()):
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            payload = json.loads(line)
        except json.JSONDecodeError:
            continue
        record["run_dir"] = payload.get("run_dir") or payload.get("result", {}).get("run_dir")
        record["status"] = payload.get("status")
        record["message"] = payload.get("message") or payload.get("error")
        break
    record["raw_tail"] = text[-800:]
    return record


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="X/Y 二维偏置扫描（快速口径）")
    parser.add_argument("--timeout", type=int, default=900, help="单点运行时限（s）")
    parser.add_argument("--out", default=str(REPO / "scripts/rf_phase_sensitivity/20261202_xy_bias_2d_scan/manifest.json"))
    parser.add_argument("--rf-vpp", type=float, default=0.5, help="Y 射频幅度（Vpp），默认 0.5")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args(argv)

    out = Path(args.out)
    manifest = dict(experiment=EXPERIMENT, rf_vpp_float=float(args.rf_vpp),
                    pm_frequencies=PM_FREQUENCIES, pm_tone_duration_s=PM_TONE_DURATION_S,
                    x_mv=list(X_MV), y_mv=list(Y_MV),
                    runs=[], started_at=time.strftime("%Y-%m-%d %H:%M:%S"))
    if args.dry_run:
        for y in Y_MV:
            for x in X_MV:
                print(f"[dry-run] X={x:+g} mV, Y={y:+g} mV, Y_RF_VPP={args.rf_vpp:g} Vpp, PM={PM_FREQUENCIES} @ {PM_TONE_DURATION_S} s")
        print(f"[dry-run] 共 {len(X_MV) * len(Y_MV)} 点，预计 {len(X_MV) * len(Y_MV) * 4.5:.0f} 分钟")
        return 0

    consecutive_failures = 0
    for y in Y_MV:
        for x in X_MV:
            if consecutive_failures >= 3:
                print("连续 3 点失败，停止扫描", flush=True)
                manifest["aborted"] = "连续 3 点失败"
                out.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
                return 1
            record = None
            for attempt in range(1, 4):
                print(f"=== X={x:+g} mV Y={y:+g} mV attempt={attempt} ===", flush=True)
                record = _run_point(x, y, args.timeout, float(args.rf_vpp))
                record["attempts"].append(dict(exit_code=record["exit_code"], run_dir=record["run_dir"]))
                if record["exit_code"] == 0 and record.get("status") in (None, "completed"):
                    consecutive_failures = 0
                    break
                message = str(record.get("message") or "")
                if "already in use" in message or "in use" in message:
                    time.sleep(30)
                    continue
                break
            manifest["runs"].append(record)
            manifest["updated_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
            out.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
            print(f"    exit={record['exit_code']} run_dir={record['run_dir']} msg={record.get('message')}", flush=True)
            if record["exit_code"] != 0:
                consecutive_failures += 1
    manifest["finished_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
    out.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    print("扫描完成：", out, flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
