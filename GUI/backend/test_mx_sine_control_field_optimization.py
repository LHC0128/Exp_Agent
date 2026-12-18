"""在主应用真路由上验证 Mx 正弦控制场最优幅度扫描的 GUI/API 接线；仅子进程执行用替身。"""

import json
import shutil
from pathlib import Path

import pytest
import yaml
from fastapi.testclient import TestClient

from lab_workflows.agent_readout import evaluate_metrics
from lab_workflows.common import DATA_ROOT_ENV, data_root
from lab_workflows.experiment_modules.mx_sine_control_field_optimization import analysis, run_format, stages
from lab_workflows.experiment_modules.mx_sine_control_field_optimization.definition import ADAPTER, DEFINITION
from lab_workflows.experiment_modules.mx_sine_control_field_optimization.models import (
    FINE_SPAN_DEG,
    FINE_STEP_DEG,
    MxSineControlFieldOptimizationParams,
)
from lab_workflows.experiment_modules.mx_sine_control_field_optimization.test_workflow import (
    full_scan_params,
    write_full_scan_run,
)
from lab_workflows.setups import SETUP_ENV_VAR

from . import main
from .jobs import JobManager
from .conftest import BASIC_MFLI, pin_lockin

ROOT = Path(__file__).resolve().parents[2]
FIXTURE = ROOT / "GUI/frontend/src/pages/MxSineControlFieldOptimizationPage.fixture.json"
ID = "mx-sine-control-field-optimization"
BASE = f"/api/experiments/{ID}"
ACQUISITION = ["A01", "A02", "A03", "A04", "A05"]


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
    assert definition["title"] == "Mx 正弦控制场最优幅度扫描"
    assert definition["execution_mode"] == "typed_workflow" and definition["can_analyze"]
    assert definition["data_type"] == run_format.DATA_TYPE == "mx_sine_control_field_optimization"
    assert definition["data_type"] != entries["mx-standard-rf-phase-sensitivity"]["data_type"]

    fixture = json.loads(FIXTURE.read_text(encoding="utf-8"))
    schema = client.get(f"{BASE}/schema")
    flow = client.get(f"{BASE}/workflow")
    assert schema.status_code == flow.status_code == 200
    assert schema.json()["fields"] == fixture["fields"]
    manifest = flow.json()
    assert manifest == fixture["flow"]
    assert [stage["id"] for stage in manifest["acquisition"]] == ACQUISITION
    assert [stage["id"] for stage in manifest["analysis"]] == ["B01"]
    assert (manifest["run_step_id"], manifest["finish_step_id"]) == ("A04", "A05")
    assert manifest["diagram_url"] == f"{BASE}/workflow/diagram"
    assert manifest == json.loads(json.dumps(stages.definition()))

    parameters = {"Y_RF_VPP": 0.2, "FREQUENCIES_HZ": [3000.0, 5000.0], "AMP_STEPS_EACH_SIDE": 3}
    response = client.post(f"{BASE}/preflight", json={"parameters": parameters})
    assert response.status_code == 200 and response.json()["ok"], response.text
    for bad in (
        {"Y_RF_VPP": 21.0},
        {"PHASE_GRID_STEP_DEG": 7.0},
        # 读出索引只允许 0（基础版）或 3；基础版锁相无 MF-MD，索引 3 在映射与选件预检拒绝。
        {"DEMOD_IDX": 1},
        {"DEMOD_IDX": 3},
        {"FREQUENCIES_HZ": [5000.0, 3000.0]},
        {"DEMOD_RATE": 300.0},
        # 参数模型通过但工作流预检按 main_magnetic_field 安全限值拒绝：标定模式反算电流越界，
        # 以及固定模式直接给出的电流越界（基线默认为固定模式）。
        {"MAIN_FIELD_MODE": "calibrated", "FREQUENCIES_HZ": [20000.0], "CAL_K_HZ_PER_MA": 1.0, "CAL_B_HZ": 0.0},
        {"MAIN_FIELD_MODE": "fixed", "MAIN_FIELD_CURRENT_MA": 25.0},
    ):
        invalid = parameters | bad
        response = client.post(f"{BASE}/preflight", json={"parameters": invalid})
        assert response.status_code == 200 and not response.json()["ok"], response.text
        assert response.json()["errors"]
        assert client.post(f"{BASE}/runs", json={"parameters": invalid}).status_code == 422
    assert client.get(f"{BASE}/sessions/active").json() is None
    assert client.get("/api/jobs").json() == []
    assert not data_root(main.ROOT).exists()


def test_derive_follows_ui_calibration_and_amplitude_grid(client):
    fields = {field["name"]: field for field in client.get(f"{BASE}/schema").json()["fields"]}
    for name in ("FREQUENCIES_HZ", "CAL_K_HZ_PER_MA", "CAL_B_HZ", "EST_SLOPE_VPP_PER_KHZ",
                 "AMP_STEP_VPP", "AMP_STEPS_EACH_SIDE"):
        assert fields[name]["read_only"] is False
    # 读出链按锁相型号二选一：0 = 基础版正弦，3 = MF-MD + MF-MOD。
    assert fields["DEMOD_IDX"]["read_only"] is False
    assert [option["value"] for option in fields["DEMOD_IDX"]["options"]] == [0, 3]
    assert fields["CAL_K_HZ_PER_MA"]["default"] == pytest.approx(11089.0)
    assert fields["CAL_B_HZ"]["default"] == pytest.approx(279.7)

    # 基线默认是固定主场；按标定式反算须显式选标定模式。
    values = {"MAIN_FIELD_MODE": "calibrated", "FREQUENCIES_HZ": [3000.0, 5000.0], "Y_RF_VPP": 0.2,
              "AMP_STEPS_EACH_SIDE": 3,
              "CAL_K_HZ_PER_MA": 12000.0, "CAL_B_HZ": 0.0, "EST_SLOPE_VPP_PER_KHZ": 0.04,
              "EST_INTERCEPT_VPP": 0.1, "AMP_STEP_VPP": 0.02}
    response = client.post(f"{BASE}/derive", json={"parameters": values})
    assert response.status_code == 200, response.text
    payload = response.json()
    assert payload["ok"]
    params = MxSineControlFieldOptimizationParams(
        main_field_mode="calibrated", frequencies_hz=[3000.0, 5000.0], y_rf_vpp=0.2, amp_steps_each_side=3,
        cal_k_hz_per_ma=12000.0, cal_b_hz=0.0, est_slope_vpp_per_khz=0.04,
        est_intercept_vpp=0.1, amp_step_vpp=0.02)
    derived = payload["values"]
    assert derived["main_field_current_ma"] == pytest.approx(params.main_field_currents_ma)
    assert derived["main_field_current_ma"] == pytest.approx([3000.0 / 12000.0, 5000.0 / 12000.0])
    assert derived["predicted_vpp"] == pytest.approx(params.predicted_vpps)
    grids = [params.amplitude_grid(frequency) for frequency in params.frequencies_hz]
    assert derived["amplitude_grid_min_vpp"] == pytest.approx([min(grid) for grid in grids])
    assert derived["amplitude_grid_max_vpp"] == pytest.approx([max(grid) for grid in grids])
    assert derived["amplitude_point_count"] == 2 * 3 + 1
    assert derived["phase_point_count"] == len(params.phase_grid_deg) == 24
    assert derived["fine_point_count"] == round(2 * FINE_SPAN_DEG / FINE_STEP_DEG) + 1
    assert derived["y_rf_vpk"] == pytest.approx(0.1)

    fixed = client.post(f"{BASE}/derive", json={"parameters": values | {
        "MAIN_FIELD_MODE": "fixed", "MAIN_FIELD_CURRENT_MA": -0.05}})
    assert fixed.status_code == 200, fixed.text
    assert fixed.json()["values"]["main_field_current_ma"] == pytest.approx([-0.05, -0.05])

    response = client.post(f"{BASE}/derive", json={"parameters": {"FREQUENCIES_HZ": [5000.0, 3000.0]}})
    assert response.status_code == 200 and response.json()["values"] == {}


def _history_run(name, *, patch=None):
    directory = data_root(main.ROOT) / run_format.DATA_TYPE / name
    directory.mkdir(parents=True)
    params = MxSineControlFieldOptimizationParams(run_tag=name)
    config = run_format.initial_metadata(params) | {
        "timestamp": "2026-12-11T15:00:00", "run_tag": name, "completion_status": "completed",
        "schema_version": params.schema_version, "parameters": params.to_external(),
    } | (patch or {})
    (directory / "experiment_config.yaml").write_text(
        yaml.safe_dump(config, allow_unicode=True), encoding="utf-8")
    return directory / "experiment_config.yaml"


def test_history_lists_only_own_format_and_serves_artifacts(client):
    archived = _history_run("history")
    _history_run("wrong_version", patch={"raw_format_version": run_format.RAW_FORMAT_VERSION + 1})
    _history_run("other_experiment",
                 patch={"experiment_id": "mx-standard-rf-phase-sensitivity",
                        "data_type": "mx_standard_rf_phase_sensitivity"})
    _history_run("running", patch={"completion_status": "running"})
    summary_name = f"results/{run_format.SUMMARY}"
    artifact = archived.parent / summary_name
    artifact.parent.mkdir()
    artifact.write_bytes(b'{"optimum_fit": "synthetic"}')
    before = archived.read_bytes(), artifact.read_bytes()

    history = client.get(f"{BASE}/runs?limit=20&offset=0")
    assert history.status_code == 200, history.text
    listed = {item["run_id"]: item for item in history.json()["runs"]}
    assert set(listed) == {"history", "running"}
    assert listed["history"]["artifacts"] == [run_format.SUMMARY]

    response = client.get(f"{BASE}/runs/history/summary")
    assert response.status_code == 200, response.text
    summary = response.json()
    assert summary["parameters"] == MxSineControlFieldOptimizationParams(run_tag="history").to_external()
    assert summary_name in summary["artifacts"]
    served = client.get(summary["artifacts"][summary_name])
    assert served.status_code == 200 and served.content == b'{"optimum_fit": "synthetic"}'
    assert client.get(f"{BASE}/runs/wrong_version/summary").status_code == 422
    assert client.get(f"{BASE}/runs/other_experiment/summary").status_code == 422
    assert client.get(f"{BASE}/runs/running/analysis").status_code == 409
    assert (archived.read_bytes(), artifact.read_bytes()) == before


def test_full_scan_amplitude_table_reaches_analysis_state_route(client):
    """完整模式离线分析后，历史分析状态接口的 summary 带逐幅度表，读回声明在其上全部可用。"""
    run = write_full_scan_run(data_root(main.ROOT) / run_format.DATA_TYPE / "full_scan", full_scan_params())
    assert client.get(f"{BASE}/runs/full_scan/analysis").json()["summary"]["status"] == "not_started"
    analysis.analyze(run)
    state = client.get(f"{BASE}/runs/full_scan/analysis")
    assert state.status_code == 200, state.text
    summary = state.json()["summary"]
    assert summary["status"] == "completed" and len(summary[run_format.AMPLITUDE_TABLE]) == 3
    assert {item["status"] for item in evaluate_metrics(DEFINITION.readout, summary)} == {"ok"}
    listed = client.get(f"{BASE}/runs/full_scan/summary").json()
    assert listed["analysis_status"] == "completed" and f"results/{run_format.SUMMARY}" in listed["artifacts"]
