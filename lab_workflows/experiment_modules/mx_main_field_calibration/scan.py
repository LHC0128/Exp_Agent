"""Mx 主磁场标定扫描轴。"""

from __future__ import annotations

import numpy as np

from .models import MxMainFieldCalibrationParams


def build_main_field_axis(params: MxMainFieldCalibrationParams) -> np.ndarray:
    """实际扫描的电流点；跨零扫描时不含过零附近扫频下限不大于 0 Hz 的点。"""
    return np.asarray(params.scan_currents_ma(), dtype=float)


def predicted_center_hz(
    params: MxMainFieldCalibrationParams, current_ma: float
) -> float:
    """预测共振频率，恒为正；场的符号见 ``params.signed_center_hz``。"""
    return abs(params.signed_center_hz(current_ma))


def build_frequency_axis(
    params: MxMainFieldCalibrationParams, current_ma: float
) -> np.ndarray:
    center = predicted_center_hz(params, current_ma)
    count = int(
        round(2.0 * params.frequency_half_width_hz / params.frequency_step_hz)
    )
    return np.linspace(
        center - params.frequency_half_width_hz,
        center + params.frequency_half_width_hz,
        count + 1,
        dtype=float,
    )
