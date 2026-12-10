"""标准 Mx（不打脉冲）射频相位图，以及用 theta 与用 y 求噪声谱算相位灵敏度的差异。

问题（O1）：射频相位灵敏度现有方案打 Z 双脉冲，必须用脉冲理论式拟合。标准 Mx 构型下
（GS200 常数主场 + Z 脉冲链关闭 + MFLI Out1 连续 5 kHz 载波）相图是否为圆、各相位处
斜率是否接近；在同一工作点采集 XY 时间序列后，用 theta=atan2(y-y0, x-x0) 的功率谱
直接得到相位噪声，和用 y 的功率谱除以斜率 K=|dy/dtheta| 得到的相位噪声，是否一致。

流程：
1. 门控（.lab_runtime）通过后读取 rf-phase-sensitivity 默认参数（--vpp / --freq-hz /
   --k-hz-per-ma / --b-hz 可覆盖）。GS200 主场电流只由标定公式 I=(f-b)/K 反算，
   不手填；--dry-run 只打印计划与电流，不连仪器。
2. 连接设备与参考时钟、准备载波后立即关闭 Z 脉冲链（1200B 与 Z 信号源 OFF 回读），
   把 GS200 设到公式电流；王湾 Pump 必须初始为 ON，收尾恢复原状态。
3. 相图：先等原子响应稳定（相邻两次直流相量差 < 0.1 mV），再按 --grid-deg（默认 24 点）
   连续改写 MFLI 载波相移，每点一段 XY；末尾回采首点量整圈漂移。圆拟合给出圆心、
   半径与残差，并给出逐段切线斜率 |dS/dphi| 与 |dY/dphi|。
4. 工作点：按圆模型取 |dy/dphi| = R|cos phi| 最大的相图点，在该相位附近等步长细扫，
   用实测相位角线性拟合 |dy/dphi|，与圆模型的 R|cos phi| 互校后定最终工作点。
5. 噪声：沿用相图那条静态解调配置（1 ms 时间常数、5 kSa/s），按独立温控窗口采集
   --segments 段 x --duration 秒的 XY 序列；每帧先体检，单音幅度超过直流 20% 判废。
   动态短时间常数（1 us、50 kSa/s）会把 5 kHz 射频分量原样放过，不用于噪声。
6. 分析：Welch 单边 PSD -> 三条路径的相位噪声谱（rad/sqrt(Hz)）：theta 直接、
   y 除以实测工作点斜率、以及沿切向投影；输出 summary.json 与两张图。
7. finally 恢复 Pump、preparation.park 安全收尾、断开设备；
   产物在 data/rf_phase_sensitivity/_studies/<时间戳>_<tag>/。

用法（运行目录内，开发目录无 .lab_runtime 会被门控拒绝）：
    $env:LAB_DATA_ROOT = "D:/Code/exp_agent_run/data"
    agent_exp_env/Scripts/python.exe scripts/rf_phase_sensitivity/20261127_mx_standard_phase_noise/measure.py --dry-run
    agent_exp_env/Scripts/python.exe scripts/rf_phase_sensitivity/20261127_mx_standard_phase_noise/measure.py --tag mx_std_stage1
    # 纯离线重算（不连仪器）：
    agent_exp_env/Scripts/python.exe scripts/rf_phase_sensitivity/20261127_mx_standard_phase_noise/measure.py --analyze <研究目录>
"""
from __future__ import annotations
import argparse
import json
from pathlib import Path
import numpy as np
import measure_bootstrap  # noqa: F401  sys.path 引导
from measure_common import DEFAULT_B_HZ, DEFAULT_K_HZ_PER_MA, FINE_POINT_S, FINE_SPAN_DEG
from measure_common import FINE_STEP_DEG, _load_params, gs200_current_for_frequency_ma
from measure_analysis import analyze_study
from measure_capture import run_capture


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="标准 Mx（不打脉冲）射频相位图与 theta/y 噪声谱路径对比")
    parser.add_argument("--analyze", type=Path, default=None, help="离线重算并重绘已有研究目录，不连接硬件")
    parser.add_argument("--dry-run", action="store_true", help="只打印计划与反算电流，不连接硬件")
    parser.add_argument("--tag", default=None, help="研究目录名后缀（默认 mx_std_phase_noise）")
    parser.add_argument("--vpp", type=float, default=None, help="覆盖 Y_RF_VPP（Vpp）")
    parser.add_argument("--freq-hz", type=float, default=None, help="覆盖射频频率（Hz），同时用于反算电流")
    parser.add_argument("--k-hz-per-ma", type=float, default=DEFAULT_K_HZ_PER_MA, help="主磁场标定斜率 K（Hz/mA）")
    parser.add_argument("--b-hz", type=float, default=DEFAULT_B_HZ, help="主磁场标定截距 b（Hz）")
    parser.add_argument("--grid-deg", type=float, nargs="*", default=None, help="整周相位网格（度，默认每 15°）")
    parser.add_argument("--point-duration", type=float, default=None, help="覆盖单点相图采样时长（s）")
    parser.add_argument("--duration", type=float, default=None, help="覆盖单段噪声采样时长（s）")
    parser.add_argument("--segments", type=int, default=None, help="覆盖噪声分段数")
    parser.add_argument("--temp-lag", type=float, default=None, help="覆盖宽带温控恢复等待（s）")
    parser.add_argument("--welch-segment", type=float, default=None, help="覆盖 Welch 段长（s）")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.analyze is not None:
        summary = analyze_study(Path(args.analyze).resolve(), welch_segment_s=args.welch_segment)
        print(json.dumps(summary["band_3_50_hz"], ensure_ascii=False, indent=2))
        print(summary["verdict"])
        return 0
    if args.dry_run:
        freq = args.freq_hz if args.freq_hz is not None else 5000.0
        current_ma = gs200_current_for_frequency_ma(freq, args.k_hz_per_ma, args.b_hz)
        print(f"[dry-run] GS200 电流 = ({freq:g} - {args.b_hz:g}) / {args.k_hz_per_ma:g} = {current_ma:.4f} mA（不连接仪器）")
        try:
            params = _load_params(Path(__file__).resolve().parents[3], args)
        except (ValueError, OSError) as exc:
            print(f"[dry-run] 参数校验不通过：{exc}")
            return 2
        grid = list(args.grid_deg) if args.grid_deg else list(np.arange(0.0, 360.0, 15.0))
        print(f"[dry-run] 参数校验通过：f={params.y_rf_freq_hz:g} Hz、{params.y_rf_vpp:g} Vpp，"
              f"相图 {len(grid)} 点 x {params.static_point_duration_s:g} s（含预热丢弃与回采首点），"
              f"细扫 {int(2 * FINE_SPAN_DEG / FINE_STEP_DEG) + 1} 点 x {FINE_POINT_S:g} s，"
              f"噪声 {params.noise_n_avg} 段 x {params.noise_duration_s:g} s（Welch {params.welch_segment_s:g} s，静态解调）")
        return 0
    return run_capture(args)


if __name__ == "__main__":
    raise SystemExit(main())
