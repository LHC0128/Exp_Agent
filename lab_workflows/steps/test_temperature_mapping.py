"""TEC 可选映射：温控为外部（TEC 升级中）时不连接、不下发，预检拒绝程控目标温度。"""
from __future__ import annotations

from pathlib import Path

import pytest

from lab_workflows.common import load_mapping
from lab_workflows.experiments import requirements
from lab_workflows.experiments.registry import list_experiments
from lab_workflows.instrument_config import resolve_mapping
from lab_workflows.setups import all_setup_mapping_paths, bound_setup
from lab_workflows.steps.temperature import (EXTERNAL_TEMPERATURE_REASON, configure_temperature_control,
                                             external_temperature_record, require_programmable_tec, tec_channel,
                                             tec_mapping)

ROOT = Path(__file__).resolve().parents[2]
TEC = {"instrument": "tec_controller", "model": "TEC103", "resource": "COM13", "channel": 2}


class FakeTEC:
    def __init__(self):
        self.targets = []

    def set_target_temperature(self, value, channel=1):
        self.targets.append((value, channel))

    def get_temperature(self, channel=1):
        return 90.1


def test_missing_mapping_means_external_temperature():
    assert tec_mapping({}) is None
    assert tec_channel({}) == 1
    with pytest.raises(ValueError, match="温控为外部（TEC 升级中），未接入程控"):
        require_programmable_tec({})


def test_present_mapping_is_checked_and_returned():
    assert tec_mapping({"temperature": TEC}) == TEC
    assert tec_channel({"temperature": TEC}) == 2
    assert require_programmable_tec({"temperature": TEC}) == TEC
    assert tec_mapping({"temperature": TEC}, {"TEC103"}) == TEC
    with pytest.raises(ValueError, match="tec_controller"):
        tec_mapping({"temperature": TEC | {"instrument": "signal_generator"}})
    with pytest.raises(ValueError, match="TEC200"):
        tec_mapping({"temperature": TEC}, {"TEC200"})


def test_configure_without_tec_records_external_mode_and_still_checks_limit():
    status = configure_temperature_control(None, 90.0)
    assert status.mode == "external" and not status.controlled_by_experiment
    assert status.to_dict()["mode"] == "external"
    with pytest.raises(ValueError):
        configure_temperature_control(None, 500.0)


def test_configure_with_tec_records_program_mode():
    tec = FakeTEC()
    status = configure_temperature_control(tec, 90.0, channel=2)
    assert tec.targets == [(90.0, 2)]
    assert status.mode == "program" and status.controlled_by_experiment


def test_external_record_distinguishes_readback():
    record = external_temperature_record()
    assert record["mode"] == "external" and record["readback"] is False
    assert record["reason"] == EXTERNAL_TEMPERATURE_REASON
    readback = external_temperature_record(90.0, readback=True)
    assert readback["mode"] == "external" and readback["readback"] is True
    assert readback["target_temperature_c"] == 90.0


def test_real_params_have_no_tec_and_no_experiment_requires_it():
    """TEC103 已移到另一台电脑：真实映射没有 temperature，注册实验也不把它列为必需映射。"""
    assert "temperature" not in load_mapping(ROOT)
    assert requirements.OPTIONAL_MAPPING_KEYS == ("temperature",)
    assert requirements.MAPPING_INSTRUMENTS["temperature"] == "tec_controller"
    assert [item.id for item in list_experiments() if "temperature" in item.required_mapping_keys] == []


def test_every_registered_setup_resolves_without_tec():
    """设备库删掉 TEC103 后，所有已登记装置（含其他磁力仪）的映射都不再引用它，仍能解析。"""
    setups = all_setup_mapping_paths(ROOT)
    assert setups
    for setup_id in setups:
        with bound_setup(setup_id):
            assert "temperature" not in resolve_mapping(ROOT), setup_id
