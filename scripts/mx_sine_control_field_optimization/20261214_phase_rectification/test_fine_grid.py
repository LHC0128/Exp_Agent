"""离线合成细扫和网格内部峰诊断。"""
import csv
from importlib import import_module
import json

import numpy as np
import pytest
import yaml

g = import_module("scripts.mx_sine_control_field_optimization.20261214_phase_rectification.fine_grid")


@pytest.mark.parametrize("peak,edge", [(12, False), (14, True), (-14, True)])
def test_narrow_fit_not_limited_by_wide_window(peak, edge):
    z = (1+2j) * np.tanh(np.deg2rad(g.OFFSETS - peak) * 10)
    row = g.local_peak(0, z)
    assert row["phase_edge"] is edge
    assert row["offset_deg"] == np.clip(peak, -13, 13)
    assert row["available_1deg"] and not row["available_5deg"]
    assert row["kxy_5deg_v_rad"] is None


def test_surface():
    rows = [dict(current_ua=i, z_vpp=v, kxy_v_rad=3 - (i+26.3)**2 - (v-2.93)**2, phase_edge=False)
            for i in g.CURRENTS for v in g.AMPLITUDES]
    peak = g.surface(rows)
    assert peak["valid"] and peak["current_ua"] == pytest.approx(-26.3)
    assert peak["z_vpp"] == pytest.approx(2.93)
    assert not g.surface(rows[:15])["valid"]
    assert not g.surface([dict(r, kxy_v_rad=r["current_ua"]**2) for r in rows])["valid"]
    assert not g.surface([dict(r, kxy_v_rad=r["kxy_v_rad"] + r["current_ua"]*3) for r in rows])["valid"]
    rows[0]["phase_edge"] = True
    assert not g.surface(rows)["valid"]


def test_row(tmp_path):
    run = tmp_path / "row"
    raw = run / "raw"
    raw.mkdir(parents=True)
    params = dict(MAIN_FIELD_MODE="fixed", FREQUENCIES_HZ=[5000], FULL_PHASE_SCAN=True,
                  FINE_PHASE_SCAN=True, Y_RF_VPP=.5, X_BIAS_V=0, Y_BIAS_V=0, PHASE_GRID_STEP_DEG=15,
                  MAIN_FIELD_CURRENT_MA=-.0262, AMPLITUDES_VPP=g.AMPLITUDES)
    cfg = dict(experiment_type="mx_sine_control_field_optimization", parameters=params,
               frequencies=[dict(frequency_hz=5000, main_field_current_ma=-.0262)],
               amplitude_grids_vpp=[g.AMPLITUDES])
    (run / "experiment_config.yaml").write_text(yaml.safe_dump(cfg), encoding="utf8")

    def write(name, amp, phase, offset=None):
        meta = dict(frequency_hz=5000, vpp=amp, command_deg=phase % 360, offset_deg=offset)
        y = np.sin(np.deg2rad(phase)) * (1 + .2*np.cos(np.deg2rad(phase)))
        np.savez(raw / name, metadata=json.dumps(meta), x_v=[0.], y_v=[y])

    for i, amp in enumerate(g.AMPLITUDES):
        for j in range(24):
            write(f"mx_sine_full_00_{i:02}_{j:02}", amp, j*15)
        write(f"mx_sine_scan_repeat_00_{i:02}", amp, 0)
        for j, offset in enumerate(g.OFFSETS):
            write(f"mx_sine_detail_00_{i:02}_{j:02}", amp, offset, offset)
    out = tmp_path / "study"
    assert not g.analyze([run], out)["valid"]
    assert (out / "fine_grid.png").stat().st_size > 0
    with (out / "fine_grid.csv").open(encoding="utf-8-sig") as f:
        rows = list(csv.DictReader(f))
    assert len(rows) == 5 and float(rows[0]["kxy_v_rad"]) == pytest.approx(1.2, abs=.001)
    assert float(rows[0]["balanced_v"]) == pytest.approx(1)
    write("mx_sine_detail_00_00_01", 2.7, 98, 1)
    with pytest.raises(ValueError, match="相位不符"):
        list(g.load_row(run))
