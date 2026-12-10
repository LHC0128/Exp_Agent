"""跨相位异常点识别与单次定点重采。"""

from __future__ import annotations

from typing import Any

import numpy as np

from ...experiment_runtime import check_cancelled
from ...steps.mx_z_optimal_control import rearm_y_rf as _rearm_y_rf
from .acquisition_points import _acquire_valid_rxy_point, _rxy_summary_arrays
from .models import MxZOptimalControlRFParams
from .phase import detect_complex_phase_outliers


def _reacquire_phase_outliers_once(
    params: MxZOptimalControlRFParams,
    run_dir: Any,
    devices: dict[str, Any],
    channels: dict[str, int],
    axis: np.ndarray,
    summaries: list[dict[str, float]],
    attempts: list[int],
    files: list[str],
    *,
    actual_rate: float,
    device_id: str,
    point_acquirer=None,
) -> tuple[dict[str, Any], list[int], list[str], np.ndarray]:
    """识别跨相位异常点，并对每个具体异常相位定点重采一次。"""
    x_mean, y_mean, complex_std = _rxy_summary_arrays(summaries)
    initial = detect_complex_phase_outliers(
        axis,
        x_mean,
        y_mean,
        complex_std,
        sigma_threshold=params.phase_outlier_sigma_threshold,
    )
    initial_attempts = list(attempts)
    initial_files = list(files)
    reacquired = np.zeros(axis.size, dtype=bool)
    replacement_files: list[str] = []
    too_many = (
        len(initial.outlier_indices)
        > params.phase_outlier_max_reacquire_points
    )
    indices_to_reacquire = (
        ()
        if too_many
        else initial.outlier_indices
    )
    rf = devices["xy_field"]
    for index in indices_to_reacquire:
        check_cancelled()
        phase_deg = float(axis[index])
        original_file = files[index]
        print(
            "跨相位异常点重采 "
            f"{phase_deg:.3f} deg: residual="
            f"{initial.residual_v[index]:.6g} V > "
            f"{initial.threshold_v:.6g} V"
        )

        def set_phase(
            phase_deg: float = phase_deg,
        ) -> None:
            _rearm_y_rf(
                rf,
                channels["y_rf"],
                amplitude_vpp=params.phase_cal_rf_amplitude_vpp,
                phase_deg=phase_deg,
                offset_v=params.y_rf_offset_v,
            )

        summary, attempt, filename = (point_acquirer or _acquire_valid_rxy_point)(
            params,
            run_dir,
            devices,
            channels,
            file_stem=f"phase_{index:04d}_cross_retry",
            metadata={
                "scanned_phase_deg": np.float64(phase_deg),
                "y_rf_burst_phase_deg": np.float64(phase_deg),
                "y_rf_amplitude_vpp": np.float64(
                    params.phase_cal_rf_amplitude_vpp
                ),
                "y_rf_output_on": np.uint8(True),
                "cross_phase_reacquisition": np.uint8(True),
                "replaced_file": np.asarray(original_file),
                "initial_cross_phase_residual_v": np.float64(
                    initial.residual_v[index]
                ),
                "cross_phase_threshold_v": np.float64(
                    initial.threshold_v
                ),
            },
            set_y_rf=set_phase,
            settle_time_s=params.system_settle_s,
            duration_s=params.response_duration_s,
            actual_rate=actual_rate,
            device_id=device_id,
        )
        summaries[index] = summary
        attempts[index] = attempt
        files[index] = filename
        reacquired[index] = True
        replacement_files.append(filename)

    x_mean, y_mean, complex_std = _rxy_summary_arrays(summaries)
    final = detect_complex_phase_outliers(
        axis,
        x_mean,
        y_mean,
        complex_std,
        sigma_threshold=params.phase_outlier_sigma_threshold,
    )
    report = {
        "enabled": True,
        "passes": 1,
        "max_reacquire_points": (
            params.phase_outlier_max_reacquire_points
        ),
        "too_many_initial_outliers": too_many,
        "initial_detection": initial.to_dict(),
        "reacquired_indices": [
            int(index) for index in np.flatnonzero(reacquired)
        ],
        "reacquired_phase_deg": [
            float(axis[index]) for index in np.flatnonzero(reacquired)
        ],
        "original_files": [
            initial_files[index] for index in np.flatnonzero(reacquired)
        ],
        "replacement_files": replacement_files,
        "final_detection": final.to_dict(),
    }
    return report, initial_attempts, initial_files, reacquired
