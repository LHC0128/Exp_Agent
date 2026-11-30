"""经运行目录 GUI 连续测量多次 A05 频响（默认 0.15 Vpp、3 次），用于重复性检查。

每次调用 tools/lab_client.py run，由 GUI 创建新的运行目录、执行完整 A01–A07 与 B01；
脚本只做顺序调度、记录退出码与运行目录，不直接连接任何仪器。任一 次非零退出即停止。

用法（在开发目录）：
    python scripts/mx_standard_rf_phase_sensitivity/20261130_pm_complex/run_repeats.py --dry-run
    python scripts/mx_standard_rf_phase_sensitivity/20261130_pm_complex/run_repeats.py --count 3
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


def call_lab_client(arguments: list[str]) -> subprocess.CompletedProcess:
    return subprocess.run(
        [str(PYTHON), "-m", "tools.lab_client", *arguments],
        cwd=str(REPO), capture_output=True, text=True, encoding="utf-8", errors="replace",
    )


def main() -> int:
    parser = argparse.ArgumentParser(description="连续测量 A05 频响")
    parser.add_argument("--count", type=int, default=3)
    parser.add_argument("--vpp", type=float, default=0.15)
    parser.add_argument("--tag-prefix", default="pm_rep")
    parser.add_argument("--timeout", type=int, default=2400)
    parser.add_argument("--cleanup-timeout", type=int, default=600)
    parser.add_argument("--dry-run", action="store_true", help="只做一次 GUI 预检，不开始实验")
    args = parser.parse_args()

    log_path = STUDY / "run_repeats.log"
    log = log_path.open("a", encoding="utf-8")
    started = datetime.now().isoformat(timespec="seconds")
    log.write(f"\n=== {started} count={args.count} vpp={args.vpp} dry_run={args.dry_run}\n")

    status = call_lab_client(["status"])
    if status.returncode != 0:
        print("GUI 未就绪：", status.stderr.strip() or status.stdout.strip())
        log.write("GUI status failed\n")
        log.close()
        return 2

    tags = [f"{args.tag_prefix}{index}" for index in range(1, args.count + 1)]
    tag_choices = "|".join(tags)
    run_dirs: list[str] = []
    total = 1 if args.dry_run else args.count
    for index in range(1, total + 1):
        tag = tags[index - 1]
        arguments = [
            "run", EXPERIMENT,
            "--allow", EXPERIMENT,
            "--allow-param", "Y_RF_VPP=0.1:0.2",
            "--allow-param", f"RUN_TAG={tag_choices}",
            "--param", f"Y_RF_VPP={args.vpp}",
            "--param", f"RUN_TAG={tag}",
            "--timeout", str(args.timeout),
            "--cleanup-timeout", str(args.cleanup_timeout),
        ]
        if args.dry_run:
            arguments.append("--dry-run")
        print(f"[{index}/{total}] {tag}: {' '.join(arguments)}", flush=True)
        log.write(f"[{index}/{total}] {tag}\n")
        proc = call_lab_client(arguments)
        log.write(proc.stdout + ("\n" + proc.stderr if proc.stderr else "") + "\n")
        if proc.returncode != 0:
            print(proc.stdout[-3000:])
            print(proc.stderr[-2000:], file=sys.stderr)
            print(f"第 {index} 次以退出码 {proc.returncode} 结束，停止后续测量。", file=sys.stderr)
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
