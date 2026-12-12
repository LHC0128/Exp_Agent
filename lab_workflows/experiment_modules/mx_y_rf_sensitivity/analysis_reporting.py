"""分析数值产物、报告字段与文本落盘。"""

from __future__ import annotations

from ...experiments import analysis_steps_helpers

import json
from pathlib import Path
from typing import Any, TypeVar, overload

import numpy as np
import yaml

from .analysis_core import absolute_dispersive_response
from .analysis_figures_response import _plot_measured_amplitude_response
from .models import MxYRFParams


_builtin = analysis_steps_helpers.builtin_value
_Params = TypeVar("_Params", bound=MxYRFParams)


@overload
def _load_params(run_dir: Path) -> tuple[MxYRFParams, dict[str, Any]]: ...
@overload
def _load_params(run_dir: Path, params_type: type[_Params]) -> tuple[_Params, dict[str, Any]]: ...
def _load_params(
    run_dir: Path,
    params_type: type[MxYRFParams] = MxYRFParams,
) -> tuple[MxYRFParams, dict[str, Any]]:
    """按运行配置重建参数模型；返回传入参数类的实例与原始配置。"""
    config_path = run_dir / "experiment_config.yaml"
    if not config_path.exists():
        raise FileNotFoundError(f"未找到实验配置: {config_path}")
    with config_path.open(encoding="utf-8") as stream:
        config = yaml.safe_load(stream) or {}
    params = params_type.from_external(
        config.get("parameters", {}),
        schema_version=int(config.get("schema_version", 1)),
    )
    return params, config


def _write_failed_response_fit(results_dir, evaluation):
    """幅度色散拟合失败时保存实测数据图与诊断，并按原错误文案抛出。"""
    amplitude_vpp = evaluation["amplitude_vpp"]
    r_mean_v = evaluation["r_mean_v"]
    r_std_v = evaluation["r_std_v"]
    bad_point_mask = evaluation["bad_point_mask"]
    response_fit = evaluation["response_fit"]
    response_result = evaluation["response_result"]
    if not response_fit.success:
        measured_plot = _plot_measured_amplitude_response(
            results_dir=results_dir,
            amplitude_vpp=amplitude_vpp,
            r_mean_v=r_mean_v,
            r_std_v=r_std_v,
            bad_point_mask=bad_point_mask,
        )
        payload = {
            "success": False,
            "response_fit": response_result,
            "plot_profile": "paper",
            "warnings": [
                "幅度色散拟合失败；已输出实际测量数据图，未绘制拟合曲线。"
            ],
            "files": [measured_plot],
        }
        (results_dir / "analysis.yaml").write_text(
            yaml.safe_dump(_builtin(payload), allow_unicode=True, sort_keys=False),
            encoding="utf-8",
        )
        raise RuntimeError(
            "幅度色散拟合质量不合格: " + "；".join(response_fit.rejection_reasons)
        )


def _save_numeric_products(results_dir, evaluation):
    """保存响应拟合、噪声 PSD 与灵敏度 NPZ 数值产物。"""
    amplitude_vpp = evaluation["amplitude_vpp"]
    r_mean_v = evaluation["r_mean_v"]
    r_std_v = evaluation["r_std_v"]
    bad_point_mask = evaluation["bad_point_mask"]
    response_fit = evaluation["response_fit"]
    primary_slope = evaluation["primary_slope"]
    zero_point_linear = evaluation["zero_point_linear"]
    zero_point_slope = evaluation["zero_point_slope"]
    frequency_hz = evaluation["frequency_hz"]
    psd_r = evaluation["psd_r"]
    rates = evaluation["noise_rates"]
    sensitivity = evaluation["sensitivity"]
    zero_point_sensitivity = evaluation["zero_point_sensitivity"]
    np.savez(
        results_dir / "response_fit.npz",
        signed_amplitude_vpp=amplitude_vpp,
        r_mean_v=r_mean_v,
        r_std_v=r_std_v,
        bad_point_mask=bad_point_mask,
        fitted_r_v=absolute_dispersive_response(
            amplitude_vpp,
            *response_fit.parameters,
        ),
        fit_parameters=np.asarray(response_fit.parameters),
        fit_uncertainties=np.asarray(response_fit.uncertainties),
        primary_slope_v_per_vpp=np.float64(primary_slope),
        zero_point_slope_v_per_vpp=np.float64(zero_point_slope),
        zero_point_fit_mask=np.asarray(
            zero_point_linear["mask"],
            dtype=bool,
        ),
    )
    np.savez(
        results_dir / "noise_psd.npz",
        frequency_hz=frequency_hz,
        psd_r_v2_per_hz=psd_r,
        actual_rates_sa_s=np.asarray(rates),
    )
    np.savez(
        results_dir / "sensitivity.npz",
        frequency_hz=frequency_hz,
        **sensitivity,
    )
    if zero_point_sensitivity is not None:
        np.savez(
            results_dir / "sensitivity_zero_point.npz",
            frequency_hz=frequency_hz,
            **zero_point_sensitivity,
        )


def _zero_point_method_result(evaluation):
    """零基点方法结果段（全局色散拟合定位 V0，实测斜率回归）。"""
    zero_point_linear = evaluation["zero_point_linear"]
    zero_point_sensitivity = evaluation["zero_point_sensitivity"]
    zero_point_slope = evaluation["zero_point_slope"]
    return {
    "name": "adaptive_zero_point_absolute_linear",
    "description": (
        "Global dispersive fit locates V0; the slope is regressed "
        "from at least five nearest measured R-versus-|V-V0| points "
        "with at least two points on each side."
    ),
    "valid": evaluation["zero_point_valid"],
    "invalid_reasons": evaluation["zero_point_invalid_reasons"],
    "slope_v_per_vpp": zero_point_slope,
    "linear_fit": {
        key: value
        for key, value in zero_point_linear.items()
        if key != "mask"
    },
    "flat_median_vpp_per_sqrt_hz": (
        zero_point_sensitivity[
            "flat_median_vpp_per_sqrt_hz"
        ]
        if zero_point_sensitivity is not None
        else None
    ),
    "flat_median_ft_per_sqrt_hz": (
        zero_point_sensitivity.get(
            "flat_median_ft_per_sqrt_hz"
        )
        if zero_point_sensitivity is not None
        else None
    ),
    "flat_detection": (
        {
            "success": zero_point_sensitivity[
                "flat_detection_success"
            ],
            "reason": zero_point_sensitivity[
                "flat_detection_reason"
            ],
            "flat_band_hz": (
                zero_point_sensitivity["flat_band_hz"].tolist()
                if bool(
                    zero_point_sensitivity[
                        "flat_detection_success"
                    ]
                )
                else None
            ),
        }
        if zero_point_sensitivity is not None
        else None
    ),
    }


def _flat_detection_section(sensitivity):
    """平坦灵敏度带检测结果段。"""
    return {
    "success": sensitivity["flat_detection_success"],
    "reason": sensitivity["flat_detection_reason"],
    "candidate_count": sensitivity[
        "flat_detection_candidate_count"
    ],
    "median_cv": sensitivity["flat_detection_median_cv"],
    "median_p10_p90_span": sensitivity[
        "flat_detection_median_p10_p90_span"
    ],
    "drift": sensitivity["flat_detection_drift"],
    "relative_mad": sensitivity[
        "flat_detection_relative_mad"
    ],
    "rise_sigma": sensitivity["flat_detection_rise_sigma"],
    "low_boundary_p10_p90_hz": sensitivity[
        "flat_detection_low_boundary_p10_p90_hz"
    ],
    "high_boundary_p10_p90_hz": sensitivity[
        "flat_detection_high_boundary_p10_p90_hz"
    ],
    }


def _write_analysis_files(results_dir, result):
    """把最终分析结果写入 analysis.yaml 与 analysis.json。"""
    (results_dir / "analysis.yaml").write_text(
        yaml.safe_dump(_builtin(result), allow_unicode=True, sort_keys=False),
        encoding="utf-8",
    )
    (results_dir / "analysis.json").write_text(
        json.dumps(_builtin(result), ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
