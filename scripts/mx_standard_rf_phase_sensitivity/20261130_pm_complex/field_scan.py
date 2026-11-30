"""在主磁场电流设定值附近取几个点，测每个电流下的 A05 频响。

实验的 GS200 电流由标定式 I = (Y_RF_FREQ_HZ - CAL_B_HZ) / CAL_K_HZ_PER_MA 反算。
保持载波 5 kHz 不变、把 CAL_B_HZ 平移 delta，等效于把自旋的 Larmor 频率相对载波失谐
delta（Hz），电流同时平移 delta / K：
    I = I0 + delta / K,   CAL_B_HZ = 219.7 - delta.
本脚本按给定的失谐列表逐个调用 tools/lab_client.py run（每次完整 A01–A06，新建运行目录），
只做顺序调度与记录；不直接连接仪器。任一次非零退出即停止。

用法（开发目录）：
    python scripts/mx_standard_rf_phase_sensitivity/20261130_pm_complex/field_scan.py --dry-run
    python scripts/mx_standard_rf_phase_sensitivity/20261130_pm_complex/field_scan.py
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
DEFAULT_DETUNING_HZ = (0.0, 111.0, -111.0, 222.0, -222.0)


def call_lab_client(arguments: list[str]) -> subprocess.CompletedProcess:
    return subprocess.run(
        [str(PYTHON), "-m", "tools.lab_client", *arguments],
        cwd=str(REPO), capture_output=True, text=True, encoding="utf-8", errors="replace",
    )


def main() -> int:
    parser = argparse.ArgumentParser(description="主磁场电流附近的 A05 频响扫描")
    parser.add_argument("--detuning-hz", default=",".join(str(v) for v in DEFAULT_DETUNING_HZ),
                        help="自旋相对 5 kHz 载波的失谐列表（Hz），逗号分隔")
    parser.add_argument("--vpp", type=float, default=0.15)
    parser.add_argument("--cal-k", type=float, default=11089.0)
    parser.add_argument("--cal-b", type=float, default=219.7)
    parser.add_argument("--carrier-hz", type=float, default=5000.0)
    parser.add_argument("--timeout", type=int, default=2400)
    parser.add_argument("--cleanup-timeout", type=int, default=600)
    parser.add_argument("--dry-run", action="store_true", help="只做一次 GUI 预检，不开始实验")
    args = parser.parse_args()

    detunings = [float(item) for item in args.detuning_hz.split(",") if item.strip()]
    base_current = (args.carrier_hz - args.cal_b) / args.cal_k
    targets = []
    for delta in detunings:
        current = base_current + delta / args.cal_k
        b_value = args.cal_b - delta
        tag = f"det_{'0' if delta == 0 else ('p' if delta > 0 else 'm') + str(abs(int(delta)))}"
        targets.append((delta, current, b_value, tag))

    log = (STUDY / "field_scan.log").open("a", encoding="utf-8")
    log.write(f"\n=== {datetime.now().isoformat(timespec='seconds')} "
              f"vpp={args.vpp} detunings={detunings} dry_run={args.dry_run}\n")
    print(f"base current (0 Hz) = {base_current:.6f} mA")
    for delta, current, b_value, tag in targets:
        print(f"  {tag}: detuning {delta:+.0f} Hz  current {current:.6f} mA  CAL_B_HZ {b_value:.4f}")

    status = call_lab_client(["status"])
    if status.returncode != 0:
        print("GUI 未就绪：", status.stderr.strip() or status.stdout.strip())
        log.write("GUI status failed\n")
        log.close()
        return 2

    tags = "|".join(item[3] for item in targets)
    run_dirs: list[str] = []
    total = 1 if args.dry_run else len(targets)
    for index in range(total):
        delta, current, b_value, tag = targets[index]
        arguments = [
            "run", EXPERIMENT,
            "--allow", EXPERIMENT,
            "--allow-param", "Y_RF_VPP=0.1:0.2",
            "--allow-param", "CAL_B_HZ=-1000:1000",
            "--allow-param", f"RUN_TAG={tags}",
            "--param", f"Y_RF_VPP={args.vpp}",
            "--param", f"CAL_B_HZ={b_value:.6f}",
            "--param", f"RUN_TAG={tag}",
            "--timeout", str(args.timeout),
            "--cleanup-timeout", str(args.cleanup_timeout),
        ]
        if args.dry_run:
            arguments.append("--dry-run")
        print(f"[{index + 1}/{total}] {tag}: detuning {delta:+.0f} Hz, current {current:.6f} mA", flush=True)
        log.write(f"[{index + 1}/{total}] {tag} det={delta:+.0f}Hz current={current:.6f}mA\n")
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
