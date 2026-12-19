"""换硬件后重测 Z 场频响：依次调用两个已注册实验，跑完做 B01 分析并写出运行清单。

客户端型脚本，在开发目录运行，经 tools.lab_client 走 GUI 的硬件队列、限值与安全收尾；
任一步退出码不为 0 就停下，不重试。步骤与判读见同目录 README.md。

    python run_scan.py survey --tag newtec [--dry-run]            # 5 kHz 宽扫，先看零点在哪
    python run_scan.py scan   --tag newtec --h5 0.98 [--dry-run]  # 其余频率，幅度范围按 h5 预测
    python run_scan.py iv     --tag newtec [--dry-run]            # 采样电阻实测正弦 I/V，不需要原子
"""
import argparse
import json
import os
import subprocess
import sys
from pathlib import Path

import numpy as np

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
RUN_DATA = Path(r"D:\Code\exp_agent_run\data")
SINE, DRIVE = "mx-sine-control-field-optimization", "coil-drive-characterization"
K_DC, I_PER_V = 650.3, 13.7             # Hz/mA、mA/V，只用来预测扫描范围
OLD_RESPONSE = (0.595, 50.6)            # 2026-12-19 旧温控的 (s, τ/µs)
SURVEY_VPP = [round(v, 2) for v in np.arange(3.8, 6.61, 0.2)]  # 覆盖无慢场 4.3 与旧值 5.8 Vpp
IV_PEAKS_MA = (10, 17.6, 40, 90)        # 覆盖 1.5–10 kHz 零点处的驱动幅度


def old_ratio(frequency):
    instant, tau_us = OLD_RESPONSE
    return abs(instant + (1 - instant) / (1 + 2j * np.pi * frequency * tau_us * 1e-6))


def predicted_zero(frequency, h5):
    """把旧的下降量按 5 kHz 实测值同比缩放，预测该频率的 J₁ 零点电压（Vpp）。"""
    ratio = 1 - (1 - old_ratio(frequency)) * (1 - h5) / (1 - old_ratio(5000))
    return 3.8317 * 2 * frequency / (K_DC * I_PER_V * ratio)


def allow(name, value):
    if isinstance(value, list):
        return f"{name}={min(value)}:{max(value)}"
    if isinstance(value, (bool, str)):
        return f"{name}={json.dumps(value) if isinstance(value, bool) else value}"
    return f"{name}={value}:{value}"


def run(experiment, parameters, steps, dry_run):
    """跑一轮并返回 run_id；预检模式返回 None。"""
    command = [sys.executable, "-m", "tools.lab_client", "run", experiment, "--allow", experiment]
    if steps:
        command += ["--steps", steps]
    for name, value in parameters.items():
        command += ["--param", f"{name}={json.dumps(value)}", "--allow-param", allow(name, value)]
    if dry_run:
        command.append("--dry-run")
    result = subprocess.run(command, cwd=ROOT, stdout=subprocess.PIPE, encoding="utf-8",
                            env={**os.environ, "PYTHONIOENCODING": "utf-8"})
    if result.returncode:
        print(result.stdout)
        raise SystemExit(result.returncode)
    report = json.loads(result.stdout)
    if dry_run:
        print(f"预检通过 {parameters['RUN_TAG']}：{report['preflight']}")
        return None
    shutdown = report.get("safety_shutdown") or {}
    if not shutdown.get("completed") or shutdown.get("errors"):
        raise SystemExit(f"{report['run_id']} 安全收尾未确认，停止：{shutdown}")
    print(f"完成 {report['run_id']}，安全收尾正常")
    return report["run_id"]


def record(tag, key, run_id):
    """每跑完一轮就写清单，中途停止也保留已完成的部分。"""
    path = HERE / f"runs_{tag}.json"
    manifest = (json.loads(path.read_text(encoding="utf-8")) if path.is_file() else
                {"label": tag, "note": "", "k_dc_hz_per_ma": K_DC, "beta_runs": [], "iv_runs": []})
    manifest[key].append(run_id)
    path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8", newline="\n")


def sine_run(tag, frequency, amplitudes, args):
    run_id = run(SINE, {
        "Y_RF_VPP": 0.05, "X_BIAS_V": 0, "Y_BIAS_V": 0, "MAIN_FIELD_MODE": "fixed",
        "MAIN_FIELD_CURRENT_MA": args.main_field_ma, "FULL_PHASE_SCAN": True, "PHASE_GRID_STEP_DEG": 30,
        "FREQUENCIES_HZ": [frequency], "AMPLITUDES_VPP": amplitudes,
        "RUN_TAG": f"z_response_{tag}_{frequency / 1000:g}k".replace(".", "p"),
    }, None, args.dry_run)
    if run_id is None:
        return
    run_dir = RUN_DATA / "mx_sine_control_field_optimization" / run_id
    subprocess.run([sys.executable, "-m", "lab_workflows.experiment_modules.mx_sine_control_field_optimization.analysis"],
                   cwd=ROOT, check=True, env={**os.environ, "LAB_RUN_DIR": str(run_dir), "LAB_DATA_ROOT": str(RUN_DATA)})
    record(tag, "beta_runs", run_id)


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("stage", choices=("survey", "scan", "iv"))
    parser.add_argument("--tag", required=True, help="本批标签，决定清单名 runs_<tag>.json")
    parser.add_argument("--h5", type=float, help="survey 得到的 5 kHz |H|，scan 用它预测各频率的幅度范围")
    parser.add_argument("--frequencies", type=int, nargs="+", default=[1500, 2500, 7500, 10000])
    parser.add_argument("--main-field-ma", type=float, default=-0.0252, help="抵消 Z 向剩磁的主场电流")
    parser.add_argument("--dry-run", action="store_true", help="只做预检，不动仪器")
    args = parser.parse_args()
    if args.stage == "survey":
        sine_run(args.tag, 5000, SURVEY_VPP, args)
    elif args.stage == "scan":
        if args.h5 is None:
            parser.error("scan 需要 --h5（先跑 survey 并分析）")
        for frequency in args.frequencies:
            center = predicted_zero(frequency, args.h5)
            amplitudes = [round(float(v), 3) for v in center * np.linspace(0.86, 1.14, 10)]
            print(f"{frequency} Hz：预测零点 {center:.2f} Vpp，扫 {amplitudes[0]}–{amplitudes[-1]} Vpp")
            sine_run(args.tag, frequency, amplitudes, args)
    else:
        for peak in IV_PEAKS_MA:
            run_id = run(DRIVE, {
                "SINE_PEAK_CURRENT_MA": peak, "FREQUENCY_START_HZ": 100, "FREQUENCY_STOP_HZ": 10000,
                "POINTS_PER_DECADE": 6, "RUN_TAG": f"z_iv_{args.tag}_{peak:g}ma".replace(".", "p"),
            }, "A01,A02,A03,A04", args.dry_run)
            if run_id is not None:
                record(args.tag, "iv_runs", run_id)


if __name__ == "__main__":
    main()
