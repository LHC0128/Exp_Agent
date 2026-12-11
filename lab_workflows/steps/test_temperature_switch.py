"""温控开关带回读与重连重试的写入：假仪器覆盖正常、回读不符、超时重连、重试用尽与限值拦截。"""

import pytest
from pyvisa.constants import StatusCode
from pyvisa.errors import InvalidSession, VisaIOError

from lab_workflows.steps import temperature as step
from lab_workflows.steps.coil_drive_chain import SafetyAbort

LIMITS = {"Temp_Switch": {"min": 0.0, "max": 5.0}}


class FakeSwitch:
    """只实现温控开关会用到的 DG 接口；failures 次 setup_dc 先抛 VISA 超时。"""

    def __init__(self, *, failures: int = 0, readback_offset: float = 0.0, error: Exception | None = None):
        self.failures, self.readback_offset, self.error = failures, readback_offset, error
        self.dc, self.output, self.shape = None, False, "SIN"
        self.events: list[tuple] = []

    def setup_dc(self, volts, *, channel):
        self.events.append(("setup_dc", volts, channel))
        if self.error is not None:
            raise self.error
        if self.failures > 0:
            self.failures -= 1
            raise VisaIOError(StatusCode.error_timeout)
        self.dc, self.shape = volts, "DC"

    def set_output(self, state, *, channel):
        self.events.append(("output", state, channel))
        self.output = state

    def wait_for_operation_complete(self):
        self.events.append(("opc",))

    def get_dc_voltage(self, *, channel):
        return self.dc + self.readback_offset

    def get_output(self, *, channel):
        return self.output

    def get_shape(self, *, channel):
        return self.shape


class ReconnectableSwitch(FakeSwitch):
    close_error: Exception | None = None
    connect_failures = 0

    def connect(self):
        self.events.append(("connect",))
        if self.connect_failures > 0:
            self.connect_failures -= 1
            raise VisaIOError(StatusCode.error_timeout)

    def disconnect(self):
        self.events.append(("disconnect",))
        if self.close_error is not None:
            raise self.close_error


@pytest.fixture(autouse=True)
def _no_sleep(monkeypatch):
    monkeypatch.setattr(step.time, "sleep", lambda _seconds: None)


def _write(device, enabled=True, **kwargs):
    return step.write_temperature_switch_verified(device, enabled, channel=2, limits=LIMITS, **kwargs)


@pytest.mark.parametrize("enabled, volts", [(True, 5.0), (False, 0.0)])
def test_on_and_off_are_dc_with_output_on_and_read_back(enabled, volts):
    device = ReconnectableSwitch()
    assert _write(device, enabled) == {"output": True, "dc_setting_v": volts}
    assert (device.dc, device.output, device.shape) == (volts, True, "DC")
    assert ("connect",) not in device.events


def test_readback_mismatch_aborts_without_retry():
    device = ReconnectableSwitch(readback_offset=0.01)
    with pytest.raises(SafetyAbort, match="未回读为 DC 5 V"):
        _write(device)
    assert ("connect",) not in device.events


def test_visa_timeout_reconnects_then_reads_back():
    device = ReconnectableSwitch(failures=1)
    assert _write(device) == {"output": True, "dc_setting_v": 5.0}
    assert device.events.index(("disconnect",)) < device.events.index(("connect",))
    assert sum(event[0] == "setup_dc" for event in device.events) == 2


def test_failed_close_of_broken_session_still_reconnects():
    device = ReconnectableSwitch(failures=1)
    device.close_error = InvalidSession()
    assert _write(device) == {"output": True, "dc_setting_v": 5.0}
    assert ("connect",) in device.events


def test_reconnect_timeout_counts_as_a_retry():
    device = ReconnectableSwitch(failures=1)
    device.connect_failures = 1
    assert _write(device) == {"output": True, "dc_setting_v": 5.0}
    assert sum(event == ("connect",) for event in device.events) == 2


def test_reconnect_timeouts_exhausted_raise_safety_abort():
    device = ReconnectableSwitch(failures=1)
    device.connect_failures = 5
    with pytest.raises(SafetyAbort, match="状态未确认") as raised:
        _write(device)
    assert isinstance(raised.value.__cause__, VisaIOError)


def test_exhausted_retries_raise_safety_abort_with_visa_cause():
    device = ReconnectableSwitch(failures=5)
    with pytest.raises(SafetyAbort, match="状态未确认") as raised:
        _write(device)
    assert isinstance(raised.value.__cause__, VisaIOError)
    assert sum(event[0] == "setup_dc" for event in device.events) == 3


def test_device_without_reconnect_aborts_on_first_visa_error():
    device = FakeSwitch(failures=1)
    with pytest.raises(SafetyAbort, match="状态未确认") as raised:
        _write(device)
    assert isinstance(raised.value.__cause__, VisaIOError)
    assert sum(event[0] == "setup_dc" for event in device.events) == 1


def test_non_visa_error_propagates_unchanged():
    device = ReconnectableSwitch(error=RuntimeError("驱动内部错误"))
    with pytest.raises(RuntimeError, match="驱动内部错误"):
        _write(device)
    assert ("connect",) not in device.events


def test_limit_violation_blocks_any_write():
    device = ReconnectableSwitch()
    with pytest.raises(ValueError, match="安全拦截"):
        _write(device, on_voltage=6.0)
    assert device.events == []
