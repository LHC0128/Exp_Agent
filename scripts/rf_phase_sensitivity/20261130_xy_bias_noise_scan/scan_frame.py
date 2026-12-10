"""scan 的阶段子模块：解调帧/功率谱的稳健中位统计（拆分自 scan.py）。"""
from __future__ import annotations
import math
from pathlib import Path
from typing import Any
import numpy as np
from lab_workflows.experiment_modules.rf_phase_sensitivity import analysis_steps, run_format
import noise_breakdown_6states as nb
from scan_common import MAINS_HZ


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
