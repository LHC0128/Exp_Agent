"""Mx Y RF 既有离线报告与论文图生成；保留变体分析入口。"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

import matplotlib
import numpy as np
import yaml

from ...plotting import (
    COLOR_GRAY,
    COLOR_GREEN,
    COLOR_OPTIMAL,
    COLOR_ORANGE,
    COLOR_PURPLE,
    COLOR_TRAD,
    PAPER_STANDARD,
    format_axis,
    new_figure,
    save_figure_chart,
    set_plot_style,
    style_legend,
)
from .analysis_core import (
    absolute_dispersive_response,
    lorentzian_response,
)
from .models import MxYRFParams
from .point_analysis import evaluate_mx_y_rf_point

matplotlib.use(os.environ.get("MPLBACKEND", "Agg"))

from .analysis_figures_full import _plot_full_analysis, _plot_full_analyses
from .analysis_figures_response import (
    _plot_amplitude_response,
    _plot_frequency_linewidth,
    _plot_measured_amplitude_response,
    _plot_noise_psd,
)
from .analysis_reporting import (
    _builtin,
    _flat_detection_section,
    _load_params,
    _save_numeric_products,
    _write_analysis_files,
    _write_failed_response_fit,
    _zero_point_method_result,
)

def analyze(
    run_dir: Path,
    *,
    params_type: type[MxYRFParams] = MxYRFParams,
    ignore_relative_gamma_uncertainty: bool = False,
    initial_center: float | None = None,
) -> dict[str, Any]:
    run_dir = Path(run_dir).resolve()
    params, config = _load_params(run_dir, params_type)
    return analyze_core(
        run_dir,
        params,
        config,
        ignore_relative_gamma_uncertainty=ignore_relative_gamma_uncertainty,
        initial_center=initial_center,
    )


def analyze_core(
    run_dir: Path,
    params: MxYRFParams,
    config: dict[str, Any],
    *,
    ignore_relative_gamma_uncertainty: bool,
    initial_center: float | None,
    evaluation: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """执行 RF 灵敏度分析核心；参数和配置由调用方读取并校验。"""
    raw_dir = run_dir / "raw"
    results_dir = run_dir / "results"
    results_dir.mkdir(parents=True, exist_ok=True)

    evaluation = evaluation if evaluation is not None else evaluate_mx_y_rf_point(
        raw_dir,
        params,
        ignore_relative_gamma_uncertainty=ignore_relative_gamma_uncertainty,
        initial_center=initial_center,
    )
    amplitude_vpp = evaluation["amplitude_vpp"]
    r_mean_v = evaluation["r_mean_v"]
    r_std_v = evaluation["r_std_v"]
    bad_point_mask = evaluation["bad_point_mask"]
    fit_mask = evaluation["fit_mask"]
    response_fit = evaluation["response_fit"]
    response_result = evaluation["response_result"]
    _write_failed_response_fit(results_dir, evaluation)
    if evaluation["invalid_reasons"] and params.linewidth_mode == "frequency_sweep":
        raise RuntimeError("；".join(evaluation["invalid_reasons"]))
    primary_slope = evaluation["primary_slope"]
    linear = evaluation["linear"]
    slope_difference = evaluation["slope_difference"]
    warnings = evaluation["warnings"]
    frequency_scan_hz = evaluation["frequency_scan_hz"]
    frequency_response_v = evaluation["frequency_response_v"]
    linewidth_fit = evaluation["linewidth_fit"]
    hwhm_hz = evaluation["hwhm_hz"]
    linewidth_result = evaluation["linewidth_result"]
    rates = evaluation["noise_rates"]
    frequency_hz = evaluation["frequency_hz"]
    psd_r = evaluation["psd_r"]
    sensitivity = evaluation["sensitivity"]
    zero_point_linear = evaluation["zero_point_linear"]
    zero_point_slope = evaluation["zero_point_slope"]
    zero_point_sensitivity = evaluation["zero_point_sensitivity"]
    # ---- 数值产物 ----
    _save_numeric_products(results_dir, evaluation)
    # ---- 科学图 ----
    _plot_amplitude_response(results_dir, evaluation)
    _plot_frequency_linewidth(results_dir, evaluation)
    _plot_noise_psd(results_dir, evaluation)
    full_analysis_file, zero_point_full_analysis_file = _plot_full_analyses(
        results_dir, params, evaluation)
    # ---- 结果与落盘 ----
    result = {
        "success": True,
        "experiment_id": config.get("experiment_id", "mx-y-rf-sensitivity"),
        "run_dir": str(run_dir),
        "linewidth_mode": params.linewidth_mode,
        "response_fit": response_result,
        "response_signal": "R",
        "noise_signal": "R",
        "sensitivity_noise_source": "PSD_R",
        "bad_point_mask": bad_point_mask.tolist(),
        "primary_slope_v_per_vpp": primary_slope,
        "central_absolute_linear_fit": {
            key: value for key, value in linear.items() if key != "mask"
        },
        "relative_slope_difference": slope_difference,
        "zero_point_method": _zero_point_method_result(evaluation),
        "linewidth": linewidth_result,
        "actual_noise_rates_sa_s": rates,
        "flat_band_hz": (
            sensitivity["flat_band_hz"].tolist()
            if bool(sensitivity["flat_detection_success"])
            else None
        ),
        "flat_detection": _flat_detection_section(sensitivity),
        "flat_median_vpp_per_sqrt_hz": sensitivity[
            "flat_median_vpp_per_sqrt_hz"
        ],
        "flat_median_ft_per_sqrt_hz": sensitivity.get(
            "flat_median_ft_per_sqrt_hz"
        ),
        "plot_profile": "paper",
        "warnings": warnings,
        "files": [
            "response_fit.npz",
            "noise_psd.npz",
            "sensitivity.npz",
            *(
                ["sensitivity_zero_point.npz"]
                if zero_point_sensitivity is not None
                else []
            ),
            "amplitude_response.png",
            "noise_psd.png",
            *([full_analysis_file] if full_analysis_file else []),
            *(
                [zero_point_full_analysis_file]
                if zero_point_full_analysis_file
                else []
            ),
        ],
    }
    _write_analysis_files(results_dir, result)
    return result
