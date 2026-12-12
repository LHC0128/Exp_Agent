"""相位扫描结果拟合、判决载荷组装与校相入口。"""

from __future__ import annotations

from dataclasses import replace
from typing import Any

import numpy as np
import yaml

from ...steps.dispersion import save_scan
from ..mx_y_rf_sensitivity.workflow import RPointQualityError, _acquire_valid_r_point
from .acquisition_outliers import _reacquire_phase_outliers_once
from .acquisition_points import _acquire_valid_rxy_point, _rxy_summary_arrays
from .acquisition_phase_scan import (
    _acquire_phase_scan_points,
    _phase_scan_arrays,
    _phase_scan_axis,
)
from .models import MxZOptimalControlRFParams
from .phase import fit_phase_scan, fit_quadrature_phase_scan
from .phase_plot import plot_phase_calibration


def _residual_phase_payload(
    params: MxZOptimalControlRFParams,
    axis: np.ndarray,
    r_mean: np.ndarray,
    *,
    mode: str,
    phase_target: str,
) -> tuple[Any, dict[str, Any]]:
    """拟合剩磁控制相位并组装判决载荷。"""
    primary, diagnostic = fit_phase_scan(
        axis,
        r_mean,
        r_squared_min=params.phase_fit_r_squared_min,
        amplitude_sigma_min=params.phase_fit_amplitude_sigma_min,
    )
    payload = {
        "mode": mode,
        "phase_target": phase_target,
        "success": primary.success,
        "scan_completed": True,
        "fit_accepted": primary.success,
        "selected_phase_deg": primary.selected_phase_deg,
        "primary_fit": primary.to_dict(),
        "diagnostic_fit": diagnostic.to_dict(),
        "phase_scan": {
            "start_deg": params.phase_scan_start_deg,
            "stop_deg": params.phase_scan_stop_deg,
            "step_deg": params.phase_scan_step_deg,
            "points": int(axis.size),
            "rf_amplitude_vpp": 0.0,
            "rf_dc_offset_v": params.y_rf_offset_v,
            "rf_output_on": params.y_rf_offset_v != 0.0,
            "control_restored_phase_deg": (
                params.control_burst_phase_deg
            ),
            "point_value": "mean(R)",
        },
    }
    payload["candidate_control_phase_deg"] = primary.selected_phase_deg
    payload["selected_control_phase_deg"] = (
        primary.selected_phase_deg if primary.success else None
    )
    return primary, payload


def _quadrature_phase_arrays(
    summaries: list[dict[str, float]],
) -> tuple[np.ndarray, np.ndarray, dict[str, Any]]:
    """提取正交校相拟合所需的 X/Y 均值、噪声与留出数组。"""
    x_mean, y_mean, complex_std = _rxy_summary_arrays(summaries)
    x_std = np.asarray(
        [item["x_std_v"] for item in summaries],
        dtype=float,
    )
    y_std = np.asarray(
        [item["y_std_v"] for item in summaries],
        dtype=float,
    )
    arrays = {
        "x_mean_v": x_mean,
        "x_std_v": x_std,
        "y_mean_v": y_mean,
        "y_std_v": y_std,
        "complex_std_v": complex_std,
    }
    return x_mean, y_mean, arrays


def _reject_cross_phase_outlier_fit(
    quadrature_fit: Any,
    cross_phase_report: dict[str, Any],
) -> Any:
    """单次重采后仍有跨相位异常点时拒绝正交拟合。"""
    final_outlier_phases = cross_phase_report["final_detection"][
        "outlier_phase_deg"
    ]
    if not final_outlier_phases:
        return quadrature_fit
    reason = (
        "单次重采后仍存在跨相位异常点: "
        + ", ".join(
            f"{float(value):.6g}°"
            for value in final_outlier_phases
        )
    )
    return replace(
        quadrature_fit,
        success=False,
        rejection_reasons=(
            *quadrature_fit.rejection_reasons,
            reason,
        ),
    )


def _quadrature_phase_payload(
    params: MxZOptimalControlRFParams,
    axis: np.ndarray,
    *,
    mode: str,
    phase_target: str,
    dummy_file: str | None,
    quadrature_fit: Any,
    cross_phase_report: dict[str, Any],
) -> dict[str, Any]:
    """组装 Y RF 正交校相判决载荷。"""
    return {
        "mode": mode,
        "phase_target": phase_target,
        "success": quadrature_fit.success,
        "scan_completed": True,
        "fit_accepted": quadrature_fit.success,
        "selected_phase_deg": quadrature_fit.selected_phase_deg,
        "selected_y_rf_phase_deg": (
            quadrature_fit.selected_phase_deg
        ),
        "quadrature_fit": quadrature_fit.to_dict(),
        "cross_phase_reacquisition": cross_phase_report,
        "phase_scan": {
            "start_deg": params.phase_scan_start_deg,
            "stop_deg": params.phase_scan_stop_deg,
            "step_deg": params.phase_scan_step_deg,
            "points": int(axis.size),
            "pair_count": quadrature_fit.pair_count,
            "rf_amplitude_vpp": params.phase_cal_rf_amplitude_vpp,
            "rf_dc_offset_v": params.y_rf_offset_v,
            "rf_output_on": True,
            "control_restored_phase_deg": None,
            "point_value": "mean(R/X/Y)",
            "acquisition_order": "phi_then_phi_plus_180",
            "discarded_dummy_file": dummy_file,
        },
    }


def _acquire_phase_scan(
    params: MxZOptimalControlRFParams,
    run_dir: Any,
    devices: dict[str, Any],
    channels: dict[str, int],
    actual_rate: float,
    device_id: str,
    *, r_point_acquirer=None, rxy_point_acquirer=None,
) -> tuple[float, dict[str, Any]]:
    """按校相幅度选择 Y RF 校相或无 RF 交流的 Z 控制相位扫描。"""
    r_point_acquirer = r_point_acquirer or _acquire_valid_r_point
    rxy_point_acquirer = rxy_point_acquirer or _acquire_valid_rxy_point
    axis, residual_mode, mode, phase_target = _phase_scan_axis(params)
    summaries, attempts, files, dummy_file = _acquire_phase_scan_points(
        params,
        run_dir,
        devices,
        channels,
        actual_rate,
        device_id,
        axis=axis,
        residual_mode=residual_mode,
        r_point_acquirer=r_point_acquirer,
        rxy_point_acquirer=rxy_point_acquirer,
    )

    cross_phase_report: dict[str, Any] | None = None
    initial_attempts = list(attempts)
    initial_files = list(files)
    cross_phase_reacquired = np.zeros(axis.size, dtype=bool)
    if not residual_mode:
        (
            cross_phase_report,
            initial_attempts,
            initial_files,
            cross_phase_reacquired,
        ) = _reacquire_phase_outliers_once(
            params,
            run_dir,
            devices,
            channels,
            axis,
            summaries,
            attempts,
            files,
            actual_rate=actual_rate,
            device_id=device_id,
            point_acquirer=rxy_point_acquirer,
        )

    r_mean = np.asarray(
        [item["r_scalar_mean_v"] for item in summaries],
        dtype=float,
    )
    r_std = np.asarray([item["r_std_v"] for item in summaries], dtype=float)
    phase_arrays = _phase_scan_arrays(
        params,
        axis,
        residual_mode,
        summaries,
        attempts,
        files,
        initial_attempts,
        initial_files,
        cross_phase_reacquired,
        r_mean,
        r_std,
        actual_rate,
    )
    if residual_mode:
        primary, payload = _residual_phase_payload(
            params,
            axis,
            r_mean,
            mode=mode,
            phase_target=phase_target,
        )
        fit_success, selected_phase = primary.success, primary.selected_phase_deg
        rejection_reasons: list[str] = []
    else:
        x_mean, y_mean, quadrature_base = _quadrature_phase_arrays(
            summaries
        )
        quadrature_fit, quadrature_arrays = fit_quadrature_phase_scan(
            axis,
            x_mean,
            y_mean,
            r_squared_min=params.phase_fit_r_squared_min,
            amplitude_sigma_min=params.phase_fit_amplitude_sigma_min,
        )
        assert cross_phase_report is not None
        quadrature_fit = _reject_cross_phase_outlier_fit(
            quadrature_fit,
            cross_phase_report,
        )
        quadrature_base.update(
            {
                "cross_phase_initial_residual_v": np.asarray(
                    cross_phase_report["initial_detection"][
                        "residual_v"
                    ],
                    dtype=float,
                ),
                "cross_phase_final_residual_v": np.asarray(
                    cross_phase_report["final_detection"]["residual_v"],
                    dtype=float,
                ),
                **quadrature_arrays,
            }
        )
        phase_arrays.update(quadrature_base)
        payload = _quadrature_phase_payload(
            params,
            axis,
            mode=mode,
            phase_target=phase_target,
            dummy_file=dummy_file,
            quadrature_fit=quadrature_fit,
            cross_phase_report=cross_phase_report,
        )
        fit_success, selected_phase = quadrature_fit.success, quadrature_fit.selected_phase_deg
        rejection_reasons = list(quadrature_fit.rejection_reasons)
    save_scan(run_dir.raw / "phase_scan.npz", phase_arrays)
    (run_dir.results / "phase_calibration.yaml").write_text(
        yaml.safe_dump(payload, allow_unicode=True, sort_keys=False),
        encoding="utf-8",
    )
    plot_phase_calibration(run_dir.raw, run_dir.results, payload)
    if not residual_mode and not fit_success:
        raise RPointQualityError(
            "Y RF 正交相位拟合不合格: "
            + "；".join(rejection_reasons)
        )
    if residual_mode and not fit_success:
        return float("nan"), payload
    return float(selected_phase), payload
