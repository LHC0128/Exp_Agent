"""XY 偏置扫描的采集驱动：按 runlist 逐点跑 rf-phase-response，逐点校验并离线分析。

用法（开发目录，先设数据根）：
    export LAB_DATA_ROOT="D:/Code/exp_agent_run/data"
    agent_exp_env/Scripts/python.exe scripts/rf_phase_response/20261120_xy_bias_scan/scripts/run_xy_scan.py [--runlist ysweep]

行为：逐点显式传 X_BIAS_V / Y_BIAS_V 与冻结的脉冲参数，每个参数配 --allow-param；
校验退出码、任务状态、raw/phase_response.csv 行数（36 点 + 表头 = 37）；
逐点做离线分析取 S 与 c0 复数；任一点失败立即停、不重试；记录与日志写运行目录 _studies。
不直接连接仪器，经运行目录 GUI 的 tools.lab_client 启停实验。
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
STUDY = "20261120_xy_bias_scan"
PROCESS_DIR = data_root() / DATA_TYPE / "_studies" / STUDY
RESULT_DIR = Path(__file__).resolve().parents[1]
REPO = Path(__file__).resolve().parents[4]
PY = str(REPO / "agent_exp_env" / "Scripts" / "python.exe")
LOG_DIR = PROCESS_DIR / "logs"
EXPERIMENT = "rf-phase-response"

# 冻结的脉冲参数（当前最优），逐点显式传，避免默认值被改动后悄悄改变比较基准。
FROZEN = {"MAIN_FIELD_CURRENT_MA": -0.0655, "Z_PULSE_WIDTH_US": 8.6,
          "Z_TAIL_S_F": 0.5, "Z_TAIL_TAU_E_US": 38.3, "N_REPEAT": 1}


def point_values(row):
    return dict(FROZEN, X_BIAS_V=float(row["x"]), Y_BIAS_V=float(row["y"]), RUN_TAG=row["tag"])


def limits_for(rows):
    xs = [float(row["x"]) for row in rows]
    ys = [float(row["y"]) for row in rows]
    return scan.bounds(FROZEN, {
        "X_BIAS_V": f"{min(xs):g}:{max(xs):g}",
        "Y_BIAS_V": f"{min(ys):g}:{max(ys):g}",
        "RUN_TAG": "|".join(row["tag"] for row in rows),
    })


def describe(row):
    return f"order={row['order']} {row['tag']} x={row['x']} y={row['y']}"


def analyse(run_dir, handle):
    record, _summary = scan.analyse_common(run_dir)
    scan.log(handle, f"分析完成 S={record['S_mV_per_deg']:.4f} mV/deg |c0|={record['c0_abs_mV']:.2f} mV "
                     f"arg={record['c0_arg_deg']:.1f}° R峰={record['r_peak_v']:.3f} V 残差={record['residual_mV']:.1f} mV")
    return record


def record_extra(row):
    return dict(x=float(row["x"]), y=float(row["y"]))


def main(argv=None):
    parser = argparse.ArgumentParser()
    parser.add_argument("--start-order", type=int, default=1)
    parser.add_argument("--runlist", default="xy_scan", help="runlists/<名字>.csv，默认 xy_scan")
    args = parser.parse_args(argv)
    return scan.run_scan(
        args, repo=REPO, python=PY, experiment=EXPERIMENT,
        process_dir=PROCESS_DIR, result_dir=RESULT_DIR, log_dir=LOG_DIR,
        title="XY 偏置扫描", point_values=point_values, limits_for=limits_for,
        describe=describe, analyse=analyse, record_extra=record_extra,
    )


if __name__ == "__main__":
    sys.exit(main())
