"""标准 Mx 与 Mx 正弦控制场实验共用的 XY 帧采集编排。

两个实验的每帧顺序一致：确认锁相配置未变 → 关温控 → SYSTEM_SETTLE_S 稳定 → DAQ 采到
内存 → 恢复温控（5 V DC + ON）→ 等恢复滞后 → 写盘。帧体检由调用方传入的 quality 回调
完成，本模块只负责时序、温控窗口、稳定等待与内存数据交接，不导入任何具体实验包。

调用方通过回调提供实验绑定：save_frame 写帧并登记路径，write_temperature 写温控开关，
wait 等秒，readback 回读锁相配置，read_daq 采一帧同步 X/Y，quality 做帧体检。
"""
from __future__ import annotations

import math
import time

import numpy as np
from lockin_amplifier import DAQConfig, daq

from ...experiment_runtime import check_cancelled
from ...steps import DeferredAcquisitionWrites, acquisition_window
from ...steps.coil_drive_chain import SafetyAbort

# 开扫前等原子响应建立：相邻两次直流相量差降到阈值以下再扫，超时带读数继续并记录。
STABLE_TOL_V = 0.1e-3
STABLE_TIMEOUT_S = 180.0
STABLE_POLL_S = 3.0
STABLE_READ_S = 0.2


def lockin_readback(ctx, *, readout_osc_idx: int, dynamic: bool = False,
                    frequency_hz: float | None = None) -> dict:
    """回读参考、滤波与传输，确认原子读出锁定在指定读出振荡器上。

    dynamic 为真时按宽带档核对时间常数，并要求传输率不低于最高调相频率的 10 倍；
    frequency_hz 为显式频点（逐频点切换的实验传入），缺省取参数里的固定载波频率。
    """
    d, p = ctx.devices["hf2"], ctx.params
    base = d.demod_path(p.demod_idx)
    expected_tc = p.demod_dynamic_tc_s if dynamic else p.demod_tc_s
    min_rate = 10 * max(p.pm_frequencies_hz) if dynamic else 0.0
    expected_hz = p.y_rf_freq_hz if frequency_hz is None else float(frequency_hz)
    state = dict(
        phase_deg=float(d.get_double(f"{base}/phaseshift")),
        time_constant_s=float(d.get_double(f"{base}/timeconstant")),
        stream_rate_sa_s=float(d.get_double(f"{base}/rate")),
        order=int(d.get_int(f"{base}/order")),
        oscillator_hz=float(d.get_double(f"{d.osc_path(readout_osc_idx)}/freq")),
    )
    if (not d.get_extclk() or not all(math.isfinite(value) for value in state.values())
            or state["stream_rate_sa_s"] <= 0
            or state["stream_rate_sa_s"] < min_rate
            or not math.isclose(state["oscillator_hz"], expected_hz, rel_tol=1e-6)
            or not math.isclose(state["time_constant_s"], expected_tc, rel_tol=0.01)
            or state["order"] != p.demod_order
            or any(d.get_int(f"{base}/{node}") != value for node, value in
                   (("adcselect", 0), ("oscselect", readout_osc_idx), ("harmonic", 1), ("enable", 1)))):
        raise SafetyAbort(f"MFLI Demod {p.demod_idx + 1} 输入、参考、解调滤波或采样率回读不符：{state}")
    return state


def daq_frame(ctx, duration_s: float, lockin: dict, *, requested_rate: float):
    """连续流采一帧同步 X/Y；短帧、丢样、配置改变或无真实时间戳都拒绝。"""
    rate = lockin["stream_rate_sa_s"]
    d, p = ctx.devices["hf2"], ctx.params
    cols = round(rate * duration_s)
    cfg = DAQConfig(device=d.device_id, duration=duration_s, grid_cols=cols, grid_rows=1, grid_mode=4,
                    signal_paths=["sample.x", "sample.y"])
    results = daq.acquire_data(d, cfg, p.demod_idx, rate, timeout=duration_s + 15.0,
                               requested_rate=requested_rate, cancellation_check=check_cancelled,
                               strict_cleanup=True)
    by_name = {result.signal_name: result for result in results}
    if len(results) != 2 or set(by_name) != {"sample.x", "sample.y"}:
        raise SafetyAbort("DAQ 未返回完整同步 X/Y")
    x, y = by_name["sample.x"], by_name["sample.y"]
    details = x.config_snapshot
    got = details["actual_rate"]
    if (x.config_snapshot != y.config_snapshot or not np.array_equal(x.time, y.time)
            or any(result.record_slices != [(0, cols)] or len(result.values) != cols for result in results)
            or details.get("acquisition_module") != "daq" or details.get("time_source") != "module_timestamp"
            or details.get("unit") != "V" or not math.isclose(got, rate, rel_tol=0.003)):
        raise SafetyAbort("DAQ 短帧、丢样、配置改变或无真实同步时间戳，不把插值波形当作有效记录")
    return dict(rate_sa_s=got, time_source=details["time_source"], lockin=lockin, daq=details), dict(
        time_s=x.time, x_v=x.values, y_v=y.values)


def xy_frame(ctx, label: str, duration_s: float, *, save_frame, write_temperature, wait, quality,
             readback, read_daq, lockin=None, dynamic: bool = False, recovery_wait_s: float | None = None,
             off_settle_s: float | None = None, record_dynamic: bool = False, **record) -> complex:
    """仪器设置在关温控前，缓冲数据仅在开温控后保存；返回该帧直流相量。

    off_settle_s 覆盖关温控后的系统稳定等待（默认取参数 system_settle_s）；
    recovery_wait_s 覆盖恢复温控后的滞后等待（默认按 dynamic 取参数）；
    record_dynamic 为真时帧元数据写入 dynamic 键，否则保持调用方的历史字段不变。
    """
    if off_settle_s is None:
        settle_s = float(ctx.params.system_settle_s)
    else:
        settle_s = float(off_settle_s)
        if not math.isfinite(settle_s) or settle_s < 0:
            raise ValueError("关温控后的稳定等待必须是非负有限秒数")
    before = readback(ctx, dynamic=dynamic)
    if lockin is not None and before != lockin:
        raise SafetyAbort("MFLI 配置发生变化，拒绝并入同轮记录")
    p = ctx.params
    requested_rate = p.demod_dynamic_rate_sa_s if dynamic else p.demod_rate_sa_s
    if recovery_wait_s is None:
        wait_lag_s = p.dynamic_temp_switch_on_lag_s if dynamic else p.temp_switch_on_lag_s
    else:
        wait_lag_s = float(recovery_wait_s)
    temperature_on = True

    def set_enabled(enabled):
        nonlocal temperature_on
        if not enabled:
            temperature_on = False
        write_temperature(ctx, enabled)
        temperature_on = enabled

    def retry_restore():
        if not temperature_on:
            set_enabled(True)

    def write_record(metadata, **arrays):
        path = save_frame(ctx.directory.root, label, "xy", metadata, **arrays)
        ctx.state["data_files"].append(path)

    with DeferredAcquisitionWrites(restore=retry_restore) as pending:
        with acquisition_window(set_enabled, wait, settle_s):
            metadata, arrays = read_daq(ctx, duration_s, before, requested_rate=requested_rate)
            checked = quality(label, arrays["x_v"], arrays["y_v"], metadata["rate_sa_s"])
            extra = dict(quality=checked)
            if record_dynamic:
                extra["dynamic"] = dynamic
            pending.add(write_record, dict(metadata, **extra, **record), **arrays)
        if wait_lag_s > 0:
            wait(wait_lag_s)
        if readback(ctx, dynamic=dynamic) != before:
            raise SafetyAbort("MFLI 采集前后回读不一致；原始记录仅供诊断")
    return complex(np.mean(arrays["x_v"]), np.mean(arrays["y_v"]))


def read_point(ctx, label: str, duration_s: float, lockin: dict, *, frame, source_mode: str,
               dynamic: bool = False, **record) -> complex:
    """采一段 XY 并返回其直流相量；温控窗口、写盘与前后回读一致性由 frame 保证。"""
    return frame(ctx, label, duration_s, lockin=lockin, dynamic=dynamic,
                 command_deg=float(ctx.carrier["command_deg"]) if ctx.carrier else None,
                 source_mode=source_mode, **record)


def _record_settle(ctx, record: dict, state_key: str, collect_key: str | None) -> None:
    """登记稳定等待结果：主状态键保留原语义，collect_key 另追加列表供离线核对。"""
    if state_key:
        ctx.state[state_key] = record
    if collect_key:
        ctx.state.setdefault(collect_key, []).append(dict(record))
    ctx.save()


def wait_for_stable(ctx, phase_deg: float, lockin: dict, *, read_point, set_phase, wait,
                    label_prefix: str, frequency_index: int | None = None,
                    state_key: str = "settle", collect_key: str | None = None) -> dict:
    """等原子响应建立：相邻两次直流相量差小于阈值才开扫；超时也继续，但记进状态。

    frequency_index 非空时帧标签追加频点编号并在记录里保留频点号；state_key 为空字符串时
    只写收集列表。两个实验的帧标签、记录键与超时提示由调用方按原有约定传入。
    """
    set_phase(ctx, phase_deg)
    history: list[complex] = []
    started = time.monotonic()
    index = 0
    while True:
        label = (f"{label_prefix}_{index:02d}" if frequency_index is None
                 else f"{label_prefix}_{frequency_index:02d}_{index:02d}")
        mean = read_point(ctx, label, STABLE_READ_S, lockin)
        history.append(mean)
        elapsed = time.monotonic() - started
        delta = abs(history[-1] - history[-2]) if len(history) > 1 else float("nan")
        record = {}
        if frequency_index is not None:
            record["frequency_index"] = int(frequency_index)
        record.update(stable=False, waited_s=elapsed, reads=len(history), last_delta_v=float(delta),
                      phasors=[[float(z.real), float(z.imag)] for z in history])
        if len(history) > 1 and delta <= STABLE_TOL_V:
            record["stable"] = True
            _record_settle(ctx, record, state_key, collect_key)
            return record
        if elapsed >= STABLE_TIMEOUT_S:
            _record_settle(ctx, record, state_key, collect_key)
            if frequency_index is None:
                print(f"  [警告] 稳定等待超时（{elapsed:.1f} s），按当前读数继续", flush=True)
            else:
                print(f"  [警告] 第 {frequency_index + 1} 个频点稳定等待超时（{elapsed:.1f} s），"
                      "按当前读数继续", flush=True)
            return record
        index += 1
        wait(STABLE_POLL_S)
