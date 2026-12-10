"""六态示波器时域波形采集（DHO900 CH1 平衡探测器读出、CH2 控制场、CH3 控制脉冲触发）。

回答的问题：六态（全开、仅射频、仅控制、关泵浦、常数 Z + 射频开/关）下，平衡探测器
读出与控制/触发通道的时域波形分别是什么样子；50 Hz 与低频结构出现在哪一路、是否随态
变化，为定位 10–100 Hz 噪声来源提供原始时域证据。

流程：
1. 复用六态噪声脚本的设备连接、状态切换与安全收尾；默认先跑 A03 整周相位响应 + A04 局部
   标定，把载波命令相位与解调相位校准到最大切线（--no-calibrate 可跳过）。示波器先连上并
   保存原设置，连不上就在改任何输出前退出。
2. 六个状态按与六态噪声相同的顺序切换并回读；每个状态在 --timebase-us 指定的有限个时基下
   采集一帧 CH1/CH2/CH3（CH3 上升沿触发）。按 scope-acquisition skill：先设时基，再设存储
   深度（--points），采样率由仪器按 深度 ÷ (时基 × 10 格) 自动推出；预热一帧后只回读实际
   时基/深度/采样率并如实记录，不强求等于请求值，窗口以帧 preamble 实际点数为准。
3. 每个时基各拍温控开、关两种条件各一帧：关温控覆盖冻结瞬间（--temp-off-settle 稳定等待），
   冻结后立即恢复温控、等待 --temp-lag 再读回通道；关窗/恢复窗时长记入 study_config.yaml。
4. finally 中恢复 Pump、停止并恢复示波器原设置、preparation.park 安全关断并断开；
   任何一项失败只记录、不跳过后续项。
5. 离线出图：每个时基一张三通道六态对照图；最慢时基再出三通道 PSD（含 50 Hz 标记）；
   统计表 scope_stats.csv 给出各帧三路均值/RMS/峰峰值/50 Hz 相干幅度/削顶标记。
"""
from __future__ import annotations
import argparse
from pathlib import Path
import capture_bootstrap  # noqa: F401  sys.path 引导
import noise_breakdown_6states as nb
from capture_common import DEFAULT_POINTS, DEFAULT_SCOPE_DEVICE_ID, DEFAULT_TEMP_OFF_SETTLE_S
from capture_common import DEFAULT_TEMP_RECOVER_S, DEFAULT_TIMEBASE_US
from capture_capture import _dry_run, run_capture
from capture_analysis import analyze_study


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="六态示波器时域波形采集：CH1 平衡探测器 / CH2 控制场 / CH3 控制脉冲触发，多时基对照")
    parser.add_argument("--tag", default="six_state_scope", help="研究目录名后缀（默认 six_state_scope）")
    parser.add_argument("--scope-device", default=DEFAULT_SCOPE_DEVICE_ID, help="设备库中的示波器 ID")
    parser.add_argument("--timebase-us", type=float, nargs="+", default=list(DEFAULT_TIMEBASE_US),
                        help=f"时基列表（us/div，默认 {DEFAULT_TIMEBASE_US}）")
    parser.add_argument("--points", type=int, default=DEFAULT_POINTS,
                        help="存储深度（点数，默认 10000；采样率由仪器按 深度/窗口 推算）")
    parser.add_argument("--maximum-points", type=int, default=5_000_000, help="采集器点数预算上限")
    parser.add_argument("--trigger-level", type=float, default=None,
                        help="CH3 触发电平（V；缺省沿用面板已设电平，否则用 2.5 V）")
    parser.add_argument("--heater-modes", nargs="+", choices=("on", "off"), default=("on", "off"),
                        help="温控条件（默认 on 与 off 各拍一帧）")
    parser.add_argument("--temp-off-settle", type=float, default=DEFAULT_TEMP_OFF_SETTLE_S,
                        help="关温控后到开始冻结的稳定等待（s，默认 0.3）")
    parser.add_argument("--temp-lag", type=float, default=DEFAULT_TEMP_RECOVER_S,
                        help="冻结后恢复温控的等待（s，默认 1.0）")
    parser.add_argument("--settle-after-switch", type=float, default=1.0,
                        help="状态切换后的稳定等待（s，默认 1.0）")
    parser.add_argument("--no-calibrate", action="store_true",
                        help="跳过 A03/A04 工作点相位校准（默认先校准载波/解调相位）")
    parser.add_argument("--const-z-ma", type=float, default=nb.CONST_Z_MA_DEFAULT,
                        help=f"常数 Z 控制电流（mA，默认 {nb.CONST_Z_MA_DEFAULT}）")
    parser.add_argument("--analyze", type=Path, default=None, help="只做离线重算与出图")
    parser.add_argument("--dry-run", action="store_true", help="只校验参数与计划，不连接硬件、不建目录")
    # 与六态脚本共用参数加载器所需的兼容参数（本脚本不扫这些量）。
    parser.add_argument("--vpp", type=float, default=None, help=argparse.SUPPRESS)
    parser.add_argument("--duration", type=float, default=None, help=argparse.SUPPRESS)
    parser.add_argument("--n-avg", type=int, default=None, help=argparse.SUPPRESS)
    parser.add_argument("--welch-segment", type=float, default=None, help=argparse.SUPPRESS)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.dry_run:
        return _dry_run(args)
    if args.analyze is not None:
        summary = analyze_study(args.analyze)
        print(f"离线分析完成：{summary['study_dir']}（{summary['frame_count']} 帧）")
        print(f"图：{summary['figures']}")
        if summary["warnings"]:
            print("警告：" + "；".join(summary["warnings"]))
        return 0
    return run_capture(args)


if __name__ == "__main__":
    raise SystemExit(main())
