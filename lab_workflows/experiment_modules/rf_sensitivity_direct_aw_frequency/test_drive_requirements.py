"""线圈驱动层：能力声明、Y 在 DG 上运行的驱动快照、Y 改接 MFLI 时的预检拒绝（假仪器，不连接硬件）。"""
import pytest
import yaml

from ..noise_spectrum_xy.test_sine_mode import assert_y_capability_rejection, use_y_on_mfli
from ..test_direct_aw_migration import copy_configuration, install_fake, small_params
from . import run_format
from .definition import DEFINITION

MODULE = "rf_sensitivity_direct_aw_frequency"


@pytest.fixture
def rig(tmp_path, monkeypatch):
    copy_configuration(tmp_path)
    result = install_fake(MODULE, tmp_path, monkeypatch)
    result.params, result.root = small_params(MODULE), tmp_path
    return result


def test_definition_declares_module_requirements():
    assert DEFINITION.required_mapping_keys == run_format.REQUIRED_MAPPING_KEYS
    assert "rf_coil" not in run_format.REQUIRED_MAPPING_KEYS
    assert DEFINITION.effective_drive_requirements() == run_format.DRIVE_REQUIREMENTS


@pytest.mark.usefixtures("tec_mapping_present")
def test_y_on_dg_runs_and_records_drive_snapshots(rig):
    """Y 在 DG：X/Y 任意波经 require() 句柄、Z 正弦经驱动方法；收尾后 Z 驱动记录为关闭。"""
    directory = rig.workflow.run(rig.params)
    config = yaml.safe_load((directory / "experiment_config.yaml").read_text(encoding="utf-8"))
    assert config["completion_status"] == "completed" and config["safety_shutdown"]["completed"]
    drives = config["drives"]
    assert set(drives) == set(run_format.DRIVE_REQUIREMENTS)
    assert {item["backend"] for item in drives.values()} == {"dg_channel"}
    assert drives["Z_magnetic_field"]["commanded"]["mode"] == "off"
    assert drives["Z_magnetic_field"]["commanded"]["output"] is False


def test_y_on_mfli_rejected_at_preflight_before_connecting(rig):
    """X/Y 直接任意波需要 DG 外触发无限 Burst：Y 改接 MFLI 输出时预检按「需要 / 当前 / 改法」拒绝。"""
    use_y_on_mfli(rig.root)
    with pytest.raises(ValueError) as caught:
        rig.workflow.Workflow(rig.params)
    assert_y_capability_rejection(str(caught.value))
    assert "connect" not in rig.state["events"]
