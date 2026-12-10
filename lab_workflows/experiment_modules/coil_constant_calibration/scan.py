"""采集侧的电流预测与驱动电压换算；纯函数，不连接仪器。"""
from __future__ import annotations

from .models import CoilConstantCalibrationParams


def drive_voltage_for_current(params: CoilConstantCalibrationParams, current_ma: float, *,
                              amps_per_drive_volt: float, offset_a: float = 0.0) -> float:
    """按实测直流 I–V 反算驱动电压：I = k·V + I_offset。"""
    if amps_per_drive_volt <= 0:
        raise ValueError("实测 I/V 必须为正")
    return (float(current_ma) * 1e-3 - float(offset_a)) / float(amps_per_drive_volt)
