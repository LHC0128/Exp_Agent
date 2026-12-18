"""在主应用真路由上验证 Mx 正弦控制射频相位灵敏度接线；仅子进程执行用替身。"""

import json
import shutil
from pathlib import Path

import pytest
import yaml
from fastapi.testclient import TestClient

from lab_workflows.common import DATA_ROOT_ENV, data_root
from lab_workflows.experiment_modules.mx_sine_control_rf_phase_sensitivity import run_format, stages
from lab_workflows.experiment_modules.mx_sine_control_rf_phase_sensitivity.definition import ADAPTER, DEFINITION
from lab_workflows.experiment_modules.mx_sine_control_rf_phase_sensitivity.models import (
    MxSineControlRfPhaseSensitivityParams,
)
from lab_workflows.setups import SETUP_ENV_VAR

from . import main
from .jobs import JobManager
from .conftest import BASIC_MFLI, pin_lockin

ROOT = Path(__file__).resolve().parents[2]
FIXTURE = ROOT / "GUI/frontend/src/pages/MxSineControlRfPhaseSensitivityPage.fixture.json"
ID = "mx-sine-control-rf-phase-sensitivity"
BASE = f"/api/experiments/{ID}"
PEER = "/api/experiments/rf-phase-sensitivity"
ACQUISITION = ["A01", "A02", "A03", "A04", "A05", "A06", "A07"]


@pytest.fixture
def client(tmp_path, monkeypatch):
    config_dir = tmp_path / "params"
    config_dir.mkdir()
    for filename in ("devices.yaml", "mapping.yaml", "safety_limits.yaml"):
        shutil.copy2(ROOT / "params" / filename, config_dir / filename)
    pin_lockin(config_dir, BASIC_MFLI)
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
    # 历史资格由定义声明，WORKFLOW_RUN_FORMATS 由注册表按 run_history 自动派生。
    assert main.WORKFLOW_RUN_FORMATS[ID] is run_format

    catalog = client.get("/api/experiments")
    assert catalog.status_code == 200, catalog.text
    entries = {item["id"]: item for item in catalog.json()}
    definition = entries[ID]
    assert definition["title"] == "Mx 正弦控制射频相位灵敏度"
    assert definition["execution_mode"] == "typed_workflow" and definition["can_analyze"]
    assert definition["data_type"] == run_format.DATA_TYPE == "mx_sine_control_rf_phase_sensitivity"
    assert definition["data_type"] != entries["rf-phase-sensitivity"]["data_type"]

    fixture = json.loads(FIXTURE.read_text(encoding="utf-8"))
    schema = client.get(f"{BASE}/schema")
    flow = client.get(f"{BASE}/workflow")
    assert schema.status_code == flow.status_code == 200
    fields = schema.json()["fields"]
    assert fields == fixture["fields"]
    manifest = flow.json()
    assert manifest == fixture["flow"]
    assert [stage["id"] for stage in manifest["acquisition"]] == ACQUISITION
    assert [stage["id"] for stage in manifest["analysis"]] == ["B01"]
    assert (manifest["run_step_id"], manifest["finish_step_id"]) == ("A06", "A07")
    assert manifest["diagram_url"] == f"{BASE}/workflow/diagram"

    parameters = {"Y_RF_VPP": 0.2, "Z_CTRL_SINE_VPP": 0.1,
                  "PM_FREQUENCIES_HZ": [10.0, 20.0, 40.0]}
    response = client.post(f"{BASE}/preflight", json={"parameters": parameters})
    assert response.status_code == 200 and response.json()["ok"], response.text
    # 跳过基带频响只改 A05 的扫频路径，预检仍需通过。
    skipped = parameters | {"SKIP_FREQUENCY_RESPONSE": True}
    response = client.post(f"{BASE}/preflight", json={"parameters": skipped})
    assert response.status_code == 200 and response.json()["ok"], response.text
    # 读出索引只允许 0（基础版）或 3；基础版锁相无 MF-MD，索引 3 在映射与选件预检拒绝。
    for bad in ({"Y_RF_VPP": 21.0}, {"PHASE_GRID_STEP_DEG": 7.0}, {"DEMOD_IDX": 1}, {"DEMOD_IDX": 3},
                {"PM_FREQUENCIES_HZ": [40.0, 20.0]}, {"DEMOD_DYNAMIC_RATE": 300.0},
                {"Z_CTRL_SINE_VPP": 0.0}):
        invalid = parameters | bad
        response = client.post(f"{BASE}/preflight", json={"parameters": invalid})
        assert response.status_code == 200 and not response.json()["ok"], response.text
        assert response.json()["errors"]
        assert client.post(f"{BASE}/runs", json={"parameters": invalid}).status_code == 422
    assert client.get(f"{BASE}/sessions/active").json() is None
    assert client.get("/api/jobs").json() == []
    assert not data_root(main.ROOT).exists()


def test_derive_gs200_current_and_z_sine_preview(client):
    fields = {field["name"]: field for field in client.get(f"{BASE}/schema").json()["fields"]}
    for name in ("Y_RF_FREQ_HZ", "CAL_K_HZ_PER_MA", "CAL_B_HZ", "Z_CTRL_SINE_VPP"):
        assert fields[name]["read_only"] is False
    assert fields["Z_CTRL_SINE_VPP"]["default"] == pytest.approx(0.05)
    # 读出链按锁相型号二选一：0 = 基础版正弦 + Demod 1，3 = MF-MOD + Demod 4。
    assert fields["DEMOD_IDX"]["read_only"] is False
    assert [option["value"] for option in fields["DEMOD_IDX"]["options"]] == [0, 3]
    cases = ((5000.0, 11089.0, 219.7), (4000.0, 11089.0, 219.7), (5000.0, 12000.0, 0.0))
    for freq, k, b in cases:
        # 基线默认是固定主场；按标定式反算须显式选标定模式。
        parameters = {"MAIN_FIELD_MODE": "calibrated", "Y_RF_FREQ_HZ": freq, "CAL_K_HZ_PER_MA": k, "CAL_B_HZ": b}
        expected = (freq - b) / k
        response = client.post(f"{BASE}/derive", json={"parameters": parameters})
        assert response.status_code == 200, response.text
        payload = response.json()
        assert payload["ok"]
        assert payload["values"]["main_field_current_ma"] == pytest.approx(expected)
        # Z 通道始终写连续正弦控制场：预览给出 Vpp 与峰值，避免误把 Vpp 当峰值。
        assert payload["values"]["z_ctrl_vpp"] == pytest.approx(0.05)
        assert payload["values"]["z_ctrl_peak_v"] == pytest.approx(0.025)
        assert payload["values"]["response_fc_hz_effective"] == pytest.approx(130.0)
        params = MxSineControlRfPhaseSensitivityParams(
            main_field_mode="calibrated", y_rf_freq_hz=freq, cal_k_hz_per_ma=k, cal_b_hz=b)
        assert params.main_field_current_ma == pytest.approx(expected)
        assert params.z_ctrl_peak_v == pytest.approx(params.z_ctrl_sine_vpp / 2.0)
    fixed = client.post(f"{BASE}/derive", json={"parameters": {
        "MAIN_FIELD_MODE": "fixed", "MAIN_FIELD_CURRENT_MA": -0.05, "CAL_K_HZ_PER_MA": 12000.0}})
    assert fixed.status_code == 200, fixed.text
    assert fixed.json()["values"]["main_field_current_ma"] == pytest.approx(-0.05)
    skipped = client.post(f"{BASE}/derive", json={
        "parameters": {"SKIP_FREQUENCY_RESPONSE": True, "DEFAULT_RESPONSE_FC_HZ": 120.0}})
    assert skipped.status_code == 200, skipped.text
    assert skipped.json()["values"]["response_fc_hz_effective"] == pytest.approx(120.0)
    # 实测 PM 频响只在 MF-MOD 读出（索引 3）下可选；基础版索引 0 只允许固定带宽。
    measured = client.post(f"{BASE}/derive", json={"parameters": {"SKIP_FREQUENCY_RESPONSE": False, "DEMOD_IDX": 3}})
    assert measured.status_code == 200, measured.text
    assert measured.json()["values"]["response_fc_hz_effective"] is None


def test_workflow_diagram_matches_stage_ids_and_z_sine_wording():
    """可编辑流程图必须随实验交付，且节点 ID 与流程清单一致。"""
    path = ROOT / "lab_workflows/experiment_modules/mx_sine_control_rf_phase_sensitivity/workflow.excalidraw"
    payload = json.loads(path.read_text(encoding="utf-8"))
    assert payload["type"] == "excalidraw"
    elements = payload["elements"]
    stage_ids = {stage.id for stage in (*stages.ACQUISITION, *stages.ANALYSIS)}
    assert stage_ids <= {element["id"] for element in elements}
    labels = [element.get("text", "") for element in elements if element["type"] == "text"]
    assert any("Mx 正弦控制射频相位灵敏度" in label for label in labels)
    assert any("Z 正弦" in label for label in labels)
    assert not any("Z 链关闭" in label for label in labels)


def _history_run(name, *, patch=None):
    directory = data_root(main.ROOT) / run_format.DATA_TYPE / name
    directory.mkdir(parents=True)
    params = MxSineControlRfPhaseSensitivityParams(run_tag=name)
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
    artifact.write_bytes(b'{"phase_sensitivity": "synthetic"}')
    before = archived.read_bytes(), artifact.read_bytes()

    history = client.get(f"{BASE}/runs?limit=20&offset=0")
    assert history.status_code == 200, history.text
    assert {item["run_id"] for item in history.json()["runs"]} == {"history", "running"}

    response = client.get(f"{BASE}/runs/history/summary")
    assert response.status_code == 200, response.text
    summary = response.json()
    assert summary["parameters"] == MxSineControlRfPhaseSensitivityParams(run_tag="history").to_external()
    assert summary_name in summary["artifacts"]
    served = client.get(summary["artifacts"][summary_name])
    assert served.status_code == 200 and served.content == b'{"phase_sensitivity": "synthetic"}'
    assert client.get(f"{BASE}/runs/wrong_version/summary").status_code == 422
    assert client.get(f"{BASE}/runs/other_experiment/summary").status_code == 422
    assert client.get(f"{BASE}/runs/running/analysis").status_code == 409
    # 历史接口只有只读 GET：写方法直接拒绝，不会改写历史目录。
    assert client.post(f"{BASE}/runs/history/summary").status_code == 405
    assert (archived.read_bytes(), artifact.read_bytes()) == before
