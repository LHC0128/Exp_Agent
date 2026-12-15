"""幅扫单构型端到端复算和频谱数值验证。"""
import json

import numpy as np
import pytest

from . import analysis, analysis_steps, workflow
from .fake_devices import install_rig
from .models import MxRfAmplitudeSensitivityScanParams as Params


@pytest.mark.parametrize("mode", ["standard", "sine"])
def test_single_reanalysis(tmp_path, monkeypatch, mode):
    params = Params(mode=mode, amplitudes_vpp=[.05], noise_segments=2, noise_duration_s=1.,
                    welch_segment_s=1., demod_dynamic_rate_sa_s=4000.)
    install_rig(tmp_path, monkeypatch, params)
    run = workflow.run(params, project_root=tmp_path)
    analysis.analyze(run, analysis_parameters={"SINE_FC_HZ": 90., "STANDARD_FC_HZ": 110.})
    out = run / "results"
    summary = json.loads((out / "summary.json").read_text(encoding="utf8"))
    assert summary["quality_passed"] and summary["completed_pairs"] == 0
    point, = summary["points"]
    assert point["mode"] == mode
    assert (point["circle_radius_v"] is None) == (mode == "sine")
    f, v, phase, model = np.loadtxt(out / "p0000_asd.csv", delimiter=",", skiprows=1).T
    np.testing.assert_allclose(v / point["slope_v_per_rad"], phase)
    np.testing.assert_allclose(model, phase * np.hypot(1, f / (90. if mode == "sine" else 110.)))
    for name in ("spectra", "comparison", "voltage", "gain", "p0000_phase"):
        assert (out / f"{name}.png").stat().st_size > 0


def test_pair_and_inverse():
    s = dict(repeat=0, mode="sine", vpp=.1, floor_urad=4., band_urad=8., voltage_uv=4., slope_v_per_rad=2.)
    a = dict(s, mode="standard", floor_urad=8., slope_v_per_rad=.5)
    rows = [s, dict(s, vpp=.2, floor_urad=2.), a, dict(a, repeat=1)]
    pair, = analysis_steps.gains(rows)
    assert pair["floor_gain"] == 2 and pair["slope_gain"] == 4
    fit = analysis_steps.inverse_fit(rows, Params())
    assert fit["count"] == 2 and fit["coefficient_mvpp_urad"] == pytest.approx(400.)
    with pytest.raises(ValueError):
        analysis_steps.gains(rows + [a])
