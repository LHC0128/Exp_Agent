"""线圈驱动解析层的无硬件回归：映射端点、能力预检、两个后端的写入/回读、限值交集与连接复用。"""
from __future__ import annotations

import math
from pathlib import Path

import pytest
import yaml

from lockin_amplifier import MFLIInstrument

from lab_workflows import instrument_config
from lab_workflows.experiments.contracts import ExperimentDefinition
from lab_workflows.instrument_config import resolve_mapping
from lab_workflows.steps import field_drive, routed_signal_generator
from lab_workflows.steps.field_drive import (
    FieldDrive, FieldDriveError, MfliModHandle, capability_error, drive_requirement_errors,
    endpoint_capabilities, resolve_drive,
)
from lab_workflows.steps.routed_signal_generator import SignalGeneratorRoute, connect_signal_generator_routes
from lab_workflows.steps.session import DeviceSession

DG_RESOURCE = "TCPIP0::192.0.2.34::INSTR"
PORT_KEY = "mfli_lab_signal_output_0"
LIMITS = {
    "X_magnetic_field": {"min": -20.0, "max": 20.0},
    "Y_magnetic_field": {"min": -20.0, "max": 20.0},
    PORT_KEY: {"min": -10.0, "max": 10.0},
}
DEVICES = {
    "dg_xy": {"instrument": "signal_generator", "model": "DG4000", "label": "XY 信号源",
              "resource": DG_RESOURCE, "capabilities": {"channels": [1, 2]}},
    "mfli_lab": {"instrument": "lockin_amplifier", "model": "MFLI", "label": "MFLI",
                 "connection": {"device_id": "dev32501", "host": "192.0.2.163", "port": 8004, "interface": "PCIe"},
                 "capabilities": {"channels": [0], "options": [], "max_frequency_hz": 500000}},
}
X_ON_DG = {"instrument": "signal_generator", "device_id": "dg_xy", "endpoint": {"kind": "channel", "index": 1}}
Y_ON_DG = {"instrument": "signal_generator", "device_id": "dg_xy", "endpoint": {"kind": "channel", "index": 2},
           "coil": ["hh-y", "cos-y"], "loop": "y-dg-20261218"}
Y_ON_MFLI = {"instrument": "lockin_amplifier", "device_id": "mfli_lab",
             "endpoint": {"kind": "signal_output", "index": 0}, "coil": ["hh-y", "cos-y"], "loop": "y-mfli-20261218"}
DEMOD0 = {"instrument": "lockin_amplifier", "device_id": "mfli_lab", "endpoint": {"kind": "demod", "index": 0}}


def write_root(root: Path, mapping: dict, *, constraints: dict | None = None, limits: dict | None = None,
               devices: dict | None = None) -> Path:
    params = root / "params"
    params.mkdir(parents=True, exist_ok=True)
    (params / "devices.yaml").write_text(yaml.safe_dump({"devices": devices or DEVICES}, allow_unicode=True),
                                         encoding="utf-8")
    (params / "mapping.yaml").write_text(yaml.safe_dump(
        {"schema_version": 2, "mapping": mapping, "constraints": constraints or {}}, allow_unicode=True),
        encoding="utf-8")
    (params / "safety_limits.yaml").write_text(yaml.safe_dump({"safety_limits": LIMITS if limits is None else limits}),
                                               encoding="utf-8")
    return root


@pytest.fixture
def dg_root(tmp_path):
    return write_root(tmp_path, {"X_magnetic_field": X_ON_DG, "Y_magnetic_field": Y_ON_DG, "lockin_demod0": DEMOD0})


@pytest.fixture
def mfli_root(tmp_path):
    return write_root(tmp_path, {"X_magnetic_field": X_ON_DG, "Y_magnetic_field": Y_ON_MFLI, "lockin_demod0": DEMOD0})


@pytest.fixture
def mfli_mod_root(tmp_path):
    """设备库登记了 MF-MD/MF-MOD 的 MFLI（当前实验室的基础版 MFLI 两者都没有）。"""
    devices = {**DEVICES, "mfli_lab": {**DEVICES["mfli_lab"], "capabilities": {
        "channels": [0, 1, 2, 3], "options": ["MF-MD", "MF-MOD"], "max_frequency_hz": 500000}}}
    return write_root(tmp_path / "mod", {"X_magnetic_field": X_ON_DG, "Y_magnetic_field": Y_ON_MFLI,
                                         "lockin_demod0": DEMOD0}, devices=devices)


@pytest.fixture
def legacy_root(tmp_path):
    rf_coil = dict(Y_ON_DG, label="RF 线圈 (Y方向)")
    return write_root(
        tmp_path, {"X_magnetic_field": X_ON_DG, "Y_magnetic_field": Y_ON_DG, "rf_coil": rf_coil,
                   "lockin_demod0": DEMOD0},
        constraints={"shared_channel_groups": {"y_field_rf": ["Y_magnetic_field", "rf_coil"]}})


class FakeDG:
    """记录全部命令的 DG；不回读，与 DG 后端约定一致。"""

    def __init__(self, resource: str = DG_RESOURCE):
        self.resource_string = resource
        self.calls: list[tuple] = []
        self.connects = 0

    def connect(self):
        self.connects += 1

    def disconnect(self):
        pass

    def __getattr__(self, name):
        if name.startswith(("_", "iter_")):
            raise AttributeError(name)

        def command(*args, channel=None, **kwargs):
            self.calls.append((name, *args, *(f"{k}={v}" for k, v in kwargs.items()), channel))
        return command

    def named(self, name):
        return [call for call in self.calls if call[0] == name]


class FakeMFLI(MFLIInstrument):
    """节点读写存在字典里；``frozen`` 中的节点忽略写入，用来模拟回读不符。"""

    def __init__(self, options=(), frozen=()):
        super().__init__(device_id="dev32501", host="192.0.2.163")
        self.capabilities = MFLIInstrument._capabilities(list(options))
        self.nodes: dict[str, float] = {}
        self.writes: list[tuple[str, float]] = []
        self.frozen = set(frozen)
        self.connects = 0

    def connect(self):
        self.connects += 1

    def disconnect(self):
        pass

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


OUT = "/dev32501/sigouts/0/"


def mfli_drive(root, *, needs=("sine", "dc"), **fake):
    device = FakeMFLI(**fake)
    drive = resolve_drive("Y_magnetic_field", mapping=resolve_mapping(root), needs=set(needs),
                          devices={"hf2": device}, root=root)
    return drive, device


def dg_drive(root, *, needs=("sine", "dc")):
    device = FakeDG()
    drive = resolve_drive("Y_magnetic_field", mapping=resolve_mapping(root), needs=set(needs),
                          devices={"xy": device}, root=root)
    return drive, device


# ---------------------------------------------------------------------------
# 映射端点与别名
# ---------------------------------------------------------------------------


def test_signal_output_endpoint_resolves_device_and_index(mfli_root):
    mapping = resolve_mapping(mfli_root)
    y = mapping["Y_magnetic_field"]
    assert y["instrument"] == "lockin_amplifier" and y["signal_output_idx"] == 0
    assert y["device_library_id"] == "mfli_lab" and y["device_id"] == "dev32501"
    assert y["coil"] == ["hh-y", "cos-y"] and y["loop"] == "y-mfli-20261218"
    # 别名：映射里没有 rf_coil 时按 rf_coil 取到 Y 的条目。
    assert mapping["rf_coil"]["signal_output_idx"] == 0
    assert mapping["rf_coil"]["alias_of"] == "Y_magnetic_field"
    # 设备库登记的选件里没有 MF-MOD（基础版 MFLI）：离线即不提供 mfmod，预检就能拒绝。
    assert sorted(endpoint_capabilities(y)) == ["dc", "sine"]


def test_registered_mod_option_offers_mfmod_offline(mfli_mod_root):
    y = resolve_mapping(mfli_mod_root)["Y_magnetic_field"]
    assert sorted(endpoint_capabilities(y)) == ["dc", "mfmod", "sine"]
    # 连接后按实机回读的选件核对，优先于设备库登记。
    assert sorted(endpoint_capabilities(y, device_capabilities={"options": []})) == ["dc", "sine"]


def test_y_on_dg_channel_and_alias(dg_root):
    mapping = resolve_mapping(dg_root)
    assert mapping["Y_magnetic_field"]["channel"] == 2
    assert mapping["rf_coil"]["channel"] == 2 and mapping["rf_coil"]["mapping_key"] == "rf_coil"
    assert sorted(endpoint_capabilities(mapping["Y_magnetic_field"])) == [
        "am", "arbitrary", "burst", "dc", "infinite_burst", "sine"]


def test_legacy_rf_coil_entry_still_readable_and_must_share_endpoint(legacy_root):
    mapping = resolve_mapping(legacy_root)
    assert mapping["rf_coil"]["label"] == "RF 线圈 (Y方向)" and "alias_of" not in mapping["rf_coil"]
    assert mapping["rf_coil"]["channel"] == mapping["Y_magnetic_field"]["channel"] == 2
    moved = dict(Y_ON_DG, endpoint={"kind": "channel", "index": 1})
    write_root(legacy_root, {"Y_magnetic_field": Y_ON_DG, "rf_coil": moved, "lockin_demod0": DEMOD0})
    with pytest.raises(ValueError, match="rf_coil 是 Y_magnetic_field 的别名"):
        resolve_mapping(legacy_root)


@pytest.mark.parametrize("entry, message", [
    (dict(Y_ON_DG, endpoint={"kind": "signal_output", "index": 0}), "只能绑定锁相放大器"),
    (dict(Y_ON_MFLI, endpoint={"kind": "signal_output", "index": 1}), "超出 MFLI 的 1 路输出"),
])
def test_signal_output_endpoint_rejected_on_wrong_device_or_index(tmp_path, entry, message):
    write_root(tmp_path, {"Y_magnetic_field": entry, "lockin_demod0": DEMOD0})
    with pytest.raises(ValueError, match=message):
        resolve_mapping(tmp_path)


# ---------------------------------------------------------------------------
# 能力与预检
# ---------------------------------------------------------------------------


def test_capability_error_states_need_current_and_fix(mfli_root):
    mapping = resolve_mapping(mfli_root)
    errors = drive_requirement_errors({"rf_coil": {"infinite_burst", "sine"}}, mapping)
    assert len(errors) == 1
    assert "需要 Y_magnetic_field 提供外触发无限 Burst" in errors[0]
    assert "MFLI mfli_lab Signal Output 1（signal_output/0）" in errors[0]
    assert "改法：把 Y_magnetic_field 改接到一台 DG 通道并更新映射" in errors[0]
    assert drive_requirement_errors({"Y_magnetic_field": {"sine", "dc"}}, mapping) == []
    dg_mapping = dict(mapping, Y_magnetic_field=dict(mapping["X_magnetic_field"], capabilities={}))
    assert "supports_arbitrary" in capability_error("Y_magnetic_field", dg_mapping["Y_magnetic_field"], {"arbitrary"})
    assert "带 MF-MOD 选件的 MFLI" in drive_requirement_errors({"Y_magnetic_field": {"mfmod"}},
                                                             resolve_mapping(mapfix_dg(mfli_root)))[0]


def mapfix_dg(root):
    return write_root(root, {"X_magnetic_field": X_ON_DG, "Y_magnetic_field": Y_ON_DG, "lockin_demod0": DEMOD0})


def _definition(**changes):
    values = dict(id="field-drive-test", title="", category="", family="", variant="", description="",
                  data_type="", required_devices=(), required_mapping_keys=("Y_magnetic_field", "lockin_demod0"))
    return ExperimentDefinition(**{**values, **changes})


def _patch_mapping(monkeypatch, mapping):
    from lab_workflows import common

    monkeypatch.setattr(common, "load_mapping", lambda: mapping)
    monkeypatch.setattr(instrument_config, "validate_mapping_usage", lambda keys: None)


def test_preflight_accepts_mfli_output_for_declared_sine_and_rejects_dg_only_need(monkeypatch, mfli_root):
    _patch_mapping(monkeypatch, resolve_mapping(mfli_root))
    assert _definition(drive_requirements={"Y_magnetic_field": {"sine"}})._mapping_errors() == []
    errors = _definition(drive_requirements={"Y_magnetic_field": {"sine", "infinite_burst"}})._mapping_errors()
    assert len(errors) == 1 and "外触发无限 Burst" in errors[0] and "改接到一台 DG 通道" in errors[0]
    # 未声明能力的键照旧限定 signal_generator：未迁移的实验仍走 DG 接口，不放宽。
    assert any("需要 signal_generator" in item for item in _definition()._mapping_errors())


def test_definition_normalizes_alias_and_rejects_unknown_capability():
    definition = _definition(drive_requirements={"rf_coil": {"sine"}})
    assert definition.drive_requirements == {"Y_magnetic_field": frozenset({"sine"})}
    with pytest.raises(ValueError, match="未知驱动能力"):
        _definition(drive_requirements={"Y_magnetic_field": {"square"}})


def test_effective_requirements_are_module_declarations():
    """中央兜底表已删除：预检核对的能力就是各模块 definition 的声明。"""
    from lab_workflows.experiments import get_experiment, list_experiments

    needs = get_experiment("rf-sensitivity-aw").effective_drive_requirements()
    assert {"arbitrary", "infinite_burst"} <= needs["Y_magnetic_field"]
    assert "infinite_burst" in needs["Z_magnetic_field"]
    legacy = get_experiment("mx-y-optimal-control-rf-frequency-response").effective_drive_requirements()
    assert "rf_coil" not in legacy and "infinite_burst" in legacy["Y_magnetic_field"]
    for definition in list_experiments():
        assert definition.effective_drive_requirements() == dict(definition.drive_requirements), definition.id
    assert get_experiment("coil-constant-calibration").effective_drive_requirements() == {
        "Y_magnetic_field": {"sine"}}


# ---------------------------------------------------------------------------
# DG 后端
# ---------------------------------------------------------------------------


def test_dg_sine_signed_amplitude_and_output(dg_root):
    drive, dg = dg_drive(dg_root)
    assert isinstance(drive, FieldDrive) and drive.mapping_key == "Y_magnetic_field"
    drive.start_sine(30e3, 0.05, output=False)
    assert dg.named("setup_sine") == [("setup_sine", 30e3, 0.05, "offset=0.0", "phase=0.0", 2)]
    assert dg.calls[-1] == ("set_output", False, 2)
    drive.set_frequency(31e3)
    drive.set_amplitude(-0.04)
    assert dg.calls[-3:] == [("set_frequency", 31e3, 2), ("set_phase_adjust", 180.0, 2), ("set_amplitude", 0.04, 2)]
    drive.set_output(True)
    assert dg.calls[-1] == ("set_output", True, 2)
    drive.set_amplitude(0.0)  # DG 不能输出 0 Vpp 正弦：关输出
    assert dg.calls[-1] == ("set_output", False, 2)
    with pytest.raises(FieldDriveError, match="幅度为 0"):
        drive.set_output(True)
    snapshot = drive.snapshot()
    assert snapshot["backend"] == "dg_channel" and snapshot["endpoint"] == {"kind": "channel", "index": 2}
    assert snapshot["coil"] == ["hh-y", "cos-y"] and snapshot["loop"] == "y-dg-20261218"
    assert snapshot["safety_keys"] == ["Y_magnetic_field"]
    yaml.safe_dump(snapshot)  # 可写入运行状态


def test_dg_safe_off_and_dc(dg_root):
    drive, dg = dg_drive(dg_root)
    drive.set_dc(1.5)
    assert dg.calls[-2:] == [("setup_dc", 1.5, 2), ("set_output", True, 2)]
    result = drive.safe_off()
    assert [call[0] for call in dg.calls[-5:]] == [
        "set_output", "set_burst_state", "set_mod_state", "setup_dc", "set_output"]
    assert dg.calls[-2] == ("setup_dc", 0.0, 2) and dg.calls[-1] == ("set_output", False, 2)
    assert result["output"] is False and drive.snapshot()["commanded"]["mode"] == "off"


def test_dg_checks_vpp_and_levels_before_any_write(dg_root):
    write_root(dg_root, {"X_magnetic_field": X_ON_DG, "Y_magnetic_field": Y_ON_DG, "lockin_demod0": DEMOD0},
               limits={**LIMITS, "Y_magnetic_field": {"min": -1.0, "max": 1.0}})
    drive, dg = dg_drive(dg_root)
    with pytest.raises(ValueError, match="安全拦截.*Y_magnetic_field"):
        drive.start_sine(1e3, 1.5)  # Vpp 本身 1.5 越限（峰值 0.75 仍在限内）
    assert dg.calls == []


def test_dg_require_returns_channel_handle_and_refuses_undeclared(dg_root):
    drive, dg = dg_drive(dg_root, needs=("sine", "arbitrary"))
    handle = drive.require("arbitrary")
    assert handle == SignalGeneratorRoute(device=dg, actual_channel=2, mapping_key="Y_magnetic_field")
    assert drive.require("sine") is drive
    with pytest.raises(FieldDriveError, match="未声明能力 burst"):
        drive.require("burst")
    with pytest.raises(FieldDriveError, match="未声明能力 dc"):
        drive.set_dc(0.1)


# ---------------------------------------------------------------------------
# MFLI 后端
# ---------------------------------------------------------------------------


def test_mfli_sine_writes_basic_carrier_nodes_in_vpk_and_reads_back(mfli_root):
    drive, d = mfli_drive(mfli_root)
    assert drive.snapshot()["safety_keys"] == ["Y_magnetic_field", PORT_KEY]
    drive.start_sine(30e3, 0.5, offset_v=0.2, output=True, oscillator=0)
    n = d.nodes
    assert n[OUT + "amplitudes/1"] == pytest.approx(0.25) and n[OUT + "enables/1"] == 1
    assert n[OUT + "range"] == 1.0 and n[OUT + "offset"] == pytest.approx(0.2) and n[OUT + "on"] == 1
    assert n["/dev32501/oscs/0/freq"] == 30e3 and n["/dev32501/demods/1/oscselect"] == 0
    assert n["/dev32501/demods/1/phaseshift"] == 0.0
    drive.set_amplitude(-0.5)
    assert n["/dev32501/demods/1/phaseshift"] == 180.0 and n[OUT + "amplitudes/1"] == pytest.approx(0.25)
    writes = len(d.writes)
    drive.set_amplitude(-0.5)  # 未变不写
    drive.set_output(True)
    assert len(d.writes) == writes
    drive.set_frequency(31e3)
    assert n["/dev32501/oscs/0/freq"] == 31e3
    drive.set_amplitude(0.0)
    assert n[OUT + "on"] == 0 and n[OUT + "amplitudes/1"] == 0.0
    with pytest.raises(FieldDriveError, match="幅度为 0"):
        drive.set_output(True)
    snapshot = drive.snapshot()
    assert snapshot["backend"] == "mfli_signal_output" and snapshot["output_mixer_idx"] == 1
    assert snapshot["last_readback"]["output"] is False
    yaml.safe_dump(snapshot)


def test_mfli_readback_mismatch_raises(mfli_root):
    drive, _ = mfli_drive(mfli_root, frozen=(OUT + "amplitudes/1",))
    with pytest.raises(FieldDriveError, match="回读不符"):
        drive.start_sine(30e3, 0.5, oscillator=0)


def test_mfli_refuses_add_and_requires_oscillator(mfli_root):
    drive, d = mfli_drive(mfli_root)
    with pytest.raises(ValueError, match="oscillator"):
        drive.start_sine(30e3, 0.5)
    with pytest.raises(ValueError, match="振荡器 0"):
        drive.start_sine(30e3, 0.5, oscillator=2)
    d.nodes[OUT + "add"] = 1
    with pytest.raises(FieldDriveError, match="Add"):
        drive.start_sine(30e3, 0.5, oscillator=0)
    assert d.nodes.get(OUT + "on", 0) == 0


def test_mfli_dc_from_offset(mfli_root):
    drive, d = mfli_drive(mfli_root)
    drive.set_dc(-0.3)
    assert d.nodes[OUT + "offset"] == pytest.approx(-0.3) and d.nodes[OUT + "on"] == 1
    assert d.nodes[OUT + "enables/1"] == 0 and d.nodes[OUT + "range"] == 1.0


def test_mfli_safe_off_zeroes_and_reads_back(mfli_root):
    drive, d = mfli_drive(mfli_root, options=("MD", "MOD"))
    drive.start_sine(30e3, 0.5, offset_v=0.1, output=True, oscillator=2, mixer=2)
    assert d.nodes[OUT + "enables/2"] == 1  # 有 MF-MD 时混频解调器由实验显式指定
    result = drive.safe_off()
    assert all(d.nodes.get(OUT + f"enables/{m}", 0) == 0 for m in range(4))
    assert all(d.nodes.get(OUT + f"amplitudes/{m}", 0) == 0 for m in range(4))
    assert d.nodes[OUT + "on"] == 0 and d.nodes[OUT + "offset"] == 0.0
    assert d.nodes["/dev32501/mods/0/enable"] == 0
    assert result["output"] is False and result["offset_v"] == 0.0


def test_mfli_safe_off_reports_unconfirmed_zero(mfli_root):
    drive, _ = mfli_drive(mfli_root, frozen=(OUT + "offset",))
    drive.device.nodes[OUT + "offset"] = 0.4
    with pytest.raises(FieldDriveError, match="offset_v 回读不符"):
        drive.safe_off()


def test_mfli_mfmod_handle_requires_connected_option(mfli_mod_root, mfli_root):
    drive, d = mfli_drive(mfli_mod_root, needs=("sine", "mfmod"), options=("MD", "MOD"))
    handle = drive.require("mfmod")
    assert isinstance(handle, MfliModHandle) and handle.device is d
    assert handle.sigout_path == "/dev32501/sigouts/0" and handle.mod_path == "/dev32501/mods/0"
    assert handle.limit_keys == ("Y_magnetic_field", PORT_KEY)
    # 设备库登记了 MF-MOD 但实机没有：连接后按实机选件拒绝。
    with pytest.raises(ValueError, match="MF-MOD.*实机选件"):
        mfli_drive(mfli_mod_root, needs=("sine", "mfmod"), options=())
    # 设备库未登记 MF-MOD：解析时离线即拒绝，不看实机。
    with pytest.raises(ValueError, match="MF-MOD"):
        mfli_drive(mfli_root, needs=("sine", "mfmod"), options=("MD", "MOD"))


# ---------------------------------------------------------------------------
# 限值交集
# ---------------------------------------------------------------------------


def test_mfli_missing_port_limit_refuses_write(mfli_root):
    write_root(mfli_root, {"X_magnetic_field": X_ON_DG, "Y_magnetic_field": Y_ON_MFLI, "lockin_demod0": DEMOD0},
               limits={k: v for k, v in LIMITS.items() if k != PORT_KEY})
    drive, d = mfli_drive(mfli_root)
    with pytest.raises(ValueError, match=f"{PORT_KEY} 未在 params/safety_limits.yaml 登记"):
        drive.start_sine(30e3, 0.5, oscillator=0)
    assert d.writes == []
    drive.safe_off()  # 收尾归零不因缺端口限值而中断


def test_mfli_port_limit_tighter_than_mapping_limit(mfli_root):
    write_root(mfli_root, {"X_magnetic_field": X_ON_DG, "Y_magnetic_field": Y_ON_MFLI, "lockin_demod0": DEMOD0},
               limits={**LIMITS, PORT_KEY: {"min": -0.5, "max": 0.5}})
    drive, d = mfli_drive(mfli_root)
    with pytest.raises(ValueError, match=f"安全拦截.*{PORT_KEY}"):
        drive.start_sine(30e3, 0.6, offset_v=0.3, oscillator=0)  # offset+Vpk = 0.6 V 超出端口 0.5 V
    assert d.writes == []
    drive.start_sine(30e3, 0.4, offset_v=0.2, oscillator=0)  # 0.4 V 峰值在交集内


# ---------------------------------------------------------------------------
# 别名、能力不足与连接复用
# ---------------------------------------------------------------------------


def test_alias_resolves_to_canonical_key(mfli_root):
    drive = resolve_drive("rf_coil", mapping=resolve_mapping(mfli_root), needs={"sine"},
                          devices={"hf2": FakeMFLI()}, root=mfli_root)
    assert drive.mapping_key == "Y_magnetic_field"
    assert drive.snapshot()["safety_keys"] == ["Y_magnetic_field", PORT_KEY]


def test_unmet_capability_raises_before_connecting(mfli_root, monkeypatch):
    session = DeviceSession()
    monkeypatch.setattr(field_drive, "create_lockin", lambda config: pytest.fail("不应连接"))
    with pytest.raises(ValueError, match="需要 Y_magnetic_field 提供任意波.*改接到一台 DG 通道"):
        resolve_drive("Y_magnetic_field", mapping=resolve_mapping(mfli_root), needs={"arbitrary"}, session=session)
    assert session.unique_devices() == ()


def test_mfli_output_reuses_readout_lockin_connection(mfli_root, monkeypatch):
    session = DeviceSession()
    readout = FakeMFLI()
    session.connect("hf2", "hf2://192.0.2.163/dev32501", lambda: readout)  # 实验各自的连接键写法不同
    monkeypatch.setattr(field_drive, "create_lockin", lambda config: pytest.fail("不应开第二个锁相连接"))
    drive = resolve_drive("Y_magnetic_field", mapping=resolve_mapping(mfli_root), needs={"sine"},
                          session=session, root=mfli_root)
    assert drive.device is readout and readout.connects == 1 and session.unique_devices() == (readout,)


def test_dg_drive_reuses_routed_connection_and_resource_match(dg_root, monkeypatch):
    mapping = resolve_mapping(dg_root)
    dg = FakeDG()
    monkeypatch.setattr(routed_signal_generator, "create_signal_generator", lambda config: dg)
    monkeypatch.setattr(field_drive, "create_signal_generator", lambda config: pytest.fail("不应重复连接 DG"))
    session = DeviceSession()
    connect_signal_generator_routes(session, "xy_field", {"x_field": ("X_magnetic_field", mapping["X_magnetic_field"])})
    drive = resolve_drive("Y_magnetic_field", mapping=mapping, needs={"sine"}, session=session, root=dg_root)
    assert drive.device is dg and dg.connects == 1
    # 以别的键连接（如 resource#channel）时按 resource_string 认出同一台 DG。
    other = DeviceSession()
    other.connect("sg", f"{DG_RESOURCE}#1", lambda: dg)
    assert resolve_drive("Y_magnetic_field", mapping=mapping, needs={"sine"}, session=other).device is dg


def test_new_connection_when_not_connected_and_error_without_session(mfli_root, monkeypatch):
    created = FakeMFLI()
    monkeypatch.setattr(field_drive, "create_lockin", lambda config: created)
    session = DeviceSession()
    drive = resolve_drive("Y_magnetic_field", mapping=resolve_mapping(mfli_root), needs={"sine"}, session=session)
    assert drive.device is created and created.connects == 1
    with pytest.raises(field_drive.DriveNotConnected, match="未连接"):
        resolve_drive("Y_magnetic_field", mapping=resolve_mapping(mfli_root), needs={"sine"}, devices={})


def test_sine_levels_cover_offset_and_peaks():
    assert field_drive.sine_levels(-0.4, 0.1) == (0.0, 0.1, pytest.approx(0.3), pytest.approx(-0.1))
    assert math.isclose(field_drive.select_mfli_output_range((0.0, 0.05, -0.12)), 1.0)


# ---------------------------------------------------------------------------
# 审查回归
# ---------------------------------------------------------------------------


def test_mfli_output_on_readback_mismatch_switches_off_and_later_off_still_writes(mfli_root):
    """开输出后回读不符：先关输出再抛错；之后 set_output(False) 不因缓存跳过，照样写入并回读。"""
    drive, d = mfli_drive(mfli_root)
    drive.start_sine(30e3, 0.5, oscillator=0)
    d.frozen.add(OUT + "offset")
    d.nodes[OUT + "offset"] = 0.3  # 模拟仪器端偏置被改：开输出后的回读不符
    with pytest.raises(FieldDriveError, match="回读不符"):
        drive.set_output(True)
    assert d.nodes[OUT + "on"] == 0
    d.frozen.discard(OUT + "offset")
    d.nodes[OUT + "offset"] = 0.0
    d.nodes[OUT + "on"] = 1  # 仪器被外部重新打开
    before = len(d.writes)
    drive.set_output(False)
    assert (OUT + "on", 0) in d.writes[before:] and d.nodes[OUT + "on"] == 0


def test_module_declaration_is_checked_per_declared_key(monkeypatch, mfli_root):
    """能力按模块声明逐键核对：Z 声明任意波/无限 Burst 而所接 DG 通道未登记时拒绝，Y 只要正弦时放行。"""
    mapping = resolve_mapping(mfli_root)
    # Z 接在一台未声明任意波/无限 Burst 能力的 DG 通道上。
    z_entry = dict(mapping["X_magnetic_field"], capabilities={})
    _patch_mapping(monkeypatch, {**mapping, "Z_magnetic_field": z_entry})
    keys = ("Y_magnetic_field", "Z_magnetic_field", "lockin_demod0")
    declared = _definition(drive_requirements={"Y_magnetic_field": {"sine"},
                                               "Z_magnetic_field": {"arbitrary", "infinite_burst"}},
                           required_mapping_keys=keys)
    errors = declared._mapping_errors()
    assert any("需要 Z_magnetic_field 提供外触发无限 Burst（supports_infinite_burst）、任意波" in item
               for item in errors)
    assert not any("Y_magnetic_field" in item for item in errors)
    # 未声明 Z 时只按仪器类型与端点检查，不再从中央表补能力要求。
    only_y = _definition(drive_requirements={"Y_magnetic_field": {"sine"}}, required_mapping_keys=keys)
    assert only_y.effective_drive_requirements() == {"Y_magnetic_field": {"sine"}}
    assert only_y._mapping_errors() == []


def test_mfli_md_default_mixer_leaves_readout_demod_untouched(mfli_root):
    """有 MF-MD 时默认混频解调器是 1：振荡器 0 + 负幅度也不改读出 demod 0 的相位。"""
    drive, d = mfli_drive(mfli_root, options=("MD",))
    d.nodes["/dev32501/demods/0/phaseshift"] = 37.0  # 读出相位
    drive.start_sine(30e3, -0.5, oscillator=0)
    drive.set_amplitude(0.4)
    assert d.nodes["/dev32501/demods/0/phaseshift"] == 37.0
    assert not [path for path, _ in d.writes if path.startswith("/dev32501/demods/0/")]
    assert d.nodes[OUT + "enables/1"] == 1 and d.nodes["/dev32501/demods/1/oscselect"] == 0
    assert drive.snapshot()["output_mixer_idx"] == 1


def test_mfli_explicit_mixer_selects_demod_and_is_checked(mfli_root):
    drive, d = mfli_drive(mfli_root, options=("MD",))
    drive.start_sine(30e3, 0.5, oscillator=3, mixer=2)
    assert d.nodes[OUT + "enables/2"] == 1 and d.nodes["/dev32501/demods/2/oscselect"] == 3
    with pytest.raises(ValueError, match="混频解调器 4 超出"):
        drive.start_sine(30e3, 0.5, oscillator=0, mixer=4)
    plain, _ = mfli_drive(mfli_root)
    with pytest.raises(ValueError, match="无 MF-MD 的 MFLI 只能用 Demod 2"):
        plain.start_sine(30e3, 0.5, oscillator=0, mixer=0)


@pytest.mark.parametrize("backend", ["dg", "mfli"])
def test_safe_off_validates_zero_with_experiment_root_limits(backend, request, monkeypatch):
    seen = []
    monkeypatch.setattr(field_drive, "validate_zero_write", lambda key, limits=None: seen.append((key, limits)))
    root = request.getfixturevalue(f"{backend}_root")
    drive, _ = dg_drive(root) if backend == "dg" else mfli_drive(root)
    drive.safe_off()
    assert seen and all(limits == LIMITS for _, limits in seen)


def test_mfli_safe_off_still_zeroes_when_limits_unreadable(mfli_root):
    drive, d = mfli_drive(mfli_root)
    drive.start_sine(30e3, 0.5, offset_v=0.2, output=True, oscillator=0)
    (mfli_root / "params/safety_limits.yaml").write_text("safety_limits: [", encoding="utf-8")
    with pytest.raises(FieldDriveError, match="归零限值校验"):
        drive.safe_off()
    assert d.nodes[OUT + "on"] == 0 and d.nodes[OUT + "amplitudes/1"] == 0.0 and d.nodes[OUT + "offset"] == 0.0
    assert d.nodes[OUT + "enables/1"] == 0


def test_empty_needs_and_unsupported_endpoint_are_rejected(mfli_root):
    mapping = resolve_mapping(mfli_root)
    hf2 = dict(mapping, Y_magnetic_field=dict(mapping["Y_magnetic_field"], model="HF2"))
    with pytest.raises(ValueError, match="不支持"):
        resolve_drive("Y_magnetic_field", mapping=hf2, needs=set(), devices={"hf2": FakeMFLI()}, root=mfli_root)
    with pytest.raises(ValueError, match="至少声明一项"):
        resolve_drive("Y_magnetic_field", mapping=mapping, needs=set(), devices={"hf2": FakeMFLI()}, root=mfli_root)
    with pytest.raises(ValueError, match="至少声明一项"):
        _definition(drive_requirements={"Y_magnetic_field": set()})


def test_drive_connects_lockin_under_shared_key_so_readout_reuses_it(mfli_root, monkeypatch):
    """Y 驱动先连上 MFLI 时，实验随后按 hf2://<host>/<device_id> 连读出锁相直接复用同一连接。"""
    created = FakeMFLI()
    monkeypatch.setattr(field_drive, "create_lockin", lambda config: created)
    session = DeviceSession()
    mapping = resolve_mapping(mfli_root)
    drive = resolve_drive("Y_magnetic_field", mapping=mapping, needs={"sine"}, session=session)
    readout_cfg = mapping["lockin_demod0"]
    readout = session.connect("hf2", f"hf2://{readout_cfg.get('host', '127.0.0.1')}/{readout_cfg['device_id']}",
                              lambda: pytest.fail("不应开第二个锁相连接"))
    assert readout is drive.device is created and created.connects == 1


def test_dg_set_phase_keeps_sign_rule_and_output(dg_root):
    drive, dg = dg_drive(dg_root)
    with pytest.raises(FieldDriveError, match="start_sine"):
        drive.set_phase(30.0)
    drive.start_sine(30e3, -0.05, output=True)
    before = len(dg.calls)
    drive.set_phase(30.0)
    assert dg.calls[before:] == [("set_phase_adjust", 210.0, 2)]  # 负幅度：基础相位 + 180°
    assert drive.commanded()["phase_deg"] == 30.0 and drive.commanded()["output"] is True
    drive.set_amplitude(0.05)
    assert ("set_phase_adjust", 30.0, 2) in dg.calls[before:]


def test_mfli_set_phase_writes_mixer_phase_without_touching_output(mfli_root):
    drive, d = mfli_drive(mfli_root)
    with pytest.raises(FieldDriveError, match="start_sine"):
        drive.set_phase(30.0)
    drive.start_sine(30e3, -0.5, output=True, oscillator=0)
    drive.set_phase(30.0)
    assert d.nodes["/dev32501/demods/1/phaseshift"] == 210.0
    assert d.nodes[OUT + "on"] == 1 and d.nodes[OUT + "amplitudes/1"] == pytest.approx(0.25)
    assert drive.commanded()["phase_deg"] == 30.0
    drive.set_amplitude(0.0)
    before = len(d.writes)
    drive.set_phase(45.0)  # 幅度为 0：只记基础相位，不写入
    assert d.writes[before:] == [] and drive.commanded()["phase_deg"] == 45.0
    drive.set_amplitude(0.5)
    assert d.nodes["/dev32501/demods/1/phaseshift"] == 45.0


def test_mfli_set_phase_readback_mismatch_switches_off(mfli_root):
    drive, d = mfli_drive(mfli_root, frozen=("/dev32501/demods/1/phaseshift",))
    drive.start_sine(30e3, 0.5, output=True, oscillator=0)
    with pytest.raises(FieldDriveError, match="回读不符"):
        drive.set_phase(90.0)
    assert d.nodes[OUT + "on"] == 0


def test_unregistered_lockin_model_for_signal_output_is_value_error(tmp_path, monkeypatch):
    write_root(tmp_path, {"Y_magnetic_field": Y_ON_MFLI, "lockin_demod0": DEMOD0})
    monkeypatch.setattr(instrument_config, "_LOCKIN_SIGNAL_OUTPUTS", {"HF2": 2})  # 模拟设备库里出现未登记信号输出数的型号
    with pytest.raises(ValueError, match="MFLI 未登记信号输出数"):
        resolve_mapping(tmp_path)


def test_select_lockin_device_moves_demods_but_keeps_signal_output_wiring(tmp_path):
    devices = dict(DEVICES, hf2_lab={"instrument": "lockin_amplifier", "model": "HF2",
                                     "connection": {"device_id": "dev18246"}, "capabilities": {"channels": [0, 1, 2]}})
    write_root(tmp_path, {"Y_magnetic_field": Y_ON_MFLI, "lockin_demod0": DEMOD0})
    (tmp_path / "params/devices.yaml").write_text(yaml.safe_dump({"devices": devices}, allow_unicode=True),
                                                  encoding="utf-8")
    library = instrument_config.public_device_library(tmp_path)
    original = instrument_config.public_physical_mappings(tmp_path)
    selected = instrument_config.select_lockin_device(
        "hf2_lab", device_library_revision=library["revision"],
        physical_mapping_revision=original["revision"], root=tmp_path)
    assert selected["mapping"]["lockin_demod0"]["device_id"] == "hf2_lab"
    assert selected["mapping"]["Y_magnetic_field"]["device_id"] == "mfli_lab"
    assert resolve_mapping(tmp_path)["Y_magnetic_field"]["signal_output_idx"] == 0
