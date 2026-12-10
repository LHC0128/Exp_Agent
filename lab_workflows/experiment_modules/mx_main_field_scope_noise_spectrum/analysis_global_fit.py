"""二维全局分解的频带截取、模型拟合、精度评估与数组落盘。"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import numpy as np

from .global_analysis import (
    assess_global_noise_accuracy,
    fit_global_noise_separation,
    project_global_noise_separation,
)
from .models import MxMainFieldScopeNoiseSpectrumParams


def _global_frequency_bands(
    params: MxMainFieldScopeNoiseSpectrumParams,
    frequency_axis_hz: np.ndarray,
    psd_matrix: np.ndarray,
) -> dict[str, np.ndarray]:
    """按报告频带与核心拟合频带截取频率轴和 PSD 矩阵。"""
    global_upper_hz = min(
        params.global_fit_frequency_max_hz,
        params.control_frequency_stop_hz,
        float(frequency_axis_hz[-1]),
    )
    global_frequency_mask = (
        (frequency_axis_hz >= params.global_fit_frequency_min_hz)
        & (frequency_axis_hz <= global_upper_hz)
    )
    core_frequency_mask = (
        (frequency_axis_hz >= params.global_core_fit_frequency_min_hz)
        & (frequency_axis_hz <= global_upper_hz)
    )
    return {
        "global_frequency_hz": frequency_axis_hz[global_frequency_mask],
        "global_psd_matrix": psd_matrix[:, global_frequency_mask],
        "core_frequency_hz": frequency_axis_hz[core_frequency_mask],
        "core_psd_matrix": psd_matrix[:, core_frequency_mask],
    }


def _fit_global_models(
    params: MxMainFieldScopeNoiseSpectrumParams,
    core_psd_matrix: np.ndarray,
    core_frequency_hz: np.ndarray,
    global_psd_matrix: np.ndarray,
    global_frequency_hz: np.ndarray,
    calibrated_control_hz: np.ndarray,
) -> tuple[Any, Any, Any]:
    """在核心频带拟合全局响应，再投影到报告频带并评估精度。"""
    core_fit = fit_global_noise_separation(
        core_psd_matrix,
        core_frequency_hz,
        calibrated_control_hz,
        gamma_guess_hz=params.fit_gamma_guess_hz,
        background_margin_hz=params.global_background_margin_hz,
        cv_folds=params.global_cv_folds,
    )
    global_fit = project_global_noise_separation(
        global_psd_matrix,
        global_frequency_hz,
        calibrated_control_hz,
        core_fit,
        cv_folds=params.global_cv_folds,
    )
    global_accuracy = assess_global_noise_accuracy(
        core_psd_matrix,
        core_frequency_hz,
        calibrated_control_hz,
        core_fit,
        background_margin_hz=params.global_background_margin_hz,
        cv_folds=params.global_cv_folds,
        projection_psd_matrix=global_psd_matrix,
        projection_frequency_hz=global_frequency_hz,
        projection_result=global_fit,
    )
    return core_fit, global_fit, global_accuracy


def _global_diagnostics(
    params: MxMainFieldScopeNoiseSpectrumParams,
    records: list[dict[str, Any]],
    global_fit: Any,
    global_accuracy: Any,
) -> dict[str, Any]:
    """计算有效频点、最短 Welch 段数与经验相对残差。"""
    valid = global_accuracy.quantitative_valid_mask
    valid_count = int(np.count_nonzero(valid))
    overlap_points = max(1, params.welch_nperseg // 2)
    welch_segment_counts = np.asarray(
        [
            1 + max(0, (len(record["voltage_v"]) - params.welch_nperseg) // overlap_points)
            for record in records
        ],
        dtype=int,
    )
    minimum_welch_segments = int(np.min(welch_segment_counts))
    expected_relative_sigma = 1.0 / np.sqrt(minimum_welch_segments)
    empirical_fractional_residual = np.abs(
        global_fit.residual_matrix
        / np.maximum(global_fit.model_matrix, np.finfo(float).tiny)
    )
    return {
        "valid": valid,
        "valid_count": valid_count,
        "minimum_welch_segments": minimum_welch_segments,
        "expected_relative_sigma": expected_relative_sigma,
        "empirical_fractional_residual": empirical_fractional_residual,
    }


def _save_global_arrays(
    results_dir: Path,
    global_fit: Any,
    global_accuracy: Any,
    valid: np.ndarray,
) -> None:
    """保存二维全局分解数组与逐频点 CSV。"""
    np.savez(
        results_dir / "global_2d_noise_separation.npz",
        frequency_hz=global_fit.frequency_hz,
        control_frequency_hz=global_fit.control_frequency_hz,
        gamma_hz=np.float64(global_fit.gamma_hz),
        control_offset_hz=np.float64(global_fit.control_offset_hz),
        N_S1=global_fit.n_s1,
        C_S_beta=global_fit.c_s_beta,
        peak_contribution_v2_hz=global_fit.peak_contribution,
        background_profile=global_fit.background_profile,
        model_matrix=global_fit.model_matrix,
        residual_matrix=global_fit.residual_matrix,
        median_absolute_fractional_residual=(
            global_fit.median_absolute_fractional_residual
        ),
        cv_N_S1_relative_std=global_fit.cv_n_s1_relative_std,
        cv_C_S_beta_relative_std=global_fit.cv_c_s_beta_relative_std,
        N_S1_systematic_relative_std=(
            global_accuracy.n_s1_systematic_relative_std
        ),
        C_S_beta_systematic_relative_std=(
            global_accuracy.c_s_beta_systematic_relative_std
        ),
        N_S1_total_relative_uncertainty=(
            global_accuracy.n_s1_total_relative_uncertainty
        ),
        C_S_beta_total_relative_uncertainty=(
            global_accuracy.c_s_beta_total_relative_uncertainty
        ),
        cv_deviance=global_fit.cv_deviance,
        quantitative_valid_mask=valid,
        fold_gamma_hz=global_accuracy.fold_gamma_hz,
        fold_control_offset_hz=global_accuracy.fold_control_offset_hz,
        background_margin_hz=global_accuracy.background_margin_hz,
        margin_gamma_hz=global_accuracy.margin_gamma_hz,
        margin_control_offset_hz=(
            global_accuracy.margin_control_offset_hz
        ),
    )
    np.savetxt(
        results_dir / "global_2d_noise_spectra.csv",
        np.column_stack(
            [
                global_fit.frequency_hz,
                global_fit.c_s_beta,
                global_fit.n_s1,
                global_fit.peak_contribution,
                global_fit.cv_c_s_beta_relative_std,
                global_fit.cv_n_s1_relative_std,
                global_accuracy.c_s_beta_systematic_relative_std,
                global_accuracy.n_s1_systematic_relative_std,
                global_accuracy.c_s_beta_total_relative_uncertainty,
                global_accuracy.n_s1_total_relative_uncertainty,
                global_fit.median_absolute_fractional_residual,
                global_fit.cv_deviance,
                valid.astype(int),
            ]
        ),
        delimiter=",",
        header=(
            "frequency_Hz,C_S_beta,N_S1_V2_per_Hz,"
            "peak_contribution_V2_per_Hz,C_S_beta_cv_rel_std,"
            "N_S1_cv_rel_std,C_S_beta_systematic_rel_std,"
            "N_S1_systematic_rel_std,C_S_beta_total_rel_uncertainty,"
            "N_S1_total_rel_uncertainty,median_abs_fractional_residual,"
            "cv_deviance,quantitative_valid"
        ),
        comments="",
    )


def _global_representative_points(
    global_fit: Any,
    global_accuracy: Any,
    valid: np.ndarray,
) -> list[dict[str, Any]]:
    """抽取八个代表频点的分解值与总不确定度。"""
    representative_points = []
    for target_hz in (
        500.0,
        1000.0,
        1500.0,
        2000.0,
        5500.0,
        11125.0,
        30000.0,
        40000.0,
    ):
        index = int(np.argmin(np.abs(global_fit.frequency_hz - target_hz)))
        representative_points.append(
            {
                "frequency_hz": float(global_fit.frequency_hz[index]),
                "C_S_beta": float(global_fit.c_s_beta[index]),
                "N_S1_v2_hz": float(global_fit.n_s1[index]),
                "C_S_beta_total_relative_uncertainty": float(
                    global_accuracy.c_s_beta_total_relative_uncertainty[index]
                ),
                "N_S1_total_relative_uncertainty": float(
                    global_accuracy.n_s1_total_relative_uncertainty[index]
                ),
                "quantitative_valid": bool(valid[index]),
            }
        )
    return representative_points
