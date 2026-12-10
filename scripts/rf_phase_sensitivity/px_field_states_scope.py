"""RF 关断条件下，用 DHO924 直接读平衡探测器 Px（CH1）在五种 Z 场 / 泵浦状态下的时域波形并对比。

回答的问题：脉冲控制场、常数 Z 场与泵浦光分别对 Px 时域信号有多大影响。

流程概要：
1. 读取并校验 ``rf-phase-sensitivity`` 运行参数（``--window`` / ``--rate`` / ``--frames`` 可覆盖），
   沿用其准备步骤：时钟同步、温控、1200B 增益与阻抗、GS200 脉冲工作点、共同触发（5 kHz 方波）
   与 Z 通道 5 kHz 突发脉冲（8.6 µs 宽、含拖尾补偿）；随后立即关闭 MFLI Y 射频输出并回读，
   本次测量全程 RF OFF。
2. 五种状态（基线为 ``z_pulse_off``，除两个常数场态外 GS200 保持脉冲工作点电流）：
   - ``z_pulse_on``: 脉冲控制场开（Z 信号源 + 1200B ON），Pump ON
   - ``z_pulse_off``: 脉冲控制场关（Z 信号源与 1200B OFF），Pump ON
   - ``pump_off``: 关闭泵浦光（``192.168.124.32`` CH1 OFF），Z 控制 OFF
   - ``const_0p3893``: GS200 常数场 0.3893 mA，Z 控制 OFF，Pump ON
   - ``const_8p08``: GS200 常数场 8.08 mA，Z 控制 OFF，Pump ON
3. 每帧沿用温控开窗：只在冻结瞬间关 ``Temp_Switch``（5 V→0 V），冻结后立即恢复、再读回，
   关窗时长必须小于恢复时长；每帧 ``--window`` 秒
   （默认 10 ms，1 ms/div）；DHO900 没有采样率写命令，存储深度取 AUTO、上限为「窗口 × ``--rate``」
   （默认 10 MS/s，约 10 万点），实际采样率与点数逐帧回读记录；CH1 = Px，CH3 = 控制场
   触发电平按 5 Vpp / 2.5 V 偏置取 2.5 V，触发方式统一 CH3 上升沿 + AUTO；每态拍完恢复温控并等待。
4. ``finally`` 中先恢复 ``王湾pump`` CH1，再停示波器、恢复示波器原设置并断开，随后执行
   ``preparation.park(ctx)`` 安全关断（1200B OFF、Z 归零、MFLI RF OFF、X 偏置归零、温控恢复、
   GS200 回运行前状态）；任一收尾项失败只记录不跳过后续项。
5. 出图（全英文）：``px_states_time.png`` 五态 Px 时域（逐帧 + 均值 + 触发边沿标记），
   ``px_states_folded.png`` 按触发边沿折叠到脉冲周期的 Px 波形与均值/起伏统计柱状图；
   连同 ``px_states_stats.csv``、``summary.json`` 与 README 一起写入
   ``data/rf_phase_sensitivity/_studies/<MMDD_HHMMSS>_px_states/``。``--analyze <dir>`` 纯离线重绘。
"""
from __future__ import annotations
import argparse
from pathlib import Path
import _px_field_states_scope_bootstrap  # noqa: F401  sys.path 引导
import signal_generator  # noqa: F401  硬件：采集阶段在子模块中连接仪器
from _px_field_states_scope_common import DEFAULT_FRAMES, DEFAULT_RATE_SA_S, DEFAULT_TRIGGER_LEVEL_V
from _px_field_states_scope_common import DEFAULT_WINDOW_S, SCOPE_DEVICE_ID
from _px_field_states_scope_analysis import analyze_study
from _px_field_states_scope_capture import run_capture


# ---------------------------------------------------------------- 命令行


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="RF 关断时用 DHO924 读平衡探测器 Px（CH1）在五态 Z 场/泵浦下的时域波形并对比"
    )
    parser.add_argument("--analyze", type=Path, default=None, help="对已有 _studies 目录离线重绘，不连接硬件")
    parser.add_argument("--tag", default="px_states", help="研究目录名后缀（默认 px_states）")
    parser.add_argument("--use-scope-config", action="store_true",
                        help="不改示波器时基/深度，按面板设置冻结读帧（采样率由仪器自行推导）")
    parser.add_argument("--scope-device", default=SCOPE_DEVICE_ID, help=f"示波器设备库 ID（默认 {SCOPE_DEVICE_ID}）")
    parser.add_argument("--window", type=float, default=DEFAULT_WINDOW_S, help="单帧采集时长（s，默认 10 ms）")
    parser.add_argument("--rate", type=float, default=DEFAULT_RATE_SA_S,
                        help="目标采样率（Sa/s，默认 10 MS/s）；DHO900 无写入命令，实际值由「窗口×该值」作深度上限决定并回读记录")
    parser.add_argument("--frames", type=int, default=DEFAULT_FRAMES, help="每态帧数（默认 5）")
    parser.add_argument("--trigger-level", type=float, default=DEFAULT_TRIGGER_LEVEL_V,
                        help=f"CH3 触发电平（V，默认 {DEFAULT_TRIGGER_LEVEL_V}）")
    parser.add_argument("--settle", type=float, default=0.5, help="切态后进温控窗前的稳定等待（s）")
    parser.add_argument("--temp-off-settle", type=float, default=0.3, help="关温控后到第一帧之间的等待（s）")
    parser.add_argument("--temp-lag", type=float, default=1.0,
                        help="每帧恢复温控等待（s）；须大于关温控时长（默认 1.0）")
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.analyze is not None:
        summary = analyze_study(args.analyze)
        print(f"离线出图完成：{Path(args.analyze).resolve() / 'results'}")
        for state_id, item in summary["states"].items():
            print(f"  {state_id:14s} | mean={item['mean_v']:+.4e} V | std={item['std_v']:.3e} V | "
                  f"p2p={item['peak_to_peak_v']:.3e} V")
        return 0
    return run_capture(args)


if __name__ == "__main__":
    raise SystemExit(main())
