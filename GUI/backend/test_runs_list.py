"""GET /api/runs 跨实验总列表：门控、分页、缓存与落盘索引的无硬件回归。"""

import json
import os
from pathlib import Path

import pytest
import yaml
from fastapi.testclient import TestClient

from . import main, run_index

WORKFLOW_ID = "scope-capture"
STATIC_ID = "static-sensitivity"
XY_ID = "noise-spectrum-xy"
RF_ID = "rf-sensitivity-aw"


@pytest.fixture
def runs_env(tmp_path, monkeypatch):
    """把后端数据根指向临时目录，并在用例前后清空门控缓存与落盘索引。"""
    monkeypatch.setattr(main, "ROOT", tmp_path)
    run_index.clear_runs_cache()
    yield tmp_path
    run_index.clear_runs_cache()


def data_root(root):
    return main.data_root(Path(root))


def write_run(root, data_type, name, config, *, artifacts=(), create_results=True):
    path = data_root(root) / data_type / name
    path.mkdir(parents=True)
    if config is not None:
        (path / "experiment_config.yaml").write_text(
            yaml.safe_dump(config, allow_unicode=True, sort_keys=False), encoding="utf-8")
    if create_results:
        results = path / "results"
        results.mkdir()
        for artifact in artifacts:
            (results / artifact).write_text("artifact", encoding="utf-8")
    return path


def workflow_config(**updates):
    config = dict(experiment_id=WORKFLOW_ID, experiment_type="Scope_Capture", raw_format_version=1,
                  parameters={"SYSTEM_SETTLE_S": 3.0}, completion_status="completed",
                  timestamp="2026", run_tag="采集")
    config.update(updates)
    return config


def static_config(**updates):
    config = dict(experiment_id=STATIC_ID, acquisition_method="dc_step", raw_format_version=3,
                  parameters={"z_v_to_nt": 1.5}, completion_status="completed")
    config.update(updates)
    return config


def xy_config(**updates):
    config = dict(experiment_id=XY_ID, experiment_type="Noise_Spectrum_XY_Ctrl", raw_format_version=1,
                  parameters={}, completion_status="running",
                  scan_params={"xy_envelope_voltage_V": [1.0, 2.0]},
                  hf2_daq={"actual_rate_Sa_s": 1000.0, "DAQ_duration_s": 1.0})
    config.update(updates)
    return config


def rf_config(**updates):
    config = dict(experiment_id=RF_ID, schema_version=2, execution_mode="typed_workflow",
                  acquisition_method="direct_aw_x", parameters={"RUN_TAG": "rf"},
                  completion_status="completed", controls_sealed=True,
                  phase_calibration_status="completed",
                  xy_phase_calibration={"converged": True})
    config.update(updates)
    return config


def reference_runs(experiment_id=None, limit=50, offset=0):
    """改动前 GET /api/runs 的判定逻辑，用于对照门控与响应等价性。"""
    definitions = [
        definition for definition in main.list_experiments()
        if experiment_id is None or definition.id == experiment_id
    ]
    result = []
    for definition in definitions:
        base = data_root(main.ROOT) / definition.data_type
        try:
            if not base.exists():
                continue
            candidates = [item for item in base.iterdir() if item.is_dir()]
        except OSError:
            continue
        for path in candidates:
            try:
                modified_at = path.stat().st_mtime
            except OSError:
                continue
            results_dir = path / "results"
            try:
                artifacts = (
                    [item.name for item in results_dir.iterdir() if item.is_file()]
                    if results_dir.is_dir() else []
                )
            except OSError:
                artifacts = []
            can_analyze = definition.analysis_runner is not None
            if definition.id in main.WORKFLOW_RUN_FORMATS:
                identity = main.WORKFLOW_RUN_FORMATS[definition.id]
                config = getattr(identity, "read_config", main._read_yaml)(path / "experiment_config.yaml")
                if identity.format_block_reason(config):
                    continue
                can_analyze = can_analyze and not identity.analysis_block_reason(config)
            if definition.id in main.RF_RUN_FORMATS:
                identity = main.RF_RUN_FORMATS[definition.id]
                config = main._read_yaml(path / "experiment_config.yaml")
                if not identity.is_new_run(config):
                    continue
                can_analyze = can_analyze and not identity.analysis_block_reason(config)
            if definition.id == main.STATIC_SENSITIVITY_ID:
                config = main._read_yaml(path / "experiment_config.yaml")
                if config and config.get("experiment_id") not in (None, definition.id):
                    continue
                can_analyze = can_analyze and not main.static_analysis_block_reason(config)
            if definition.id == main.xy_format.EXPERIMENT_ID:
                config = main._read_yaml(path / "experiment_config.yaml")
                can_analyze = can_analyze and not main.xy_format.analysis_block_reason(config)
            if definition.id == main.NOISE_SPECTRUM_XY_KNOWN_NOISE_ID:
                config = main._read_yaml(path / "experiment_config.yaml")
                can_analyze = can_analyze and not main.known_noise_analysis_block_reason(config)
            result.append({
                "id": path.name,
                "experiment_id": definition.id,
                "experiment_title": definition.title,
                "path": str(path),
                "artifacts": artifacts,
                "can_analyze": can_analyze,
                "modified_at": modified_at,
            })
    result.sort(key=lambda item: item["modified_at"], reverse=True)
    page_size = max(1, min(limit, 200))
    page_start = max(0, offset)
    return {"total": len(result), "offset": page_start, "limit": page_size,
            "runs": result[page_start:page_start + page_size]}


def normalize(payload):
    """产物顺序不参与语义比较。"""
    return {**payload,
            "runs": [{**item, "artifacts": sorted(item["artifacts"])} for item in payload["runs"]]}


def listing(limit=200, offset=0, experiment_id=None):
    params = {"limit": limit, "offset": offset}
    if experiment_id is not None:
        params["experiment_id"] = experiment_id
    response = TestClient(main.app).get("/api/runs", params=params)
    assert response.status_code == 200
    return response.json()


def create_mixed_runs(root):
    write_run(root, "Scope_Capture", "scope_new", workflow_config(), artifacts=("waveform.png", "notes.txt"))
    write_run(root, "Scope_Capture", "scope_legacy",
              workflow_config(raw_format_version=None, completion_status="running"))
    write_run(root, "Scope_Capture", "scope_broken", None)
    write_run(root, "Static_Magnetic_Field_Sensitivity", "static_ok", static_config())
    write_run(root, "Static_Magnetic_Field_Sensitivity", "static_legacy",
              static_config(raw_format_version=None, schema_version=2))
    write_run(root, "Static_Magnetic_Field_Sensitivity", "static_wrong_identity",
              static_config(experiment_id="another-experiment"))
    write_run(root, "Noise_Spectrum_XY_Ctrl", "xy_running", xy_config())
    write_run(root, "Noise_Spectrum_XY_Ctrl", "xy_invalid", xy_config(hf2_daq=None))
    write_run(root, "RF_Field_Sensitivity_AW", "rf_new", rf_config())
    write_run(root, "RF_Field_Sensitivity_AW", "rf_old", rf_config(schema_version=1))
    write_run(root, "Bell_Bloom_Z_Field_Calibration", "open_any", {"anything": 1})
    write_run(root, "Bell_Bloom_Z_Field_Calibration", "open_missing_config", None)


def test_runs_matches_reference_qualification(runs_env):
    create_mixed_runs(runs_env)
    expected = normalize(reference_runs(limit=500))
    actual = normalize(listing(limit=500))
    assert actual == expected
    assert actual["total"] == 9
    ids = {item["id"]: item for item in actual["runs"]}
    assert set(ids) == {"scope_new", "scope_legacy", "static_ok", "static_legacy", "xy_running",
                        "xy_invalid", "rf_new", "open_any", "open_missing_config"}
    assert ids["scope_new"]["can_analyze"] is True
    assert ids["scope_legacy"]["can_analyze"] is False
    assert ids["static_ok"]["can_analyze"] is True
    assert ids["static_legacy"]["can_analyze"] is False
    assert ids["xy_running"]["can_analyze"] is False
    assert ids["xy_invalid"]["can_analyze"] is False
    assert ids["rf_new"]["can_analyze"] is True
    assert ids["open_any"]["can_analyze"] is True
    assert ids["open_missing_config"]["can_analyze"] is True
    assert ids["scope_new"]["artifacts"] == ["notes.txt", "waveform.png"]


def test_runs_pagination_clamp_filter_and_order(runs_env):
    old = write_run(runs_env, "Bell_Bloom_Z_Field_Calibration", "a_old", None)
    middle = write_run(runs_env, "Bell_Bloom_Z_Field_Calibration", "b_middle", None)
    new = write_run(runs_env, "Bell_Bloom_Z_Field_Calibration", "c_new", None)
    os.utime(old, (1000.0, 1000.0))
    os.utime(middle, (2000.0, 2000.0))
    os.utime(new, (3000.0, 3000.0))

    page = listing(limit=1000)
    assert page["limit"] == 200 and page["total"] == 3
    assert [item["id"] for item in page["runs"]] == ["c_new", "b_middle", "a_old"]

    page = listing(limit=1, offset=1)
    assert page["limit"] == 1 and page["offset"] == 1
    assert [item["id"] for item in page["runs"]] == ["b_middle"]

    page = listing(limit=0, offset=-5)
    assert page["limit"] == 1 and page["offset"] == 0
    assert [item["id"] for item in page["runs"]] == ["c_new"]

    page = listing(limit=10, offset=99)
    assert page["total"] == 3 and page["runs"] == []

    assert listing(experiment_id=WORKFLOW_ID)["total"] == 0
    assert listing(experiment_id="missing-experiment")["total"] == 0


def test_runs_reuses_cache_and_follows_config_and_artifact_changes(runs_env, monkeypatch):
    run = write_run(runs_env, "Scope_Capture", "cached", workflow_config(), artifacts=("first.txt",))
    calls = []
    original_list = run_index.read_list_config
    original_gate = run_index.read_gate_config

    def counted_list(path, fallback_reader):
        calls.append(path.name)
        return original_list(path, fallback_reader)

    def counted_gate(path, fallback_reader):
        calls.append(path.name)
        return original_gate(path, fallback_reader)

    monkeypatch.setattr(run_index, "read_list_config", counted_list)
    monkeypatch.setattr(run_index, "read_gate_config", counted_gate)

    assert listing()["runs"][0]["artifacts"] == ["first.txt"]
    assert calls == ["experiment_config.yaml"]
    assert listing()["runs"][0]["artifacts"] == ["first.txt"]
    assert calls == ["experiment_config.yaml"]

    (run / "results" / "second.txt").write_text("artifact", encoding="utf-8")
    assert sorted(listing()["runs"][0]["artifacts"]) == ["first.txt", "second.txt"]
    assert calls == ["experiment_config.yaml"]

    config = run / "experiment_config.yaml"
    info = config.stat()
    config.write_text(yaml.safe_dump(workflow_config(completion_status="running"),
                                     allow_unicode=True), encoding="utf-8")
    os.utime(config, ns=(info.st_atime_ns, info.st_mtime_ns + 1_000_000_000))
    page = listing()
    assert calls == ["experiment_config.yaml"] * 2
    assert page["runs"][0]["id"] == "cached" and page["runs"][0]["can_analyze"] is False

    config.unlink()
    assert listing()["total"] == 0
    assert calls == ["experiment_config.yaml"] * 3


def test_runs_index_serves_list_without_reparsing_after_restart(runs_env, monkeypatch):
    create_mixed_runs(runs_env)
    first = normalize(listing(limit=500))
    calls = []
    monkeypatch.setattr(run_index, "read_list_config",
                        lambda path, fallback: calls.append(path.name) or None)
    monkeypatch.setattr(run_index, "read_gate_config",
                        lambda path, fallback: calls.append(path.name) or None)

    run_index.clear_runs_cache(remove_index=False)
    assert normalize(listing(limit=500)) == first
    assert calls == []

    run_index.clear_runs_cache(remove_index=False)
    write_run(runs_env, "Bell_Bloom_Z_Field_Calibration", "open_added", None)
    page = normalize(listing(limit=500))
    assert calls == []
    assert page["total"] == first["total"] + 1


def test_runs_index_rebuilds_when_file_is_unusable(runs_env):
    create_mixed_runs(runs_env)
    first = normalize(listing(limit=500))
    indexes = list((Path(runs_env) / "tmp" / "all-runs-index").glob("all-runs-*.json"))
    assert len(indexes) == 1
    indexes[0].write_text("{not json", encoding="utf-8")
    run_index.clear_runs_cache(remove_index=False)
    assert normalize(listing(limit=500)) == first
    payload = json.loads(indexes[0].read_text(encoding="utf-8"))
    assert payload["version"] == run_index.RUNS_INDEX_VERSION
    assert isinstance(payload["sections"], dict)


def test_runs_keeps_old_and_anchored_configs_equivalent(runs_env):
    anchored = write_run(runs_env, "Scope_Capture", "scope_anchored", workflow_config())
    config_path = anchored / "experiment_config.yaml"
    text = "wiring_snapshot: &snapshot\n  nested: [1, 2]\n" + config_path.read_text(encoding="utf-8")
    text += "copied_snapshot: *snapshot\n"
    config_path.write_text(text, encoding="utf-8")

    legacy = write_run(runs_env, "Scope_Capture", "scope_legacy_sections",
                       workflow_config(raw_format_version=None))
    legacy_path = legacy / "experiment_config.yaml"
    legacy_path.write_text(legacy_path.read_text(encoding="utf-8") +
                           "legacy_section:\n  nested: [3, 4]\n", encoding="utf-8")

    expected = normalize(reference_runs(limit=500))
    actual = normalize(listing(limit=500))
    assert actual == expected
    assert {item["id"] for item in actual["runs"]} == {"scope_anchored", "scope_legacy_sections"}
