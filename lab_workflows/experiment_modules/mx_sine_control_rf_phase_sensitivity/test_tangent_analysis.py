"""切向分析假机：跨零标定、带外正交分量、功率平均和档位一致性。"""
import json

import numpy as np
import pytest

from . import analysis_steps, run_format, tangent_analysis, tangent_selection
from .models import MxSineControlRfPhaseSensitivityParams

def test_signed_carrier_phase():
    tangent_analysis._match({"carrier_command_deg": 208.00003051757812}, carrier_command_deg=208.0)
    with pytest.raises(ValueError):
        tangent_analysis._match({"carrier_command_deg": 208.001}, carrier_command_deg=208.0)
    tangent_analysis._match({"carrier_command_deg": -163.5}, carrier_command_deg=196.5)
    with pytest.raises(ValueError):
        tangent_analysis._match({"carrier_command_deg": -163.0}, carrier_command_deg=196.5)
    with pytest.raises(ValueError):
        tangent_analysis._match({"offset_deg": -163.5}, offset_deg=196.5)



def _data(root, *, phase=0, drift=0):
    p = MxSineControlRfPhaseSensitivityParams(tangent_mode=True, demod_idx=0, noise_segments=2)
    (root / "raw").mkdir()
    config = run_format.initial_metadata(p) | dict(completion_status="completed",
                parameters=p.to_external(), schema_version=p.schema_version)
    axis = 0.6 + 0.8j
    ref = 0.2 + .3j

    def save(label, command, z, offset=None, dynamic=False):
        rate = 1024
        n = rate * 4 if dynamic else 128
        time = np.arange(n) / rate
        state = dict(time_constant_s=1e-6 if dynamic else .001, phase_deg=phase if dynamic else 0,
                     oscillator_hz=p.y_rf_freq_hz, order=4, stream_rate_sa_s=rate)
        metadata = dict(rate_sa_s=rate, time_source="module_timestamp", lockin=state,
                        command_deg=command % 360, offset_deg=offset, dynamic=dynamic)
        arr = z + np.zeros(n)
        run_format.write_frame(root, label, "xy", metadata, x_v=arr.real, y_v=arr.imag, time_s=time)

    for j, command in enumerate(p.phase_grid_deg):
        z = ref + axis * np.sin(np.deg2rad(command)) * (1 + .05 * np.cos(np.deg2rad(command)))
        save(f"mx_sine_coarse_{j:02d}", command, z)
    save("mx_sine_repeat_00", 0, ref)
    offsets = np.arange(-15., 15.25, .5)
    values = ref + axis * 2 * np.sin(np.deg2rad(offsets))
    for j, (off, z) in enumerate(zip(offsets, values)):
        save(f"mx_sine_fine_{j:02d}", off, z, off)
    point = tangent_selection.select_tangent(values, 0)
    config["working_point"] = point
    labels = []
    for j, amp in enumerate([1e-3, 3e-3]):
        t = np.arange(4096) / 1024
        signal = amp * np.sin(2 * np.pi * 50 * t) + .01j * np.cos(2 * np.pi * 32 * t)
        labels.append(f"mx_sine_noise_{j:02d}_xy")
        save(labels[-1], 0, ref + axis * (signal + drift), dynamic=True)
    config["noise"] = dict(labels=labels, accepted=True, carrier_command_deg=0)
    return config


def test_tangent_spectrum(tmp_path):
    config = _data(tmp_path)
    s = analysis_steps.analyze_data(tmp_path, config)
    assert s["quality_passed"]
    assert s["working_point"]["best_index"] == 30
    assert s["working_point"]["slope_v_per_rad"] == pytest.approx(2, rel=.001)
    # 4 s Hann 的等效噪声带宽为 0.375 Hz；先均方，再开根号。
    peak = np.sqrt((1e-6 + 9e-6) / (4 * .375))
    row = s["mains_50_hz"]
    assert row["output_v_sqrt_hz"] == pytest.approx(peak)
    assert row["model_urad_sqrt_hz"] / row["static_urad_sqrt_hz"] == pytest.approx(np.hypot(1, 50 / 130))
    result = tmp_path / "results"
    table = np.loadtxt(result / "tangent_asd.csv", delimiter=",", skiprows=1)
    assert table[table[:, 0] == 32, 1].item() < 1e-12
    summary = json.loads((result / "summary.json").read_text(encoding="utf8"))
    assert len(summary["segment_metrics"]) == 2
    assert len(list(result.glob("*.chart.json"))) == 4


def test_reject_changed_reference(tmp_path):
    with pytest.raises(ValueError, match="解调参考"):
        analysis_steps.analyze_data(tmp_path, _data(tmp_path, phase=1))


def test_recheck_slope(tmp_path):
    config = _data(tmp_path)
    config["working_point"]["kx_v_per_rad"] = .1
    with pytest.raises(ValueError, match="kx_v_per_rad"):
        analysis_steps.analyze_data(tmp_path, config)


def test_drift_is_not_accepted(tmp_path, monkeypatch):
    monkeypatch.setattr(tangent_analysis, "_plots", lambda *args: None)
    result = analysis_steps.analyze_data(tmp_path, _data(tmp_path, drift=.1))
    assert not result["quality_passed"] and not result["referral_available"]


def test_tangent_workflow_roundtrip(tmp_path, monkeypatch):
    from . import analysis
    from .test_workflow import fast_params, install_rig, Workflow

    p = fast_params(tangent_mode=True, phase_grid_step_deg=15, demod_idx=0, skip_frequency_response=True)
    rig = install_rig(tmp_path, monkeypatch, p, lockin_options=[])
    d = Workflow.run(p, project_root=rig.root)
    result = analysis.analyze(d)
    assert result["measurement_route"] == "xy_tangent_projection"
    assert result["working_point"]["slope_v_per_rad"] == pytest.approx(.1, rel=.02)
