"""射频幅度扫描的采集驱动（Y 或 X 方向，按清单 direction 列）：按 runlist 逐点跑 rf-phase-response，逐点校验并离线分析。

用法（开发目录，先设数据根）：
    export LAB_DATA_ROOT="D:/Code/exp_agent_run/data"
    agent_exp_env/Scripts/python.exe scripts/rf_phase_response/20261120_rf_vpp_scan/scripts/run_vpp_sweep.py [--runlist y_sweep]

行为：逐点显式传 Y_RF_VPP 与冻结的脉冲/偏置参数，每个参数配 --allow-param；
校验退出码、任务状态、raw/phase_response.csv 行数（36 点 + 表头 = 37）；
逐点做离线分析取 S、c0 复数、R 峰与残差（R 峰用于判断读出链路是否削顶）；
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
STUDY = "20261120_rf_vpp_scan"
PROCESS_DIR = data_root() / DATA_TYPE / "_studies" / STUDY
RESULT_DIR = Path(__file__).resolve().parents[1]
REPO = Path(__file__).resolve().parents[4]
PY = str(REPO / "agent_exp_env" / "Scripts" / "python.exe")
LOG_DIR = PROCESS_DIR / "logs"
EXPERIMENT = "rf-phase-response"

# 冻结参数（当前默认工作点），逐点显式传，避免默认值被改动后悄悄改变比较基准。
FROZEN = {"MAIN_FIELD_CURRENT_MA": -0.0655, "Z_PULSE_WIDTH_US": 8.6,
          "Z_TAIL_S_F": 0.5, "Z_TAIL_TAU_E_US": 38.3, "N_REPEAT": 1,
          "X_BIAS_V": 0.16, "Y_BIAS_V": 0.08}


def point_values(row):
    return dict(FROZEN, Y_RF_VPP=float(row["vpp"]), RF_DIRECTION=scan.direction_of(row), RUN_TAG=row["tag"])


def limits_for(rows):
    vpps = [float(row["vpp"]) for row in rows]
    return scan.bounds(FROZEN, {
        "Y_RF_VPP": f"{min(vpps):g}:{max(vpps):g}",
        "RF_DIRECTION": "|".join(sorted({scan.direction_of(row) for row in rows})),
        "RUN_TAG": "|".join(row["tag"] for row in rows),
    })


def describe(row):
    return f"order={row['order']} {row['tag']} vpp={row['vpp']} V rf={scan.direction_of(row)}"


def analyse(run_dir, handle):
    record, _summary = scan.analyse_common(run_dir)
    scan.log(handle, f"分析完成 S={record['S_mV_per_deg']:.4f} mV/deg |c0|={record['c0_abs_mV']:.2f} mV "
                     f"R峰={record['r_peak_v']:.3f} V 残差={record['residual_mV']:.1f} mV")
    return record


def record_extra(row):
    return dict(vpp=float(row["vpp"]), rf_direction=scan.direction_of(row))


def main(argv=None):
    parser = argparse.ArgumentParser()
    parser.add_argument("--start-order", type=int, default=1)
    parser.add_argument("--runlist", default="y_sweep", help="runlists/<名字>.csv，默认 y_sweep")
    args = parser.parse_args(argv)
    return scan.run_scan(
        args, repo=REPO, python=PY, experiment=EXPERIMENT,
        process_dir=PROCESS_DIR, result_dir=RESULT_DIR, log_dir=LOG_DIR,
        title="射频幅度扫描", point_values=point_values, limits_for=limits_for,
        describe=describe, analyse=analyse, record_extra=record_extra,
    )


if __name__ == "__main__":
    sys.exit(main())
