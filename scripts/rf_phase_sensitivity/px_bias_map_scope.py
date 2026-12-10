"""RF 关断、脉冲控制场开启时，扫描 X/Y 静态偏置，测量 Px（DHO924 CH1）时域波形随偏置的变化。

回答的问题：Px 上 5 kHz 的方波状调制是否随 X/Y 静态偏置变化——若不变，更像电学串扰；若随偏置变，
说明它来自极化/预cession 的物理响应。

流程概要：
1. 沿用 ``rf-phase-sensitivity`` 的准备步骤（时钟、温控、1200B、GS200 脉冲工作点、共同触发与
   Z 通道 5 kHz 突发脉冲），随后关闭 MFLI Y 射频并回读，本次测量全程 RF OFF、脉冲控制场 ON、
   泵浦 ON。
2. X/Y 偏置按 ``--x-range/--x-step/--y-range/--y-step`` 组成二维网格（默认 −0.1…+0.1 V、步长
   0.02 V，即 11×11=121 点），逐点写 DG X/Y 通道 DC 电平并回读；每点沿用温控开窗
   （``Temp_Switch`` 5 V→0 V）后取 ``--frames`` 帧（默认 3 帧 × 10 ms、``--rate`` 默认 1 MS/s，
   即每帧 1 万点），拍完恢复温控并等待。
3. ``finally`` 先恢复泵浦与 X/Y 偏置，再停示波器、恢复示波器原设置并断开，随后执行
   ``preparation.park(ctx)`` 安全关断（1200B OFF、Z 归零、MFLI RF OFF、温控恢复、GS200 回运行前状态）。
4. 出图（全英文）：``px_bias_map.png`` 三个二维图（5 kHz 同步 p2p、DC 均值、去同步残差 std），
   ``px_bias_folded_slices.png`` 沿 X 与沿 Y 的折叠波形切片，``px_bias_shapes.png`` 网格四角与
   中心的折叠波形对比；``--drift-control`` 模式另出 ``px_drift.png``（同步 p2p 随时间的单指数拟合，
   可用 ``--monitor-channel 2`` 同步记录线圈采样电阻电压做对照）；连同 ``px_bias_stats.csv``、``summary.json`` 与 README 写入
   ``data/rf_phase_sensitivity/_studies/<MMDD_HHMMSS>_px_bias_map/``。``--analyze <dir>`` 纯离线重绘。
"""
from __future__ import annotations
import argparse
from pathlib import Path
import _px_bias_map_scope_bootstrap  # noqa: F401  sys.path 引导
import signal_generator  # noqa: F401  硬件：采集阶段在子模块中连接仪器
from _px_bias_map_scope_common import DEFAULT_FRAMES, DEFAULT_RATE_SA_S, DEFAULT_TRIGGER_LEVEL_V
from _px_bias_map_scope_common import DEFAULT_WINDOW_S, DEFAULT_X_RANGE, DEFAULT_X_STEP
from _px_bias_map_scope_common import DEFAULT_Y_RANGE, DEFAULT_Y_STEP, SCOPE_DEVICE_ID
from _px_bias_map_scope_analysis import analyze_study
from _px_bias_map_scope_capture import _print_summary, run_capture


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="脉冲控制场开启时扫描 X/Y 静态偏置，测量 Px（CH1）时域波形与 5 kHz 同步方波随偏置的变化"
    )
    parser.add_argument("--analyze", type=Path, default=None, help="对已有 _studies 目录离线重绘，不连接硬件")
    parser.add_argument("--tag", default="px_bias_map", help="研究目录名后缀（默认 px_bias_map）")
    parser.add_argument("--temp-per-frame", action="store_true", default=True,
                        help="冻结读帧模式下令温控只在冻结瞬间关闭（默认）；--no-temp-per-frame 关闭")
    parser.add_argument("--no-temp-per-frame", dest="temp_per_frame", action="store_false")
    parser.add_argument("--use-scope-config", action="store_true",
                        help="不改示波器时基/深度，按面板设置冻结读帧（采样率由仪器自行推导）")
    parser.add_argument("--scope-device", default=SCOPE_DEVICE_ID, help=f"示波器设备库 ID（默认 {SCOPE_DEVICE_ID}）")
    parser.add_argument("--x-range", type=float, nargs=2, default=list(DEFAULT_X_RANGE), metavar=("LO", "HI"),
                        help=f"X 偏置范围（V，默认 {DEFAULT_X_RANGE}）")
    parser.add_argument("--x-step", type=float, default=DEFAULT_X_STEP, help="X 偏置步长（V）")
    parser.add_argument("--y-range", type=float, nargs=2, default=list(DEFAULT_Y_RANGE), metavar=("LO", "HI"),
                        help=f"Y 偏置范围（V，默认 {DEFAULT_Y_RANGE}）")
    parser.add_argument("--y-step", type=float, default=DEFAULT_Y_STEP, help="Y 偏置步长（V）")
    parser.add_argument("--window", type=float, default=DEFAULT_WINDOW_S, help="单帧采集时长（s，默认 10 ms）")
    parser.add_argument("--rate", type=float, default=DEFAULT_RATE_SA_S, help="目标采样率（Sa/s，默认 1 MS/s）")
    parser.add_argument("--frames", type=int, default=DEFAULT_FRAMES, help="每点帧数（默认 3）")
    parser.add_argument("--trigger-level", type=float, default=DEFAULT_TRIGGER_LEVEL_V,
                        help=f"CH3 触发电平（V，默认 {DEFAULT_TRIGGER_LEVEL_V}）")
    parser.add_argument("--drift-control", action="store_true", help="漂移对照模式：固定偏置重复采点")
    parser.add_argument("--drift-points", type=int, default=25, help="漂移对照点数（默认 25）")
    parser.add_argument("--drift-x", type=float, default=0.0, help="漂移对照的 X 偏置（V，默认 0）")
    parser.add_argument("--drift-y", type=float, default=0.0, help="漂移对照的 Y 偏置（V，默认 0）")
    parser.add_argument("--interleave", action="store_true",
                        help="交错参考点模式：每 --ref-every 个偏置点插一次 (0,0) 参考点，用于扣除时间衰减")
    parser.add_argument("--ref-every", type=int, default=2, help="交错模式的参考点间隔（默认每 2 点一次）")
    parser.add_argument("--settle", type=float, default=0.3, help="切偏置后进温控窗前的稳定等待（s）")
    parser.add_argument("--temp-off-settle", type=float, default=0.3, help="关温控后到第一帧之间的等待（s）")
    parser.add_argument("--temp-lag", type=float, default=1.0,
                        help="每帧恢复温控的固定时长（s，默认 1.0）；关闭温控的实际时长记录在 temp_off_windows_s")
    parser.add_argument("--monitor-channel", type=int, default=0,
                        help="额外监视通道（如 2 = 线圈采样电阻），0 表示不启用")
    parser.add_argument("--monitor-scale", type=float, default=0.5, help="监视通道垂直档位（V/div，默认 0.5）")
    parser.add_argument("--monitor-offset", type=float, default=0.0, help="监视通道偏移（V，默认 0）")
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.analyze is not None:
        summary = analyze_study(args.analyze)
        print(f"离线出图完成：{Path(args.analyze).resolve() / 'results'}")
        _print_summary(summary)
        return 0
    return run_capture(args)


if __name__ == "__main__":
    raise SystemExit(main())
