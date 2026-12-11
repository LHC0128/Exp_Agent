"""Mx Y RF 单工作点离线评估。"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import numpy as np

from .analysis_core import (
    adaptive_zero_point_absolute_linear_fit,
    amplitude_gamma_to_hz,
    average_welch_psd,
    central_absolute_linear_fit,
    fit_absolute_dispersive_response,
    fit_lorentzian_response,
    sensitivity_spectrum,
)
from .models import MxYRFParams


def _load_noise(
    raw_dir: Path,
    count: int,
) -> tuple[list[np.ndarray], list[float]]:
    waveforms: list[np.ndarray] = []
    rates: list[float] = []
    for index in range(count):
        path = raw_dir / f"noise_{index:03d}.npz"
        if not path.exists():
            raise FileNotFoundError(f"缺少噪声记录: {path}")
        with np.load(path) as data:
            waveforms.append(np.asarray(data["r_v"], dtype=float))
            rates.append(float(data["actual_rate_sa_s"]))
    return waveforms, rates


def _load_amplitude_scan(raw_dir: Path) -> dict[str, Any]:
    """读取幅度扫描汇总并给出坏点/拟合掩码。"""
    amplitude_path = raw_dir / "amplitude_scan.npz"
    if not amplitude_path.exists():
        raise FileNotFoundError(f"缺少幅度扫描汇总: {amplitude_path}")
    with np.load(amplitude_path) as data:
        amplitude_vpp = np.asarray(data["signed_amplitude_vpp"], dtype=float)
        r_key = "r_mean_v" if "r_mean_v" in data.files else "r_scalar_mean_v"
        r_mean_v = np.asarray(data[r_key], dtype=float)
        r_std_v = np.asarray(data["r_std_v"], dtype=float)
    return dict(amplitude_vpp=amplitude_vpp, r_mean_v=r_mean_v, r_std_v=r_std_v)


def _fit_amplitude_response(
    loaded: dict[str, Any],
    params: MxYRFParams,
    *,
    ignore_relative_gamma_uncertainty: bool = False,
    initial_center: float | None = None,
) -> dict[str, Any]:
    """幅度色散拟合及坏点判据、响应结果字典。"""
    amplitude_vpp = loaded["amplitude_vpp"]
    r_mean_v = loaded["r_mean_v"]
    r_std_v = loaded["r_std_v"]
    bad_point_mask = (
        ~np.isfinite(amplitude_vpp)
        | ~np.isfinite(r_mean_v)
        | ~np.isfinite(r_std_v)
        | (r_std_v > params.r_bad_point_std_threshold_v)
    )
    fit_mask = ~bad_point_mask
    relative_gamma_uncertainty_max = (
        None
        if ignore_relative_gamma_uncertainty
        else params.fit_relative_gamma_uncertainty_max
    )
    response_fit = fit_absolute_dispersive_response(
        amplitude_vpp[fit_mask],
        r_mean_v[fit_mask],
        r_squared_min=params.fit_r_squared_min,
        relative_gamma_uncertainty_max=relative_gamma_uncertainty_max,
        initial_center=initial_center,
    )
    response_result = {
        **response_fit.to_dict(),
        "linewidth_kind": "amplitude_domain",
        "response_signal": "R",
        "model": "abs(A*(V-V0)/((V-V0)^2+gamma^2)+C)",
        "bad_point_criterion": "std(R) > threshold",
        "bad_point_std_threshold_v": params.r_bad_point_std_threshold_v,
        "excluded_point_count": int(np.count_nonzero(bad_point_mask)),
        "excluded_amplitude_vpp": amplitude_vpp[bad_point_mask].tolist(),
    }
    return dict(bad_point_mask=bad_point_mask, fit_mask=fit_mask,
                response_fit=response_fit, response_result=response_result,
                relative_gamma_uncertainty_max=relative_gamma_uncertainty_max)


def _base_result(loaded, params, response) -> dict[str, Any]:
    return {
        "valid": False,
        "invalid_reasons": [],
        "warnings": [],
        "amplitude_vpp": loaded["amplitude_vpp"],
        "r_mean_v": loaded["r_mean_v"],
        "r_std_v": loaded["r_std_v"],
        "bad_point_mask": response["bad_point_mask"],
        "fit_mask": response["fit_mask"],
        "response_fit": response["response_fit"],
        "response_result": response["response_result"],
    }


def _slope_checks(loaded, params, response) -> dict[str, Any]:
    """中心线性斜率、零点实测斜率与两者偏差告警。"""
    amplitude_vpp = loaded["amplitude_vpp"]
    r_mean_v = loaded["r_mean_v"]
    fit_mask = response["fit_mask"]
    response_fit = response["response_fit"]

    primary_slope = abs(response_fit.amplitude / response_fit.gamma**2)
    linear = central_absolute_linear_fit(
        amplitude_vpp[fit_mask],
        r_mean_v[fit_mask],
        center=response_fit.center,
        gamma=response_fit.gamma,
        gamma_fraction=params.linear_check_gamma_fraction,
    )
    zero_point_linear = adaptive_zero_point_absolute_linear_fit(
        amplitude_vpp[fit_mask],
        r_mean_v[fit_mask],
        center=response_fit.center,
    )
    zero_point_slope = (
        float(zero_point_linear["slope"])
        if zero_point_linear["success"]
        else float("nan")
    )
    slope_difference = (
        abs(abs(float(linear["slope"])) - primary_slope) / primary_slope
        if linear["success"] and primary_slope > 0
        else float("nan")
    )
    warnings: list[str] = []
    if (
        np.isfinite(slope_difference)
        and slope_difference > params.slope_agreement_tolerance
    ):
        warnings.append(
            f"中心线性斜率与色散零点导数相差 {slope_difference:.1%}，"
            f"超过 {params.slope_agreement_tolerance:.1%}"
        )
    if (
        zero_point_linear["success"]
        and float(zero_point_linear["r_squared"])
        < params.fit_r_squared_min
    ):
        warnings.append(
            "零点局部实测斜率回归的 "
            f"R^2={zero_point_linear['r_squared']:.4f}，"
            f"低于全局拟合参考门槛 {params.fit_r_squared_min:.4f}"
        )
    return dict(primary_slope=primary_slope, linear=linear,
                zero_point_linear=zero_point_linear, zero_point_slope=zero_point_slope,
                slope_difference=slope_difference, warnings=warnings)


def _linewidth_stage(raw_dir, params, response, warnings) -> dict[str, Any]:
    """模式1扫频或幅度等效线宽；扫频拟合失败时返回 fit_failed 供调用方提前返回。"""
    response_fit = response["response_fit"]
    relative_gamma_uncertainty_max = response["relative_gamma_uncertainty_max"]
    frequency_scan_hz: np.ndarray | None = None
    frequency_response_v: np.ndarray | None = None
    linewidth_fit = None
    if params.linewidth_mode == "frequency_sweep":
        frequency_path = raw_dir / "frequency_scan.npz"
        if not frequency_path.exists():
            raise FileNotFoundError(f"缺少模式1扫频汇总: {frequency_path}")
        with np.load(frequency_path) as data:
            frequency_scan_hz = np.asarray(data["frequency_hz"], dtype=float)
            frequency_response_v = np.asarray(
                data["r_scalar_mean_v"],
                dtype=float,
            )
        linewidth_fit = fit_lorentzian_response(
            frequency_scan_hz,
            frequency_response_v,
            r_squared_min=params.fit_r_squared_min,
            relative_gamma_uncertainty_max=relative_gamma_uncertainty_max,
        )
        if not linewidth_fit.success:
            return dict(fit_failed=True,
                        frequency_scan_hz=frequency_scan_hz,
                        frequency_response_v=frequency_response_v,
                        linewidth_fit=linewidth_fit,
                        hwhm_hz=None, linewidth_result=None)
        hwhm_hz: float | None = linewidth_fit.gamma
        linewidth_result = {
            **linewidth_fit.to_dict(),
            "linewidth_kind": "frequency_sweep_true_hwhm",
            "hwhm_hz": hwhm_hz,
        }
    else:
        hwhm_hz = amplitude_gamma_to_hz(
            response_fit.gamma,
            params.y_rf_nt_per_vpp,
        )
        linewidth_result = {
            "success": hwhm_hz is not None,
            "linewidth_kind": "amplitude_equivalent",
            "gamma_vpp": response_fit.gamma,
            "hwhm_hz": hwhm_hz,
            "note": (
                "Rabi/amplitude-equivalent HWHM; "
                "not a swept-frequency resonance linewidth"
            ),
        }
        if hwhm_hz is None:
            warnings.append(
                "Y_RF_NT_PER_VPP 未填写：不计算模式2等效 HWHM 和频段中位数"
            )
    return dict(fit_failed=False,
                frequency_scan_hz=frequency_scan_hz,
                frequency_response_v=frequency_response_v,
                linewidth_fit=linewidth_fit,
                hwhm_hz=hwhm_hz, linewidth_result=linewidth_result)


def _noise_sensitivity(raw_dir, params, *, slope, linewidth, warnings) -> dict[str, Any]:
    """噪声 Welch PSD 与主/零点两条灵敏度谱。"""
    primary_slope = slope["primary_slope"]
    zero_point_linear = slope["zero_point_linear"]
    zero_point_slope = slope["zero_point_slope"]
    hwhm_hz = linewidth["hwhm_hz"]
    noise_waveforms, rates = _load_noise(raw_dir, params.noise_n_avg)
    frequency_hz, psd_r = average_welch_psd(noise_waveforms, rates)
    sensitivity = sensitivity_spectrum(
        psd_r,
        frequency_hz,
        slope_signal_v_per_vpp=primary_slope,
        hwhm_hz=hwhm_hz,
        low_freq_skip_hz=params.low_freq_skip_hz,
        y_rf_nt_per_vpp=params.y_rf_nt_per_vpp,
    )
    zero_point_sensitivity: dict[str, Any] | None = None
    if zero_point_linear["success"]:
        zero_point_sensitivity = sensitivity_spectrum(
            psd_r,
            frequency_hz,
            slope_signal_v_per_vpp=zero_point_slope,
            hwhm_hz=hwhm_hz,
            low_freq_skip_hz=params.low_freq_skip_hz,
            y_rf_nt_per_vpp=params.y_rf_nt_per_vpp,
        )
    flat_success = bool(sensitivity["flat_detection_success"])
    if hwhm_hz is not None and not flat_success:
        warnings.append(
            "自动平坦段识别失败，未报告灵敏度单值："
            f"{sensitivity['flat_detection_reason']}"
        )
    return dict(rates=rates, frequency_hz=frequency_hz, psd_r=psd_r,
                sensitivity=sensitivity, zero_point_sensitivity=zero_point_sensitivity,
                flat_success=flat_success)


def _invalid_reasons(response_rejection_reasons, linewidth, noise, slope):
    """主法与零点局部斜率法各自的无效原因。"""
    hwhm_hz = linewidth["hwhm_hz"]
    sensitivity = noise["sensitivity"]
    zero_point_linear = slope["zero_point_linear"]
    zero_point_sensitivity = noise["zero_point_sensitivity"]
    invalid_reasons = list(response_rejection_reasons)
    if hwhm_hz is None:
        invalid_reasons.append("缺少有效的幅度等效 HWHM")
    if not noise["flat_success"]:
        invalid_reasons.append(
            "自动平坦段识别失败: "
            f"{sensitivity['flat_detection_reason']}"
        )
    zero_point_invalid_reasons = list(response_rejection_reasons)
    if not zero_point_linear["success"]:
        zero_point_invalid_reasons.append(
            "零点局部实测斜率计算失败: "
            + "；".join(zero_point_linear["rejection_reasons"])
        )
    if hwhm_hz is None:
        zero_point_invalid_reasons.append("缺少有效的幅度等效 HWHM")
    if zero_point_sensitivity is not None and not bool(
        zero_point_sensitivity["flat_detection_success"]
    ):
        zero_point_invalid_reasons.append(
            "零点局部斜率法自动平坦段识别失败: "
            f"{zero_point_sensitivity['flat_detection_reason']}"
        )
    return invalid_reasons, zero_point_invalid_reasons


def evaluate_mx_y_rf_point(
    raw_dir: Path,
    params: MxYRFParams,
    *,
    include_rejected_fit_diagnostics: bool = False,
    ignore_relative_gamma_uncertainty: bool = False,
    initial_center: float | None = None,
) -> dict[str, Any]:
    """评估一个完整的 Mx Y RF 灵敏度工作点，不写文件也不连接仪器。

    ``include_rejected_fit_diagnostics`` 只允许幅度等效线宽模式在响应拟合被
    质量门槛拒绝后继续计算诊断谱；该点仍保持无效，不参与最优值判断。
    ``ignore_relative_gamma_uncertainty`` 用于需要保留线宽不确定度、但不以该
    指标拒绝拟合的实验变体；其他拟合质量门槛仍然生效。
    ``initial_center`` 用于实验变体指定幅度色散拟合的 V0 初始值；不指定时
    保留 Mx Y 的历史初始化方式。
    """
    raw_dir = Path(raw_dir)
    loaded = _load_amplitude_scan(raw_dir)
    response = _fit_amplitude_response(
        loaded,
        params,
        ignore_relative_gamma_uncertainty=ignore_relative_gamma_uncertainty,
        initial_center=initial_center,
    )
    result = _base_result(loaded, params, response)
    response_rejection_reasons: list[str] = []
    if not response["response_fit"].success:
        response_rejection_reasons = [
            "幅度色散拟合质量不合格: "
            + "；".join(response["response_fit"].rejection_reasons)
        ]
        result["invalid_reasons"] = response_rejection_reasons
        if (
            not include_rejected_fit_diagnostics
            or params.linewidth_mode != "amplitude_equivalent"
        ):
            return result

    slope = _slope_checks(loaded, params, response)
    warnings = slope["warnings"]
    linewidth = _linewidth_stage(raw_dir, params, response, warnings)
    if linewidth["fit_failed"]:
        result["invalid_reasons"] = [
            "模式1 R-sqrt-Lorentzian 拟合质量不合格: "
            + "；".join(linewidth["linewidth_fit"].rejection_reasons)
        ]
        result.update(
            {
                "primary_slope": slope["primary_slope"],
                "linear": slope["linear"],
                "slope_difference": slope["slope_difference"],
                "frequency_scan_hz": linewidth["frequency_scan_hz"],
                "frequency_response_v": linewidth["frequency_response_v"],
                "linewidth_fit": linewidth["linewidth_fit"],
                "warnings": warnings,
            }
        )
        return result

    noise = _noise_sensitivity(raw_dir, params, slope=slope, linewidth=linewidth, warnings=warnings)
    invalid_reasons, zero_point_invalid_reasons = _invalid_reasons(
        response_rejection_reasons, linewidth, noise, slope
    )
    result.update(
        {
            "valid": not invalid_reasons,
            "invalid_reasons": invalid_reasons,
            "warnings": warnings,
            "primary_slope": slope["primary_slope"],
            "linear": slope["linear"],
            "slope_difference": slope["slope_difference"],
            "zero_point_linear": slope["zero_point_linear"],
            "zero_point_slope": slope["zero_point_slope"],
            "zero_point_sensitivity": noise["zero_point_sensitivity"],
            "zero_point_valid": not zero_point_invalid_reasons,
            "zero_point_invalid_reasons": zero_point_invalid_reasons,
            "frequency_scan_hz": linewidth["frequency_scan_hz"],
            "frequency_response_v": linewidth["frequency_response_v"],
            "linewidth_fit": linewidth["linewidth_fit"],
            "hwhm_hz": linewidth["hwhm_hz"],
            "linewidth_result": linewidth["linewidth_result"],
            "noise_rates": noise["rates"],
            "frequency_hz": noise["frequency_hz"],
            "psd_r": noise["psd_r"],
            "sensitivity": noise["sensitivity"],
        }
    )
    return result
