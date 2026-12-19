"""基础正弦载波：MFLI 独立输出相位与故障关断、DG 通道后端（假节点）。"""
from types import SimpleNamespace

import pytest

from ...steps import field_drive
from ...steps.field_drive import DgChannelDrive, MfliOutputDrive
from . import basic_carrier as bc

Y_KEY = "Y_magnetic_field"

KEY = "fake_signal_output_0"
OUT = "/fake/sigouts/0/"
REF = "/fake/demods/0/phaseshift"
PHASE = "/fake/demods/1/phaseshift"


class Fake:
    model = "MFLI"
    device_id = "fake"

    def __init__(self):
        self.capabilities = dict(options=[], demodulators=1, oscillators=1, max_frequency_hz=500000)
        self.values = {REF: 20.911, OUT + "add": 0, OUT + "diff": 0, OUT + "imp50": 0}
        self.writes = []
        self.ignore = None
        self.coupled = False

    def set_int(self, node, value):
        self.writes.append((node, value))
        if node != self.ignore:
            self.values[node] = value
        if self.coupled and node == PHASE:
            self.values[REF] = value

    set_double = set_int

    def get_int(self, node):
        return self.values[node]

    get_double = get_int

    def sync(self):
        pass

    def get_extclk(self):
        return True


@pytest.fixture
def case(monkeypatch):
    device = Fake()
    params = SimpleNamespace(y_bias_v=0.1, y_carrier_vpk=0.25, y_rf_vpp=0.5, y_rf_freq_hz=5000,
                             demod_idx=0, skip_frequency_response=True,
                             y_output_envelope=lambda **kw: (-0.15, 0.35))
    entry = {"instrument": "lockin_amplifier", "model": "MFLI", "device_id": "fake", "device_library_id": "fake",
             "signal_output_idx": 0}
    drive = MfliOutputDrive(Y_KEY, entry, device, capabilities=frozenset({"dc", "sine"}),
                            needs=frozenset({"sine"}), root=None)
    ctx = SimpleNamespace(params=params, root=None, devices={"hf2": device, "drives": {Y_KEY: drive}},
                          carrier=None, outputs={}, state={}, mapping={"lockin_demod0": {"device_library_id": "fake"}})
    limits = {KEY: {"min": -1, "max": 1}, Y_KEY: {"min": -20, "max": 20}}
    monkeypatch.setattr(bc, "load_safety_limits", lambda root: limits)
    monkeypatch.setattr(field_drive, "load_safety_limits", lambda root=None: limits)
    return bc.BasicCarrier(ctx), device, limits


@pytest.mark.parametrize("readback", [0.10000000149011612, 0.100001, 1.0])
def test_small_range_readback(case, readback):
    c, d, _ = case
    p = c.ctx.params
    p.y_bias_v, p.y_rf_vpp, p.y_carrier_vpk = 0.0, 0.05, 0.025
    p.y_output_envelope = lambda **kw: (-0.025, 0.025)
    d.ignore = OUT + "range"
    d.values[d.ignore] = readback
    if readback == 0.10000000149011612:
        c.begin()
        assert d.values[OUT + "on"] == 1
    else:
        with pytest.raises(bc.SafetyAbort):
            c.begin()
        assert (OUT + "on", 1) not in d.writes


@pytest.mark.parametrize("readback,limit,accepted", [
    (1.49993896484375, 10.0, True),
    (1.500099, 10.0, True),
    (1.500101, 10.0, False),
    (1.500061, 1.5, False),
])
def test_large_range_amplitude_readback(case, readback, limit, accepted):
    c, d, limits = case
    p = c.ctx.params
    p.y_bias_v, p.y_rf_vpp, p.y_carrier_vpk = 0.0, 3.0, 1.5
    p.y_output_envelope = lambda **kw: (-1.5, 1.5)
    limits[KEY] = {"min": -limit, "max": limit}
    d.ignore = OUT + "amplitudes/1"
    d.values[d.ignore] = readback
    if accepted:
        c.begin()
        assert c.verify(output=True)["carrier_vpk"] == readback
    else:
        with pytest.raises(bc.SafetyAbort):
            c.begin()
        assert (OUT + "on", 1) not in d.writes


def test_small_range_amplitude_stays_strict(case):
    c, d, _ = case
    d.ignore = OUT + "amplitudes/1"
    d.values[d.ignore] = 0.250061
    with pytest.raises(bc.SafetyAbort):
        c.begin()
    assert (OUT + "on", 1) not in d.writes


def test_frequency_change_preserves_both_phases(case):
    c, d, _ = case
    c.begin(phase_deg=45)
    d.writes.clear()
    assert c.set_rf_frequency(7000)["carrier_hz"] == 7000
    assert d.writes == [(c.osc, 7000)]
    assert c.ctx.state["carrier"]["frequency_hz"] == 7000
    assert d.values[REF] == 20.911 and d.values[PHASE] == 45


@pytest.mark.parametrize("freq", [7000, 500001, 0, float("nan")])
def test_frequency_failure_shuts_down(case, freq):
    c, d, _ = case
    c.begin()
    d.ignore = c.osc
    with pytest.raises(bc.SafetyAbort):
        c.set_rf_frequency(freq)
    assert d.values[OUT + "on"] == d.values[OUT + "amplitudes/1"] == 0


@pytest.mark.parametrize("pulse", [False, True])
def test_independent_phases(case, pulse):
    c, d, _ = case
    if pulse:
        del c.ctx.params.demod_idx
        c.ctx.params.demod0_idx = 0
    assert c.begin(phase_deg=-15)["command_deg"] == 345
    assert d.values[REF] == 20.911
    assert d.values[OUT + "amplitudes/1"] == 0.25
    assert d.values["/fake/oscs/0/freq"] == 5000
    assert all("/mods/" not in path and path != REF for path, _ in d.writes)
    if pulse:
        c.ctx.carrier = c
    else:
        c = bc.BasicCarrier(c.ctx)
    d.values[REF] = 38.5
    d.writes.clear()
    assert c.set_phase(370) == 10
    assert d.writes == [(PHASE, 10)]
    assert c.verify(output=True)["demod_phase_deg"] == 38.5
    bc.shutdown(c.ctx)
    assert c.ctx.state["shutdown_readbacks"][KEY]["output"] is False
    assert all(d.values[OUT + k] == 0 for k in ("on", "enables/1", "amplitudes/1", "offset"))


@pytest.mark.parametrize("bad", [{}, {"min": -1}, {"min": -1, "max": 0.3}, {"min": -1, "max": float("nan")}])
def test_require_limits_and_total_envelope(case, bad):
    c, d, limits = case
    limits[KEY] = bad
    with pytest.raises(ValueError):
        c.begin()
    assert not d.writes


@pytest.mark.parametrize("node", ["diff", "imp50", "add"])
def test_unsafe_load_rejected(case, node):
    c, d, _ = case
    d.values[OUT + node] = 1
    with pytest.raises(bc.SafetyAbort):
        c.begin()
    assert (OUT + "on", 1) not in d.writes


@pytest.mark.parametrize("coupled", [True, False])
def test_phase_failure_shuts_down(case, coupled):
    c, d, _ = case
    c.begin()
    d.coupled = coupled
    d.ignore = None if coupled else PHASE
    with pytest.raises(bc.SafetyAbort, match="回读不符"):
        c.set_phase(42)
    assert d.values[OUT + "on"] == 0
    assert c.ctx.carrier is None


def test_before_enable(case):
    c, d, _ = case
    d.values[PHASE] = 12
    d.ignore = PHASE
    with pytest.raises(bc.SafetyAbort, match="回读不符"):
        c.begin()
    assert (OUT + "on", 1) not in d.writes


def test_unconfirmed_off(case):
    c, d, _ = case
    c.begin()
    d.ignore = OUT + "on"
    with pytest.raises(bc.SafetyAbort, match="收尾未通过"):
        c.shutdown()
    assert d.values[OUT + "enables/1"] == 0
    # 驱动层收尾：关输出未确认时照常把混频幅度与偏置写 0（归零是安全态）。
    assert d.values[OUT + "offset"] == 0
    assert c.ctx.state["shutdown_readbacks"][KEY]["errors"]


class FakeDG:
    """DG 通道假对象：按通道记录正弦设定与输出开关，读回即写入值。"""

    def __init__(self):
        self.channel = 2
        self.state = dict(shape="SIN", frequency=0.0, amplitude=0.0, offset=0.0, phase=0.0, output=False,
                          burst=False, mod=False)
        self.calls = []

    def set_burst_state(self, value, channel=None):
        self.state["burst"] = bool(value)

    def set_mod_state(self, value, channel=None):
        self.state["mod"] = bool(value)

    def setup_sine(self, freq, amplitude, offset=0.0, phase=0.0, channel=None):
        self.calls.append(("sine", channel, freq, amplitude, offset, phase))
        self.state.update(shape="SIN", frequency=freq, amplitude=amplitude, offset=offset, phase=phase)

    def setup_dc(self, volts, channel=None):
        self.calls.append(("dc", channel, volts))
        self.state.update(shape="DC", offset=volts, amplitude=0.0)

    def set_output(self, value, channel=None):
        self.calls.append(("output", channel, bool(value)))
        self.state["output"] = bool(value)

    def set_frequency(self, value, channel=None):
        self.state["frequency"] = value

    def set_phase_adjust(self, value, channel=None):
        self.calls.append(("phase", channel, value))
        self.state["phase"] = value

    def get_output(self, channel=None):
        return self.state["output"]

    def get_shape(self, channel=None):
        return self.state["shape"]

    def get_burst_state(self, channel=None):
        return self.state["burst"]

    def get_mod_state(self, channel=None):
        return self.state["mod"]

    def get_offset(self, channel=None):
        return self.state["offset"]

    def get_amplitude(self, channel=None):
        return self.state["amplitude"]

    def get_frequency(self, channel=None):
        return self.state["frequency"]

    def get_phase_adjust(self, channel=None):
        return self.state["phase"]


def test_dg_backend_follows_readout_oscillator(case):
    """Y 接 DG 通道：同一份基础载波代码输出正弦，读出 Osc 0 跟随载波频率，MFLI 信号输出不被写。"""
    c, d, limits = case
    dg = FakeDG()
    entry = {"instrument": "signal_generator", "model": "DG4000", "resource": "dg", "channel": 2}
    c.ctx.devices["drives"][Y_KEY] = DgChannelDrive(Y_KEY, entry, dg, capabilities=frozenset({"dc", "sine"}),
                                                    needs=frozenset({"sine"}), root=None)
    carrier = bc.BasicCarrier(c.ctx)
    session = carrier.begin(phase_deg=30)
    assert session["command_deg"] == 30 and dg.state["output"] is True
    assert dg.state["frequency"] == 5000 and dg.state["amplitude"] == 0.5 and dg.state["offset"] == 0.1
    assert d.values["/fake/oscs/0/freq"] == 5000
    assert not any(path.startswith(OUT) for path, _ in d.writes)
    assert c.ctx.state["carrier"]["backend"] == "dg_channel"
    carrier.set_rf_frequency(6000)
    assert dg.state["frequency"] == 6000 and d.values["/fake/oscs/0/freq"] == 6000
    assert carrier.set_phase(400) == 40 and dg.state["phase"] == 40
    bc.shutdown(c.ctx)
    assert dg.state["output"] is False and dg.calls[-2] == ("dc", 2, 0.0)
    assert c.ctx.state["shutdown_readbacks"][Y_KEY]["output"] is False


def test_dg_backend_readback_mismatch_shuts_down(case):
    c, d, _ = case
    dg = FakeDG()
    entry = {"instrument": "signal_generator", "model": "DG4000", "resource": "dg", "channel": 2}
    c.ctx.devices["drives"][Y_KEY] = DgChannelDrive(Y_KEY, entry, dg, capabilities=frozenset({"dc", "sine"}),
                                                    needs=frozenset({"sine"}), root=None)
    dg.get_frequency = lambda channel=None: 4999.0
    with pytest.raises(bc.SafetyAbort, match="回读不符"):
        bc.BasicCarrier(c.ctx).begin()
    assert dg.state["output"] is False and dg.state["shape"] == "DC"
