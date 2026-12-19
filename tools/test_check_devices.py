"""设备自检脚本的假仪器回归：不连接任何硬件。"""
from unittest.mock import Mock

import pytest

from tools import check_devices


class FakeDevice:
    def __init__(self, *, fail: bool = False):
        self.fail = fail
        self.connected = False
        self.disconnected = False

    def connect(self):
        if self.fail:
            raise TimeoutError("模拟连接超时")
        self.connected = True

    def disconnect(self):
        self.disconnected = True


def build_mapping():
    return {
        "Z_magnetic_field": {"instrument": "signal_generator", "resource": "USB::Z"},
        "lockin_demod0": {"instrument": "lockin_amplifier", "device_id": "devfake"},
        "temperature": {"instrument": "tec_controller", "resource": "COM9"},
        "without_resource": {"instrument": "gs200"},
    }


def test_probe_reports_each_mapped_device(monkeypatch):
    created = {}

    def factory(config):
        def make():
            device = FakeDevice()
            created[config["instrument"]] = device
            return device
        return make

    monkeypatch.setattr(check_devices, "_factory", factory)
    results = check_devices.probe(build_mapping())

    # 没有地址的 GS200 跳过；没有 VISA resource 的 LabOne 锁相仍按设备 ID 检查。
    assert [item["key"] for item in results] == ["Z_magnetic_field", "lockin_demod0", "temperature"]
    assert all(item["ok"] for item in results)
    assert all(item["error"] == "" for item in results)
    assert all(device.disconnected for device in created.values())


@pytest.mark.parametrize("model", ("DG4000", "DG900"))
def test_signal_generator_check_queries_identity_without_setting_load(monkeypatch, model):
    visa = Mock()
    visa.query.return_value = f"RIGOL,{model},FAKE,1.0"
    manager = Mock()
    manager.open_resource.return_value = visa
    monkeypatch.setattr("pyvisa.ResourceManager", lambda: manager)
    monkeypatch.setattr("hardware_gate.denial_reason", lambda: None)
    config = {"instrument": "signal_generator", "model": model, "resource": "USB::Z", "channel": 1}
    [entry] = check_devices.probe({"Z_magnetic_field": config})
    assert entry["ok"], entry
    visa.query.assert_called_once_with("*IDN?")
    visa.write.assert_not_called()
    visa.close.assert_called_once_with()


def test_explicit_mapping_without_connection_fails_instead_of_skipping(monkeypatch, capsys):
    monkeypatch.setattr(check_devices, "load_mapping", lambda root: build_mapping())
    assert check_devices.main(["--key", "missing", "--key", "without_resource"]) == 1
    output = capsys.readouterr().out
    assert output.count("FAIL") == 2 and "共 2 台，失败 2 台" in output


def test_probe_marks_failure_and_keeps_going(monkeypatch):
    def factory(config):
        return lambda: FakeDevice(fail=config["instrument"] == "lockin_amplifier")

    monkeypatch.setattr(check_devices, "_factory", factory)
    results = {item["key"]: item for item in check_devices.probe(build_mapping())}

    assert results["lockin_demod0"]["ok"] is False
    assert "模拟连接超时" in results["lockin_demod0"]["error"]
    assert results["Z_magnetic_field"]["ok"] is True


def test_main_returns_failure_code_when_a_device_fails(monkeypatch, capsys):
    monkeypatch.setattr(check_devices, "load_mapping", lambda root: build_mapping())
    monkeypatch.setattr(check_devices, "_factory",
                        lambda config: (lambda: FakeDevice(fail=config["instrument"] == "lockin_amplifier")))
    code = check_devices.main([])
    out = capsys.readouterr().out
    assert code == 1
    assert "FAIL" in out and "lockin_demod0" in out


def test_main_exits_two_when_hardware_gate_denies(monkeypatch, capsys):
    monkeypatch.setattr(check_devices, "load_mapping", lambda root: build_mapping())

    def denied(config):
        raise check_devices.HardwareAccessDenied("不在运行目录")

    monkeypatch.setattr(check_devices, "_factory", denied)
    code = check_devices.main([])
    assert code == 2
    assert "硬件门控拒绝" in capsys.readouterr().out


def test_same_physical_device_is_connected_once(monkeypatch, capsys):
    """Y、rf_coil 与读出同在一台 MFLI、X/Z 同在一台 DG：每台只连接一次，其余映射键复用结果。"""
    mfli = {"instrument": "lockin_amplifier", "device_id": "dev32501", "host": "192.168.124.163"}
    dg = {"instrument": "signal_generator", "resource": "USB::XY"}
    mapping = {"lockin_demod0": dict(mfli), "Y_magnetic_field": dict(mfli, signal_output_idx=0),
               "rf_coil": dict(mfli, alias_of="Y_magnetic_field"),
               "X_magnetic_field": dict(dg, channel=1), "Z_magnetic_field": dict(dg, channel=2)}
    connects = []

    def factory(config):
        def make():
            connects.append(config["instrument"])
            return FakeDevice()
        return make

    monkeypatch.setattr(check_devices, "_factory", factory)
    monkeypatch.setattr(check_devices, "load_mapping", lambda root: mapping)
    results = check_devices.probe(mapping)
    assert sorted(connects) == ["lockin_amplifier", "signal_generator"]
    assert len(results) == 5 and all(item["ok"] for item in results)
    assert {item["key"]: item.get("shared_with") for item in results} == {
        "X_magnetic_field": None, "Y_magnetic_field": None,
        "Z_magnetic_field": "X_magnetic_field", "lockin_demod0": "Y_magnetic_field", "rf_coil": "Y_magnetic_field"}
    assert check_devices.main([]) == 0
    assert "同一设备，复用 Y_magnetic_field 的结果" in capsys.readouterr().out


def test_shared_device_failure_is_reported_for_every_key(monkeypatch):
    mfli = {"instrument": "lockin_amplifier", "device_id": "dev32501", "host": "h"}
    monkeypatch.setattr(check_devices, "_factory", lambda config: lambda: FakeDevice(fail=True))
    results = check_devices.probe({"lockin_demod0": dict(mfli), "Y_magnetic_field": dict(mfli)})
    assert [item["ok"] for item in results] == [False, False]
    assert results[1]["shared_with"] == "Y_magnetic_field" and "模拟连接超时" in results[1]["error"]
