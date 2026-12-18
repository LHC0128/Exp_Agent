"""控制目标接口对锁相 signal_output 端点的响应校验：目录不再 500，写入走 lockin-output 路由，请求严格校验。"""
from __future__ import annotations

from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from lab_workflows.test_lockin_output_control import DEMOD0, X_ON_DG, Y_ON_MFLI, write_root

from . import main
from .schemas import LockinOutputSettings

SNAPSHOT = {
    "type": "LOCKIN_SIGNAL_OUTPUT", "id": "mfli_lab", "label": "MFLI", "resource": "", "short_resource": "dev32501",
    "options": {}, "model": "MFLI", "mapping_key": "Y_magnetic_field", "output_index": 0, "enabled": True,
    "offset_v": 0.5, "range_v": 1.0, "autorange": False, "load": "HiZ", "differential": False, "add": False,
    "mixers": [{"index": 1, "enabled": False, "amplitude_peak_v": 0.0, "oscillator": 0, "frequency_hz": 1000.0}],
    "amplitude_vpp": 0.0, "frequency_hz": None, "mod_enabled": None,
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


def test_lockin_output_route_passes_settings_and_validates_snapshot(client):
    catalog = client.get("/api/control-targets").json()
    target = next(item for item in catalog["targets"] if item["mapping_key"] == "Y_magnetic_field")
    body = {"device_library_revision": catalog["device_library_revision"],
            "physical_mapping_revision": catalog["physical_mapping_revision"], "settings": {"offset_v": 0.5}}
    reply = {"target": target, "snapshot": SNAPSHOT, "read_at": "2026-12-18T00:00:00+00:00"}
    with patch.object(main, "_with_short_hardware_lock", side_effect=lambda action: action()), \
         patch.object(main, "apply_control_target_lockin_output", return_value=reply) as apply:
        response = client.put("/api/control-targets/Y_magnetic_field/lockin-output", json=body)
    assert response.status_code == 200, response.text
    assert response.json()["snapshot"]["type"] == "LOCKIN_SIGNAL_OUTPUT"
    apply.assert_called_once_with("Y_magnetic_field", body["device_library_revision"],
                                  body["physical_mapping_revision"], {"offset_v": 0.5})


@pytest.mark.parametrize("settings", [{}, {"offset_v": float("inf")}, {"amplitude_vpp": 0.1}, {"output": "maybe"}])
def test_lockin_output_settings_are_strict(settings):
    with pytest.raises(ValidationError):
        LockinOutputSettings.model_validate(settings)
