"""补测两个 Mx 构型在 10–100 mVpp（步进 10）的射频强度数据，串行跑完再合并画图。

50 与 100 mVpp 已经由当天 12 点扫描测过，这里只补 10/20/30/40/60/70/80/90 八个点，
同一 RUN_TAG 前缀（vpp_），compare.py 会自动按幅度合并成 10–1000 mVpp 的一条曲线。

用法（开发目录，GUI 在运行目录里跑；两个构型各 8 点，单点约 12 min）：
    python scripts/rf_phase_sensitivity/20261202_vpp_scan/run_supplementary.py
    python scripts/rf_phase_sensitivity/20261202_vpp_scan/run_supplementary.py --dry-run

失败即停：任一构型的驱动返回非零（退出码 3、预检拒绝或连续两点失败）就不再跑下一个构型。
"""
from __future__ import annotations

import argparse
import subprocess
import sys
import time
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
PYTHON = REPO / "agent_exp_env" / "Scripts" / "python.exe"
SUPPLEMENTARY_MV = "10,20,30,40,60,70,80,90"
# 50 与 100 mVpp 已有当天的数据，不重复采集。
TARGETS = (
    ("标准 Mx（不打脉冲）", REPO / "scripts" / "mx_standard_rf_phase_sensitivity" / "20261202_rf_vpp_scan"),
    ("Mx 脉冲", REPO / "scripts" / "rf_phase_sensitivity" / "20261202_vpp_scan"),
)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="两块构型的低射频幅度补测（10–100 mVpp 步进 10）")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args(argv)

    for name, study in TARGETS:
        script = study / "run_scan.py"
        # 用各驱动自己的 manifest.json 做 resume：已经采过的幅度（标准构型 10–70 mVpp）不会重跑。
        command = [str(PYTHON), str(script), "--points-mv", SUPPLEMENTARY_MV, "--resume"]
        print(f"\n===== {name}：{SUPPLEMENTARY_MV} mVpp =====", flush=True)
        if args.dry_run:
            command.append("--dry-run")
        started = time.time()
        completed = subprocess.run(command, cwd=str(REPO))
        elapsed = (time.time() - started) / 60.0
        print(f"===== {name} 结束：退出码 {completed.returncode}，用时 {elapsed:.0f} min =====",
              flush=True)
        if completed.returncode != 0:
            print("补测失败即停：不再跑下一个构型", flush=True)
            return completed.returncode
    print("\n补测完成：两个构型的 8 点都已采完，接着跑 compare.py 与 compare_experiments.py 合并画图",
          flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
