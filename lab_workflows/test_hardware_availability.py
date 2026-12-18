"""离线硬件可用性评估：临时设备/映射配置、缓存失效与异常降级。"""

from __future__ import annotations

import os
from pathlib import Path
from unittest.mock import patch

import yaml

from lab_workflows import hardware_availability as hw
from lab_workflows import lockin_compatibility
from lab_workflows.agent_views import (
    HW_REASON_LIMIT,
    project_experiment_catalog,
    project_show,
    short_hardware_availability,
)
from lab_workflows.experiments.archived import ARCHIVED_EXPERIMENTS
from lab_workflows.experiments.contracts import ExperimentDefinition


EXPERIMENT_ID = "bperp-null"


def _write_params(root: Path, options: list[str]) -> Path:
    params = root / "params"
    params.mkdir(parents=True, exist_ok=True)
    devices_path = params / "devices.yaml"
    devices_path.write_text(
        yaml.safe_dump(
            {
                "schema_version": 1,
                "network_resources": [],
                "devices": {
                    "mfli_test": {
                        "instrument": "lockin_amplifier",
                        "model": "MFLI",
                        "label": "测试 MFLI",
                        "resource": None,
                        "reference_clock": "EXT",
                        "connection": {
                            "device_id": "dev99999",
                            "host": "127.0.0.1",
                            "port": 8004,
                            "interface": "PCIe",
                        },
                        "capabilities": {
                            "channels": [0],
                            "options": options,
                            "max_frequency_hz": 500000,
                            "voltage_inputs": 1,
                            "aux_input_feedback_verified": False,
                        },
                        "acquisition_mode": "auto",
                    }
                },
            },
            allow_unicode=True,
            sort_keys=False,
        ),
        encoding="utf-8",
    )
    (params / "mapping.yaml").write_text(
        yaml.safe_dump(
            {
                "schema_version": 2,
                "mapping": {
                    "lockin_demod0": {
                        "instrument": "lockin_amplifier",
                        "device_id": "mfli_test",
                        "endpoint": {"kind": "demod", "index": 0},
                        "label": "锁相解调器 0",
                    }
                },
                "constraints": {},
            },
            allow_unicode=True,
            sort_keys=False,
        ),
        encoding="utf-8",
    )
    return devices_path


def test_basic_mfli_blocked_md_dig_mfli_available(tmp_path):
    base_root = tmp_path / "basic"
    full_root = tmp_path / "md-dig"
    _write_params(base_root, [])
    _write_params(full_root, ["MF-MD", "MF-DIG"])

    blocked = hw.hardware_availability(EXPERIMENT_ID, base_root)
    available = hw.hardware_availability(EXPERIMENT_ID, full_root)

    assert blocked is not None and blocked["available"] is False
    assert blocked["reasons"]
    assert "解调器索引 1" in blocked["reasons"][0]
    assert any("超出 MFLI 解调器范围 0–0" in reason for reason in blocked["reasons"])
    assert available == {"available": True, "reasons": []}


def test_cache_reuses_result_until_devices_mtime_changes(tmp_path):
    root = tmp_path / "cache"
    devices_path = _write_params(root, [])
    calls: list[str] = []
    original = lockin_compatibility.lockin_preflight

    def counting(experiment_id, values, root=None, **kwargs):
        calls.append(experiment_id)
        return original(experiment_id, values, root, **kwargs)

    with patch.object(lockin_compatibility, "lockin_preflight", side_effect=counting):
        first = hw.hardware_availability(EXPERIMENT_ID, root)
        second = hw.hardware_availability(EXPERIMENT_ID, root)

    assert first == second and first["available"] is False
    assert calls == [EXPERIMENT_ID]

    _write_params(root, ["MF-MD", "MF-DIG"])
    stamp = devices_path.stat().st_mtime_ns + 1_000_000_000
    os.utime(devices_path, ns=(stamp, stamp))
    with patch.object(lockin_compatibility, "lockin_preflight", side_effect=counting):
        third = hw.hardware_availability(EXPERIMENT_ID, root)

    assert third == {"available": True, "reasons": []}
    assert calls == [EXPERIMENT_ID, EXPERIMENT_ID]


def test_cache_key_includes_experiment_id(tmp_path):
    root = tmp_path / "distinct"
    _write_params(root, [])
    calls: list[str] = []
    original = lockin_compatibility.lockin_preflight

    def counting(experiment_id, values, root=None, **kwargs):
        calls.append(experiment_id)
        return original(experiment_id, values, root, **kwargs)

    with patch.object(lockin_compatibility, "lockin_preflight", side_effect=counting):
        hw.hardware_availability("bperp-null", root)
        hw.hardware_availability("noise-spectrum-xy", root)
    assert calls == ["bperp-null", "noise-spectrum-xy"]


def test_lockin_preflight_exception_degrades_to_unknown(tmp_path):
    root = tmp_path / "boom"
    _write_params(root, [])
    with patch.object(
        lockin_compatibility, "lockin_preflight", side_effect=RuntimeError("预检爆炸")
    ):
        result = hw.hardware_availability(EXPERIMENT_ID, root)
    assert result is not None and result["available"] is None
    assert result["reasons"] == ["硬件预检异常: RuntimeError: 预检爆炸"]


def test_archived_legacy_and_unknown_experiments_are_skipped(tmp_path):
    root = tmp_path / "skip"
    _write_params(root, [])
    archived_id = next(iter(ARCHIVED_EXPERIMENTS))
    assert hw.hardware_availability(archived_id, root) is None
    legacy_id = next(
        key for key, card in ARCHIVED_EXPERIMENTS.items()
        if card.execution_mode == "legacy_script"
    )
    assert hw.hardware_availability(legacy_id, root) is None
    assert hw.hardware_availability("not-an-experiment", root) is None


def test_short_hw_field_and_detail_projection(tmp_path):
    root = tmp_path / "projection"
    _write_params(root, [])
    availability = hw.hardware_availability(EXPERIMENT_ID, root)
    assert availability is not None and availability["available"] is False

    base_item = {
        "id": EXPERIMENT_ID,
        "title": "测试实验",
        "category": "measurement",
        "category_label": "测量",
        "data_type": "Test",
        "archived": False,
        "can_analyze": True,
        "hardware_availability": availability,
    }
    [row] = project_experiment_catalog([base_item])
    assert row["hw"].startswith("blocked: ")
    assert row["hw"] == f"blocked: {availability['reasons'][0]}"
    assert len(row["hw"]) <= len("blocked: ") + HW_REASON_LIMIT
    assert project_experiment_catalog([row]) == [row]

    assert short_hardware_availability({"available": True, "reasons": []}) == "ok"
    assert short_hardware_availability(None) == "n/a"
    assert short_hardware_availability({"available": None, "reasons": []}) == "unknown"
    assert short_hardware_availability(
        {"available": None, "reasons": ["预检异常"]}
    ) == "unknown: 预检异常"
    long_reason = "原" * (HW_REASON_LIMIT + 10)
    short = short_hardware_availability({"available": False, "reasons": [long_reason]})
    assert short.endswith("…") and len(short) == len("blocked: ") + HW_REASON_LIMIT

    shown = project_show(
        {**base_item, "hardware_availability": availability},
        {"fields": []},
        None,
        experiment_id=EXPERIMENT_ID,
    )
    assert shown["hardware_availability"] == availability


def test_definition_public_exposes_hardware_availability():
    definition = ExperimentDefinition(
        id="fake-not-registered",
        title="伪实验",
        category="measurement",
        family="fake",
        variant="fake",
        description="伪实验",
        data_type="Fake",
        required_devices=(),
    )
    assert definition.public()["hardware_availability"] is None


def test_drive_capability_mismatch_marks_experiment_unavailable(tmp_path):
    """Y 映射到锁相信号输出时，需要 Y 任意波/无限 Burst 的实验在目录里显示为不可用并给出改法。"""
    root = tmp_path / "y-on-mfli"
    _write_params(root, ["MF-MD", "MF-DIG"])
    mapping_path = root / "params" / "mapping.yaml"
    config = yaml.safe_load(mapping_path.read_text(encoding="utf-8"))
    config["mapping"]["Y_magnetic_field"] = {
        "instrument": "lockin_amplifier", "device_id": "mfli_test",
        "endpoint": {"kind": "signal_output", "index": 0}, "label": "Y方向磁场"}
    mapping_path.write_text(yaml.safe_dump(config, allow_unicode=True, sort_keys=False), encoding="utf-8")
    result = hw.hardware_availability("pi-width-scan", root)
    assert result is not None and result["available"] is False
    assert any("需要 Y_magnetic_field 提供" in reason and "改法" in reason for reason in result["reasons"])
