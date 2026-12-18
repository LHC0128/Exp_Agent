"""三个焦点实验的 agent 读出声明：合成 summary 全部可求值，真实运行（若在）同样全部可求值。"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from lab_workflows.agent_readout import evaluate_metrics, extract_table
from lab_workflows.experiment_modules.mx_rf_amplitude_sensitivity_scan.definition import (
    READOUT as AMP,
)
from lab_workflows.experiment_modules.mx_sine_control_rf_phase_sensitivity.definition import (
    READOUT as SINE,
)
from lab_workflows.experiment_modules.mx_standard_rf_phase_sensitivity.definition import (
    READOUT as STANDARD,
)

RUN_ROOT = Path("D:/Code/exp_agent_run/data")
REAL_RUNS = {
    "amp": (AMP, "mx_rf_amplitude_sensitivity_scan/1216_162300_mx_rf_amp"),
    "sine": (SINE, "mx_sine_control_rf_phase_sensitivity/1215_091920_mx_sine_phase_noise"),
    "standard": (STANDARD, "mx_standard_rf_phase_sensitivity/1127_182021_mx_std_v3_vpp005"),
}


def _point(mode, repeat, vpp, floor, band, slope):
    return {"mode": mode, "repeat": repeat, "vpp": vpp, "slope_v_per_rad": slope, "floor_urad": floor,
            "floor_se_urad": 1.0, "band_urad": band, "band_se_urad": 1.0, "static_band_urad": band * 0.9,
            "voltage_uv": 5.0, "quality_passed": True}


def _amp_summary():
    points = [_point("standard", 0, 0.01, 150., 160., 0.05), _point("sine", 0, 0.01, 140., 150., 0.06),
              _point("standard", 0, 0.5, 30., 31., 0.5), _point("sine", 0, 0.5, 3., 3.5, 4.0),
              _point("sine", 0, 1.0, 5., 6., 3.0)]
    gains = [{"repeat": 0, "vpp": 0.01, "floor_gain": 1.07, "band_gain": 1.07, "voltage_gain": 0.9,
              "slope_gain": 1.2},
             {"repeat": 0, "vpp": 0.5, "floor_gain": 10., "band_gain": 8.9, "voltage_gain": 1.1,
              "slope_gain": 8.}]
    return {"points": points, "gains": gains,
            "inverse_fit": {"coefficient_mvpp_urad": 1422., "log_se": 0.0146, "count": 2, "exponent": -1}}


def _sine_summary():
    band = {"model_urad_sqrt_hz": 2.4, "static_urad_sqrt_hz": 2.3, "output_v_sqrt_hz": 7e-6}
    return {"band_3_50_hz": band, "mains_50_hz": dict(band), "response_fc_hz": 130.,
            "working_point": {"slope_v_per_rad": 3.06, "command_deg": 32.}}


def _standard_summary():
    return {"band_3_50_hz": {"theta_rad_per_sqrt_hz": 1.0e-4, "y_over_slope_rad_per_sqrt_hz": 1.0e-4,
                             "projected_rad_per_sqrt_hz": 1.0e-4, "theta_over_y_route_ratio": 1.01,
                             "mains_theta_rad_per_sqrt_hz": 1.1e-4},
            "working_point": {"noise_slope_v_per_rad": 0.053},
            "diagram": {"tangent_median_v_per_rad": 0.053},
            "transfer": {"fc_hz": 147.}}


def _by_name(items):
    return {item["name"]: item for item in items}


def _assert_all_ok(readout, summary):
    items = evaluate_metrics(readout, summary)
    assert [i["name"] for i in items] == [m.name for m in readout.metrics]
    bad = [(i["name"], i.get("reason")) for i in items if i["status"] != "ok"]
    assert not bad, bad
    for table in readout.tables:
        result = extract_table(summary, table.name, readout=readout)
        assert result["columns"] == list(table.columns)
        assert result["total"] > 0
    return _by_name(items)


def test_amp_synthetic():
    got = _assert_all_ok(AMP, _amp_summary())
    assert got["standard_floor_min"]["value"] == 30.
    assert got["standard_floor_min"]["at"] == {"vpp": 0.5, "repeat": 0}
    assert got["sine_floor_min"]["value"] == 3.
    assert got["sine_floor_min"]["at"] == {"vpp": 0.5, "repeat": 0}
    assert got["standard_band_min"]["value"] == 31.
    assert got["sine_band_min"]["value"] == 3.5
    assert got["sine_slope_max"]["value"] == 4.0
    assert (got["standard_slope_max"]["value"], got["standard_slope_max"]["at"]) == (0.5, {"vpp": 0.5, "repeat": 0})
    assert got["sine_floor_inverse_coefficient"]["value"] == 1422.
    assert got["sine_floor_inverse_log_se"]["value"] == 0.0146
    # 各取最佳的控制收益，与 gains 表的同幅度比值是两种口径。
    assert got["best_floor_gain"]["value"] == pytest.approx(10.)
    assert got["best_band_gain"]["value"] == pytest.approx(31. / 3.5)
    assert got["best_slope_gain"]["value"] == pytest.approx(8.)
    # 正弦网格 0.01/0.5/1 Vpp 的最优在内点；标准只有两个幅度，不判端点。
    assert not any("at_edge" in item for item in got.values())
    edge_summary = _amp_summary()
    edge_summary["points"][-1]["floor_urad"] = 2.
    edged = _by_name(evaluate_metrics(AMP, edge_summary))
    assert (edged["sine_floor_min"]["at"]["vpp"], edged["sine_floor_min"]["at_edge"]) == (1.0, ["vpp"])


def test_sine_synthetic():
    got = _assert_all_ok(SINE, _sine_summary())
    assert got["band_phase_noise_model"]["value"] == 2.4
    assert got["band_phase_noise_static"]["value"] == 2.3
    assert got["working_point_slope"]["value"] == 3.06
    assert got["working_point_command"]["value"] == 32.
    assert got["mains_50hz_phase_noise_model"]["value"] == 2.4
    assert got["response_fc"]["value"] == 130.


def test_standard_synthetic():
    got = _assert_all_ok(STANDARD, _standard_summary())
    assert got["band_phase_noise_y_route"]["value"] == pytest.approx(100.0)
    assert got["band_phase_noise_y_route"]["unit"] == "µrad/√Hz"
    assert got["theta_over_y_route_ratio"]["value"] == 1.01
    assert got["working_point_slope"]["value"] == 0.053
    assert got["response_fc"]["value"] == 147.


@pytest.mark.parametrize("key", sorted(REAL_RUNS))
def test_real_run_all_metrics_ok(key):
    readout, relative = REAL_RUNS[key]
    path = RUN_ROOT / relative / "analysis_state.json"
    if not path.is_file():
        pytest.skip(f"运行目录没有 {path}")
    summary = json.loads(path.read_text(encoding="utf-8"))["summary"]
    _assert_all_ok(readout, summary)
