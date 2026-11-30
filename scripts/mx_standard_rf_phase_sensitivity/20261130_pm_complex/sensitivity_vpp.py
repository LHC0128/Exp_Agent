"""标准洛伦兹工作点下的三档相位灵敏度测量（0.05 / 0.15 / 0.5 Vpp）。

工作点取 11-30 电流扫描找到的 −60 Hz：CAL_B_HZ=279.7，GS200 电流
I = (5000 − 279.7)/11089 ≈ 0.425674 mA。每个幅度经运行目录 GUI 跑一次完整
A01–A06 + B01，新目录、不改旧数据；任一次非零退出即停止。

用法（开发目录）：
    python scripts/mx_standard_rf_phase_sensitivity/20261130_pm_complex/sensitivity_vpp.py --dry-run
    python scripts/mx_standard_rf_phase_sensitivity/20261130_pm_complex/sensitivity_vpp.py
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
from datetime import datetime
from pathlib import Path

REPO = Path(r"D:\Code\exp_agent")
PYTHON = REPO / "agent_exp_env" / "Scripts" / "python.exe"
EXPERIMENT = "mx-standard-rf-phase-sensitivity"
STUDY = Path(__file__).resolve().parent
CAL_K = 11089.0
CARRIER_HZ = 5000.0
DETUNING_HZ = -60.0
CAL_B_HZ = 219.7 - DETUNING_HZ
AMPLITUDES = (0.05, 0.15, 0.5)


def call_lab_client(arguments: list[str]) -> subprocess.CompletedProcess:
    return subprocess.run(
        [str(PYTHON), "-m", "tools.lab_client", *arguments],
        cwd=str(REPO), capture_output=True, text=True, encoding="utf-8", errors="replace",
    )


def main() -> int:
    parser = argparse.ArgumentParser(description="标准洛伦兹工作点下的三档相位灵敏度")
    parser.add_argument("--vpp", default=",".join(str(v) for v in AMPLITUDES),
                        help="载波幅度列表（Vpp），逗号分隔")
    parser.add_argument("--timeout", type=int, default=2400)
    parser.add_argument("--cleanup-timeout", type=int, default=600)
    parser.add_argument("--dry-run", action="store_true", help="只做一次 GUI 预检")
    args = parser.parse_args()

    amplitudes = [float(item) for item in args.vpp.split(",") if item.strip()]
    tags = [f"lz_vpp{int(round(value * 1000)):03d}" for value in amplitudes]
    current = (CARRIER_HZ - CAL_B_HZ) / CAL_K
    print(f"working point: detuning {DETUNING_HZ:+.0f} Hz  CAL_B_HZ {CAL_B_HZ:.1f}  "
          f"GS200 {current:.6f} mA")
    for value, tag in zip(amplitudes, tags):
        print(f"  {tag}: Y_RF_VPP={value}")

    log = (STUDY / "sensitivity_vpp.log").open("a", encoding="utf-8")
    log.write(f"\n=== {datetime.now().isoformat(timespec='seconds')} vpp={amplitudes} "
              f"CAL_B={CAL_B_HZ} dry_run={args.dry_run}\n")

    status = call_lab_client(["status"])
    if status.returncode != 0:
        print("GUI 未就绪：", status.stderr.strip() or status.stdout.strip())
        log.close()
        return 2

    tag_choices = "|".join(tags)
    run_dirs: list[str] = []
    total = 1 if args.dry_run else len(amplitudes)
    for index in range(total):
        value, tag = amplitudes[index], tags[index]
        arguments = [
            "run", EXPERIMENT,
            "--allow", EXPERIMENT,
            "--allow-param", "Y_RF_VPP=0.04:0.6",
            "--allow-param", f"CAL_B_HZ={CAL_B_HZ:.1f}",
            "--allow-param", f"RUN_TAG={tag_choices}",
            "--param", f"Y_RF_VPP={value}",
            "--param", f"CAL_B_HZ={CAL_B_HZ:.1f}",
            "--param", f"RUN_TAG={tag}",
            "--timeout", str(args.timeout),
            "--cleanup-timeout", str(args.cleanup_timeout),
        ]
        if args.dry_run:
            arguments.append("--dry-run")
        print(f"[{index + 1}/{total}] {tag}: Y_RF_VPP={value}", flush=True)
        log.write(f"[{index + 1}/{total}] {tag} vpp={value}\n")
        proc = call_lab_client(arguments)
        log.write(proc.stdout + ("\n" + proc.stderr if proc.stderr else "") + "\n")
        if proc.returncode != 0:
            print(proc.stdout[-3000:])
            print(proc.stderr[-2000:], file=sys.stderr)
            print(f"第 {index + 1} 次以退出码 {proc.returncode} 结束，停止后续测量。", file=sys.stderr)
            log.write(f"STOP exit={proc.returncode}\n")
            log.close()
            return proc.returncode
        try:
            report = json.loads(proc.stdout)
        except json.JSONDecodeError:
            report = {}
        run_dir = report.get("run_dir")
        run_dirs.append(run_dir or "")
        print(f"    -> status={report.get('status')} run_dir={run_dir}", flush=True)

    log.write("RUNS:\n" + "\n".join(run_dirs) + "\n")
    log.close()
    print(json.dumps({"run_dirs": run_dirs, "status": "ok"}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
