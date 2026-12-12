"""SDS 自动量程波形采集的无硬件回归：尝试序列、取消点与最终校验。"""

from types import SimpleNamespace
from unittest.mock import Mock

import numpy as np
import pytest
from sds_acquisition import AcquisitionConfig, ChannelConfig

from .common import WorkflowCancelled
from .steps.scope_waveform import (
    ScopeAutoRangeState,
    ScopeCaptureSettings,
    acquire_autoranged_waveform,
)


def make_settings(**overrides):
    values = dict(
        sample_rate_sa_s=500_000.0,
        duration_s=0.002,
        pd_channel=2,
        trigger_mode="AUTO",
        initial_scale_v_div=0.1,
        offset_v=0.0,
        vertical_divisions=8,
        scale_min_v_div=0.001,
        scale_max_v_div=10.0,
        auto_range_low_fraction=0.1,
        auto_range_high_fraction=0.9,
        auto_offset_tolerance_fraction=0.05,
        auto_range_max_attempts=3,
        welch_nperseg=64,
        maximum_frequency_hz=10_000.0,
    )
    values.update(overrides)
    return ScopeCaptureSettings(**values)


def make_scope_config(scale: float = 0.1, offset: float = 0.0) -> AcquisitionConfig:
    channels = [
        ChannelConfig(number=number, enabled=number == 2, scale=scale, offset=offset)
        for number in range(1, 5)
    ]
    return AcquisitionConfig(sampling_rate=500_000.0, sampling_time=0.002, channels=channels)


def waveform(min_v: float, max_v: float, *, points: int = 512, rate: float = 500_000.0):
    voltage = np.linspace(min_v, max_v, points)
    return SimpleNamespace(voltage=voltage, time=np.arange(points) / rate)


class FakeScope:
    """只实现自动量程使用的通道读写。"""

    def __init__(self, scale: float = 0.1, offset: float = 0.0):
        self.scale = scale
        self.offset = offset
        self.scale_writes: list[tuple[int, float]] = []
        self.offset_writes: list[tuple[int, float]] = []
        self.scale_readback: float | None = None
        self.offset_readback: float | None = None

    def set_channel_scale(self, channel: int, scale: float) -> None:
        self.scale_writes.append((channel, scale))
        self.scale = scale

    def get_channel_scale(self, channel: int) -> float:
        return self.scale if self.scale_readback is None else self.scale_readback

    def set_channel_offset(self, channel: int, offset: float) -> None:
        self.offset_writes.append((channel, offset))
        self.offset = offset

    def get_channel_offset(self, channel: int) -> float:
        return self.offset if self.offset_readback is None else self.offset_readback


class FakeCapture:
    """按调用次数返回预设波形，超出后重复最后一个。"""

    def __init__(self, waveforms):
        self._waveforms = list(waveforms)
        self.calls = 0

    def __call__(self):
        self.calls += 1
        return self._waveforms[min(self.calls - 1, len(self._waveforms) - 1)]


def channel_config(config: AcquisitionConfig, number: int) -> ChannelConfig:
    return next(item for item in config.channels if item.number == number)


def test_accepts_stable_waveform_without_writing():
    settings = make_settings()
    scope_config = make_scope_config()
    scope = FakeScope(scale=0.1)
    capture = FakeCapture([waveform(-0.1, 0.1)])
    payload = acquire_autoranged_waveform(
        settings, scope_config, scope,
        ScopeAutoRangeState(scale_v_div=0.1, offset_v=0.0),
        capture=capture, check_cancelled=lambda: None,
    )

    assert capture.calls == 1
    assert scope.scale_writes == []
    assert scope.offset_writes == []
    assert payload["attempt_count"] == 1
    np.testing.assert_allclose(payload["attempt_scales_v_div"], [0.1])
    np.testing.assert_allclose(payload["attempt_offsets_v"], [0.0])
    np.testing.assert_allclose(payload["attempt_min_v"], [-0.1])
    np.testing.assert_allclose(payload["attempt_max_v"], [0.1])
    np.testing.assert_allclose(payload["attempt_center_v"], [0.0])
    np.testing.assert_allclose(payload["attempt_peak_deviation_v"], [0.1])
    assert payload["scale_used_v_div"] == 0.1
    assert payload["offset_used_v"] == 0.0
    assert payload["next_scale_v_div"] == 0.1
    assert payload["next_offset_v"] == 0.0
    assert payload["actual_rate_sa_s"] == pytest.approx(500_000.0)
    assert payload["actual_duration_s"] == pytest.approx(511 / 500_000.0)
    np.testing.assert_allclose(payload["voltage_v"], np.linspace(-0.1, 0.1, 512))
    assert payload["result"] is capture._waveforms[0]
    assert channel_config(scope_config, 2).scale == 0.1


def test_shrinks_range_until_waveform_fills_enough_of_display():
    settings = make_settings()
    scope_config = make_scope_config(scale=0.4)
    scope = FakeScope(scale=0.4)
    capture = FakeCapture([waveform(-0.05, 0.05)])
    payload = acquire_autoranged_waveform(
        settings, scope_config, scope,
        ScopeAutoRangeState(scale_v_div=0.4, offset_v=0.0),
        capture=capture, check_cancelled=lambda: None,
    )

    assert capture.calls == 3
    assert scope.scale_writes == [(2, 0.2), (2, 0.1)]
    assert scope.offset_writes == []
    np.testing.assert_allclose(payload["attempt_scales_v_div"], [0.4, 0.2, 0.1])
    assert payload["scale_used_v_div"] == 0.1
    assert payload["next_scale_v_div"] == 0.1
    assert channel_config(scope_config, 2).scale == 0.1


def test_writes_offset_and_reads_it_back():
    settings = make_settings()
    scope_config = make_scope_config(scale=0.1)
    scope = FakeScope(scale=0.1)
    capture = FakeCapture([waveform(0.8, 1.0)])
    auto_range = ScopeAutoRangeState(scale_v_div=0.1, offset_v=0.0)
    payload = acquire_autoranged_waveform(
        settings, scope_config, scope, auto_range,
        capture=capture, check_cancelled=lambda: None,
    )

    assert capture.calls == 2
    assert scope.scale_writes == []
    assert scope.offset_writes == [(2, pytest.approx(-0.9))]
    np.testing.assert_allclose(payload["attempt_offsets_v"], [0.0, -0.9])
    assert payload["offset_used_v"] == pytest.approx(-0.9)
    assert payload["next_offset_v"] == pytest.approx(-0.9)
    assert auto_range.offset_v == pytest.approx(-0.9)
    assert channel_config(scope_config, 2).offset == pytest.approx(-0.9)


def test_offset_change_suppresses_shrink_that_would_clip_display():
    settings = make_settings(auto_range_max_attempts=1)
    scope_config = make_scope_config(scale=0.4)
    scope = FakeScope(scale=0.4)
    payload = acquire_autoranged_waveform(
        settings, scope_config, scope,
        ScopeAutoRangeState(scale_v_div=0.4, offset_v=0.0),
        capture=FakeCapture([waveform(1.6, 1.7)]), check_cancelled=lambda: None,
    )

    assert scope.scale_writes == []
    assert scope.offset_writes == [(2, pytest.approx(-1.65))]
    assert payload["scale_used_v_div"] == 0.4
    assert payload["offset_used_v"] == 0.0
    assert payload["next_scale_v_div"] == 0.4
    assert payload["next_offset_v"] == pytest.approx(-1.65)
    assert payload["attempt_count"] == 1


def test_cancellation_is_checked_at_each_attempt_before_capture():
    settings = make_settings()
    scope = FakeScope(scale=0.4)
    capture = FakeCapture([waveform(-0.05, 0.05)])
    check_cancelled = Mock(side_effect=[None, WorkflowCancelled("自动量程取消")])
    with pytest.raises(WorkflowCancelled):
        acquire_autoranged_waveform(
            settings, make_scope_config(scale=0.4), scope,
            ScopeAutoRangeState(scale_v_div=0.4, offset_v=0.0),
            capture=capture, check_cancelled=check_cancelled,
        )

    assert check_cancelled.call_count == 2
    assert capture.calls == 1
    assert scope.scale_writes == [(2, 0.2)]


@pytest.mark.parametrize("case, match", [
    ("samples", "有效样本数"),
    ("nonfinite", "非有限值"),
    ("scale_readback", "通道量程无效"),
    ("offset_readback", "通道偏置不是有限值"),
    ("no_result", "未获得有效波形"),
    ("time_size", "长度不一致"),
    ("sample_interval", "采样间隔无效"),
    ("nyquist", "Nyquist"),
])
def test_rejects_invalid_attempt_or_final_waveform(case, match):
    settings = make_settings()
    scope_config = make_scope_config()
    scope = FakeScope(scale=0.1)
    capture = FakeCapture([waveform(-0.1, 0.1)])
    auto_range = ScopeAutoRangeState(scale_v_div=0.1, offset_v=0.0)

    if case == "samples":
        capture = FakeCapture([waveform(-0.1, 0.1, points=32)])
    elif case == "nonfinite":
        bad = waveform(-0.1, 0.1)
        bad.voltage = np.array(bad.voltage, dtype=float)
        bad.voltage[0] = np.nan
        capture = FakeCapture([bad])
    elif case == "scale_readback":
        scope_config = make_scope_config(scale=0.4)
        scope = FakeScope(scale=0.4)
        scope.scale_readback = float("inf")
        auto_range = ScopeAutoRangeState(scale_v_div=0.4, offset_v=0.0)
        capture = FakeCapture([waveform(-0.05, 0.05)])
    elif case == "offset_readback":
        scope.offset_readback = float("nan")
        capture = FakeCapture([waveform(0.8, 1.0)])
    elif case == "no_result":
        settings = make_settings(auto_range_max_attempts=0)
    elif case == "time_size":
        good = waveform(-0.1, 0.1)
        good.time = np.arange(good.voltage.size - 1) / 500_000.0
        capture = FakeCapture([good])
    elif case == "sample_interval":
        good = waveform(-0.1, 0.1)
        good.time = np.zeros_like(good.time)
        capture = FakeCapture([good])
    elif case == "nyquist":
        settings = make_settings(maximum_frequency_hz=300_000.0)

    with pytest.raises(RuntimeError, match=match):
        acquire_autoranged_waveform(
            settings, scope_config, scope, auto_range,
            capture=capture, check_cancelled=lambda: None,
        )
