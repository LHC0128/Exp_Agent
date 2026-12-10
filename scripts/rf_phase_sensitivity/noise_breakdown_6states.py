"""新链路六态解调 Y 噪声功率谱对照与噪声构成分析（Y 射频由 MFLI Out1 产生，Z 控制场由 DG4000 直驱）。

回答的问题：在 A03/A04 把 Demod 4 解调相位对齐到最大切线、并切到 A05/A06 宽带档之后，
解调 Y 的基带噪声由哪些源主导——泵浦光、Y 方向 5 kHz 射频载波、Z 方向脉冲控制场
（DG4000 直驱 Z 线圈，1200B 已物理旁路），以及 GS200 常数 Z 控制。本脚本只测探测器
Y 的原始 PSD 并做态间差分，不把非工作点的谱折算成相位灵敏度。

流程概要：
1. 读取并校验 `rf-phase-sensitivity` 运行参数（`--vpp` / `--duration` / `--n-avg` /
   `--duration` / `--n-avg` / `--temp-lag` / `--welch-segment` 可覆盖，默认每段 `2 s × 4 段`、
   关温控期间连续采集、恢复温控后等 `2 s`）
   以及 Z 常数控制目标电流 `--const-z-ma`（默认 `0.3893` mA，可用 `--skip-const-z` 只测前四态）。
2. 在运行目录门控（`.lab_runtime`）通过后连接设备与 `王湾pump`（`TCPIP0::192.168.124.32::5025::SOCKET` CH1），
   记录并要求 Pump 初始为 ON；经时钟同步与激励准备后依次执行 `A03 phase_response`、
   `A04 local_calibration` 与宽带解调配置（`1e-6 s / 50000 Sa/s`）。
   射频链与正式实验一致：MFLI Signal Output 1 的 MF-MOD 连续 5 kHz 载波，Demod 4 读出；
   Z 控制链与正式实验一致：DG4000 直驱 Z 线圈（20 Vpp 高阻档、外触发无限 burst），不连接也不开关 1200B。
3. 保持 `Demod 4` 在对齐工作点与宽带参数下，依次切换并按独立温控窗口分段采集各态无调制噪声
   （每段均严格受 `Temp_Switch` 门控保护：关温控期间连续采集，恢复后等 `--temp-lag`
   才写盘及进下一段；
   状态间按安全顺序切换并回读确认——先断 Z 脉冲再改 GS200 电流，回读通过后才开射频/泵浦）：
   各态定义见 `FOUR_STATES` / `CONST_Z_STATES`：全开、仅射频、仅控制、关泵浦、GS200 常数 Z 射频开/关。
4. `finally` 中先恢复 `王湾pump` CH1 到原始状态并回读确认，随后执行 `preparation.park(ctx)`
   安全关断与设备断开（GS200 恢复至运行前状态；DG 直驱下 Z 通道归零并关输出）。
5. 对各态独立温控分段逐帧计算 Welch 单边 PSD 后按频率点取中位（中位统计，单帧大瞬态不会
   把整段 PSD 抬起来；`V^2/Hz`，不跨恢复温控间隔拼接波形，不做 √Lorentzian 频响回补）；
   信号相量取「先去 5 kHz 解调镜像、再取中位」的稳健估计，同时保留均值对照。并复用
   `analysis_steps.coarse_figure` / `local_figure` 补画 A03 整周相位响应与 A04 局部标定图；
   另按态间差分输出噪声构成（控制场 / 射频载波 / 泵浦光 / 常数 Z 的扣除量），
   只有 `all_on` 态按本轮 K0 折算成相位噪声。
   输出至 `data/rf_phase_sensitivity/_studies/<MMDD_HHMMSS>_<tag>/results/`，
   同时支持 `--analyze <study_dir>` 对历史单段（4/6 态）与新版分段目录纯离线重算与重绘。
"""
from __future__ import annotations
import argparse
from pathlib import Path
import _noise_breakdown_bootstrap  # noqa: F401  sys.path 引导
import signal_generator  # noqa: F401  硬件：采集阶段在子模块中连接仪器
from _noise_breakdown_common import ALL_STATES, CONST_Z_MA_DEFAULT, CONST_Z_STATES, FOUR_STATES
from _noise_breakdown_common import MAINS_HARMONICS_HZ, PUMP_CHANNEL, PUMP_DEVICE_ID, PUMP_RESOURCE
from _noise_breakdown_common import SHORT_LABELS, StateSpec, StudyContext, StudyDirectory
from _noise_breakdown_common import _create_study_directory, _format_labels, _load_params
from _noise_breakdown_common import _median_phasor, _median_spectrum, _noise_config, _smooth
from _noise_breakdown_common import _spur_window, _trapz
from _noise_breakdown_devices import _apply_noise_state, _connect_or_reuse_pump
from _noise_breakdown_devices import _resolve_pump_config, _set_main_field_ma, _set_pump_output
from _noise_breakdown_devices import _set_rf_output, _set_z_control
from _noise_breakdown_metrics import _band_metrics, _frame_signal_estimates, _noise_budget
from _noise_breakdown_metrics import _phase_band_metrics, _resolve_state_frame_labels
from _noise_breakdown_metrics import _selected_specs_from_config, _write_study_readme
from _noise_breakdown_analysis import analyze_study
from _noise_breakdown_capture import _dry_run, run_capture


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="新链路六态解调 Y 噪声谱对照与噪声构成：MFLI Out1 Y 射频 + DG4000 直驱 Z 控制场"
                    "（1200B 旁路），含 GS200 常数 Z 对照"
    )
    parser.add_argument("--analyze", type=Path, default=None, help="离线重算并重绘已有 _studies 目录，不连接硬件")
    parser.add_argument("--dry-run", action="store_true", help="只校验参数与激励计划，不连接硬件、不建目录")
    parser.add_argument("--tag", default=None, help="研究目录名后缀（默认 noise_6states；--skip-const-z 时 noise_4states）")
    parser.add_argument("--vpp", type=float, default=None, help="覆盖 Y_RF_VPP（Vpp）")
    parser.add_argument("--duration", type=float, default=2.0, help="覆盖单段噪声采样时长（s，默认 2 s）")
    parser.add_argument("--n-avg", type=int, default=4, help="覆盖每态噪声分段次数（默认 4）")
    parser.add_argument("--temp-lag", type=float, default=2.0,
                        help="覆盖每段恢复温控后的等待时长（s，默认 2 s）")
    parser.add_argument("--welch-segment", type=float, default=None, help="覆盖 Welch 分段时长（s，默认 4 s）")
    parser.add_argument("--const-z-ma", type=float, default=CONST_Z_MA_DEFAULT, help="Z 常数控制 GS200 电流（mA，默认 0.3893）")
    parser.add_argument("--skip-const-z", action="store_true", help="跳过 GS200 常数控制对照，仅测原四态（快速调试）")
    parser.add_argument("--settle-after-switch", type=float, default=0.5, help="每次切态后进温控窗前的稳定等待（s）")
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.analyze is not None:
        summary = analyze_study(args.analyze, welch_segment_s=args.welch_segment)
        print(f"离线 PSD 分析完成：{Path(args.analyze).resolve() / 'results'}")
        for state_id, item in summary["states"].items():
            med3 = item["band_3_203hz"]["median_v2_per_hz"]
            med1 = item["band_1_250hz"]["median_v2_per_hz"]
            phi3 = ((item.get("phase_noise") or {}).get("band_3_203") or {}).get("median_urad_per_sqrt_hz")
            phi_txt = f" | phi(3-203 Hz)={phi3:.3e} urad/rtHz" if isinstance(phi3, (int, float)) else ""
            print(f"  {state_id:16s} | med(1-250 Hz)={med1:.3e} V^2/Hz | med(3-203 Hz)={med3:.3e} V^2/Hz{phi_txt}")
        return 0
    if args.dry_run:
        return _dry_run(args)
    return run_capture(args)


if __name__ == "__main__":
    raise SystemExit(main())
