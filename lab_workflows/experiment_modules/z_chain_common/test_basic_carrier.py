"""基础 MFLI 独立输出相位与故障关断（假节点）。"""
from types import SimpleNamespace

import pytest

from . import basic_carrier as bc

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
    ctx = SimpleNamespace(params=params, root=None, devices={"hf2": device}, carrier=None, outputs={},
                          state={}, mapping={"lockin_demod0": {"device_library_id": "fake"}})
    limits = {KEY: {"min": -1, "max": 1}}
    monkeypatch.setattr(bc, "load_safety_limits", lambda root: limits)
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
    assert d.values[OUT + "offset"] == 0.1
    assert c.ctx.state["shutdown_readbacks"][KEY]["errors"]
