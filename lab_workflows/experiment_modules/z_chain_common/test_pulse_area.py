"""用已知面积和不同沿宽核对三个实验的单位与默认转角。"""

import pytest

from ..bperp_null.models import BperpNullParams
from ..pi_pulse_calibration.models import PiPulseCalibrationParams
from ..pi_width_scan.models import PiWidthScanParams
from .pulse_area import predicted_width_us


@pytest.mark.parametrize("edge", [0.5, 1.0, 2.5])
def test_prediction_consistency(edge):
    # 500 Hz/mA × 100 mA = 50 kHz，半周等效时长 10 μs。
    assert predicted_width_us(1, coil_constant_hz_per_ma=500, peak_current_ma=100, edge_us=edge) == 10 + edge
    z = dict(coil_constant_hz_per_ma=500, z_peak_current_ma=100, z_pulse_edge_us=edge)
    width = PiWidthScanParams(**z, target_angle_pi=0.5)
    calibration = PiPulseCalibrationParams(
        coil_constant_hz_per_ma=500, pulse_peak_current_ma=100, pulse_edge_us=edge, target_angle_pi=0.5,
    )
    null = BperpNullParams(**z)
    assert width.predicted_width_us() == calibration.predicted_width_us() == 5 + edge
    assert null.predicted_width_us() == 10 + edge
    for params in (width, calibration, null):
        assert params.predicted_width_us(1.5) == pytest.approx(15 + edge)
