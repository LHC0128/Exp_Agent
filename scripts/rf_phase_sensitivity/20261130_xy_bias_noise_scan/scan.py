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
import csv
import json
import math
import sys
from pathlib import Path
from typing import Any

import numpy as np

_SCRIPT_DIR = Path(__file__).resolve().parent
_RF_SCRIPT_DIR = _SCRIPT_DIR.parent
_REPO_ROOT = _RF_SCRIPT_DIR.parents[1]
for _path in (str(_REPO_ROOT), str(_RF_SCRIPT_DIR)):
    if _path not in sys.path:
        sys.path.insert(0, _path)

from hardware_gate import require_hardware_access, runtime_root

from lab_workflows.common import load_mapping, load_safety_limits, validate_safety_limit
from lab_workflows.experiment_modules.rf_phase_sensitivity import (
    acquisition,
    analysis_steps,
    preparation,
    run_format,
)
from lab_workflows.experiment_modules.z_chain_common.keys import X_KEY
from lab_workflows.plotting import (
    COLOR_BROWN,
    COLOR_GRAY,
    COLOR_GREEN,
    COLOR_OPTIMAL,
    COLOR_ORANGE,
    COLOR_PURPLE,
    new_figure,
    plot_style_context,
    style_legend,
)
from lab_workflows.steps import DeviceSession, DisconnectTarget, run_safety_shutdown
from lab_workflows.steps.coil_drive_chain import SafetyAbort, sleep

import noise_breakdown_6states as nb


BIAS_GRID_MV = (-50.0, -25.0, 0.0, 25.0, 50.0)
CORNER_BIASES_MV = ((-50.0, -50.0), (-50.0, 50.0), (50.0, -50.0), (50.0, 50.0))
SEGMENTS = 4
SEGMENT_DURATION_S = 2.0
TEMP_LAG_S = 2.0
SETTLE_S = 1.0
MAINS_HZ = 50.0
PSD_TABLE_MAX_HZ = 1000.0
AM_COLOR = COLOR_OPTIMAL
PM_COLOR = COLOR_ORANGE


class StudyContext(nb.StudyContext):
    """复用六态噪声脚本的上下文，只改研究类型标记。"""

    def __init__(self, params, root: Path, directory) -> None:
        super().__init__(params, root, directory)
        self.state["study_type"] = "rf_phase_xy_bias_noise_scan"


def _conditions() -> list[dict[str, Any]]:
    """14 个偏置条件：基线、单轴扫描、四角与末点复测。"""
    items: list[dict[str, Any]] = [
        dict(label="baseline", group="baseline", x_mv=0.0, y_mv=0.0),
        dict(label="baseline_repeat", group="baseline", x_mv=0.0, y_mv=0.0),
    ]
    for mv in BIAS_GRID_MV:
        if mv != 0.0:
            items.append(dict(label=f"x_{mv:+.0f}".replace("+", "p").replace("-", "m"),
                              group="x_sweep", x_mv=mv, y_mv=0.0))
    for mv in BIAS_GRID_MV:
        if mv != 0.0:
            items.append(dict(label=f"y_{mv:+.0f}".replace("+", "p").replace("-", "m"),
                              group="y_sweep", x_mv=0.0, y_mv=mv))
    for x_mv, y_mv in CORNER_BIASES_MV:
        items.append(dict(label=f"xy_{x_mv:+.0f}_{y_mv:+.0f}".replace("+", "p").replace("-", "m"),
                          group="corners", x_mv=x_mv, y_mv=y_mv))
    # 末点复测放在最后，和首点一起用于判断慢漂移。
    ordered = [items[0], *items[2:], items[1]]
    return ordered


def _set_x_bias(ctx: StudyContext, volts: float) -> dict[str, Any]:
    """写 X 通道 DC 静态偏置；先关输出再改 DC 电平（DG4162 在 DC 下忽略 offset 写入）。"""
    limits = load_safety_limits(ctx.root)
    validate_safety_limit(X_KEY, 0.0, limits)
    if volts:
        validate_safety_limit(X_KEY, float(volts), limits)
    device, channel = preparation._route(ctx, "x")
    device.set_burst_state(False, channel=channel)
    device.set_mod_state(False, channel=channel)
    device.set_output(False, channel=channel)
    device.wait_for_operation_complete()
    if preparation.dg_output(device, channel):
        raise SafetyAbort("X 偏置未回读为 OFF，拒绝改写 DC 电平")
    preparation._dc_level(device, channel, float(volts))
    output_on = abs(float(volts)) > 0.0
    device.set_output(output_on, channel=channel)
    device.wait_for_operation_complete()
    device.raise_for_errors()
    actual_on = bool(preparation.dg_output(device, channel))
    readback = float(device.get_dc_voltage(channel=channel))
    shape = device.get_shape(channel=channel).strip().upper()
    if shape != "DC" or actual_on is not output_on or abs(readback - float(volts)) > 1e-4:
        raise SafetyAbort(
            f"X 偏置回读不符：目标 {float(volts):+.4f} V，回读 {readback:+.4f} V，"
            f"output={actual_on}，shape={shape}"
        )
    return dict(x_bias_v=float(readback), output_on=actual_on, channel=int(channel), shape=shape)


def _set_y_bias(ctx: StudyContext, carrier: Any, volts: float) -> dict[str, Any]:
    """写 MFLI Out1 的 DC offset 作为 Y 方向静态偏置，并按偏置后的包络复核安全限值。"""
    limits = load_safety_limits(ctx.root)
    key = preparation.mfli_sigout_safety_key(ctx.mapping)
    p = ctx.params
    half_span = float(p.y_carrier_vpk) * (1.0 + float(p.y_pm_depth_rad))
    for value in (0.0, float(volts), float(volts) - half_span, float(volts) + half_span):
        validate_safety_limit(key, value, limits)
    mfli = carrier.device
    dev = mfli.device_id
    if not bool(int(mfli.get_int(f"/{dev}/sigouts/0/on"))):
        raise SafetyAbort("写 Y 偏置前 MFLI Out1 未回读为 ON")
    mfli.set_double(f"/{dev}/sigouts/0/offset", float(volts))
    mfli.sync()
    readback = float(mfli.get_double(f"/{dev}/sigouts/0/offset"))
    if abs(readback - float(volts)) > 1e-4 or not bool(int(mfli.get_int(f"/{dev}/sigouts/0/on"))):
        raise SafetyAbort(
            f"Y 偏置回读不符：目标 {float(volts):+.4f} V，回读 {readback:+.4f} V"
        )
    return dict(y_bias_v=float(readback), output_on=True)


def _apply_condition(ctx: StudyContext, carrier: Any, cond: dict[str, Any], settle_s: float) -> dict[str, Any]:
    x_readback = _set_x_bias(ctx, cond["x_mv"] / 1000.0)
    y_readback = _set_y_bias(ctx, carrier, cond["y_mv"] / 1000.0)
    if settle_s > 0:
        sleep(settle_s)
    x_verify = _set_x_bias(ctx, cond["x_mv"] / 1000.0)
    y_verify = _set_y_bias(ctx, carrier, cond["y_mv"] / 1000.0)
    return dict(x=x_readback, y=y_readback, x_verify=x_verify, y_verify=y_verify)


def _dry_run(args: argparse.Namespace) -> int:
    root = runtime_root()
    params = nb._load_params(root, args)
    limits = load_safety_limits(root)
    for cond in _conditions():
        validate_safety_limit(X_KEY, cond["x_mv"] / 1000.0, limits)
        key = preparation.mfli_sigout_safety_key(load_mapping(root))
        half_span = params.y_carrier_vpk * (1.0 + params.y_pm_depth_rad)
        for value in (0.0, cond["y_mv"] / 1000.0, cond["y_mv"] / 1000.0 - half_span,
                      cond["y_mv"] / 1000.0 + half_span):
            validate_safety_limit(key, value, limits)
    print(f"[dry-run] 运行目录：{root}")
    print(f"[dry-run] 工作点：全开态（Pump ON + Y 射频 {params.y_rf_vpp:g} Vpp + Z 脉冲 "
          f"{params.z_pulse_width_us:g} us {params.z_pulse_vpp:g} Vpp），"
          f"主磁场 {params.main_field_current_ma:g} mA")
    print(f"[dry-run] 条件数 {len(_conditions())}：{', '.join(c['label'] for c in _conditions())}")
    print(f"[dry-run] 每条件 {args.n_avg} 段 × {args.duration:g} s（关温控期间采集），"
          f"恢复温控后等 {args.temp_lag:g} s")
    return 0

def run_capture(args: argparse.Namespace) -> int:
    require_hardware_access("XY 静态偏置噪声扫描脚本")
    root = runtime_root()
    params = nb._load_params(root, args)
    study_dir = nb._create_study_directory(root, args.tag or "xy_bias_scan")
    ctx = StudyContext(params, root, study_dir)
    ctx.save()

    pump_dev: Any = None
    pump_initial_on: bool | None = None
    capture_failed: BaseException | None = None
    try:
        preparation.connect_and_synchronize(ctx)
        pump_dev = nb._connect_or_reuse_pump(ctx)
        pump_initial_on = bool(pump_dev.get_output(channel=nb.PUMP_CHANNEL))
        ctx.state["pump_control"] = dict(
            resource=nb.PUMP_RESOURCE,
            device_id=nb.PUMP_DEVICE_ID,
            channel=nb.PUMP_CHANNEL,
            initial_output_on=pump_initial_on,
            restored=False,
        )
        ctx.save()
        if not pump_initial_on:
            raise SafetyAbort(
                f"王湾pump ({nb.PUMP_RESOURCE}) CH{nb.PUMP_CHANNEL} 当前为 OFF；请先开启泵浦光"
            )

        carrier = preparation.prepare_measurement(ctx)
        ctx.save()

        # A03 整周粗扫 + A04 局部 K0：基准偏置 (0,0) 上把 Demod 4 对齐到工作点。
        acquisition.phase_response(ctx, carrier)
        cal = acquisition.local_calibration(ctx, carrier)
        preparation.configure_dynamic_lockin(ctx, phase_deg=float(cal["lockin_phase_deg"]))
        dyn_lockin = acquisition.lockin_readback(ctx, dynamic=True)
        ctx.save()
        if params.system_settle_s > 0:
            sleep(params.system_settle_s)

        conditions = _conditions()
        ctx.state["xy_bias_scan"] = dict(
            study_question="全开工作点 10–100 Hz 解调噪声是否随 X/Y 静态偏置（横向剩余磁场）变化",
            order=[cond["label"] for cond in conditions],
            segments_per_condition=int(args.n_avg),
            segment_duration_s=float(args.duration),
            temp_switch_off_settle_s=float(ctx.params.system_settle_s),
            temp_switch_on_lag_s=float(args.temp_lag),
            settle_s=float(args.settle),
            bias_note="X 偏置写 DG4000 X 通道 DC；Y 偏置写 MFLI Out1 sigouts/0/offset；单位 mV",
            z_drive=dict(mode="dg_direct", pulse_vpp=float(params.z_pulse_vpp),
                         pulse_width_us=float(params.z_pulse_width_us),
                         estimated_peak_current_ma=float(params.estimated_peak_current_ma)),
            conditions={},
        )
        for idx, cond in enumerate(conditions, 1):
            print(
                f"[{idx}/{len(conditions)}] 设置偏置 {cond['label']}：X={cond['x_mv']:+g} mV，"
                f"Y={cond['y_mv']:+g} mV（{args.n_avg} 段 × {args.duration:g} s，"
                f"恢复温控后等 {args.temp_lag:g} s）",
                flush=True,
            )
            readbacks = _apply_condition(ctx, carrier, cond, settle_s=float(args.settle))
            record = dict(
                label=cond["label"],
                group=cond["group"],
                x_bias_mv=float(cond["x_mv"]),
                y_bias_mv=float(cond["y_mv"]),
                x_bias_v=float(readbacks["x_verify"]["x_bias_v"]),
                y_bias_v=float(readbacks["y_verify"]["y_bias_v"]),
                xy_labels=[],
                segments_requested=int(args.n_avg),
                segments_completed=0,
                mean_x_v=None,
                mean_y_v=None,
                verified_readbacks=readbacks,
            )
            ctx.state["xy_bias_scan"]["conditions"][cond["label"]] = record
            ctx.save()

            def _on_seg(done: int, total: int, _label: str, _mean_z: complex, labels: list[str],
                        means: list[complex], _rec: dict[str, Any] = record) -> None:
                mean_all = sum(means) / len(means)
                _rec["xy_labels"] = labels
                _rec["segments_completed"] = done
                _rec["mean_x_v"] = float(mean_all.real)
                _rec["mean_y_v"] = float(mean_all.imag)
                ctx.save()
                print(f"  [{_rec['label']}] 分段 {done}/{total} 完成", flush=True)

            acquisition.acquire_noise_segments(
                ctx,
                label_prefix=f"bias_{idx:02d}",
                count=int(args.n_avg),
                duration_s=float(args.duration),
                lockin=dyn_lockin,
                recovery_wait_s=float(args.temp_lag),
                on_segment=_on_seg,
                source_mode="xy_bias_noise_scan",
                x_bias_mv=float(cond["x_mv"]),
                y_bias_mv=float(cond["y_mv"]),
            )
        ctx.state["completion_status"] = "completed"
        ctx.save()
    except BaseException as exc:
        capture_failed = exc
        ctx.state["completion_status"] = "failed"
        ctx.state["failure_reason"] = str(exc)
    finally:
        cleanup_interrupt: KeyboardInterrupt | None = None
        pump_errors: list[str] = []
        if pump_dev is not None and pump_initial_on is not None:
            try:
                restored = nb._set_pump_output(pump_dev, pump_initial_on)
                ctx.state["pump_control"]["restored"] = True
                ctx.state["pump_control"]["restored_output_on"] = restored
            except (Exception, KeyboardInterrupt) as exc:
                if isinstance(exc, KeyboardInterrupt):
                    cleanup_interrupt = cleanup_interrupt or exc
                pump_errors.append(f"恢复 王湾pump CH{nb.PUMP_CHANNEL} 失败：{exc}")
                ctx.state["pump_control"]["restore_error"] = str(exc)

        park_errors: list[str] = []
        if ctx.active:
            try:
                park_errors = preparation.park(ctx)
            except (Exception, KeyboardInterrupt) as exc:
                if isinstance(exc, KeyboardInterrupt):
                    cleanup_interrupt = cleanup_interrupt or exc
                park_errors = [f"安全收尾异常：{exc}"]

        devices = reversed(ctx.device_session.unique_devices())
        disconnect_report = run_safety_shutdown(
            disconnect_targets=(DisconnectTarget(str(i), dev) for i, dev in enumerate(devices))
        )
        prior_sd = ctx.state.get("safety_shutdown") or disconnect_report.to_dict()
        all_errors = [*pump_errors, *park_errors, *disconnect_report.errors]
        ctx.state["safety_shutdown"] = {
            **prior_sd,
            "completed": not all_errors,
            "errors": all_errors,
            "pump_errors": pump_errors,
            "action_errors": park_errors,
            "disconnect_errors": list(disconnect_report.disconnect_errors),
        }
        ctx.save()
        if capture_failed is None and cleanup_interrupt is not None:
            raise cleanup_interrupt
        if capture_failed is None and all_errors:
            raise SafetyAbort("安全收尾存在未完成项：" + "；".join(all_errors))

    if capture_failed is not None:
        raise capture_failed

    summary = analyze_study(study_dir.root)
    print(f"完成采集与分析：{study_dir.root}")
    print(f"Y PSD 对照图：{study_dir.results / 'xy_bias_psd.png'}")
    print(f"噪声 vs 偏置图：{study_dir.results / 'xy_bias_noise.png'}")
    print(f"表格：{study_dir.results / 'xy_bias_scan.csv'}、{study_dir.results / 'xy_bias_psd.csv'}")
    return 0


def _read_frames(study_dir: Path, record: dict[str, Any]):
    frames = []
    for label in record.get("xy_labels") or ():
        meta, arr = run_format.read_frame(study_dir, str(label), "xy")
        frames.append((np.asarray(arr["time_s"], float), np.asarray(arr["x_v"], float),
                       np.asarray(arr["y_v"], float), float(meta["rate_sa_s"])))
    if not frames:
        raise FileNotFoundError(f"{record.get('label')} 没有可读的噪声帧")
    return frames


def _smooth(values, window_samples: int):
    """居中移动平均；窗长取 5 kHz 解调镜像周期的整数倍时会把该镜像压掉。"""
    v = np.asarray(values, float)
    n = int(window_samples)
    if n <= 1 or n >= v.size:
        return v
    cumulative = np.cumsum(np.concatenate(([0.0], v)))
    return (cumulative[n:] - cumulative[:-n]) / n


def _spur_window(rate_sa_s: float, carrier_hz: float = 5000.0, cycles: int = 7) -> int:
    """去 5 kHz 解调镜像的移动平均窗：正好覆盖整数个镜像周期（53571.4 Sa/s 时为 75 点）。"""
    return max(1, int(round(cycles * float(rate_sa_s) / float(carrier_hz))))


def _frame_signal_estimates(frames):
    """每帧的中位信号相量与均值相量。

    宽带 Demod 4 输出含约 0.8 V、5 kHz 的解调镜像（输入直流偏置经解调混频）。
    原始样本分布是反正弦形，直接取中位数会被镜像的相位覆盖偏差带偏（实测
    +13.7 mV，而真值约 +0.2 mV）；先用覆盖整数个镜像周期的移动平均把镜像压掉，
    再取中位才是稳健信号估计。均值相量保留作对照。
    """
    median_phasors, mean_phasors = [], []
    for _time_s, x, y, rate in frames:
        window = _spur_window(rate)
        xs, ys = _smooth(x, window), _smooth(y, window)
        median_phasors.append(complex(float(np.median(xs)), float(np.median(ys))))
        mean_phasors.append(complex(float(np.mean(x)), float(np.mean(y))))
    return np.asarray(median_phasors, dtype=complex), np.asarray(mean_phasors, dtype=complex)


def _median_phasor(phasors) -> complex:
    return complex(float(np.median(phasors.real)), float(np.median(phasors.imag)))


def _project_frames(frames, ux: float, uy: float):
    am, pm = [], []
    for time_s, x, y, rate in frames:
        am.append((time_s, x * ux + y * uy, rate))
        pm.append((time_s, -x * uy + y * ux, rate))
    return am, pm


def _fifty_hz_amplitude(frames, f_hz: float = MAINS_HZ) -> tuple[float | None, list[float]]:
    amplitudes = []
    for time_s, values, rate in frames:
        t = np.asarray(time_s, float)
        v = np.asarray(values, float)
        if t.size < 8:
            continue
        basis = np.column_stack((np.ones_like(t), t,
                                 np.sin(2 * np.pi * f_hz * t), np.cos(2 * np.pi * f_hz * t)))
        coef, *_ = np.linalg.lstsq(basis, v, rcond=None)
        amplitudes.append(float(math.hypot(coef[2], coef[3])))
    if not amplitudes:
        return None, []
    return float(np.median(amplitudes)), amplitudes


def _band(freq: np.ndarray, psd: np.ndarray, f_lo: float, f_hi: float) -> dict[str, Any]:
    mask = (freq >= f_lo) & (freq <= f_hi)
    if not mask.any():
        return dict(bins=0, median_v2_per_hz=None, rms_v=None, rms_excl_mains_v=None)
    f_sub, p_sub = freq[mask], psd[mask]
    mains = (np.abs(f_sub - MAINS_HZ) <= 0.75) | (np.abs(f_sub - 2 * MAINS_HZ) <= 0.75)
    rms = float(math.sqrt(max(0.0, nb._trapz(p_sub, f_sub)))) if f_sub.size >= 2 else 0.0
    keep = ~mains
    rms_excl = (float(math.sqrt(max(0.0, nb._trapz(p_sub[keep], f_sub[keep]))))
                if keep.sum() >= 2 else None)
    return dict(
        bins=int(f_sub.size),
        median_v2_per_hz=float(np.median(p_sub)),
        rms_v=rms,
        rms_excl_mains_v=rms_excl,
    )


def _spectrum(frames, segment_s: float):
    freq, psd, details = analysis_steps.welch_segmented(frames, segment_s)
    return freq, psd, details


def _median_spectrum(frames, segment_s: float):
    """逐帧算 Welch PSD 后按频率点取中位；单帧大瞬态不会把整段 PSD 抬起来。"""
    frequency = None
    stacked = []
    first_details: dict[str, Any] = {}
    for frame in frames:
        freq, psd, details = analysis_steps.welch_segmented([frame], segment_s)
        if frequency is None:
            frequency, first_details = freq, details
        elif freq.shape != frequency.shape or not np.allclose(freq, frequency, rtol=1e-9, atol=1e-9):
            raise ValueError("各噪声帧的 Welch 频率网格不一致")
        stacked.append(np.asarray(psd, float))
    combined = dict(first_details, aggregation="median_across_frames", frames=len(stacked))
    return frequency, np.median(np.vstack(stacked), axis=0), combined


def _metrics(freq: np.ndarray, psd: np.ndarray, mean_abs_v: float) -> dict[str, Any]:
    bands = {"3_10_hz": (3.0, 10.0), "10_50_hz": (10.0, 50.0), "50_100_hz": (50.0, 100.0),
             "10_100_hz": (10.0, 100.0), "100_203_hz": (100.0, 203.0), "203_500_hz": (203.0, 500.0)}
    out: dict[str, Any] = {}
    for name, (f_lo, f_hi) in bands.items():
        band = _band(freq, psd, f_lo, f_hi)
        usable = band["rms_excl_mains_v"]
        band["fraction_of_signal"] = (usable / mean_abs_v) if (usable is not None and mean_abs_v > 0) else None
        band["rms_mv"] = (band["rms_v"] * 1e3) if band["rms_v"] is not None else None
        band["rms_excl_mains_mv"] = (usable * 1e3) if usable is not None else None
        band["median_asd_uv_per_rt_hz"] = (math.sqrt(max(band["median_v2_per_hz"], 0.0)) * 1e6
                                           if band["median_v2_per_hz"] is not None else None)
        out[name] = band
    return out


def analyze_study(study_dir: Path) -> dict[str, Any]:
    study_dir = Path(study_dir).resolve()
    config = run_format.read_config(study_dir / "study_config.yaml")
    scan = config.get("xy_bias_scan") or {}
    records = scan.get("conditions") or {}
    order = scan.get("order") or list(records)
    segment_s = float(scan.get("segment_duration_s") or SEGMENT_DURATION_S)
    cal = config.get("calibration") or {}
    dyn = config.get("dynamic_lockin") or {}

    rows: dict[str, dict[str, Any]] = {}
    spectra: dict[str, dict[str, Any]] = {}
    for label in order:
        record = records.get(label)
        if not record:
            continue
        frames = _read_frames(study_dir, record)
        median_phasors, mean_phasors = _frame_signal_estimates(frames)
        phasor = _median_phasor(median_phasors)
        mean_phasor = _median_phasor(mean_phasors)
        mean_abs = abs(phasor)
        if mean_abs > 0:
            ux, uy = phasor.real / mean_abs, phasor.imag / mean_abs
        else:
            ux, uy = 1.0, 0.0
        am_frames, pm_frames = _project_frames(frames, ux, uy)
        y_frames = [(t, y, rate) for t, _x, y, rate in frames]
        f_am, p_am, _ = _median_spectrum(am_frames, segment_s)
        f_pm, p_pm, _ = _median_spectrum(pm_frames, segment_s)
        f_y, p_y, _ = _median_spectrum(y_frames, segment_s)
        _, p_am_mean, _ = _spectrum(am_frames, segment_s)
        _, p_pm_mean, _ = _spectrum(pm_frames, segment_s)
        _, p_y_mean, _ = _spectrum(y_frames, segment_s)
        amp50_am, per_seg_am = _fifty_hz_amplitude(am_frames)
        amp50_pm, _ = _fifty_hz_amplitude(pm_frames)
        am_metrics = _metrics(f_am, p_am, mean_abs)
        pm_metrics = _metrics(f_pm, p_pm, mean_abs)
        am_mean_metrics = _metrics(f_am, p_am_mean, mean_abs)
        pm_mean_metrics = _metrics(f_pm, p_pm_mean, mean_abs)
        rows[label] = dict(
            label=label,
            group=record.get("group"),
            x_bias_mv=float(record["x_bias_mv"]),
            y_bias_mv=float(record["y_bias_mv"]),
            signal_x_mv=float(phasor.real * 1e3),
            signal_y_mv=float(phasor.imag * 1e3),
            signal_mv=float(mean_abs * 1e3),
            mean_signal_mv=float(abs(mean_phasor) * 1e3),
            phasor_angle_deg=float(math.degrees(math.atan2(phasor.imag, phasor.real))),
            mean_phasor_angle_deg=float(math.degrees(math.atan2(mean_phasor.imag, mean_phasor.real))),
            xy_labels=list(record.get("xy_labels") or ()),
            am=am_metrics,
            pm=pm_metrics,
            y=_metrics(f_y, p_y, mean_abs),
            am_mean_psd_10_100_rms_excl_mains_mv=am_mean_metrics["10_100_hz"]["rms_excl_mains_mv"],
            pm_mean_psd_10_100_rms_excl_mains_mv=pm_mean_metrics["10_100_hz"]["rms_excl_mains_mv"],
            mains_50hz_am_mv=(amp50_am * 1e3) if amp50_am is not None else None,
            mains_50hz_pm_mv=(amp50_pm * 1e3) if amp50_pm is not None else None,
            mains_50hz_am_per_segment_mv=[value * 1e3 for value in per_seg_am],
        )
        spectra[label] = dict(freq=f_am, am=p_am, pm=p_pm, y=p_y, y_mean=p_y_mean)

    baseline = rows.get("baseline")
    if baseline is not None:
        angle0 = baseline["phasor_angle_deg"]
        for row in rows.values():
            row["phasor_rotation_rel_baseline_deg"] = (
                float(((row["phasor_angle_deg"] - angle0 + 180.0) % 360.0) - 180.0))

    results_dir = study_dir / "results"
    results_dir.mkdir(parents=True, exist_ok=True)
    csv_path = results_dir / "xy_bias_scan.csv"
    header = ["label", "group", "x_bias_mv", "y_bias_mv", "signal_mv", "mean_signal_mv",
              "phasor_angle_deg", "mean_phasor_angle_deg", "phasor_rotation_rel_baseline_deg",
              "am_10_100_median_v2_per_hz", "am_10_100_rms_excl_mains_mv", "am_10_100_fraction",
              "am_10_100_rms_excl_mains_mean_psd_mv",
              "am_10_50_median_v2_per_hz", "am_50_100_median_v2_per_hz",
              "pm_10_100_median_v2_per_hz", "pm_10_100_rms_excl_mains_mv", "pm_10_100_fraction",
              "pm_10_100_rms_excl_mains_mean_psd_mv",
              "y_10_100_median_v2_per_hz", "y_10_100_rms_excl_mains_mv",
              "am_3_10_median_v2_per_hz", "am_100_203_median_v2_per_hz",
              "mains_50hz_am_mv", "mains_50hz_pm_mv"]
    with csv_path.open("w", encoding="utf-8", newline="") as stream:
        writer = csv.writer(stream)
        writer.writerow(header)
        for label in order:
            row = rows.get(label)
            if not row:
                continue
            am, pm = row["am"], row["pm"]
            writer.writerow([
                label, row["group"], f"{row['x_bias_mv']:g}", f"{row['y_bias_mv']:g}",
                f"{row['signal_mv']:.6g}", f"{row['mean_signal_mv']:.6g}",
                f"{row['phasor_angle_deg']:.4f}", f"{row['mean_phasor_angle_deg']:.4f}",
                f"{row.get('phasor_rotation_rel_baseline_deg', 0.0):.4f}",
                _fmt(am["10_100_hz"]["median_v2_per_hz"]), _fmt(am["10_100_hz"]["rms_excl_mains_mv"]),
                _fmt(am["10_100_hz"]["fraction_of_signal"]),
                _fmt(row["am_mean_psd_10_100_rms_excl_mains_mv"]),
                _fmt(am["10_50_hz"]["median_v2_per_hz"]), _fmt(am["50_100_hz"]["median_v2_per_hz"]),
                _fmt(pm["10_100_hz"]["median_v2_per_hz"]), _fmt(pm["10_100_hz"]["rms_excl_mains_mv"]),
                _fmt(pm["10_100_hz"]["fraction_of_signal"]),
                _fmt(row["pm_mean_psd_10_100_rms_excl_mains_mv"]),
                _fmt(row["y"]["10_100_hz"]["median_v2_per_hz"]), _fmt(row["y"]["10_100_hz"]["rms_excl_mains_mv"]),
                _fmt(am["3_10_hz"]["median_v2_per_hz"]), _fmt(am["100_203_hz"]["median_v2_per_hz"]),
                _fmt(row["mains_50hz_am_mv"]), _fmt(row["mains_50hz_pm_mv"]),
            ])

    psd_csv_path = results_dir / "xy_bias_psd.csv"
    psd_labels = [label for label in order if label in rows]
    psd_freq_full = np.asarray(spectra[psd_labels[0]]["freq"], float)
    psd_keep = psd_freq_full <= PSD_TABLE_MAX_HZ
    psd_freq = psd_freq_full[psd_keep]
    psd_header = (["frequency_hz"]
                  + [f"psd_y_{label}_median_v2_per_hz" for label in psd_labels]
                  + [f"psd_y_{label}_mean_v2_per_hz" for label in psd_labels])
    with psd_csv_path.open("w", encoding="utf-8", newline="") as stream:
        writer = csv.writer(stream)
        writer.writerow(psd_header)
        for value, index in zip(psd_freq, np.flatnonzero(psd_keep)):
            row = [f"{float(value):.10g}"]
            row.extend(f"{float(spectra[label]['y'][index]):.10e}" for label in psd_labels)
            row.extend(f"{float(spectra[label]['y_mean'][index]):.10e}" for label in psd_labels)
            writer.writerow(row)

    summary = dict(
        study_dir=str(study_dir),
        condition_count=len(rows),
        segment_duration_s=segment_s,
        segments_per_condition=scan.get("segments_per_condition"),
        temp_switch_on_lag_s=scan.get("temp_switch_on_lag_s"),
        calibration=dict(k0_v_per_rad=cal.get("k0_v_per_rad"),
                         refined_carrier_center_deg=cal.get("carrier_center_deg"),
                         lockin_phase_deg=cal.get("lockin_phase_deg")),
        dynamic_lockin=dict(rate_sa_s=dyn.get("actual_rate_Sa_s"),
                            time_constant_s=dyn.get("time_constant_s")),
        note=("Y 通道 PSD 的对照口径与六态噪声一致：逐帧 Welch 后按频率点取中位（单帧瞬态不会"
              "把整条谱抬起来），原按段平均的谱在 xy_bias_psd.csv 里以 *_mean_v2_per_hz 同时给出。"
              "信号相量与投影方向取中位信号（先按整数个 5 kHz 解调镜像周期做移动平均，再逐帧取中位"
              "并跨帧取中位）；AM = 沿信号投影（幅度噪声），PM = 垂直方向（相位噪声）；"
              "10–100 Hz 的 RMS 已剔除 50/100 Hz 附近 ±0.75 Hz 的工频 bin。"),
        outputs=dict(
            psd_figure="results/xy_bias_psd.png",
            psd_table="results/xy_bias_psd.csv",
            metrics_table="results/xy_bias_scan.csv",
            metrics_figure="results/xy_bias_noise.png",
            spectra_figure="results/xy_bias_spectra.png",
            psd_split_figure="results/xy_bias_psd_split.png",
            phasor_figure="results/xy_bias_phasor.png",
        ),
        rows=rows,
    )
    summary_path = results_dir / "xy_bias_scan_summary.json"
    summary_path.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    _write_figures(study_dir, rows, spectra, results_dir)
    _write_psd_figure(study_dir, rows, spectra, results_dir)
    _write_split_spectra_figure(study_dir, rows, results_dir, segment_s=min(0.5, segment_s))
    _write_phasor_figure(rows, results_dir)
    _write_study_readme(study_dir, summary, csv_path=csv_path, summary_path=summary_path)
    return summary


def _fmt(value) -> str:
    if value is None:
        return ""
    return f"{float(value):.6g}"

def _write_alignment_figures(study_dir: Path, results_dir: Path) -> tuple[Path, Path]:
    config = run_format.read_config(study_dir / "study_config.yaml") or {}
    cal = config.get("calibration") or {}
    coarse = analysis_steps.coarse_plot_data(study_dir, config)
    local = analysis_steps.local_plot_data(study_dir, config, cal)
    a03_png = results_dir / "a03_phase_response.png"
    a04_png = results_dir / "a04_local_calibration.png"
    with plot_style_context("paper"):
        analysis_steps.coarse_figure(coarse).savefig(a03_png, dpi=240)
        analysis_steps.local_figure(local).savefig(a04_png, dpi=240)
    return a03_png, a04_png


def _write_figures(study_dir: Path, rows: dict[str, dict[str, Any]], spectra: dict[str, dict[str, Any]],
                   results_dir: Path) -> None:
    def _sweep(group: str, axis: str) -> list[tuple[float, dict[str, Any]]]:
        points = [(float(row[axis]), row) for row in rows.values() if row["group"] == group]
        points.sort(key=lambda item: item[0])
        return points

    def _add_baseline(points: list[tuple[float, dict[str, Any]]]) -> list[tuple[float, dict[str, Any]]]:
        baseline = rows.get("baseline")
        if baseline is None:
            return points
        return sorted([*points, (0.0, baseline)], key=lambda item: item[0])

    x_sweep = _add_baseline(_sweep("x_sweep", "x_bias_mv"))
    y_sweep = _add_baseline(_sweep("y_sweep", "y_bias_mv"))

    def _values(points, path: tuple[str, ...]) -> list[float]:
        out = []
        for _bias, row in points:
            value = row
            for key in path:
                value = value.get(key) if isinstance(value, dict) else None
            out.append(float(value) if value is not None else float("nan"))
        return out

    png_path = results_dir / "xy_bias_noise.png"
    with plot_style_context("paper"):
        fig, ((ax_am, ax_pm), (ax_frac, ax_50)) = new_figure(figsize=(7.8, 6.6), nrows=2, ncols=2,
                                                             constrained_layout=True)
        styles = (("X bias sweep (Y = 0)", COLOR_OPTIMAL, "o"), ("Y bias sweep (X = 0)", COLOR_ORANGE, "s"))
        for ax, field, title in (
            (ax_am, ("am", "10_100_hz", "rms_excl_mains_mv"), "AM noise 10-100 Hz"),
            (ax_pm, ("pm", "10_100_hz", "rms_excl_mains_mv"), "PM noise 10-100 Hz"),
        ):
            for points, (label, color, marker) in zip((x_sweep, y_sweep), styles):
                bias = [b for b, _ in points]
                ax.plot(bias, _values(points, field), marker + "-", color=color, lw=1.2, ms=4.5, label=label)
            ax.set(xlabel="Static bias (mV)", ylabel="Integrated RMS 10-100 Hz (mV)", title=title)
            ax.grid(alpha=0.22)
            ax.legend(fontsize=6.6)
        for points, (label, color, marker) in zip((x_sweep, y_sweep), styles):
            bias = [b for b, _ in points]
            ax_frac.plot(bias, [v * 100.0 for v in _values(points, ("am", "10_100_hz", "fraction_of_signal"))],
                         marker + "-", color=color, lw=1.2, ms=4.5, label=label + " (AM)")
            ax_frac.plot(bias, [v * 100.0 for v in _values(points, ("pm", "10_100_hz", "fraction_of_signal"))],
                         marker + "--", color=color, lw=0.9, ms=3.5, alpha=0.6)
        ax_frac.set(xlabel="Static bias (mV)", ylabel="Fractional noise in band (%)",
                    title="Fractional AM (solid) / PM (dashed)")
        ax_frac.grid(alpha=0.22)
        ax_frac.legend(fontsize=6.6)
        for points, (label, color, marker) in zip((x_sweep, y_sweep), styles):
            bias = [b for b, _ in points]
            ax_50.plot(bias, _values(points, ("mains_50hz_am_mv",)),
                       marker + "-", color=color, lw=1.2, ms=4.5, label=label + " (AM)")
        ax_50.set(xlabel="Static bias (mV)", ylabel="50 Hz coherent amplitude (mV)",
                  title="50 Hz amplitude vs bias")
        ax_50.grid(alpha=0.22)
        ax_50.legend(fontsize=6.6)
        cal = (run_format.read_config(study_dir / "study_config.yaml") or {}).get("calibration") or {}
        fig.suptitle(
            f"{study_dir.name}: XY static-bias scan at the aligned all-ON working point | "
            f"K0={cal.get('k0_v_per_rad')} V/rad, phi={cal.get('carrier_center_deg')} deg",
            fontsize=8.6,
        )
        fig.savefig(png_path, dpi=240)

    spectra_png = results_dir / "xy_bias_spectra.png"
    selected = [("baseline", COLOR_GRAY, "-"), ("x_m50", COLOR_OPTIMAL, "-"), ("x_p50", COLOR_GREEN, "-"),
                ("y_m50", COLOR_ORANGE, "-"), ("y_p50", COLOR_PURPLE, "-")]
    with plot_style_context("paper"):
        fig, (ax_am, ax_pm) = new_figure(figsize=(7.8, 4.4), nrows=1, ncols=2, constrained_layout=True)
        for ax, key, title in ((ax_am, "am", "AM (signal-direction) PSD"),
                               (ax_pm, "pm", "PM (orthogonal) PSD")):
            for label, color, ls in selected:
                item = spectra.get(label)
                if not item:
                    continue
                freq = np.asarray(item["freq"], float)
                psd = np.asarray(item[key], float)
                mask = (freq >= 1.0) & (freq <= 300.0) & (psd > 0)
                ax.loglog(freq[mask], psd[mask], ls, color=color, lw=0.9, alpha=0.9, label=label)
            ax.axvspan(10.0, 100.0, color="#DDDDDD", alpha=0.35, lw=0)
            ax.set(xlabel="Frequency (Hz)", ylabel="PSD (V$^2$/Hz)", title=title)
            ax.grid(True, which="both", alpha=0.2)
            ax.legend(fontsize=6.4, ncol=2)
        fig.suptitle(f"{study_dir.name}: projected spectra at selected static biases (1-300 Hz)", fontsize=8.6)
        fig.savefig(spectra_png, dpi=240)

    _write_alignment_figures(study_dir, results_dir)


def _write_psd_figure(study_dir: Path, rows: dict[str, dict[str, Any]],
                      spectra: dict[str, dict[str, Any]], results_dir: Path) -> None:
    """按六态噪声的样式画每个偏置条件的解调 Y PSD（逐帧中位），便于直接比较。"""
    import matplotlib.pyplot as plt

    order = [label for label in rows]
    baseline = "baseline" if "baseline" in rows else None
    x_sweep = [label for label in order if rows[label]["group"] == "x_sweep"]
    y_sweep = [label for label in order if rows[label]["group"] == "y_sweep"]
    corners = [label for label in order if rows[label]["group"] == "corners"]
    repeats = [label for label in order if label == "baseline_repeat"]
    x_sweep.sort(key=lambda label: rows[label]["x_bias_mv"])
    y_sweep.sort(key=lambda label: rows[label]["y_bias_mv"])
    blues = plt.get_cmap("Blues")(np.linspace(0.45, 0.95, max(1, len(x_sweep))))
    oranges = plt.get_cmap("Oranges")(np.linspace(0.45, 0.95, max(1, len(y_sweep))))
    corner_colors = [COLOR_GREEN, COLOR_PURPLE, COLOR_BROWN, COLOR_GRAY]

    def _plot(ax, labels: list[str], colors: list, f_max: float, *,
              marker_styles: list[str] | None = None) -> None:
        mask = np.asarray(spectra[order[0]]["freq"], float) <= f_max
        for index, label in enumerate(labels):
            freq = np.asarray(spectra[label]["freq"], float)[mask]
            psd = np.asarray(spectra[label]["y"], float)[mask]
            positive = psd > 0
            if not positive.any():
                continue
            style = marker_styles[index] if marker_styles else "-"
            ax.loglog(freq[positive], psd[positive], style, color=colors[index],
                      lw=1.05 if style == "-" else 1.2, label=_condition_label(rows[label]))

    def _shade(ax) -> None:
        ax.axvspan(10.0, 100.0, color="#DDDDDD", alpha=0.45, lw=0)
        ax.grid(True, which="both", alpha=0.2)

    fig, (ax_main, ax_corner, ax_wide) = new_figure(figsize=(7.8, 8.2), nrows=3, ncols=1,
                                                    constrained_layout=True)
    _plot(ax_main, ([*([baseline] if baseline else [])] + x_sweep + y_sweep),
          [COLOR_GRAY] + list(blues) + list(oranges), 300.0)
    _shade(ax_main)
    ax_main.set(xlim=(1.0, 300.0), xlabel="Frequency (Hz)", ylabel="Demod 4 Y PSD (V$^2$/Hz)",
                title="X/Y bias sweeps (1-300 Hz)")
    style_legend(ax_main, loc="upper right", fontsize=5.6, ncol=2, framealpha=0.92)

    corner_labels = ([*([baseline] if baseline else [])] + corners + repeats)
    _plot(ax_corner, corner_labels,
          [COLOR_GRAY] + corner_colors[:len(corners)] + [COLOR_GRAY], 300.0,
          marker_styles=["-"] + ["--"] * len(corners) + [":"])
    _shade(ax_corner)
    ax_corner.set(xlim=(1.0, 300.0), xlabel="Frequency (Hz)", ylabel="Demod 4 Y PSD (V$^2$/Hz)",
                  title="Corners and baseline repeat (1-300 Hz)")
    style_legend(ax_corner, loc="upper right", fontsize=5.8, ncol=2, framealpha=0.92)

    all_labels = order
    all_colors = []
    for label in all_labels:
        group = rows[label]["group"]
        if group == "x_sweep":
            all_colors.append(blues[x_sweep.index(label)])
        elif group == "y_sweep":
            all_colors.append(oranges[y_sweep.index(label)])
        elif group == "corners":
            all_colors.append(corner_colors[corners.index(label) % len(corner_colors)])
        else:
            all_colors.append(COLOR_GRAY)
    _plot(ax_wide, all_labels, all_colors, 1000.0)
    _shade(ax_wide)
    ax_wide.set(xlim=(1.0, 1000.0), xlabel="Frequency (Hz)", ylabel="Demod 4 Y PSD (V$^2$/Hz)",
                title="All conditions (1-1000 Hz; known 5 kHz demod image excluded)")

    cal = (run_format.read_config(study_dir / "study_config.yaml") or {}).get("calibration") or {}
    k0 = cal.get("k0_v_per_rad")
    k0_txt = f"K0={float(k0):.4g} V/rad" if isinstance(k0, (int, float)) else "K0=N/A"
    fig.suptitle(
        f"{study_dir.name}: Demod 4 Y PSD per static-bias condition (median across segments)\n"
        f"{k0_txt}, phi={cal.get('carrier_center_deg')} deg; 5 kHz demod image outside plot ranges",
        fontsize=8.4,
    )
    fig.savefig(results_dir / "xy_bias_psd.png", dpi=240)


def _condition_label(row: dict[str, Any]) -> str:
    x_mv, y_mv = float(row["x_bias_mv"]), float(row["y_bias_mv"])
    if row["label"] == "baseline":
        return "baseline (0,0)"
    if row["label"] == "baseline_repeat":
        return "baseline repeat"
    if row["group"] == "x_sweep":
        return f"X {x_mv:+g}, Y 0"
    if row["group"] == "y_sweep":
        return f"X 0, Y {y_mv:+g}"
    return f"XY ({x_mv:+g},{y_mv:+g})"


def _split_spectra_data(rows: dict[str, dict[str, Any]]):
    """按扫描轴分组：X 组（Y=0）与 Y 组（X=0），各组按偏置排序。"""
    x_labels = [label for label in rows if rows[label]["group"] == "x_sweep"]
    y_labels = [label for label in rows if rows[label]["group"] == "y_sweep"]
    x_labels.sort(key=lambda label: float(rows[label]["x_bias_mv"]))
    y_labels.sort(key=lambda label: float(rows[label]["y_bias_mv"]))
    return x_labels, y_labels


def _write_split_spectra_figure(study_dir: Path, rows: dict[str, dict[str, Any]],
                                results_dir: Path, segment_s: float = 0.5) -> None:
    """把 X 偏置各条件画在一起、Y 偏置各条件画在一起（原始 Y 通道 PSD，1–300 与 1–1000 Hz）。

    段长 4×2 s 时用 2 s Welch 只有 4 次平均、谱太毛；这里改用 0.5 s 分段（每帧 4 段、
    共 16 次平均）再跨帧取中位，形状稳定且 50 Hz 落在 2 Hz 频点上。
    """
    import matplotlib.pyplot as plt

    x_labels, y_labels = _split_spectra_data(rows)
    psd_cache: dict[str, tuple[np.ndarray, np.ndarray]] = {}

    def _psd(label: str) -> tuple[np.ndarray, np.ndarray]:
        if label not in psd_cache:
            frames = _read_frames(study_dir, {"xy_labels": list(rows[label]["xy_labels"])})
            y_frames = [(time_s, y_v, rate_sa_s) for time_s, _x_v, y_v, rate_sa_s in frames]
            freq, psd, _ = _median_spectrum(y_frames, float(segment_s))
            psd_cache[label] = (np.asarray(freq, float), np.asarray(psd, float))
        return psd_cache[label]
    baseline = "baseline" if "baseline" in rows else None
    blues = plt.get_cmap("Blues")(np.linspace(0.40, 0.95, max(1, len(x_labels))))
    oranges = plt.get_cmap("Oranges")(np.linspace(0.40, 0.95, max(1, len(y_labels))))
    colors = {label: color for label, color in zip(x_labels, blues)}
    colors.update({label: color for label, color in zip(y_labels, oranges)})

    def _draw(axis, labels: list[str], f_max: float) -> None:
        plotted = []
        if baseline is not None:
            plotted.append((baseline, "#333333", 1.6))
        plotted.extend((label, colors[label], 1.05) for label in labels)
        for label, color, lw in plotted:
            freq, psd = _psd(label)
            keep = (freq <= f_max) & (psd > 0)
            axis.loglog(freq[keep], psd[keep], "-", color=color, lw=lw,
                        label=_condition_label(rows[label]))
        axis.axvspan(10.0, 100.0, color="#DDDDDD", alpha=0.45, lw=0)
        axis.grid(True, which="both", alpha=0.2)
        axis.set(xlim=(1.0, f_max), xlabel="Frequency (Hz)",
                 ylabel="Demod 4 Y PSD (V$^2$/Hz)")

    fig, axes = new_figure(figsize=(7.8, 8.2), nrows=2, ncols=2, constrained_layout=True)
    _draw(axes[0][0], x_labels, 300.0)
    axes[0][0].set(title="X bias (Y = 0), 1-300 Hz")
    style_legend(axes[0][0], loc="upper right", fontsize=6.0, ncol=1, framealpha=0.92)
    _draw(axes[0][1], y_labels, 300.0)
    axes[0][1].set(title="Y bias (X = 0), 1-300 Hz")
    style_legend(axes[0][1], loc="upper right", fontsize=6.0, ncol=1, framealpha=0.92)
    _draw(axes[1][0], x_labels, 1000.0)
    axes[1][0].set(title="X bias (Y = 0), 1-1000 Hz")
    _draw(axes[1][1], y_labels, 1000.0)
    axes[1][1].set(title="Y bias (X = 0), 1-1000 Hz")
    fig.suptitle("XY static-bias noise spectra (Welch 0.5 s, 16 averages, median across 4 frames): "
                 "X conditions together (blue) and Y conditions together (orange); gray = baseline (0,0)",
                 fontsize=8.2)
    fig.savefig(results_dir / "xy_bias_psd_split.png", dpi=240)


def _write_phasor_figure(rows: dict[str, dict[str, Any]], results_dir: Path) -> None:
    """中位信号相量（Demod 4 X/Y）随偏置的轨迹，用来核对“信号”到底变的是幅度还是相位。"""
    import matplotlib.pyplot as plt

    x_labels, y_labels = _split_spectra_data(rows)
    fig, axis = new_figure(figsize=(6.0, 5.2))
    marker_groups = ([(label, "x", COLOR_OPTIMAL) for label in x_labels]
                     + [(label, "y", COLOR_ORANGE) for label in y_labels]
                     + ([(label, "corner", COLOR_PURPLE) for label in rows if rows[label]["group"] == "corners"]))
    for label, group, color in marker_groups:
        row = rows[label]
        sx, sy = float(row["signal_x_mv"]), float(row["signal_y_mv"])
        axis.plot([0.0, sx], [0.0, sy], "-", color=color, lw=0.8, alpha=0.6)
        axis.plot([sx], [sy], "o" if group == "x" else "s", color=color, ms=5.0)
        axis.annotate(label, (sx, sy), fontsize=5.6, xytext=(3, 2), textcoords="offset points")
    if "baseline" in rows:
        base = rows["baseline"]
        axis.plot([0.0, float(base["signal_x_mv"])], [0.0, float(base["signal_y_mv"])],
                  "-", color="#333333", lw=1.4)
        axis.plot([float(base["signal_x_mv"])], [float(base["signal_y_mv"])], "o", color="#333333", ms=6)
    axis.axhline(0.0, color="#999999", lw=0.7)
    axis.axvline(0.0, color="#999999", lw=0.7)
    axis.grid(alpha=0.22)
    axis.set(xlabel="Demod 4 X median phasor (mV)", ylabel="Demod 4 Y median phasor (mV)",
             title="Median signal phasor vs static XY bias (circle = X sweep, square = Y sweep, diamond = corner)")
    axis.set_aspect("equal", adjustable="datalim")
    fig.savefig(results_dir / "xy_bias_phasor.png", dpi=240)


def _write_study_readme(study_dir: Path, summary: dict[str, Any], *, csv_path: Path, summary_path: Path) -> None:
    rows = summary["rows"]
    order = [label for label in (run_format.read_config(study_dir / "study_config.yaml") or {})
             .get("xy_bias_scan", {}).get("order", []) if label in rows]
    lines = [
        f"# {study_dir.name}: XY 静态偏置扫描（全开工作点 10–100 Hz 噪声）",
        "",
        "- 脚本：`scripts/rf_phase_sensitivity/20261130_xy_bias_noise_scan/scan.py`",
        f"- 工作点：全开态（Pump ON + Y 射频 ON + Z 脉冲控制 ON），"
        f"`K0 = {summary['calibration']['k0_v_per_rad']}` V/rad，"
        f"`phi = {summary['calibration']['refined_carrier_center_deg']}`°",
        f"- 分段：每条件 `{summary['segments_per_condition']}` 段 × "
        f"`{summary['segment_duration_s']}` s，段间恢复温控 `{summary['temp_switch_on_lag_s']}` s",
        "- 口径：信号与投影方向取中位信号（先消 5 kHz 解调镜像再取中位）；PSD 逐帧取中位；"
        "AM = 沿信号投影、PM = 垂直方向；10–100 Hz RMS 已剔除 50/100 Hz 工频 bin。",
        "",
        "| 条件 | X (mV) | Y (mV) | 中位信号 (mV) | 相位 (°) | AM 10–100 Hz RMS (mV) | AM 占比 (%) | PM 10–100 Hz RMS (mV) | 50 Hz AM (mV) |",
        "| --- | --- | --- | --- | --- | --- | --- | --- | --- |",
    ]
    for label in order:
        row = rows[label]
        am = row["am"]["10_100_hz"]
        pm = row["pm"]["10_100_hz"]
        frac = am.get("fraction_of_signal")
        lines.append(
            f"| `{label}` | {row['x_bias_mv']:+g} | {row['y_bias_mv']:+g} | {row['signal_mv']:.4g} | "
            f"{row['phasor_angle_deg']:.2f} | {_fmt(am.get('rms_excl_mains_mv'))} | "
            f"{(frac * 100.0):.3f} | {_fmt(pm.get('rms_excl_mains_mv'))} | {_fmt(row.get('mains_50hz_am_mv'))} |"
            if frac is not None else
            f"| `{label}` | {row['x_bias_mv']:+g} | {row['y_bias_mv']:+g} | {row['signal_mv']:.4g} | "
            f"{row['phasor_angle_deg']:.2f} | {_fmt(am.get('rms_excl_mains_mv'))} | N/A | "
            f"{_fmt(pm.get('rms_excl_mains_mv'))} | {_fmt(row.get('mains_50hz_am_mv'))} |"
        )
    lines.extend((
        "",
        "- 产物：",
        "  - 各条件解调 Y PSD（逐帧中位，六态样式）：`results/xy_bias_psd.png`",
        "  - 噪声 vs 偏置：`results/xy_bias_noise.png`",
        "  - 投影谱：`results/xy_bias_spectra.png`",
        "  - A03/A04 对齐图：`results/a03_phase_response.png`、`results/a04_local_calibration.png`",
        "  - Y PSD 表（1–1000 Hz，median 与 mean 两套列）：`results/xy_bias_psd.csv`",
        f"  - 数据：`{csv_path.relative_to(study_dir).as_posix()}`、"
        f"`{summary_path.relative_to(study_dir).as_posix()}`",
    ))
    (study_dir / "README.md").write_text("\n".join(lines) + "\n", encoding="utf-8")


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
