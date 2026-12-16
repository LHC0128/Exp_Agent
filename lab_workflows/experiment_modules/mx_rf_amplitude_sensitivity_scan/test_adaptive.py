import numpy as np
import pytest

from .adaptive import locate


@pytest.mark.parametrize("peak", [-15.25, 15.25, 0.])
def test_sharp(peak):
    point, grid, z = locate(0, lambda x: (1+2j)*np.tanh((x-peak)/1.5))
    assert point["command_deg"] == pytest.approx(peak % 360)
    assert point["slope_v_per_rad"] == pytest.approx(np.sqrt(5)/np.deg2rad(1.5), rel=.03)
    assert point["half_width_deg"] < 2
    assert point["extensions"] == int(peak != 0)
    assert np.all(np.diff(grid) > 0) and len(z) == len(grid)


def test_unbracketed():
    with pytest.raises(ValueError, match="未被包围"):
        locate(0, lambda x: np.exp(x/12))


def test_unresolved():
    with pytest.raises(ValueError, match="未收敛"):
        locate(0, lambda x: np.tanh(x/.05))


def test_broad_response_reuses_first_grid():
    calls = []

    def sample(x):
        calls.append(x)
        return np.sin(np.deg2rad(x)) + .0013j * np.cos(2*np.pi*x)

    point, _, _ = locate(0, sample)
    assert len(calls) == 61
    assert point["half_width_deg"] == 3
    assert point["slope_v_per_rad"] == pytest.approx(1, rel=.01)
    assert max(point["relative_rms"], point["window_change"]) <= .03
    calls.clear()
    with pytest.raises(ValueError, match="未收敛"):
        locate(0, sample, method="adaptive-v1")
    assert len(calls) == 136


def test_ten_degree_fallback_keeps_v2_replay():
    def sample(x):
        return np.sin(np.deg2rad(x)) + .0047j * np.cos(2*np.pi*x)

    point, grid, _ = locate(0, sample)
    assert len(grid) == 61 and point["half_width_deg"] == 10
    assert max(point["relative_rms"], point["window_change"]) <= .03
    with pytest.raises(ValueError, match="未收敛"):
        locate(0, sample, method="adaptive-v2")


def test_window_change_alone_triggers_widening_only_in_v4():
    def sample(x):
        return x + .06*np.sin(1.5*x)

    point, grid, _ = locate(0, sample)
    assert len(grid) == 61 and point["half_width_deg"] == 4
    assert max(point["relative_rms"], point["window_change"]) <= .03
    prior, _, _ = locate(0, sample, method="adaptive-v3")
    assert prior["step_deg"] == .25 and prior["half_width_deg"] == 1
