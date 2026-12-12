"""逐点 Welch PSD 矩阵与局部噪声分解拟合。"""

from __future__ import annotations

from typing import Any

import numpy as np
from scipy import signal as scipy_signal

from ...analysis.noise_spectrum_separation import fit_noise_separation


def _compute_psd_matrix(
    records: list[dict[str, Any]], nperseg: int
) -> tuple[np.ndarray, np.ndarray]:
    """使用各波形真实采样率计算 Welch PSD，并要求频率网格一致。"""
    rows: list[np.ndarray] = []
    frequency_axis: np.ndarray | None = None
    for record in records:
        waveform = np.asarray(record["voltage_v"], dtype=float)
        waveform = waveform[np.isfinite(waveform)]
        if waveform.size < 8:
            raise ValueError(f"PD 有效样本不足 8: {record['path']}")
        point_nperseg = min(int(nperseg), waveform.size)
        frequency, psd = scipy_signal.welch(
            waveform,
            fs=float(record["actual_rate_sa_s"]),
            nperseg=point_nperseg,
            noverlap=None,
            scaling="density",
        )
        if frequency_axis is None:
            frequency_axis = frequency
        elif frequency.shape != frequency_axis.shape or not np.allclose(
            frequency, frequency_axis, rtol=1e-8, atol=1e-8
        ):
            raise ValueError("各主场点的真实采样率或 Welch 频率轴不一致")
        rows.append(psd)
    assert frequency_axis is not None
    return frequency_axis, np.asarray(rows, dtype=float)


def _fit_local(params, results_dir, frequency_axis_hz, psd_matrix, calibrated_control_hz, main_field_current_ma):
    fit_frequency_mask = (
        (frequency_axis_hz > 0.0)
        & (frequency_axis_hz <= params.control_frequency_stop_hz)
    )
    fit_frequency_axis_hz = frequency_axis_hz[fit_frequency_mask]
    fit_psd_matrix = psd_matrix[:, fit_frequency_mask]
    if fit_frequency_axis_hz.size < 3:
        raise ValueError("0 Hz 以上且不超过控制频率上限的 PSD 频率点不足 3 个")
    fit = fit_noise_separation(
        fit_psd_matrix,
        fit_frequency_axis_hz,
        calibrated_control_hz,
        peak_margin_hz=params.fit_peak_margin_hz,
        fit_half_width_hz=params.fit_half_width_hz,
        gamma_guess_hz=params.fit_gamma_guess_hz,
    )
    np.savez(
        results_dir / "popt_fit.npz",
        popt=fit.parameters,
        perr=fit.uncertainties,
        fit_mask=fit.fit_mask,
        interpolated_mask=fit.interpolated_mask,
        frequency_axis_hz=fit_frequency_axis_hz,
        param_names=np.asarray(["gamma", "Amp", "D", "dw"], dtype=str),
        fit_control_half_width_hz=np.float64(params.fit_half_width_hz),
    )
    np.savez(
        results_dir / "noise_spectra.npz",
        S_beta=fit.s_beta,
        N_S1=fit.n_s1,
        freq_axis=fit_frequency_axis_hz,
        omega_ctrl=calibrated_control_hz,
        main_field_current_ma=main_field_current_ma,
        fit_mask=fit.fit_mask,
        interpolated_mask=fit.interpolated_mask,
        fit_control_half_width_hz=np.float64(params.fit_half_width_hz),
    )
    np.savetxt(
        results_dir / "noise_spectra.csv",
        np.column_stack(
            [
                fit_frequency_axis_hz,
                fit.s_beta,
                fit.n_s1,
                fit.fit_mask.astype(int),
                fit.interpolated_mask.astype(int),
            ]
        ),
        delimiter=",",
        header=(
            "frequency_Hz,S_beta_controllable_V2_per_Hz,"
            "N_S1_uncontrollable_V2_per_Hz,direct_fit,interpolated"
        ),
        comments="",
    )
    np.savetxt(
        results_dir / "lorentzian_fit_parameters.csv",
        np.column_stack(
            [
                fit_frequency_axis_hz,
                fit.parameters,
                fit.uncertainties,
                fit.fit_mask.astype(int),
                fit.interpolated_mask.astype(int),
            ]
        ),
        delimiter=",",
        header=(
            "frequency_Hz,gamma_Hz,Amp,D,dw_Hz,gamma_err,Amp_err,D_err,"
            "dw_err,direct_fit,interpolated"
        ),
        comments="",
    )

    return fit_frequency_axis_hz, fit_psd_matrix, fit
