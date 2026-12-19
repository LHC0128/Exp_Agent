"""控制目标接口对锁相 signal_output 端点的响应校验：目录不再 500，写入走 lockin-output 路由，请求严格校验。"""
from __future__ import annotations

from unittest.mock import MagicMock, call, patch

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from lab_workflows.instrument_control import targets
from lab_workflows.test_lockin_output_control import DEMOD0, X_ON_DG, Y_ON_MFLI, write_root

from . import main
from .schemas import LockinOutputSettings, ScopeSettings

SNAPSHOT = {
    "type": "LOCKIN_SIGNAL_OUTPUT", "id": "mfli_lab", "label": "MFLI", "resource": "", "short_resource": "dev32501",
    "options": {}, "model": "MFLI", "mapping_key": "Y_magnetic_field", "output_index": 0, "enabled": True,
    "offset_v": 0.5, "range_v": 1.0, "autorange": False, "load": "HiZ", "differential": False, "add": False,
    "mixers": [{"index": 1, "enabled": False, "amplitude_peak_v": 0.0, "oscillator": 0, "frequency_hz": 1000.0}],
    "amplitude_vpp": 0.0, "frequency_hz": None, "mod_enabled": None,
    "shared_demods": [0], "max_frequency_hz": 500000.0,
    "safety_keys": ["Y_magnetic_field", "mfli_lab_signal_output_0"], "writable": True,
}


@pytest.fixture
def client(tmp_path, monkeypatch):
    write_root(tmp_path, {"X_magnetic_field": X_ON_DG, "Y_magnetic_field": Y_ON_MFLI, "lockin_demod0": DEMOD0})
    monkeypatch.chdir(tmp_path)
    return TestClient(main.app)


def test_catalog_with_signal_output_endpoint_validates(client):
    response = client.get("/api/control-targets")
    assert response.status_code == 200, response.text
    targets = {item["mapping_key"]: item for item in response.json()["targets"]}
    assert targets["Y_magnetic_field"]["kind"] == "lockin_output"
    assert targets["Y_magnetic_field"]["endpoint"] == {"kind": "signal_output", "index": 0}
    assert "rf_coil" not in targets


@pytest.mark.parametrize("settings", [
    {"offset_v": 0.5},
    {"output": False},
    {"frequency_hz": 5000.0, "amplitude_vpp": 0.2, "offset_v": 0.1, "output": True},
    {"frequency_hz": 5000.0, "amplitude_vpp": 0.2},
])
def test_lockin_output_route_passes_settings_and_validates_snapshot(client, settings):
    catalog = client.get("/api/control-targets").json()
    target = next(item for item in catalog["targets"] if item["mapping_key"] == "Y_magnetic_field")
    body = {"device_library_revision": catalog["device_library_revision"],
            "physical_mapping_revision": catalog["physical_mapping_revision"], "settings": settings}
    reply = {"target": target, "snapshot": SNAPSHOT, "read_at": "2026-12-18T00:00:00+00:00"}
    with patch.object(main, "_with_short_hardware_lock", side_effect=lambda action: action()), \
         patch.object(main, "apply_control_target_lockin_output", return_value=reply) as apply:
        response = client.put("/api/control-targets/Y_magnetic_field/lockin-output", json=body)
    assert response.status_code == 200, response.text
    snapshot = response.json()["snapshot"]
    assert snapshot["type"] == "LOCKIN_SIGNAL_OUTPUT"
    assert snapshot["shared_demods"] == [0] and snapshot["max_frequency_hz"] == 500000.0
    apply.assert_called_once_with("Y_magnetic_field", body["device_library_revision"],
                                  body["physical_mapping_revision"], settings)


def test_lockin_output_route_rejects_incomplete_sine_before_connecting(client):
    catalog = client.get("/api/control-targets").json()
    body = {"device_library_revision": catalog["device_library_revision"],
            "physical_mapping_revision": catalog["physical_mapping_revision"],
            "settings": {"frequency_hz": 5000.0, "output": True}}
    with patch.object(main.manager, "check_hardware_policy"), \
         patch("lab_workflows.instrument_control.targets._connect") as connect:
        response = client.put("/api/control-targets/Y_magnetic_field/lockin-output", json=body)
    assert response.status_code == 400 and "必须同时给出" in response.json()["detail"]
    connect.assert_not_called()


@pytest.mark.parametrize("settings", [
    {}, {"offset_v": float("inf")}, {"offset_v": None}, {"output": "maybe"},
    {"frequency_hz": 5000.0, "amplitude_vpp": 0.0, "output": True},
    {"frequency_hz": -1.0, "amplitude_vpp": 0.1, "output": True},
    {"frequency_hz": float("inf"), "amplitude_vpp": 0.1, "output": True},
    {"frequency_hz": 5000.0, "amplitude_vpp": float("nan"), "output": True},
    {"phase_deg": 90.0, "output": True},
])
def test_lockin_output_settings_are_strict(settings):
    with pytest.raises(ValidationError):
        LockinOutputSettings.model_validate(settings)


def test_scope_writes_only_the_settings_it_was_given():
    """界面只发送改过的项，没写明的采样率、存储深度和通道设置保持原样；通道名不能写回。"""
    settings = ScopeSettings.model_validate(
        {"timebase_scale": 0.002, "channels": [{"number": 2, "scale": 0.5}], "trigger": {"level": 0.1}}
    ).model_dump(exclude_unset=True)
    scope = MagicMock()
    with patch.object(targets, "_resolve_control_target", return_value=({"kind": "scope"}, None, None)), \
         patch.object(targets, "_target_record"), patch.object(targets, "_connect", return_value=scope), \
         patch.object(targets, "_read_scope_state"), patch.object(targets, "_control_response"):
        targets.apply_control_target_scope("scope_waveform", "lib", "map", settings)
    assert scope.mock_calls == [call.set_timebase_scale(0.002), call.set_channel_scale(2, 0.5),
                                call.set_trigger_level(0.1), call.disconnect()]
    with pytest.raises(ValidationError):
        ScopeSettings.model_validate({"channels": [{"number": 1, "label": "CH1"}]})
