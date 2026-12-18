"""在主应用真路由上验证主场扫描实验的接线；仅子进程执行用替身。"""

import json
import shutil
from pathlib import Path

import pytest
import yaml
from fastapi.testclient import TestClient

from lab_workflows.common import DATA_ROOT_ENV, data_root
from lab_workflows.experiment_modules.rf_phase_sensitivity_main_field_scan import run_format
from lab_workflows.experiment_modules.rf_phase_sensitivity_main_field_scan.definition import ADAPTER, DEFINITION
from lab_workflows.experiment_modules.rf_phase_sensitivity_main_field_scan.models import (
    RfPhaseSensitivityMainFieldScanParams,
)
from lab_workflows.setups import SETUP_ENV_VAR

from . import main
from .jobs import JobManager
from lab_workflows.experiment_modules.z_chain_common.drive_fixtures import y_on_lockin_file

from .conftest import ENHANCED_MFLI, pin_lockin

ROOT = Path(__file__).resolve().parents[2]
FIXTURE = ROOT / "GUI/frontend/src/pages/RfPhaseSensitivityMainFieldScanPage.fixture.json"
ID = "rf-phase-sensitivity-main-field-scan"
BASE = f"/api/experiments/{ID}"
ACQUISITION = ["A01", "A02", "A03", "A04", "A05", "A06"]


@pytest.fixture
def client(tmp_path, monkeypatch):
    config_dir = tmp_path / "params"
    config_dir.mkdir()
    for filename in ("devices.yaml", "mapping.yaml", "safety_limits.yaml"):
        shutil.copy2(ROOT / "params" / filename, config_dir / filename)
    pin_lockin(config_dir, ENHANCED_MFLI)
    y_on_lockin_file(config_dir)  # MF-MOD 载波要求 Y 接在该 MFLI 的 Signal Output 上
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv(SETUP_ENV_VAR, raising=False)
    monkeypatch.setenv(DATA_ROOT_ENV, str(tmp_path / "fake_runs"))
    monkeypatch.setattr(ADAPTER, "root", tmp_path)
    monkeypatch.setattr(main, "ROOT", tmp_path)

    manager = JobManager()
    service = main.workflow_services[ID]
    monkeypatch.setattr(main, "manager", manager)
    monkeypatch.setattr(service, "manager", manager)
    monkeypatch.setattr(service, "sessions", {})

    def unexpected_execution(*args, **kwargs):
        raise AssertionError("API 测试不能启动真实采集或分析子进程")

    monkeypatch.setattr(ADAPTER, "_execute", unexpected_execution)
    http = TestClient(main.app)
    try:
        yield http
    finally:
        service.close_communication()
        manager.wait_for_shutdown()
        http.close()


def test_discovery_schema_workflow_and_real_preflight(client):
    service = main.workflow_services[ID]
    assert service in main._workflow_session_services()
    assert service.run_history is DEFINITION.run_history
    assert service.run_history.historical_parameters is run_format.recorded_parameters
    assert main.WORKFLOW_RUN_FORMATS[ID] is run_format

    catalog = client.get("/api/experiments")
    assert catalog.status_code == 200, catalog.text
    entries = {item["id"]: item for item in catalog.json()}
    definition = entries[ID]
    assert definition["title"] == "Mx 脉冲射频相位灵敏度：主磁场扫描"
    assert definition["execution_mode"] == "typed_workflow" and definition["can_analyze"]
    assert definition["data_type"] == run_format.DATA_TYPE == "rf_phase_sensitivity_main_field_scan"
    assert definition["data_type"] != entries["rf-phase-sensitivity"]["data_type"]

    fixture = json.loads(FIXTURE.read_text(encoding="utf-8"))
    schema = client.get(f"{BASE}/schema")
    flow = client.get(f"{BASE}/workflow")
    assert schema.status_code == flow.status_code == 200
    assert schema.json()["fields"] == fixture["fields"]
    manifest = flow.json()
    assert manifest == fixture["flow"]
    assert [stage["id"] for stage in manifest["acquisition"]] == ACQUISITION
    assert [stage["id"] for stage in manifest["analysis"]] == ["B01"]
    assert (manifest["run_step_id"], manifest["finish_step_id"]) == ("A04", "A06")
    assert manifest["diagram_url"] == f"{BASE}/workflow/diagram"

    parameters = {"MAIN_FIELD_CURRENTS_MA": [-0.068, -0.058], "Y_RF_VPP": 0.2}
    response = client.post(f"{BASE}/preflight", json={"parameters": parameters})
    assert response.status_code == 200 and response.json()["ok"], response.text
    for bad in ({"Y_RF_VPP": 21.0}, {"MAIN_FIELD_CURRENTS_MA": [25.0]},
                {"MAIN_FIELD_CURRENTS_MA": [-0.06, -0.06]}, {"MAIN_FIELD_CURRENTS_MA": []},
                {"PM_FREQUENCIES_HZ": [40.0, 20.0]}, {"DEMOD0_IDX": 0}, {"MAIN_FIELD_SETTLE_S": -1.0}):
        invalid = parameters | bad
        response = client.post(f"{BASE}/preflight", json={"parameters": invalid})
        assert response.status_code == 200 and not response.json()["ok"], (bad, response.text)
        assert response.json()["errors"]
        assert client.post(f"{BASE}/runs", json={"parameters": invalid}).status_code == 422
    assert client.get(f"{BASE}/sessions/active").json() is None
    assert client.get("/api/jobs").json() == []
    assert not data_root(main.ROOT).exists()


def _history_run(name, *, patch=None):
    directory = data_root(main.ROOT) / run_format.DATA_TYPE / name
    directory.mkdir(parents=True)
    params = RfPhaseSensitivityMainFieldScanParams(run_tag=name)
    config = run_format.initial_metadata(params) | {
        "timestamp": "2026-12-08T15:00:00", "run_tag": name, "completion_status": "completed",
        "schema_version": params.schema_version, "parameters": params.to_external(),
    } | (patch or {})
    (directory / "experiment_config.yaml").write_text(
        yaml.safe_dump(config, allow_unicode=True), encoding="utf-8")
    return directory / "experiment_config.yaml"


def test_history_lists_only_own_format_and_serves_artifacts(client):
    archived = _history_run("history")
    _history_run("wrong_version", patch={"raw_format_version": run_format.RAW_FORMAT_VERSION + 1})
    _history_run("other_experiment",
                 patch={"experiment_id": "rf-phase-sensitivity", "data_type": "rf_phase_sensitivity"})
    _history_run("running", patch={"completion_status": "running"})
    summary_name = f"results/{run_format.SUMMARY}"
    artifact = archived.parent / summary_name
    artifact.parent.mkdir()
    artifact.write_bytes(b'{"optimum": "synthetic"}')
    before = archived.read_bytes(), artifact.read_bytes()

    history = client.get(f"{BASE}/runs?limit=20&offset=0")
    assert history.status_code == 200, history.text
    assert {item["run_id"] for item in history.json()["runs"]} == {"history", "running"}

    response = client.get(f"{BASE}/runs/history/summary")
    assert response.status_code == 200, response.text
    summary = response.json()
    assert summary["parameters"] == RfPhaseSensitivityMainFieldScanParams(run_tag="history").to_external()
    assert summary_name in summary["artifacts"]
    served = client.get(summary["artifacts"][summary_name])
    assert served.status_code == 200 and served.content == b'{"optimum": "synthetic"}'
    assert client.get(f"{BASE}/runs/wrong_version/summary").status_code == 422
    assert client.get(f"{BASE}/runs/other_experiment/summary").status_code == 422
    assert client.get(f"{BASE}/runs/running/analysis").status_code == 409
    assert (archived.read_bytes(), artifact.read_bytes()) == before
