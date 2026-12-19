"""双构型射频幅度扫描：真实编排、帧读写、复算与安全收尾。"""
import json
from dataclasses import replace

import pytest

from ...common import WorkflowCancelled
from . import analysis, run_format, workflow
from .fake_devices import install_rig
from .models import MxRfAmplitudeSensitivityScanParams as Params


def params(mode="paired", amps=(0.05,)):
    return Params(mode=mode, amplitudes_vpp=list(amps), noise_segments=2, noise_duration_s=1.0,
                  welch_segment_s=1.0, demod_dynamic_rate_sa_s=4000.0)


def config(run):
    return run_format.read_config(run / "experiment_config.yaml")


def restored(rig, run):
    shutdown = config(run)["safety_shutdown"]
    assert shutdown["completed"] and not shutdown["errors"]
    assert not rig.z.channels[1]["output"]
    assert not rig.lockin.values[f"/{rig.lockin.device_id}/sigouts/0/on"]
    assert rig.gs.state["current"] == pytest.approx(-0.001)
    assert rig.temp.channels[2]["dc_level"] == 5.0


@pytest.mark.parametrize("mode", ["standard", "sine"])
def test_single(tmp_path, monkeypatch, mode):
    p = params(mode)
    rig = install_rig(tmp_path, monkeypatch, p)
    run = workflow.run(p, project_root=tmp_path)
    restored(rig, run)
    assert {a[0] for a in rig.acquisitions} == {mode}
    record, = config(run)["points"]
    assert record["status"] == "completed"
    assert record["metrics"]["slope_v_per_rad"] == pytest.approx(.05 if mode == "standard" else .1, rel=.01)


def test_single_with_y_on_dg(tmp_path, monkeypatch):
    """普通射频实验在 Y 接 DG 时同样可跑：载波由 DG 通道输出，MFLI 只做读出，收尾 DG 关断。"""
    p = params("sine")
    rig = install_rig(tmp_path, monkeypatch, p, y_on_mfli=False)
    run = workflow.run(p, project_root=tmp_path)
    restored(rig, run)
    record, = config(run)["points"]
    assert record["status"] == "completed"
    assert config(run)["drives"]["Y_magnetic_field"]["backend"] == "dg_channel"
    assert not any("/sigouts/" in path or "/mods/" in path for path, _ in rig.lockin.writes)
    assert rig.x.channels[2]["output"] is False


def interrupted(tmp_path):
    run, = (tmp_path / "data" / run_format.DATA_TYPE).iterdir()
    return run


def test_two_amplitudes_and_reanalysis(tmp_path, monkeypatch):
    p = params(amps=(.05, .1))
    rig = install_rig(tmp_path, monkeypatch, p)
    run = workflow.run(p, project_root=tmp_path)
    restored(rig, run)
    expected = [("standard", .05), ("sine", .05), ("sine", .1), ("standard", .1)]
    assert [(r["mode"], r["vpp"]) for r in config(run)["points"]] == expected
    assert list(dict.fromkeys(a[:2] for a in rig.acquisitions)) == expected
    for point in p.plan():
        values = [a[2] for a in rig.acquisitions if a[:2] == (point.mode, point.vpp)]
        assert all(v == pytest.approx(point.current_ma) for v in values)
        raw = run / "raw"
        for label, count in (("coarse", 24), ("fine", 61), ("repeat", 1), ("noise", 2)):
            assert len(list(raw.glob(f"{point.prefix}_{label}_*.npz"))) == count
    analysis.analyze(run)
    out = run / "results"
    data = json.loads((out / "summary.json").read_text(encoding="utf8"))
    assert data["quality_passed"] and data["completed_pairs"] == 2
    assert all(g["slope_gain"] == pytest.approx(2., rel=.01) for g in data["gains"])
    for name in ("points.csv", "gains.csv", "comparison.png", "gain.png", "voltage.png",
                 "spectra.png", "p0003_phase.png", "p0003_segments.csv", "p0003_asd.csv"):
        assert (out / name).stat().st_size > 0


def test_cancel_during_read(tmp_path, monkeypatch):
    p = params()
    rig = install_rig(tmp_path, monkeypatch, p)
    rig.cancel_at = 4
    with pytest.raises(WorkflowCancelled):
        workflow.run(p, project_root=tmp_path)
    run = interrupted(tmp_path)
    restored(rig, run)
    assert config(run)["completion_status"] == "cancelled"
    assert not config(run)["points"]


def test_switch_failure_and_resume(tmp_path, monkeypatch):
    p = params()
    rig = install_rig(tmp_path, monkeypatch, p)
    def fail_switch(**kwargs):
        raise RuntimeError("注入切换失败")
    monkeypatch.setattr(rig.z, "setup_sine", fail_switch)
    with pytest.raises(RuntimeError, match="注入切换失败"):
        workflow.run(p, project_root=tmp_path)
    source = interrupted(tmp_path)
    restored(rig, source)
    assert config(source)["completion_status"] == "failed"
    assert config(source)["completed_points"] == 1
    assert {a[0] for a in rig.acquisitions} == {"standard"}
    resume = replace(p, resume_run_dir=source.name, run_tag="resumed")
    with pytest.raises(ValueError, match="续测参数"):
        workflow._resume_source(tmp_path, replace(resume, amplitudes_vpp=[.2]))
    rig = install_rig(tmp_path, monkeypatch, resume)
    run = workflow.run(resume, project_root=tmp_path)
    assert run != source and config(source)["completed_points"] == 1
    assert {a[0] for a in rig.acquisitions} == {"sine"}
    assert config(run)["completed_points"] == 2
    assert config(run)["points"][0]["source_run"] == source.name
    restored(rig, run)


def test_failed_restoration(tmp_path, monkeypatch):
    p = params()
    rig = install_rig(tmp_path, monkeypatch, p)
    rig.fault = "restore"
    with pytest.raises(RuntimeError, match="注入采集失败"):
        workflow.run(p, project_root=tmp_path)
    run = interrupted(tmp_path)
    shutdown = config(run)["safety_shutdown"]
    assert not shutdown["completed"] and shutdown["errors"]
    assert not rig.z.channels[1]["output"]
    assert rig.gs.state["current"] == pytest.approx(-.001)
