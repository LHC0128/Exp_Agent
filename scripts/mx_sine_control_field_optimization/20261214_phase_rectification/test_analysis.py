"""线段、圆形、频谱与新模式整周网格的离线回归。"""
import json

import numpy as np
import pytest
import yaml

from importlib import import_module

_package = "scripts.mx_sine_control_field_optimization.20261214_phase_rectification"
_analysis = import_module(_package + ".analyze")
analyze, decompose, grids = _analysis.analyze, _analysis.decompose, _analysis.grids
plot = import_module(_package + ".plotting").plot


def test_geometry():
    phi = np.arange(24) * np.pi / 12
    row, k, _ = decompose(1 + 2j + 0.5 * np.exp(1j * phi))
    assert row["axis_ratio"] == pytest.approx(1)
    assert row["eta"] == pytest.approx(0)
    assert row["c0_v"] == pytest.approx(np.sqrt(5))
    assert np.allclose(k, 0.5 * np.sinc(1 / 12))
    row, _, _ = decompose(np.cos(phi) * 1j)
    assert row["eta"] == pytest.approx(1)
    assert row["balanced_v"] == pytest.approx(1)
    assert row["axis_ratio"] == pytest.approx(0)
    assert row["major_axis_deg"] == pytest.approx(90)
    assert decompose(np.zeros(24))[0]["eta"] is None
    assert decompose(np.exp(2j * phi))[0]["higher_rms_v"] == pytest.approx(1)


@pytest.mark.parametrize("fault", [None, "drop", "label", "vpp", "frequency", "nan"])
def test_full(tmp_path, fault):
    run, out = tmp_path / "run", tmp_path / "study"
    raw = run / "raw"
    raw.mkdir(parents=True)
    amps = [0.1, 1.0]
    cfg = dict(experiment_type="mx_sine_control_field_optimization", amplitude_grids_vpp=[amps],
               frequencies=[dict(frequency_hz=5000, main_field_current_ma=-0.028, sine_vpp_target=0.1)],
               parameters=dict(FREQUENCIES_HZ=[5000], AMPLITUDES_VPP=amps, FULL_PHASE_SCAN=True,
                               PHASE_GRID_STEP_DEG=45, Y_RF_VPP=0.5))
    (run / "experiment_config.yaml").write_text(yaml.safe_dump(cfg), encoding="utf-8")
    for ai, amp in enumerate(amps):
        for i in range(8):
            z = amp * np.exp(1j * i * np.pi / 4)
            meta = dict(command_deg=i * 45, frequency_hz=5000, vpp=amp)
            if ai and i == 6:
                if fault == "drop":
                    continue
                if fault == "nan":
                    z = complex(np.nan, 0)
                if fault in ("label", "vpp", "frequency"):
                    meta[dict(label="command_deg", vpp="vpp", frequency="frequency_hz")[fault]] = -1
            np.savez(raw / f"mx_sine_full_00_{ai:02d}_{i:02d}.npz", metadata=json.dumps(meta),
                     x_v=[z.real], y_v=[z.imag])
    if fault:
        with pytest.raises(ValueError):
            analyze([run], out)
        assert not out.exists()
    else:
        rows = analyze([run], out)
        assert [r["plus_v"] for r in rows] == pytest.approx(amps)
        plot(out)
        assert len(list(out.glob("*.png"))) == 4
        assert len(list(out.glob("*.csv"))) == 3
        cfg["parameters"]["FULL_PHASE_SCAN"] = False
        assert list(grids(cfg))[0][2] == 0.1
