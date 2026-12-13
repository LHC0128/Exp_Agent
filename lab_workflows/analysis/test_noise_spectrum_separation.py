"""``fit_noise_separation`` 合成数据回归：二维 Lorentzian 参数、失败列插值与输入校验。"""

from __future__ import annotations

import numpy as np
import pytest

from .noise_spectrum_separation import NoiseSeparationResult, fit_noise_separation, lorentzian_vs_control

GAMMA_HZ = 300.0
AMPLITUDE = 1.0e7
CONTROL_AXIS_HZ = np.linspace(-3000.0, 3000.0, 61)


def synthetic_matrix(frequencies, *, flat_indices=()):
    """按同一 gamma/振幅生成二维控制频率 PSD，并叠加固定种子的微小噪声。"""
    rng = np.random.default_rng(7)
    matrix = np.empty((CONTROL_AXIS_HZ.size, np.asarray(frequencies).size))
    for index, fixed_frequency in enumerate(frequencies):
        if index in flat_indices:
            matrix[:, index] = 0.0
            continue
        matrix[:, index] = lorentzian_vs_control(
            CONTROL_AXIS_HZ, GAMMA_HZ, AMPLITUDE, 0.0, 0.0, float(fixed_frequency)
        ) + rng.normal(0.0, 0.01, CONTROL_AXIS_HZ.size)
    return matrix


def test_fit_recovers_control_lorentzian_parameters():
    frequencies = np.asarray([300.0, 1000.0, 3000.0])
    result = fit_noise_separation(synthetic_matrix(frequencies), frequencies, CONTROL_AXIS_HZ)
    assert isinstance(result, NoiseSeparationResult)
    assert result.parameters.shape == (frequencies.size, 4)
    assert result.fit_mask.all()
    assert not result.interpolated_mask.any()
    np.testing.assert_allclose(result.s_beta, result.parameters[:, 1])
    np.testing.assert_allclose(result.n_s1, result.parameters[:, 2])
    np.testing.assert_allclose(result.parameters[:, 0], GAMMA_HZ, rtol=1e-2)
    np.testing.assert_allclose(result.parameters[:, 1], AMPLITUDE, rtol=1e-2)
    np.testing.assert_allclose(result.parameters[:, 2], 0.0, atol=1e-2)
    np.testing.assert_allclose(result.parameters[:, 3], 0.0, atol=0.2)
    assert np.all(np.isfinite(result.uncertainties))


def test_failed_column_is_interpolated_and_half_width_bounds_apply():
    frequencies = np.asarray([300.0, 700.0, 1000.0, 3000.0])
    matrix = synthetic_matrix(frequencies, flat_indices={1})
    result = fit_noise_separation(matrix, frequencies, CONTROL_AXIS_HZ)
    np.testing.assert_array_equal(result.fit_mask, [True, False, True, True])
    np.testing.assert_array_equal(result.interpolated_mask, [False, True, False, False])
    assert np.all(np.isfinite(result.parameters[1]))
    bounded = fit_noise_separation(matrix, frequencies, CONTROL_AXIS_HZ, fit_half_width_hz=1500.0)
    np.testing.assert_array_equal(bounded.fit_mask, result.fit_mask)
    np.testing.assert_allclose(bounded.parameters[bounded.fit_mask, 0], GAMMA_HZ, rtol=1e-2)
    assert np.all(np.isfinite(bounded.uncertainties[bounded.fit_mask]))


@pytest.mark.parametrize("change", ["ndim", "shape", "control_order", "peak_margin"])
def test_invalid_inputs_are_rejected(change):
    frequencies = np.asarray([300.0, 1000.0, 3000.0])
    matrix = synthetic_matrix(frequencies)
    control = CONTROL_AXIS_HZ.copy()
    kwargs = {}
    if change == "ndim":
        matrix = matrix[:, :, None]
    elif change == "shape":
        matrix = matrix[:, :-1]
    elif change == "control_order":
        control[::-1] = control
    else:
        kwargs["peak_margin_hz"] = 0.0
    with pytest.raises(ValueError):
        fit_noise_separation(matrix, frequencies, control, **kwargs)
