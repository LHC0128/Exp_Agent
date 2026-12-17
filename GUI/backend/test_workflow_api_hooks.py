"""18 个带定制会话钩子的实验：声明迁移前钉住网关、摘要迁移与特例路由行为。"""

from importlib import import_module
from pathlib import Path
from types import SimpleNamespace
import shutil

import pytest
import yaml
from fastapi.testclient import TestClient

from . import main

ROOT = Path(__file__).resolve().parents[2]

SUMMARY_MODULES = (
    "bb_duty_scan_burst",
    "bb_power_scan_burst",
    "coil_constant_calibration",
    "coil_drive_characterization",
    "mx_main_field_scope_noise_spectrum",
    "noise_spectrum_xy_demod3_r",
    "photon_shot_noise",
    "projection_noise",
    "rf_sensitivity_constxy_frequency",
    "rf_sensitivity_direct_aw_frequency",
    "t1_calibration",
    "xy_direct_aw_dc_calibration",
    "z_field_bandwidth",
)
SIMPLE_FORMAT_MODULES = ("rf_sensitivity_direct_aw_frequency", "xy_direct_aw_dc_calibration")


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(main, "ROOT", tmp_path)
    http = TestClient(main.app)
    yield http
    http.close()


def _module(module):
    return import_module(f"lab_workflows.experiment_modules.{module}")


def _write_run(root, data_type, name, config, files=()):
    path = root / "data" / data_type / name
    path.mkdir(parents=True)
    (path / "experiment_config.yaml").write_text(
        yaml.safe_dump(config, allow_unicode=True), encoding="utf-8")
    for relative, content in files:
        target = path / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        if isinstance(content, bytes):
            target.write_bytes(content)
        else:
            target.write_text(content, encoding="utf-8")
    return path


def _base_config(module):
    rf = _module(module).run_format
    config = {
        "experiment_id": rf.EXPERIMENT_ID,
        "data_type": rf.DATA_TYPE,
        "completion_status": "completed",
        "parameters": {"RUN_TAG": "legacy"},
    }
    if module not in SIMPLE_FORMAT_MODULES:
        config["raw_format_version"] = 1
    if module in ("rf_sensitivity_constxy_frequency", "z_field_bandwidth"):
        config["acquisition_mode"] = "both"
    return config


def _expected_parameters(module, config):
    package = _module(module)
    rf = package.run_format
    if module == "bb_duty_scan_burst":
        return rf.recorded_parameters(config)
    if module in ("bb_power_scan_burst", "photon_shot_noise", "rf_sensitivity_constxy_frequency",
                  "z_field_bandwidth", "t1_calibration"):
        return rf.parameters(config).to_external()
    if module in ("coil_constant_calibration", "coil_drive_characterization"):
        return rf.recorded_parameters(config)
    if module == "mx_main_field_scope_noise_spectrum":
        models = import_module(f"lab_workflows.experiment_modules.{module}.models")
        return models.MxMainFieldScopeNoiseSpectrumParams.from_external(
            config["parameters"], schema_version=int(config.get("schema_version", 1))).to_external()
    if module == "noise_spectrum_xy_demod3_r":
        models = import_module(f"lab_workflows.experiment_modules.{module}.models")
        return models.NoiseSpectrumXYDemod3RParams.from_external(
            config["parameters"], schema_version=config.get("schema_version", 1)).to_external()
    if module == "projection_noise":
        return package.analysis_steps.parameters_from_config(config).to_external()
    if module in SIMPLE_FORMAT_MODULES:
        return rf.historical_parameters(config)
    raise AssertionError(module)


@pytest.mark.parametrize("module", SUMMARY_MODULES)
def test_summary_parameter_migration_hooks(module, client, tmp_path):
    rf = _module(module).run_format
    config = _base_config(module)
    _write_run(tmp_path, rf.DATA_TYPE, "legacy", config)
    response = client.get(f"/api/experiments/{rf.EXPERIMENT_ID}/runs/legacy/summary")
    assert response.status_code == 200, response.text
    value = response.json()
    assert value["parameters"] == _expected_parameters(module, config)
    assert value["parameters"]["RUN_TAG"] == "legacy"


@pytest.mark.parametrize("module", SUMMARY_MODULES)
def test_history_summary_rejects_wrong_identity(module, client, tmp_path):
    rf = _module(module).run_format
    config = _base_config(module) | {"experiment_id": "other"}
    _write_run(tmp_path, rf.DATA_TYPE, "foreign", config)
    response = client.get(f"/api/experiments/{rf.EXPERIMENT_ID}/runs/foreign/summary")
    assert response.status_code == 422, response.text


@pytest.mark.parametrize("module", SUMMARY_MODULES)
def test_history_summary_rejects_bad_raw_format_version(module, client, tmp_path):
    rf = _module(module).run_format
    config = _base_config(module) | {"raw_format_version": 99}
    _write_run(tmp_path, rf.DATA_TYPE, "future", config)
    response = client.get(f"/api/experiments/{rf.EXPERIMENT_ID}/runs/future/summary")
    assert response.status_code == 422, response.text


@pytest.mark.parametrize("module", SUMMARY_MODULES)
def test_running_history_analysis_is_run_busy(module, client, tmp_path):
    rf = _module(module).run_format
    config = _base_config(module) | {"completion_status": "running"}
    _write_run(tmp_path, rf.DATA_TYPE, "busy", config)
    response = client.get(f"/api/experiments/{rf.EXPERIMENT_ID}/runs/busy/analysis")
    assert response.status_code == 409, response.text
    assert response.headers.get("X-Error-Code") == "run_busy"


def test_bb_duty_legacy_summary_records_only_present_keys_and_finalize_published(client, tmp_path):
    package = _module("bb_duty_scan_burst")
    rf = package.run_format
    models = import_module("lab_workflows.experiment_modules.bb_duty_scan_burst.models")
    config = rf.initial_metadata(models.BBDutyScanBurstParams())
    for key in ("raw_format_version", "experiment_id", "data_type", "execution_mode", "completion_status"):
        config.pop(key, None)
    config["completion_status"] = "completed"
    assert "parameters" not in config and "ACQ_REPEATS" not in rf.recorded_parameters(config)
    run = _write_run(tmp_path, rf.DATA_TYPE, "legacy", config,
                     files=(("results/analysis_pub.json", "{}"),))
    response = client.get(f"/api/experiments/{rf.EXPERIMENT_ID}/runs/{run.name}/summary")
    assert response.status_code == 200, response.text
    value = response.json()
    assert value["parameters"] == rf.recorded_parameters(config)
    assert "ACQ_REPEATS" not in value["parameters"]
    assert value["analysis_status"] == "已有历史分析产物（尚无分步记录）"
    analysis = client.get(f"/api/experiments/{rf.EXPERIMENT_ID}/runs/{run.name}/analysis")
    assert analysis.status_code == 200, analysis.text
    assert analysis.json()["summary"]["status"] == "not_started"


def test_bb_duty_identity_gate_reports_acquired_as_busy(client, tmp_path):
    rf = _module("bb_duty_scan_burst").run_format
    config = _base_config("bb_duty_scan_burst") | {"completion_status": "acquired"}
    _write_run(tmp_path, rf.DATA_TYPE, "acquired", config)
    base = f"/api/experiments/{rf.EXPERIMENT_ID}/runs/acquired"
    assert client.get(base + "/summary").status_code == 200
    response = client.get(base + "/analysis")
    assert response.status_code == 409, response.text
    assert response.headers.get("X-Error-Code") == "run_busy"
    assert response.json()["detail"] == "本轮采集仍在写入数据"


def test_bb_power_summary_hook_reads_acq_repeats_from_raw_shot(client, tmp_path):
    import numpy as np
    package = _module("bb_power_scan_burst")
    rf = package.run_format
    models = import_module("lab_workflows.experiment_modules.bb_power_scan_burst.models")
    config = rf.initial_metadata(models.BBPowerScanBurstParams())
    config.pop("parameters", None)
    config.pop("ACQ_REPEATS", None)
    config["completion_status"] = "completed"
    run = _write_run(tmp_path, rf.DATA_TYPE, "legacy", config)
    (run / "raw").mkdir()
    np.savez(run / "raw/shot_p0_avg.npz", acq_repeats=7)
    response = client.get(f"/api/experiments/{rf.EXPERIMENT_ID}/runs/{run.name}/summary")
    assert response.status_code == 200, response.text
    assert response.json()["parameters"]["ACQ_REPEATS"] == 7


def test_projection_noise_summary_switches_between_legacy_and_modern_parameters(client, tmp_path):
    package = _module("projection_noise")
    rf = package.run_format
    values = {"RUN_TAG": "legacy", "MAIN_FIELD_NORMAL_mA": 2.0}
    config = {
        "experiment_id": rf.EXPERIMENT_ID,
        "data_type": rf.DATA_TYPE,
        "raw_format_version": 1,
        "schema_version": 6,
        "completion_status": "completed",
        "parameters": values,
        "main_field_calibration": {"predicted_larmor_frequency_hz": 1234.5},
    }
    modern = _write_run(tmp_path, rf.DATA_TYPE, "modern", config)
    response = client.get(f"/api/experiments/{rf.EXPERIMENT_ID}/runs/{modern.name}/summary")
    assert response.status_code == 200, response.text
    assert response.json()["parameters"]["TARGET_LARMOR_FREQUENCY_HZ"] == 1234.5
    assert response.json()["parameters"] == package.analysis_steps.parameters_from_config(config).to_external()
    legacy = _write_run(tmp_path, rf.DATA_TYPE, "legacy", config, files=(
        ("raw/waveforms_phase1_light.npz", b"legacy"),
        ("raw/waveforms_thermal.npz", b"legacy"),
    ))
    response = client.get(f"/api/experiments/{rf.EXPERIMENT_ID}/runs/{legacy.name}/summary")
    assert response.status_code == 200, response.text
    assert "TARGET_LARMOR_FREQUENCY_HZ" not in response.json()["parameters"]


def test_t1_summary_hook_receives_run_path_for_legacy_run_tag(client, tmp_path):
    rf = _module("t1_calibration").run_format
    config = {
        "experiment_id": rf.EXPERIMENT_ID,
        "experiment_type": rf.DATA_TYPE,
        "raw_format_version": 1,
        "completion_status": "completed",
    }
    run = _write_run(tmp_path, rf.DATA_TYPE, "1001_t1", config)
    response = client.get(f"/api/experiments/{rf.EXPERIMENT_ID}/runs/{run.name}/summary")
    assert response.status_code == 200, response.text
    assert response.json()["parameters"]["RUN_TAG"] == "t1"


def test_bell_bloom_run_directory_acquired_and_analysis_qualification(client, tmp_path):
    rf = _module("bell_bloom_z_field_calibration").run_format
    acquired = _write_run(tmp_path, rf.DATA_TYPE, "acquired", {
        "experiment_id": rf.EXPERIMENT_ID, "raw_format_version": 1,
        "parameters": {}, "completion_status": "acquired",
        "started_at": "2026-01-01T00:00:00+00:00", "run_tag": "acquired",
    })
    base = f"/api/experiments/{rf.EXPERIMENT_ID}/runs/{acquired.name}"
    assert client.get(base + "/summary").status_code == 200
    response = client.get(base + "/analysis")
    assert response.status_code == 409, response.text
    assert response.headers.get("X-Error-Code") == "run_busy"
    assert response.json()["detail"] == "本轮扫描尚未完成安全收尾"
    wrong = _write_run(tmp_path, rf.DATA_TYPE, "wrong-type", {
        "experiment_id": rf.EXPERIMENT_ID, "data_type": "Other",
        "raw_format_version": 1, "parameters": {}, "completion_status": "completed",
    })
    response = client.get(f"/api/experiments/{rf.EXPERIMENT_ID}/runs/{wrong.name}/analysis")
    assert response.status_code == 422, response.text


def test_mx_y_rf_probe_detuning_run_directory_masks_running_for_summary(client, tmp_path):
    rf = _module("mx_y_rf_probe_detuning_optimization").run_format
    running = _write_run(tmp_path, rf.DATA_TYPE, "running", {
        "experiment_id": rf.EXPERIMENT_ID, "data_type": rf.DATA_TYPE,
        "raw_format_version": 1, "parameters": {}, "completion_status": "running",
    })
    base = f"/api/experiments/{rf.EXPERIMENT_ID}/runs/{running.name}"
    response = client.get(base + "/summary")
    assert response.status_code == 200, response.text
    response = client.get(base + "/analysis")
    assert response.status_code == 409, response.text
    assert response.headers.get("X-Error-Code") == "run_busy"
    bad = _write_run(tmp_path, rf.DATA_TYPE, "bad-format", {
        "experiment_id": rf.EXPERIMENT_ID, "data_type": rf.DATA_TYPE,
        "raw_format_version": 99, "parameters": {}, "completion_status": "completed",
    })
    response = client.get(f"/api/experiments/{rf.EXPERIMENT_ID}/runs/{bad.name}/summary")
    assert response.status_code == 422, response.text


def test_scope_capture_run_directory_preflight_and_diagram(client, tmp_path, monkeypatch):
    rf = _module("scope_capture").run_format
    service = main.workflow_services[rf.EXPERIMENT_ID]
    assert service.diagram_file.endswith("示波器采集.excalidraw")
    config = {
        "experiment_id": rf.EXPERIMENT_ID,
        "parameters": {"run_tag": "legacy"},
        "completion_status": "running",
    }
    running = _write_run(tmp_path, rf.DATA_TYPE, "running", config)
    base = f"/api/experiments/{rf.EXPERIMENT_ID}/runs/{running.name}"
    assert client.get(base + "/summary").status_code == 200
    response = client.get(base + "/analysis")
    assert response.status_code == 409, response.text
    assert response.headers.get("X-Error-Code") == "run_busy"
    assert response.json()["detail"] == "本轮扫描仍在写入数据"
    bad = _write_run(tmp_path, rf.DATA_TYPE, "bad-format",
                     config | {"completion_status": "completed", "raw_format_version": 99})
    response = client.get(f"/api/experiments/{rf.EXPERIMENT_ID}/runs/{bad.name}/summary")
    assert response.status_code == 422, response.text
    (tmp_path / "params").mkdir()
    for name in ("devices.yaml", "mapping.yaml", "safety_limits.yaml"):
        shutil.copy2(ROOT / "params" / name, tmp_path / "params" / name)
    result = service.preflight({"run_tag": "preflight-probe"}, tmp_path)
    assert result[0].run_tag == "preflight-probe"


def test_mx_y_rf_frequency_response_gate_and_legacy_report_summary(client, tmp_path, monkeypatch):
    rf = _module("mx_y_rf_frequency_response").run_format
    service = main.workflow_services[rf.EXPERIMENT_ID]
    config = {
        "experiment_id": rf.EXPERIMENT_ID, "data_type": rf.DATA_TYPE,
        "raw_format_version": 1, "parameters": {"RUN_TAG": "legacy"},
    }
    acquired = _write_run(tmp_path, rf.DATA_TYPE, "acquired", config | {"completion_status": "acquired"})
    base = f"/api/experiments/{rf.EXPERIMENT_ID}/runs/{acquired.name}"
    response = client.get(base + "/analysis")
    assert response.status_code == 409, response.text
    assert response.headers.get("X-Error-Code") == "run_busy"
    bad = _write_run(tmp_path, rf.DATA_TYPE, "bad-format", config | {
        "completion_status": "completed", "raw_format_version": 99,
    })
    assert client.get(f"/api/experiments/{rf.EXPERIMENT_ID}/runs/{bad.name}/summary").status_code == 422

    run = _write_run(tmp_path, rf.DATA_TYPE, "report", config | {"completion_status": "completed"},
                     files=(("results/analysis.json", '{"status": "completed", "slope": 2.5}'),))
    snapshot = {"run_id": run.name, "revision": 1, "steps": {}, "options": {}, "fingerprint": {}, "summary": {}}
    monkeypatch.setattr(service, "analysis_workflow",
                        lambda *args, **kwargs: SimpleNamespace(snapshot=lambda: dict(snapshot)))
    response = client.get(f"/api/experiments/{rf.EXPERIMENT_ID}/runs/{run.name}/analysis")
    assert response.status_code == 200, response.text
    assert response.json()["summary"] == {"status": "completed", "slope": 2.5}
    assert response.json()["revision"] == 1

    report = run / "results/analysis.json"
    report.write_text("{bad", encoding="utf-8")
    response = client.get(f"/api/experiments/{rf.EXPERIMENT_ID}/runs/{run.name}/analysis")
    assert response.status_code == 422 and response.json()["detail"] == "拟合诊断无法读取"
    report.write_text("[]", encoding="utf-8")
    response = client.get(f"/api/experiments/{rf.EXPERIMENT_ID}/runs/{run.name}/analysis")
    assert response.status_code == 422 and response.json()["detail"] == "拟合诊断必须为映射"
    report.write_text('{"status": "completed"}', encoding="utf-8")
    (run / "analysis_state.json").write_text('{}', encoding="utf-8")
    response = client.get(f"/api/experiments/{rf.EXPERIMENT_ID}/runs/{run.name}/analysis")
    assert response.status_code == 200, response.text
    assert response.json()["summary"] == {}


def test_mx_z_optimal_control_gate_and_result_route(client, tmp_path):
    rf = _module("mx_z_optimal_control_rf_sensitivity").run_format
    config = {
        "experiment_id": rf.EXPERIMENT_ID, "data_type": rf.DATA_TYPE,
        "raw_format_version": 1, "parameters": {"RUN_TAG": "legacy"},
    }
    acquired = _write_run(tmp_path, rf.DATA_TYPE, "acquired", config | {"completion_status": "acquired"})
    base = f"/api/experiments/{rf.EXPERIMENT_ID}/runs/{acquired.name}"
    response = client.get(base + "/analysis")
    assert response.status_code == 409, response.text
    assert response.headers.get("X-Error-Code") == "run_unavailable"
    bad = _write_run(tmp_path, rf.DATA_TYPE, "bad-format", config | {
        "completion_status": "completed", "raw_format_version": 99,
    })
    assert client.get(f"/api/experiments/{rf.EXPERIMENT_ID}/runs/{bad.name}/summary").status_code == 422

    run = _write_run(tmp_path, rf.DATA_TYPE, "result", config | {"completion_status": "completed"})
    result_base = f"/api/experiments/{rf.EXPERIMENT_ID}/runs/{run.name}/result"
    response = client.get(result_base)
    assert response.status_code == 200 and response.json() == {"status": "not_started"}
    report = run / "results/analysis.yaml"
    report.parent.mkdir()
    report.write_text(yaml.safe_dump({"status": "completed", "k": 1.5}), encoding="utf-8")
    response = client.get(result_base)
    assert response.status_code == 200, response.text
    assert response.json() == {"status": "completed", "k": 1.5}
    (run / "analysis_state.json").write_text(
        '{"summary": {"status": "quality_failed", "error": "失败"}}', encoding="utf-8")
    response = client.get(result_base)
    assert response.status_code == 200, response.text
    assert response.json() == {"status": "quality_failed", "error": "失败"}
    (run / "analysis_state.json").write_text(
        '{"summary": {"status": "completed"}}', encoding="utf-8")
    response = client.get(result_base)
    assert response.status_code == 200 and response.json()["k"] == 1.5
    (run / "analysis_state.json").write_text("{bad", encoding="utf-8")
    response = client.get(result_base)
    assert response.status_code == 422 and response.json()["detail"] == "分析阶段记录无法读取"
