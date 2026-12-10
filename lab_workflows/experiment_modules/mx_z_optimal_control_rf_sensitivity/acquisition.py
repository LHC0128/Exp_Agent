"""真实校相、幅度与噪声采集；恢复温控后才写盘。"""
from __future__ import annotations
from dataclasses import replace
from pathlib import Path
from typing import Any
import numpy as np
import yaml
from ...experiment_runtime import check_cancelled
from ...steps import configure_fixed_dc_field
from .models import MxZOptimalControlRFParams
from ...steps.acquisition_window import DeferredAcquisitionWrites
from ...steps.dispersion import save_scan
from ..mx_y_rf_sensitivity.acquisition import acquire_r, acquire_rxy, summarize_r, summarize_rxy
from ..mx_y_rf_sensitivity.scan import build_amplitude_axis
from ..mx_y_rf_sensitivity.workflow import RPointQualityError, _acquire_noise, _acquire_valid_r_point, _temperature_gated_acquire
from ...steps.mx_z_optimal_control import (
    validate_y_rf_envelope as _validate_y_rf_envelope, rearm_y_rf as _rearm_y_rf,
)
from .excitation import _rearm_control
from .phase import detect_complex_phase_outliers, fit_phase_scan, fit_quadrature_phase_scan, paired_phase_order
from .phase_plot import plot_phase_calibration

from .acquisition_amplitude import _acquire_amplitude_scan, _acquire_control_noise
from .acquisition_outliers import _reacquire_phase_outliers_once
from .acquisition_phase_calibration import (
    _acquire_phase_scan,
    _quadrature_phase_arrays,
    _quadrature_phase_payload,
    _reject_cross_phase_outlier_fit,
    _residual_phase_payload,
)
from .acquisition_phase_scan import (
    _acquire_phase_dummy_point,
    _acquire_phase_scan_point,
    _acquire_phase_scan_points,
    _phase_point_metadata,
    _phase_point_setter,
    _phase_scan_arrays,
    _phase_scan_axis,
    _restore_residual_phase_outputs,
)
from .acquisition_points import _acquire_valid_rxy_point, _rxy_summary_arrays, _save_rxy_point
