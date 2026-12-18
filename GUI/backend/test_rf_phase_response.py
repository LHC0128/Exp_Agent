"""射频相位响应在新实验中心的注册、流程接线与前端 fixture 一致性。"""
import json
import shutil
from pathlib import Path

from lab_workflows.experiment_modules.rf_phase_response import stages
from lab_workflows.experiment_modules.rf_phase_response.definition import ADAPTER
from lab_workflows.experiment_modules.z_chain_common.drive_fixtures import y_on_lockin_file

from . import main
from .conftest import ENHANCED_MFLI, pin_lockin

ID = "rf-phase-response"
FIXTURE = Path(__file__).resolve().parents[1] / "frontend/src/pages/RfPhaseResponsePage.fixture.json"


def test_registered_in_main_app():
    assert main.workflow_services[ID] in main._workflow_session_services()


def test_gui_fixture_matches_schema_and_workflow():
    fixture = json.loads(FIXTURE.read_text(encoding="utf-8"))
    assert fixture["fields"] == json.loads(json.dumps(ADAPTER.schema()["fields"], ensure_ascii=False))
    assert fixture["flow"] == json.loads(json.dumps(stages.definition(), ensure_ascii=False))


def test_session_snapshot_matches_strict_model(tmp_path):
    """会话快照只能含 XYSession 已声明键；实验专属读数必须放进 daq_settings。"""
    from lab_workflows.experiment_modules.rf_phase_response.models import RfPhaseResponseParams
    from lab_workflows.experiment_modules.rf_phase_response.workflow import Workflow

    from .workflow_sessions import XYSession

    # 预检要求 MF-MD + MF-MOD（Demod 4 读出、MF-MOD 载波）；在临时根目录用测试自带锁相声明，
    # 不随开发目录 params/devices.yaml 跟随的实验室装置变化。
    config = tmp_path / "params"
    config.mkdir()
    for name in ("devices.yaml", "mapping.yaml", "safety_limits.yaml"):
        shutil.copy2(Path(__file__).resolve().parents[2] / "params" / name, config / name)
    pin_lockin(config, ENHANCED_MFLI)
    y_on_lockin_file(config)  # MF-MOD 载波要求 Y 接在该 MFLI 的 Signal Output 上
    workflow = Workflow(RfPhaseResponseParams(), project_root=tmp_path, session_id="snapshot-test")
    XYSession.model_validate(dict(workflow.snapshot(), job_id="job-test"))
