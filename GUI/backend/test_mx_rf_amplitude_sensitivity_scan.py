"""在主应用真路由上验证 Mx 射频幅度与相位灵敏度扫描接线；仅子进程执行用替身。"""

import json
import shutil
from pathlib import Path

import pytest
import yaml
from fastapi.testclient import TestClient

from lab_workflows.common import DATA_ROOT_ENV, data_root
from lab_workflows.experiment_modules.mx_rf_amplitude_sensitivity_scan import run_format, stages
from lab_workflows.experiment_modules.mx_rf_amplitude_sensitivity_scan.definition import ADAPTER, DEFINITION
from lab_workflows.experiment_modules.mx_rf_amplitude_sensitivity_scan.models import (
    MxRfAmplitudeSensitivityScanParams,
)
from lab_workflows.setups import SETUP_ENV_VAR

from . import main
from .jobs import JobManager

ROOT = Path(__file__).resolve().parents[2]
ID = "mx-rf-amplitude-sensitivity-scan"
BASE = f"/api/experiments/{ID}"
ACQUISITION = ["A01", "A02", "A03", "A04"]


@pytest.fixture
def client(tmp_path, monkeypatch):
    config_dir = tmp_path / "params"
    config_dir.mkdir()
    for filename in ("devices.yaml", "mapping.yaml", "safety_limits.yaml"):
        shutil.copy2(ROOT / "params" / filename, config_dir / filename)
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv(SETUP_ENV_VAR, raising=False)
    monkeypatch.setenv(DATA_ROOT_ENV, str(tmp_path / "fake_runs"))
    monkeypatch.setattr(ADAPTER, "root", tmp_path)
    monkeypatch.setattr(main, "ROOT", tmp_path)

    manager = JobManager()
    service = main.mx_rf_amplitude_sensitivity_scan_sessions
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
    service = main.mx_rf_amplitude_sensitivity_scan_sessions
    assert service in main._workflow_session_services()
    assert service.run_history is DEFINITION.run_history
    assert service.run_history.historical_parameters is run_format.recorded_parameters
    # 历史资格由定义声明，WORKFLOW_RUN_FORMATS 由注册表按 run_history 自动派生。
    assert main.WORKFLOW_RUN_FORMATS[ID] is run_format

    catalog = client.get("/api/experiments")
    assert catalog.status_code == 200, catalog.text
    entries = {item["id"]: item for item in catalog.json()}
    definition = entries[ID]
    assert definition["title"] == "Mx 射频幅度与相位灵敏度扫描"
    assert definition["execution_mode"] == "typed_workflow" and definition["can_analyze"]
    assert definition["data_type"] == run_format.DATA_TYPE == "mx_rf_amplitude_sensitivity_scan"
    assert definition["data_type"] != entries["rf-phase-sensitivity"]["data_type"]

    schema = client.get(f"{BASE}/schema").json()
    fields = {field["name"] for field in schema["fields"]}
    assert {"MODE", "SCAN_TYPE", "RESUME_RUN_DIR", "PAIR_ORDER", "AMPLITUDES_VPP",
            "STANDARD_FC_HZ", "SINE_FC_HZ"} <= fields
    manifest = client.get(f"{BASE}/workflow").json()
    assert [stage["id"] for stage in manifest["acquisition"]] == ACQUISITION
    assert [stage["id"] for stage in manifest["analysis"]] == ["B01"]
    assert (manifest["run_step_id"], manifest["finish_step_id"]) == ("A03", "A04")
    assert manifest["diagram_url"] == f"{BASE}/workflow/diagram"
    assert client.get(f"{BASE}/sessions/active").json() is None
    for mode in ("standard", "sine", "paired"):
        params = {"MODE": mode, "SCAN_TYPE": "custom", "AMPLITUDES_VPP": [0.01, 0.02]}
        response = client.post(f"{BASE}/preflight", json={"parameters": params})
        assert response.status_code == 200 and response.json()["ok"], response.text
    for bad in ({"MODE": "pulse"}, {"AMPLITUDES_VPP": [-1]}, {"SINE_FC_HZ": 0}):
        invalid = params | bad
        response = client.post(f"{BASE}/preflight", json={"parameters": invalid})
        assert response.status_code == 200 and not response.json()["ok"], response.text
        assert response.json()["errors"]
        assert client.post(f"{BASE}/runs", json={"parameters": invalid}).status_code == 422
    assert client.get(f"{BASE}/sessions/active").json() is None
    assert client.get("/api/jobs").json() == []
    assert not data_root(main.ROOT).exists()


def test_workflow_diagram_matches_stage_ids():
    """可编辑流程图必须随实验交付，且节点 ID 与流程清单一致。"""
    path = ROOT / "lab_workflows/experiment_modules/mx_rf_amplitude_sensitivity_scan/workflow.excalidraw"
    payload = json.loads(path.read_text(encoding="utf-8"))
    assert payload["type"] == "excalidraw"
    elements = payload["elements"]
    stage_ids = {stage.id for stage in (*stages.ACQUISITION, *stages.ANALYSIS)}
    assert stage_ids <= {element["id"] for element in elements}


def _history_run(name, *, patch=None):
    directory = data_root(main.ROOT) / run_format.DATA_TYPE / name
    directory.mkdir(parents=True)
    params = MxRfAmplitudeSensitivityScanParams(run_tag=name)
    config = run_format.initial_metadata(params) | {
        "timestamp": "2026-11-27T15:00:00", "run_tag": name, "completion_status": "completed",
        "schema_version": params.schema_version, "parameters": params.to_external(),
    } | (patch or {})
    (directory / "experiment_config.yaml").write_text(
        yaml.safe_dump(config, allow_unicode=True), encoding="utf-8")
    return directory / "experiment_config.yaml"


def test_history_lists_only_own_format_and_is_read_only(client):
    archived = _history_run("history")
    _history_run("wrong_version", patch={"raw_format_version": run_format.RAW_FORMAT_VERSION + 1})
    _history_run("other_experiment",
                 patch={"experiment_id": "rf-phase-sensitivity", "data_type": "rf_phase_sensitivity"})
    _history_run("running", patch={"completion_status": "running"})
    summary_name = f"results/{run_format.SUMMARY}"
    artifact = archived.parent / summary_name
    artifact.parent.mkdir()
    artifact.write_bytes(b'{"completed_points": 2}')
    before = archived.read_bytes(), artifact.read_bytes()

    history = client.get(f"{BASE}/runs?limit=20&offset=0")
    assert history.status_code == 200, history.text
    assert {item["run_id"] for item in history.json()["runs"]} == {"history", "running"}

    response = client.get(f"{BASE}/runs/history/summary")
    assert response.status_code == 200, response.text
    summary = response.json()
    assert summary["parameters"] == MxRfAmplitudeSensitivityScanParams(run_tag="history").to_external()
    assert summary_name in summary["artifacts"]
    served = client.get(summary["artifacts"][summary_name])
    assert served.status_code == 200 and served.content == b'{"completed_points": 2}'
    assert client.get(f"{BASE}/runs/wrong_version/summary").status_code == 422
    assert client.get(f"{BASE}/runs/other_experiment/summary").status_code == 422
    assert client.get(f"{BASE}/runs/running/analysis").status_code == 409
    # 历史接口只有只读 GET：写方法直接拒绝，不会改写历史目录。
    assert client.post(f"{BASE}/runs/history/summary").status_code == 405
    assert (archived.read_bytes(), artifact.read_bytes()) == before
