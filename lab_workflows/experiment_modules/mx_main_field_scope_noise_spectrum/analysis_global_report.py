"""二维全局分解报告字段、图表与文本落盘。"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import numpy as np
import yaml

from .analysis_global_fit import (
    _fit_global_models,
    _global_diagnostics,
    _global_frequency_bands,
    _global_representative_points,
    _save_global_arrays,
)
from .analysis_inputs import _builtin
from .analysis_plotting import (
    _plot_global_2d_accuracy,
    _plot_global_2d_background,
    _plot_global_2d_examples,
    _plot_global_2d_residual,
    _plot_global_2d_spectra,
)
from .models import MxMainFieldScopeNoiseSpectrumParams


def _global_payload_head(
    params: MxMainFieldScopeNoiseSpectrumParams,
    core_fit: Any,
    global_fit: Any,
) -> dict[str, Any]:
    """组装全局分解报告的身份、模型与频率范围字段。"""
    return {
        "enabled": True,
        "status": "completed",
        "preferred_quantitative_method": True,
        "separation_strategy": (
            "fit global response and H(Omega) on the core band, then "
            "project N_S1 and C_S_beta onto the reported band"
        ),
        "model": (
            "P(Omega,w) = H(Omega)*N_S1(w) + "
            "L(Omega,w;gamma,offset)*C_S_beta(w)"
        ),
        "C_S_beta_definition": "4*G^2*S_2^2*S_beta",
        "absolute_S_beta_available": False,
        "absolute_S_beta_limitation": (
            "需要独立标定 4*G^2*S_2^2；当前结果只给出乘积 C_S_beta"
        ),
        "frequency_min_hz": float(global_fit.frequency_hz[0]),
        "frequency_max_hz": float(global_fit.frequency_hz[-1]),
        "frequency_points": int(global_fit.frequency_hz.size),
        "core_fit_frequency_min_hz": float(core_fit.frequency_hz[0]),
        "core_fit_frequency_max_hz": float(core_fit.frequency_hz[-1]),
        "core_fit_frequency_points": int(core_fit.frequency_hz.size),
        "gamma_hz": global_fit.gamma_hz,
        "control_offset_hz": global_fit.control_offset_hz,
        "optimizer_success": global_fit.optimizer_success,
        "optimizer_message": global_fit.optimizer_message,
    }


def _global_background_payload(
    params: MxMainFieldScopeNoiseSpectrumParams,
    global_fit: Any,
) -> dict[str, Any]:
    """组装背景响应字段。"""
    return {
        "rank": 1,
        "normalization": "median H above the 60th control-frequency percentile equals 1",
        "margin_hz": params.global_background_margin_hz,
        "H_at_control_start": float(global_fit.background_profile[0]),
        "H_at_control_stop": float(global_fit.background_profile[-1]),
    }


def _global_accuracy_payload(
    params: MxMainFieldScopeNoiseSpectrumParams,
    core_fit: Any,
    global_fit: Any,
    global_accuracy: Any,
    valid: np.ndarray,
    valid_count: int,
    minimum_welch_segments: int,
    expected_relative_sigma: float,
    empirical_fractional_residual: np.ndarray,
) -> dict[str, Any]:
    """组装全局分解的精度、代表频点与有效频点统计。"""
    return {
        "interpretation": "内部精度，不包含 4*G^2*S_2^2 标定误差和模型外系统误差",
        "cv_folds": params.global_cv_folds,
        "fold_gamma_mean_hz": float(np.mean(global_accuracy.fold_gamma_hz)),
        "fold_gamma_std_hz": float(np.std(global_accuracy.fold_gamma_hz, ddof=1)),
        "fold_control_offset_mean_hz": float(np.mean(global_accuracy.fold_control_offset_hz)),
        "fold_control_offset_std_hz": float(np.std(global_accuracy.fold_control_offset_hz, ddof=1)),
        "background_margin_values_hz": global_accuracy.background_margin_hz,
        "background_margin_gamma_hz": global_accuracy.margin_gamma_hz,
        "whittle_deviance_mean": global_fit.whittle_deviance_mean,
        "heldout_whittle_deviance_mean": global_fit.cv_deviance_mean,
        "log_r_squared": global_fit.log_r_squared,
        "core_whittle_deviance_mean": core_fit.whittle_deviance_mean,
        "core_heldout_whittle_deviance_mean": core_fit.cv_deviance_mean,
        "core_log_r_squared": core_fit.log_r_squared,
        "constant_background_whittle_deviance_mean": (
            global_accuracy.constant_background_whittle_deviance_mean
        ),
        "constant_background_log_r_squared": (
            global_accuracy.constant_background_log_r_squared
        ),
        "minimum_welch_segment_count": minimum_welch_segments,
        "independent_segment_relative_sigma_approx": float(
            expected_relative_sigma
        ),
        "independent_segment_median_abs_residual_approx": float(
            0.67448975 * expected_relative_sigma
        ),
        "empirical_pixel_median_abs_fractional_residual": float(
            np.median(empirical_fractional_residual)
        ),
        "empirical_pixel_p90_abs_fractional_residual": float(
            np.percentile(empirical_fractional_residual, 90.0)
        ),
        "valid_frequency_points": valid_count,
        "total_frequency_points": int(valid.size),
        "valid_frequency_min_hz": (
            float(global_fit.frequency_hz[valid][0]) if valid_count else None
        ),
        "valid_frequency_max_hz": (
            float(global_fit.frequency_hz[valid][-1]) if valid_count else None
        ),
        "C_S_beta_total_relative_uncertainty_median": float(
            np.median(
                global_accuracy.c_s_beta_total_relative_uncertainty[valid]
            )
        ) if valid_count else None,
        "C_S_beta_total_relative_uncertainty_p90": float(
            np.percentile(
                global_accuracy.c_s_beta_total_relative_uncertainty[valid],
                90.0,
            )
        ) if valid_count else None,
        "N_S1_total_relative_uncertainty_median": float(
            np.median(
                global_accuracy.n_s1_total_relative_uncertainty[valid]
            )
        ) if valid_count else None,
        "N_S1_total_relative_uncertainty_p90": float(
            np.percentile(
                global_accuracy.n_s1_total_relative_uncertainty[valid],
                90.0,
            )
        ) if valid_count else None,
    }


def _plot_global_figures(
    results_dir: Path,
    global_psd_matrix: np.ndarray,
    global_fit: Any,
    global_accuracy: Any,
) -> list[str]:
    """画五张二维全局分解图并返回文件名清单。"""
    return [
        _plot_global_2d_spectra(results_dir, global_fit, global_accuracy),
        _plot_global_2d_background(results_dir, global_fit),
        _plot_global_2d_residual(results_dir, global_fit),
        _plot_global_2d_accuracy(results_dir, global_fit, global_accuracy),
        _plot_global_2d_examples(
            results_dir, global_psd_matrix, global_fit
        ),
    ]


def _write_global_reports(
    results_dir: Path,
    global_payload: dict[str, Any],
) -> None:
    """写入 YAML 与 JSON 报告。"""
    with (results_dir / "global_2d_analysis.yaml").open(
        "w", encoding="utf-8"
    ) as stream:
        yaml.safe_dump(
            _builtin(global_payload), stream, allow_unicode=True, sort_keys=False
        )
    with (results_dir / "global_2d_analysis.json").open(
        "w", encoding="utf-8"
    ) as stream:
        json.dump(
            _builtin(global_payload), stream, ensure_ascii=False, indent=2
        )


def _fit_global(params, results_dir, records, frequency_axis_hz, psd_matrix, calibrated_control_hz):
    """二维全局分解；禁用时返回 disabled 状态，频点不足时返回 skipped。"""
    global_files: list[str] = []
    global_payload: dict[str, Any] = {
        "enabled": params.global_2d_analysis_enabled,
        "status": "disabled",
    }
    if params.global_2d_analysis_enabled:
        bands = _global_frequency_bands(params, frequency_axis_hz, psd_matrix)
        global_frequency_hz = bands["global_frequency_hz"]
        global_psd_matrix = bands["global_psd_matrix"]
        core_frequency_hz = bands["core_frequency_hz"]
        core_psd_matrix = bands["core_psd_matrix"]
        if (
            global_frequency_hz.size >= 20
            and core_frequency_hz.size >= 20
            and calibrated_control_hz.size >= 20
        ):
            core_fit, global_fit, global_accuracy = _fit_global_models(
                params,
                core_psd_matrix,
                core_frequency_hz,
                global_psd_matrix,
                global_frequency_hz,
                calibrated_control_hz,
            )
            diagnostics = _global_diagnostics(
                params, records, global_fit, global_accuracy
            )
            valid = diagnostics["valid"]
            _save_global_arrays(results_dir, global_fit, global_accuracy, valid)
            representative_points = _global_representative_points(
                global_fit, global_accuracy, valid
            )
            global_payload = _global_payload_head(
                params,
                core_fit,
                global_fit,
            )
            global_payload["background"] = _global_background_payload(
                params,
                global_fit,
            )
            global_payload["accuracy"] = _global_accuracy_payload(
                params,
                core_fit,
                global_fit,
                global_accuracy,
                valid,
                diagnostics["valid_count"],
                diagnostics["minimum_welch_segments"],
                diagnostics["expected_relative_sigma"],
                diagnostics["empirical_fractional_residual"],
            )
            global_payload["representative_points"] = (
                representative_points
            )
            plot_names = _plot_global_figures(
                results_dir, global_psd_matrix, global_fit, global_accuracy
            )
            global_files = [
                "global_2d_noise_separation.npz",
                "global_2d_noise_spectra.csv",
                *plot_names,
                "global_2d_analysis.yaml",
                "global_2d_analysis.json",
            ]
            _write_global_reports(results_dir, global_payload)
        else:
            global_payload = {
                "enabled": True,
                "status": "skipped",
                "reason": "二维拟合频率范围内有效频率点不足 20 个",
            }

    return global_files, global_payload
