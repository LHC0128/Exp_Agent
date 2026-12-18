"""6221 最优控制写入前的安全限值门：未登记上下限即拒绝，不触碰仪器。"""
from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from lab_workflows.steps import keithley_6221


def _configure(source, applied):
    return keithley_6221.configure_keithley_6221_optimal_control(
        source, SimpleNamespace(repeat_frequency_hz=1000.0), applied, current_range_ma=20.0, compliance_v=1.0)


@pytest.mark.parametrize("limits", [{}, {"keithley_6221_main_field": {"min": -100.0}}])
def test_missing_limit_refuses_before_touching_source(monkeypatch, limits):
    monkeypatch.setattr(keithley_6221, "load_safety_limits", lambda: limits)
    source = MagicMock()
    with pytest.raises(ValueError, match="未在 params/safety_limits.yaml 登记上下限"):
        _configure(source, SimpleNamespace(minimum_ma=-1.0, maximum_ma=1.0))
    assert source.mock_calls == []


def test_registered_limit_still_bounds_current(monkeypatch):
    monkeypatch.setattr(keithley_6221, "load_safety_limits",
                        lambda: {"keithley_6221_main_field": {"min": -100.0, "max": 100.0}})
    source = MagicMock()
    with pytest.raises(ValueError, match="高于上限"):
        _configure(source, SimpleNamespace(minimum_ma=-1.0, maximum_ma=150.0))
    assert source.mock_calls == []


def test_repository_params_no_longer_register_6221():
    assert "keithley_6221_main_field" not in keithley_6221.load_safety_limits()
