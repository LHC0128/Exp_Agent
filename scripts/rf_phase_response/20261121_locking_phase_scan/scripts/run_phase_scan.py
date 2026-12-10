"""锁相解调相位扫描的采集驱动：每个解调相位跑一次完整 36 点相位响应。

用法（开发目录，先设数据根）：
    export LAB_DATA_ROOT="D:/Code/exp_agent_run/data"
    agent_exp_env/Scripts/python.exe scripts/rf_phase_response/20261121_locking_phase_scan/scripts/run_phase_scan.py [--runlist phase_scan]

行为：逐点显式传 DEMOD0_PHASE_DEG 与冻结的射频/脉冲/偏置参数，每个参数配 --allow-param；
校验退出码、任务状态、raw/phase_response.csv 行数（36 点 + 表头 = 37）；
逐点做离线分析，记录 S、c0 复数、c±1、最佳读相位、R 峰与残差；
任一点失败立即停、不重试；记录与日志写运行目录 _studies。不直接连接仪器。
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

_SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(_SCRIPT_DIR))
sys.path.insert(0, str(_SCRIPT_DIR.parents[1]))
from lab_workflows.common import data_root  # noqa: E402
import _scan_runner_common as scan  # noqa: E402

DATA_TYPE = "rf_phase_response"
STUDY = "20261121_locking_phase_scan"
PROCESS_DIR = data_root() / DATA_TYPE / "_studies" / STUDY
RESULT_DIR = Path(__file__).resolve().parents[1]
REPO = Path(__file__).resolve().parents[4]
PY = str(REPO / "agent_exp_env" / "Scripts" / "python.exe")
LOG_DIR = PROCESS_DIR / "logs"
EXPERIMENT = "rf-phase-response"

# 冻结参数：当前工作点（2026-11-20 定下的最优 Z 脉冲与偏置），逐点显式传。
FROZEN = {"MAIN_FIELD_CURRENT_MA": -0.0655, "Z_PULSE_WIDTH_US": 8.6,
          "Z_TAIL_S_F": 0.5, "Z_TAIL_TAU_E_US": 38.3, "N_REPEAT": 1,
          "X_BIAS_V": 0.16, "Y_BIAS_V": 0.08, "Y_RF_VPP": 0.05}


def point_values(row):
    return dict(FROZEN, DEMOD0_PHASE_DEG=float(row["demod_deg"]),
                RF_DIRECTION=scan.direction_of(row), RUN_TAG=row["tag"])


def limits_for(rows):
    degrees = [float(row["demod_deg"]) for row in rows]
    return scan.bounds(FROZEN, {
        "DEMOD0_PHASE_DEG": f"{min(degrees):g}:{max(degrees):g}",
        "RF_DIRECTION": "|".join(sorted({scan.direction_of(row) for row in rows})),
        "RUN_TAG": "|".join(row["tag"] for row in rows),
    })


def describe(row):
    return f"order={row['order']} {row['tag']} demod={row['demod_deg']}°"


def analyse(run_dir, handle):
    record, summary = scan.analyse_common(run_dir)
    components = summary["components"]
    cp, cm = components["c_plus1"], components["c_minus1"]
    record.update(c1_arg_deg=cp["arg_deg"], cm1_arg_deg=cm["arg_deg"],
                  best_phase_deg=summary.get("best_phase_deg"))
    scan.log(handle, f"分析完成 S={record['S_mV_per_deg']:.4f} |c0|={record['c0_abs_mV']:.2f} mV "
                     f"arg(c0)={record['c0_arg_deg']:.1f}° 最佳相位={record['best_phase_deg']} "
                     f"R峰={record['r_peak_v']:.3f} V 残差={record['residual_mV']:.1f} mV")
    return record


def record_extra(row):
    return dict(demod_deg=float(row["demod_deg"]), rf_direction=row.get("direction") or "Y")


def main(argv=None):
    parser = argparse.ArgumentParser()
    parser.add_argument("--start-order", type=int, default=1)
    parser.add_argument("--runlist", default="phase_scan", help="runlists/<名字>.csv，默认 phase_scan")
    args = parser.parse_args(argv)
    return scan.run_scan(
        args, repo=REPO, python=PY, experiment=EXPERIMENT,
        process_dir=PROCESS_DIR, result_dir=RESULT_DIR, log_dir=LOG_DIR,
        title="锁相相位扫描", point_values=point_values, limits_for=limits_for,
        describe=describe, analyse=analyse, record_extra=record_extra,
    )


if __name__ == "__main__":
    sys.exit(main())
