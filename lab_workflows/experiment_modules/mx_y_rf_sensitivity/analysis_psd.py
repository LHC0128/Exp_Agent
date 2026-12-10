"""平均 Welch PSD、灵敏度谱与幅度-线宽换算。"""

from __future__ import annotations

from typing import Any

import numpy as np
from scipy import signal

from sensitivity_analysis.fitting import LARMOR_PER_NT

from .analysis_flat_band import detect_flat_sensitivity_band


def average_welch_psd(waveforms: list[np.ndarray], sample_rates: list[float]) -> tuple[np.ndarray, np.ndarray]:
    if not waveforms or len(waveforms) != len(sample_rates):
        raise ValueError("PSD 波形和采样率数量不一致或为空")
    frequencies: np.ndarray | None = None
    spectra: list[np.ndarray] = []
    for waveform, sample_rate in zip(waveforms, sample_rates):
        values = np.asarray(waveform, dtype=float)
        values = values[np.isfinite(values)]
        if values.size < 8:
            raise ValueError("PSD 波形有效点不足 8")
        f_axis, psd = signal.welch(
            values,
            fs=float(sample_rate),
            window="hann",
            nperseg=values.size,
            detrend="constant",
            scaling="density",
        )
        if frequencies is None:
            frequencies = f_axis
        elif frequencies.shape != f_axis.shape or not np.allclose(frequencies, f_axis):
            raise ValueError("不同噪声记录的 PSD 频率轴不一致")
        spectra.append(psd)
    assert frequencies is not None
    return frequencies, np.mean(np.asarray(spectra), axis=0)


def sensitivity_spectrum(
    psd_r_v2_per_hz: np.ndarray,
    frequency_hz: np.ndarray,
    *,
    slope_signal_v_per_vpp: float,
    hwhm_hz: float | None,
    low_freq_skip_hz: float,
    y_rf_nt_per_vpp: float,
) -> dict[str, Any]:
    slope = abs(float(slope_signal_v_per_vpp))
    if slope <= 1e-30:
        raise ValueError("幅度响应斜率过小，无法计算灵敏度")
    raw_vpp = np.sqrt(np.maximum(np.asarray(psd_r_v2_per_hz, dtype=float), 0.0)) / slope
    correction = np.ones_like(raw_vpp)
    if hwhm_hz is not None and hwhm_hz > 0:
        correction = np.sqrt(1.0 + (np.asarray(frequency_hz, dtype=float) / hwhm_hz) ** 2)
    corrected_vpp = raw_vpp * correction
    flat = detect_flat_sensitivity_band(
        np.asarray(frequency_hz, dtype=float),
        corrected_vpp,
        hwhm_hz=hwhm_hz,
        minimum_frequency_hz=low_freq_skip_hz,
    )
    median_vpp = float(flat["median"])
    result: dict[str, Any] = {
        "raw_vpp_per_sqrt_hz": raw_vpp,
        "corrected_vpp_per_sqrt_hz": corrected_vpp,
        "correction_factor": correction,
        "flat_mask": flat["mask"],
        "flat_band_hz": flat["band_hz"],
        "flat_median_vpp_per_sqrt_hz": median_vpp,
        "flat_detection_success": np.bool_(flat["success"]),
        "flat_detection_reason": np.str_(flat["reason"]),
        "flat_detection_candidate_count": np.int64(
            flat["candidate_count"]
        ),
        "flat_detection_median_cv": np.float64(flat["median_cv"]),
        "flat_detection_median_p10_p90_span": np.float64(
            flat["median_p10_p90_span"]
        ),
        "flat_detection_drift": np.float64(flat["drift"]),
        "flat_detection_relative_mad": np.float64(
            flat["relative_mad"]
        ),
        "flat_detection_rise_sigma": np.float64(flat["rise_sigma"]),
        "flat_detection_low_boundary_p10_p90_hz": flat[
            "low_boundary_p10_p90_hz"
        ],
        "flat_detection_high_boundary_p10_p90_hz": flat[
            "high_boundary_p10_p90_hz"
        ],
    }
    if y_rf_nt_per_vpp > 0:
        factor = y_rf_nt_per_vpp * 1e6
        result["raw_ft_per_sqrt_hz"] = raw_vpp * factor
        result["corrected_ft_per_sqrt_hz"] = corrected_vpp * factor
        result["flat_median_ft_per_sqrt_hz"] = median_vpp * factor
    return result


def amplitude_gamma_to_hz(gamma_vpp: float, y_rf_nt_per_vpp: float) -> float | None:
    if y_rf_nt_per_vpp <= 0:
        return None
    return float(abs(gamma_vpp) * y_rf_nt_per_vpp * LARMOR_PER_NT)
