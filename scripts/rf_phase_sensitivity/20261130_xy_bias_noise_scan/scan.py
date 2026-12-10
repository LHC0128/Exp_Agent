"""XY 静态偏置扫描：全开工作点下 10–100 Hz 解调噪声的 AM/PM 分量与偏置的关系。

回答的问题：全开工作点（Pump ON + Y 射频 ON + Z 脉冲控制 ON）上 10–100 Hz 的解调噪声
是否随 X/Y 方向静态偏置（横向剩余磁场）变化。若随偏置变化，噪声源指向 X/Y 方向磁场
或工作点位置；若不变，则更可能是脉冲驱动链或光强。本轮为探索性测量，偏置范围取
±50 mV。

流程：
1. 复用六态噪声脚本的链路与安全收尾：连接设备与王湾 Pump（要求初始 ON），
   A03/A04 在 (X, Y) = (0, 0)、全开态对齐工作点，再切 A05/A06 宽带 Demod 4
   （1 µs / 50 kSa/s）。
2. 在 14 个静态偏置条件（基线、X/Y 单轴 ±25/±50 mV、四角、末点复测）依次设偏置：
   X 走 DG4000 X 通道 DC（先关输出再改写 DC 电平），Y 走 MFLI Out1
   sigouts/0/offset；每个条件回读通过后采 4 段 × 2 s 解调 X/Y 帧
   （独立温控窗口：关温控期间采 2 s，恢复温控后等 2 s 再写盘；每条件 4 次）。
3. 离线用中位统计（不被个别大点带偏）：信号相量取「先去 5 kHz 解调镜像、再取中位」的
   稳健估计，沿其方向把复解调投影为 AM（沿信号）与 PM（垂直信号）；PSD 逐帧计算后按
   频率点取中位，给 10–100 Hz（并拆 10–50 / 50–100）中位 PSD、积分 RMS、分数噪声与
   50 Hz 相干幅度；同时给固定 Y 投影，便于与六态噪声对照。
4. finally 恢复 Pump、preparation.park 安全关断并断开设备；结果写
   `data/rf_phase_sensitivity/_studies/<MMDD_HHMMSS>_xy_bias`。
"""
from __future__ import annotations
import argparse
from pathlib import Path
import scan_bootstrap  # noqa: F401  sys.path 引导
from scan_common import SEGMENTS, SEGMENT_DURATION_S, SETTLE_S, TEMP_LAG_S, _fmt
from scan_setup import _dry_run
from scan_analysis import analyze_study
from scan_capture import run_capture


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="XY 静态偏置 ±50 mV 扫描：全开工作点下 10–100 Hz 解调噪声的 AM/PM 分量"
    )
    parser.add_argument("--analyze", type=Path, default=None, help="离线重算并重绘已有 _studies 目录，不连接硬件")
    parser.add_argument("--dry-run", action="store_true", help="只校验参数与偏置计划，不连接硬件、不建目录")
    parser.add_argument("--tag", default=None, help="研究目录名后缀（默认 xy_bias_scan）")
    parser.add_argument("--vpp", type=float, default=None, help="覆盖 Y_RF_VPP（Vpp，仅透传给参数校验）")
    parser.add_argument("--welch-segment", type=float, default=None, help="覆盖 WELCH_SEGMENT_S（仅透传给参数校验）")
    parser.add_argument("--duration", type=float, default=SEGMENT_DURATION_S, help="单段噪声采样时长（s）")
    parser.add_argument("--n-avg", type=int, default=SEGMENTS, help="每条件噪声分段次数")
    parser.add_argument("--temp-lag", type=float, default=TEMP_LAG_S,
                        help="每段恢复温控后的等待时长（s，默认 2 s）")
    parser.add_argument("--settle", type=float, default=SETTLE_S, help="改偏置后进采集前的稳定等待（s）")
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.analyze is not None:
        summary = analyze_study(args.analyze)
        print(f"离线分析完成：{Path(args.analyze).resolve() / 'results'}（{summary['condition_count']} 个条件）")
        for label, row in summary["rows"].items():
            am = row["am"]["10_100_hz"]
            pm = row["pm"]["10_100_hz"]
            print(f"  {label:14s} X={row['x_bias_mv']:+g} Y={row['y_bias_mv']:+g} mV | "
                  f"AM 10-100 RMS {_fmt(am.get('rms_excl_mains_mv'))} mV | "
                  f"PM {_fmt(pm.get('rms_excl_mains_mv'))} mV | 50Hz AM {_fmt(row.get('mains_50hz_am_mv'))} mV")
        return 0
    if args.dry_run:
        return _dry_run(args)
    return run_capture(args)


if __name__ == "__main__":
    raise SystemExit(main())
