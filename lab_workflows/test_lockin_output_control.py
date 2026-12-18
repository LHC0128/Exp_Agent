"""控制页锁相信号输出端点（signal_output）的无硬件回归：目录分派、别名合并、限值交集、经驱动层写入与回读、不碰解调器。"""
from __future__ import annotations

from pathlib import Path
from unittest.mock import Mock

import pytest
import yaml

from lockin_amplifier import MFLIInstrument

from lab_workflows import instrument_control
from lab_workflows.instrument_control import targets
from lab_workflows.instrument_control.base import OutputShutdownFailed
from lab_workflows.instrument_config import resolve_mapping
from lab_workflows.steps.field_drive import FieldDriveError, drive_limit_keys

PORT_KEY = "mfli_lab_signal_output_0"
LIMITS = {
    "Y_magnetic_field": {"min": -2.0, "max": 2.0},
    PORT_KEY: {"min": -1.0, "max": 1.0},
    "X_magnetic_field": {"min": -10.0, "max": 10.0},
}
DEVICES = {
    "dg_xy": {"instrument": "signal_generator", "model": "DG4000", "label": "XY 信号源",
              "resource": "TCPIP0::192.0.2.34::INSTR", "capabilities": {"channels": [1, 2]}},
    "mfli_lab": {"instrument": "lockin_amplifier", "model": "MFLI", "label": "MFLI",
                 "connection": {"device_id": "dev32501", "host": "192.0.2.163", "port": 8004, "interface": "PCIe"},
                 "capabilities": {"channels": [0], "options": [], "max_frequency_hz": 500000}},
    "hf2_lab": {"instrument": "lockin_amplifier", "model": "HF2", "label": "HF2",
                "connection": {"device_id": "dev18246", "host": "127.0.0.1", "port": 8005},
                "capabilities": {"channels": [0, 1, 2, 3, 4, 5]}},
}
X_ON_DG = {"instrument": "signal_generator", "device_id": "dg_xy", "endpoint": {"kind": "channel", "index": 1},
           "label": "X方向磁场"}
Y_ON_MFLI = {"instrument": "lockin_amplifier", "device_id": "mfli_lab", "label": "Y方向磁场",
             "endpoint": {"kind": "signal_output", "index": 0}, "coil": ["hh-y", "cos-y"], "loop": "y-mfli-20261218"}
DEMOD0 = {"instrument": "lockin_amplifier", "device_id": "mfli_lab", "label": "锁相读出",
          "endpoint": {"kind": "demod", "index": 0}}
OUT = "/dev32501/sigouts/0/"


def write_root(root: Path, mapping: dict, *, constraints: dict | None = None, limits: dict | None = None) -> Path:
    params = root / "params"
    params.mkdir(parents=True, exist_ok=True)
    (params / "devices.yaml").write_text(yaml.safe_dump({"devices": DEVICES}, allow_unicode=True), encoding="utf-8")
    (params / "mapping.yaml").write_text(yaml.safe_dump(
        {"schema_version": 2, "mapping": mapping, "constraints": constraints or {}}, allow_unicode=True),
        encoding="utf-8")
    (params / "safety_limits.yaml").write_text(
        yaml.safe_dump({"safety_limits": LIMITS if limits is None else limits}), encoding="utf-8")
    return root


class FakeMFLI(MFLIInstrument):
    """节点读写存在字典里；``frozen`` 中的节点忽略写入，用来模拟回读不符。"""

    def __init__(self, frozen=()):
        super().__init__(device_id="dev32501", host="192.0.2.163")
        self.capabilities = MFLIInstrument._capabilities([])
        self.nodes: dict[str, float] = {}
        self.writes: list[tuple[str, float]] = []
        self.frozen = set(frozen)
        self.disconnects = 0

    def connect(self):
        pass

    def disconnect(self):
        self.disconnects += 1

    def sync(self):
        pass

    def set_int(self, path, value):
        self._write(path, int(value))

    def set_double(self, path, value):
        self._write(path, float(value))

    def _write(self, path, value):
        self.writes.append((path, value))
        if path not in self.frozen:
            self.nodes[path] = value

    def get_int(self, path):
        return int(self.nodes.get(path, 0))

    def get_double(self, path):
        return float(self.nodes.get(path, 0.0))


@pytest.fixture
def mfli_root(tmp_path, monkeypatch):
    root = write_root(tmp_path, {"X_magnetic_field": X_ON_DG, "Y_magnetic_field": Y_ON_MFLI, "lockin_demod0": DEMOD0})
    monkeypatch.chdir(root)
    return root


@pytest.fixture
def fake(monkeypatch):
    device = FakeMFLI()
    connect = Mock(return_value=device)
    monkeypatch.setattr(targets, "_connect", connect)
    device.connect_mock = connect
    return device


def revisions():
    catalog = targets.list_control_targets()
    return catalog["device_library_revision"], catalog["physical_mapping_revision"]


def target_of(key):
    return next(item for item in targets.list_control_targets()["targets"] if item["mapping_key"] == key)


def apply(settings, key="Y_magnetic_field"):
    return targets.apply_control_target_lockin_output(key, *revisions(), settings)


def demod_writes(device):
    return [path for path, _ in device.writes if "/demods/" in path or "/oscs/" in path]


# ---------------------------------------------------------------------------
# 目录：端点类型分派、限值交集、别名合并
# ---------------------------------------------------------------------------


def test_signal_output_endpoint_is_separate_lockin_output_target(mfli_root):
    y = target_of("Y_magnetic_field")
    assert y["kind"] == "lockin_output" and y["endpoint"] == {"kind": "signal_output", "index": 0}
    assert y["read_only"] is False and y["shared_mapping_keys"] == []
    # 限值取映射键 ±2 V 与端口 ±1 V 的交集。
    assert (y["safety"]["min"], y["safety"]["max"]) == (-1.0, 1.0)
    assert PORT_KEY in y["safety"]["description"]
    assert target_of("lockin_demod0")["kind"] == "hf2"
    # 键名与驱动层一致。
    entry = resolve_mapping(mfli_root)["Y_magnetic_field"]
    assert list(drive_limit_keys("Y_magnetic_field", entry)) == ["Y_magnetic_field", PORT_KEY]


def test_unregistered_port_limit_disables_write_before_connecting(tmp_path, monkeypatch, fake):
    write_root(tmp_path, {"Y_magnetic_field": Y_ON_MFLI, "lockin_demod0": DEMOD0},
               limits={"Y_magnetic_field": {"min": -2.0, "max": 2.0}})
    monkeypatch.chdir(tmp_path)
    y = target_of("Y_magnetic_field")
    assert "min" not in y["safety"] and PORT_KEY in y["safety"]["description"]
    with pytest.raises(ValueError, match=PORT_KEY):
        apply({"offset_v": 0.1})
    fake.connect_mock.assert_not_called()
    read = instrument_control.read_control_target("Y_magnetic_field", *revisions())
    assert read["snapshot"]["writable"] is False and fake.writes == []


def test_legacy_rf_coil_alias_is_merged_into_y(tmp_path, monkeypatch, fake):
    rf_coil = dict(Y_ON_MFLI, label="RF 线圈 (Y方向)")
    write_root(tmp_path, {"Y_magnetic_field": Y_ON_MFLI, "rf_coil": rf_coil, "lockin_demod0": DEMOD0},
               constraints={"shared_channel_groups": {"y_field_rf": ["Y_magnetic_field", "rf_coil"]}})
    monkeypatch.chdir(tmp_path)
    keys = sorted(item["mapping_key"] for item in targets.list_control_targets()["targets"])
    assert keys == ["Y_magnetic_field", "lockin_demod0"]
    assert target_of("Y_magnetic_field")["shared_mapping_keys"] == []
    # 旧客户端按别名请求时解析到本名。
    read = instrument_control.read_control_target("rf_coil", *revisions())
    assert read["target"]["mapping_key"] == "Y_magnetic_field"


def test_alias_only_mapping_is_listed_under_canonical_name(tmp_path, monkeypatch, fake):
    write_root(tmp_path, {"rf_coil": Y_ON_MFLI, "lockin_demod0": DEMOD0})
    monkeypatch.chdir(tmp_path)
    assert sorted(item["mapping_key"] for item in targets.list_control_targets()["targets"]) == [
        "Y_magnetic_field", "lockin_demod0"]
    read = instrument_control.read_control_target("Y_magnetic_field", *revisions())
    assert read["snapshot"]["mapping_key"] == "Y_magnetic_field"


def test_hf2_signal_output_is_read_only(tmp_path, monkeypatch, fake):
    y_on_hf2 = dict(Y_ON_MFLI, device_id="hf2_lab", endpoint={"kind": "signal_output", "index": 1})
    write_root(tmp_path, {"Y_magnetic_field": y_on_hf2, "lockin_demod0": dict(DEMOD0, device_id="hf2_lab")},
               limits={**LIMITS, "hf2_lab_signal_output_1": {"min": -1.0, "max": 1.0}})
    monkeypatch.chdir(tmp_path)
    y = target_of("Y_magnetic_field")
    assert y["kind"] == "lockin_output" and y["read_only"] is True
    with pytest.raises(PermissionError, match="只支持 MFLI"):
        apply({"output": False})
    fake.connect_mock.assert_not_called()


# ---------------------------------------------------------------------------
# 回读与写入：经驱动层、限值交集、不碰解调器
# ---------------------------------------------------------------------------


def test_read_reports_output_state_without_any_write(mfli_root, fake):
    fake.nodes.update({OUT + "on": 1, OUT + "offset": 0.2, OUT + "range": 1.0, OUT + "enables/1": 1,
                       OUT + "amplitudes/1": 0.25, "/dev32501/demods/1/oscselect": 0,
                       "/dev32501/oscs/0/freq": 1234.5})
    result = instrument_control.read_control_target("Y_magnetic_field", *revisions())
    snapshot = result["snapshot"]
    assert snapshot["type"] == "LOCKIN_SIGNAL_OUTPUT" and snapshot["id"] == "mfli_lab"
    assert snapshot["enabled"] is True and snapshot["offset_v"] == 0.2 and snapshot["range_v"] == 1.0
    assert snapshot["amplitude_vpp"] == 0.5 and snapshot["frequency_hz"] == 1234.5
    assert snapshot["mixers"] == [{"index": 1, "enabled": True, "amplitude_peak_v": 0.25, "oscillator": 0,
                                   "frequency_hz": 1234.5}]
    assert snapshot["safety_keys"] == ["Y_magnetic_field", PORT_KEY] and snapshot["writable"] is True
    assert fake.writes == [] and fake.disconnects == 1


def test_offset_write_uses_drive_reads_back_and_skips_demods(mfli_root, fake):
    fake.nodes.update({OUT + "enables/1": 1, OUT + "amplitudes/1": 0.1})
    result = apply({"offset_v": 0.5})
    assert fake.nodes[OUT + "offset"] == 0.5 and fake.nodes[OUT + "on"] == 1
    assert fake.nodes[OUT + "range"] == 1.0 and fake.nodes[OUT + "enables/1"] == 0
    assert demod_writes(fake) == []
    snapshot = result["snapshot"]
    assert snapshot["enabled"] is True and snapshot["offset_v"] == 0.5 and snapshot["amplitude_vpp"] == 0.0
    assert fake.disconnects == 1

    apply({"offset_v": 0.0})
    assert fake.nodes[OUT + "on"] == 0 and fake.nodes[OUT + "offset"] == 0.0


def test_output_off_only_switches_output(mfli_root, fake):
    fake.nodes.update({OUT + "on": 1, OUT + "offset": 0.3})
    result = apply({"output": False})
    assert fake.nodes[OUT + "on"] == 0 and fake.nodes[OUT + "offset"] == 0.3
    assert [path for path, _ in fake.writes] == [OUT + "on"]
    assert result["snapshot"]["enabled"] is False


def test_offset_outside_intersection_rejected_before_connecting(mfli_root, fake):
    # 1.5 V 在映射键 ±2 V 内，但超出端口 ±1 V。
    with pytest.raises(ValueError, match=PORT_KEY):
        apply({"offset_v": 1.5})
    fake.connect_mock.assert_not_called()


def test_readback_mismatch_switches_off_and_zeroes(mfli_root, monkeypatch):
    device = FakeMFLI(frozen={OUT + "offset"})
    monkeypatch.setattr(targets, "_connect", Mock(return_value=device))
    with pytest.raises(FieldDriveError, match="回读不符"):
        apply({"offset_v": 0.5})
    assert device.nodes[OUT + "on"] == 0 and device.nodes.get(OUT + "offset", 0.0) == 0.0
    assert demod_writes(device) == [] and device.disconnects == 1


def test_failed_safe_off_reports_shutdown_failure_with_write_error(mfli_root, monkeypatch):
    # 偏置回读不符触发收尾；收尾时 on 节点也写不进去，安全收尾失败必须单独上报。
    device = FakeMFLI(frozen={OUT + "offset"})
    monkeypatch.setattr(targets, "_connect", Mock(return_value=device))
    original = device.set_int

    def stuck_on(path, value):
        if path == OUT + "on" and value == 0 and any(written == OUT + "offset" for written, _ in device.writes):
            raise RuntimeError("sigouts/0/on 写入超时")
        original(path, value)

    monkeypatch.setattr(device, "set_int", stuck_on)
    with pytest.raises(OutputShutdownFailed, match="安全收尾失败") as caught:
        apply({"offset_v": 0.5})
    assert "回读不符" in str(caught.value) and device.disconnects == 1
    assert isinstance(caught.value.__cause__.__context__, FieldDriveError)


@pytest.mark.parametrize("settings, message", [
    ({}, "至少提供"),
    ({"output": True}, "非零直流偏置"),
    ({"offset_v": 0.2, "output": False}, "只关闭输出"),
    ({"offset_v": 0.0, "output": True}, "0 V"),
    ({"offset_v": float("inf")}, "有限数值"),
    ({"amplitude_vpp": 0.1}, "只支持"),
])
def test_invalid_settings_rejected_before_connecting(mfli_root, fake, settings, message):
    with pytest.raises(ValueError, match=message):
        apply(settings)
    fake.connect_mock.assert_not_called()


def test_demod_card_cannot_write_mapped_signal_output(mfli_root, fake, monkeypatch):
    with pytest.raises(PermissionError, match="Y_magnetic_field"):
        instrument_control.apply_control_target_lockin(
            "lockin_demod0", *revisions(), {"signal_output": {"index": 0, "offset_v": 0.1}})
    fake.connect_mock.assert_not_called()
    # 关闭输出不受限，照常走解调卡写入。
    write = Mock()
    monkeypatch.setattr(targets, "apply_lockin_settings", write)
    monkeypatch.setattr(targets, "_read_hf2_state", Mock(return_value={"type": "MFLI"}))
    instrument_control.apply_control_target_lockin(
        "lockin_demod0", *revisions(), {"signal_output": {"index": 0, "enabled": False}})
    write.assert_called_once()
