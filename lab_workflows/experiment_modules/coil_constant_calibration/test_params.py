"""参数模型、外部键、迁移和过零几何派生的无硬件回归。"""
from __future__ import annotations

import math
from dataclasses import replace

import pytest

from ...common import find_project_root
from .models import CoilConstantCalibrationParams


def test_default_yaml_round_trip():
    path = find_project_root() / "params" / "experiments" / "coil-constant-calibration.yaml"
    params = CoilConstantCalibrationParams.from_yaml(path)
    assert CoilConstantCalibrationParams.from_external(params.to_external()) == params
    # 默认值是操作者按当前装置保存的（主场开关、锚点和扫频窗都会随标定更新），这里只核对文件自洽。
    assert params.validate() == []


def test_schema_1_snapshot_drops_amplifier_keys_and_uses_direct_drive():
    """1200B 拆除后 v1 快照的功放设置删掉；预测 I/V = 1/(采样 + 阻尼 + 线圈 + DG 源阻抗)。"""
    legacy = CoilConstantCalibrationParams().to_external()
    legacy.pop("Z_DRIVE_SOURCE_IMPEDANCE_OHM")
    legacy.update({"AMPLIFIER_GAIN_DB": 20.0, "AMPLIFIER_INPUT_IMPEDANCE_OHM": 1e6,
                   "AMPLIFIER_OUTPUT_IMPEDANCE_OHM": 50.0, "AMPLIFIER_WRITE_SETTINGS": True,
                   "COIL_RESISTANCE_OHM": 2.0})
    params = CoilConstantCalibrationParams.from_external(legacy, schema_version=1)
    assert "AMPLIFIER_GAIN_DB" not in params.to_external()
    assert params.loop_resistance_ohm == pytest.approx(72.0)
    assert params.amps_per_drive_volt == pytest.approx(1 / 72.0)
    with pytest.raises(ValueError, match="AMPLIFIER_GAIN_DB"):
        CoilConstantCalibrationParams.from_external({"AMPLIFIER_GAIN_DB": 20.0}, schema_version=2)


def test_missing_main_field_flag_is_inferred_from_current():
    external = CoilConstantCalibrationParams().to_external()
    external.pop("MAIN_FIELD_ENABLED")
    external["MAIN_FIELD_MA"] = 12.5
    assert CoilConstantCalibrationParams.from_external(external).main_field_enabled is True
    external["MAIN_FIELD_MA"] = 0.0
    assert CoilConstantCalibrationParams.from_external(external).main_field_enabled is False


def test_current_axis_is_bidirectional_without_repeating_endpoints():
    params = CoilConstantCalibrationParams()
    forward = params.forward_currents_ma()
    targets = params.current_targets_ma()
    directions = params.current_directions()
    # DG 直驱默认 ±100 mA（70 Ω 回路约 7 V，留在高阻档 ±10 V 内）。
    assert forward == [-100.0, -75.0, -50.0, -25.0, 0.0, 25.0, 50.0, 75.0, 100.0]
    assert targets == [*forward, *forward[-2::-1]]
    assert directions.count("reverse") == len(forward) - 1
    assert replace(params, bidirectional_scan=False).current_targets_ma() == forward


def test_anchor_geometry():
    params = CoilConstantCalibrationParams()
    geometry = params.branch_counts()
    assert geometry["crossing_current_ma"] == pytest.approx(-150_000.0 / 602.0, rel=1e-9)
    assert geometry["crossing_inside"] is False and geometry["linear_case"] is True
    assert params.predicted_center_hz(0.0) == pytest.approx(150_000.0)
    assert params.predicted_center_hz(50.0) == pytest.approx(150_000.0 + 602.0 * 50.0)
    assert params.signed_center_hz(-200.0) == pytest.approx(150_000.0 - 602.0 * 200.0)


@pytest.mark.parametrize("changes, message", [
    ({"z_drive_source_impedance_ohm": -1.0}, "Z_DRIVE_SOURCE_IMPEDANCE_OHM"),
    ({"current_start_ma": -150.0, "current_stop_ma": 150.0}, "高阻档"),
    ({"dc_check_currents_ma": [-150.0, 0.0, 150.0]}, "高阻档"),
    ({"prediction_polarity": "unselected"}, "PREDICTION_POLARITY"),
    ({"current_step_ma": 0.0}, "CURRENT_STEP_MA"),
    ({"dc_check_currents_ma": [0.0, 10.0]}, "至少需要 3"),
    ({"sense_resistor_ohm": 0.0}, "SENSE_RESISTOR_OHM"),
    ({"main_field_center_hz": 1_000.0}, "MAIN_FIELD_CENTER_HZ"),
])
def test_validation_rejects_unsupported_plans(changes, message):
    errors = replace(CoilConstantCalibrationParams(), **changes).validate()
    assert any(message in error for error in errors), errors


def test_schema_keeps_stable_external_keys_and_units():
    schema = CoilConstantCalibrationParams().schema()
    fields = {field["name"]: field for field in schema["fields"]}
    assert fields["Z_DRIVE_SOURCE_IMPEDANCE_OHM"]["unit"] == "Ω"
    assert fields["CURRENT_STEP_MA"]["unit"] == "mA"
    assert fields["MAIN_FIELD_MA"]["unit"] == "mA"
    assert fields["MAIN_FIELD_CENTER_HZ"]["unit"] == "Hz"
    assert fields["FIXED_PARAMS.temperature"]["unit"] == "°C"
    assert set(CoilConstantCalibrationParams().to_external()) == set(fields)


def test_derive_preview_reports_geometry():
    derived = CoilConstantCalibrationParams.derive_external(CoilConstantCalibrationParams().to_external())
    assert derived["crossing_inside"] is False and derived["linear_case"] is True
    assert derived["anchor_center_hz"] == pytest.approx(150_000.0)
    assert len(derived["predicted_centers_hz"]) == 17
    assert derived["predicted_amps_per_volt"] == pytest.approx(1.0 / 70.0)
