"""装置拓扑的无硬件回归：映射、线圈台账、端口档案与当前接线拼链，核对状态、预检钩子与实验可运行性。"""
from __future__ import annotations

import os
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

from lab_workflows.experiments import list_experiments
from lab_workflows.experiments.contracts import ExperimentDefinition
from lab_workflows.setup_topology import (
    SetupTopologyError, TopologyEndpoint, cached_mapping_errors, coil_object_names, endpoint_port_names, experiment_runnability,
    resolve_topology, run_reminders, setup_topology_report, wiring_reminders,
)

DEVICES = {
    "dg_xy": {"instrument": "signal_generator", "model": "DG4000", "label": "王湾xy",
              "resource": "TCPIP0::192.0.2.34::INSTR", "capabilities": {"channels": [1, 2]}},
    "dg_z": {"instrument": "signal_generator", "model": "DG4000", "label": "王湾z",
             "resource": "TCPIP0::192.0.2.35::INSTR", "capabilities": {"channels": [1, 2]}},
    "gs200_lab": {"instrument": "gs200", "model": "GS200", "label": "主磁场电流源", "resource": "TCPIP0::192.0.2.41::INSTR"},
    "mfli_lab": {"instrument": "lockin_amplifier", "model": "MFLI", "label": "MFLI",
                 "connection": {"device_id": "dev32501", "host": "192.0.2.163", "port": 8004, "interface": "PCIe"},
                 "capabilities": {"channels": [0], "options": [], "max_frequency_hz": 500000}},
}
X_ON_DG = {"instrument": "signal_generator", "device_id": "dg_xy", "endpoint": {"kind": "channel", "index": 1},
           "label": "X方向磁场", "coil": ["hh-x", "cos-x"], "loop": "x-dg"}
Y_ON_MFLI = {"instrument": "lockin_amplifier", "device_id": "mfli_lab", "label": "Y方向磁场",
             "endpoint": {"kind": "signal_output", "index": 0}, "coil": ["hh-y", "cos-y"], "loop": "y-mfli"}
Y_ON_DG = {"instrument": "signal_generator", "device_id": "dg_xy", "endpoint": {"kind": "channel", "index": 2},
           "label": "Y方向磁场", "coil": ["hh-y", "cos-y"], "loop": "y-dg"}
Z_ON_DG = {"instrument": "signal_generator", "device_id": "dg_z", "endpoint": {"kind": "channel", "index": 1},
           "label": "Z方向磁场", "coil": "z14", "loop": "z-dg"}
MAIN = {"instrument": "gs200", "device_id": "gs200_lab", "label": "主磁场", "coil": "main"}
TRIGGER = {"instrument": "signal_generator", "device_id": "dg_z", "endpoint": {"kind": "channel", "index": 2},
           "label": "时序信号2"}
DEMOD0 = {"instrument": "lockin_amplifier", "device_id": "mfli_lab", "endpoint": {"kind": "demod", "index": 0}}

COILS = {
    "schema_version": 1,
    "coils": {
        "main": {"label": "主磁场线圈", "aliases": ["Z 主磁场线圈"], "axis": "z", "description": "主场"},
        "z14": {"label": "Z 向小线圈（14 匝）", "axis": "z", "resistance_ohm": 0.47, "description": "Z 脉冲场"},
        "hh-x": {"label": "亥姆霍兹线圈 x", "axis": "x", "description": "x"},
        "cos-x": {"label": "Cosine 线圈 X", "axis": "x", "description": "x"},
        "hh-y": {"label": "亥姆霍兹线圈 y", "axis": "y", "description": "y"},
        "cos-y": {"label": "Cosine 线圈 Y", "axis": "y", "description": "y"},
    },
    "loops": {
        "x-dg": {"label": "X 通道 DG 驱动", "series": [{"name": "串联电阻", "ohm": None}], "status": "recalled",
                 "since": "2026-12-18", "note": "阻值未登记"},
        "y-mfli": {"label": "Y 通道 MFLI 驱动", "series": [{"name": "串联电阻", "ohm": None}], "status": "recalled",
                   "since": "2026-12-18", "note": "阻值未知"},
        "y-dg": {"label": "Y 通道 DG 驱动", "series": [{"name": "串联电阻", "ohm": None}], "status": "recalled",
                 "since": "2026-12-18", "note": "阻值未知"},
        "z-dg": {"label": "Z 通道 DG 直驱", "series": [{"name": "源阻抗", "ohm": 50}, {"name": "阻尼电阻", "ohm": 10},
                                                     {"name": "采样电阻", "ohm": 10}],
                 "status": "recorded", "since": "2026-12-18"},
    },
}


def _port(port_id: str, name: str, group: str, direction: str = "out") -> dict:
    return {"id": port_id, "name": name, "group": group, "signal_type": "electrical", "connector": "BNC",
            "purpose": "", "direction": direction, "modes": [], "selected_mode": None}


def _dg_profile(profile_id: str, name: str, library_id: str) -> dict:
    ports = []
    for channel in (1, 2):
        ports += [_port(f"{profile_id}-ch{channel}", f"CH{channel} Output", f"ch{channel}"),
                  _port(f"{profile_id}-ext{channel}", f"CH{channel} External", f"ch{channel}", "in")]
    return {"id": profile_id, "name": name, "model": "DG4000", "device_library_id": library_id, "ports": ports}


PROFILES = {"schema_version": 1, "devices": [
    _dg_profile("xy", "王湾xy", "dg_xy"),
    _dg_profile("z", "王湾z", "dg_z"),
    {"id": "gs", "name": "GS200 主磁场电流源", "model": "GS200", "device_library_id": "gs200_lab",
     "ports": [_port("gs-out", "主场电流输出", "")]},
    {"id": "scope", "name": "示波器", "model": "DHO900", "device_library_id": None,
     "ports": [_port("scope-ch2", "CH2 探头", "", "in")]},
]}

OBJECTS = [
    {"name": "X 小场线圈", "ports": ["驱动输入"]},
    {"name": "Y 小场线圈", "ports": ["驱动输入"]},
    {"name": "Z 方向线圈", "ports": ["端 1", "端 2"]},
    {"name": "Z 主磁场线圈", "ports": ["主场电流输入"]},
    {"name": "阻尼电阻", "ports": ["A（驱动侧）", "B（线圈侧）"]},
    {"name": "采样电阻", "ports": ["A（采样点）", "B（返回地侧）"]},
    {"name": "MFLI 锁相放大器", "device_id": "mfli_lab",
     "ports": ["Signal Output / V", "Signal Input / V", "参考时钟 / 10 MHz In"]},
]


def link(a: str, pa: str, b: str, pb: str, **extra) -> dict:
    return {"a": {"device": a, "port": pa}, "b": {"device": b, "port": pb}, **extra}


CURRENT_LINKS = [
    link("王湾xy", "ch1 / CH1 Output", "X 小场线圈", "驱动输入"),
    link("MFLI 锁相放大器", "Signal Output / V", "Y 小场线圈", "驱动输入"),
    link("王湾z", "ch1 / CH1 Output", "阻尼电阻", "A（驱动侧）"),
    link("阻尼电阻", "B（线圈侧）", "Z 方向线圈", "端 1"),
    link("Z 方向线圈", "端 2", "采样电阻", "A（采样点）"),
    link("王湾z", "ch1 / CH1 Output", "采样电阻", "B（返回地侧）"),
    link("采样电阻", "A（采样点）", "示波器", "CH2 探头"),
    link("GS200 主磁场电流源", "主场电流输出", "Z 主磁场线圈", "主场电流输入"),
    link("王湾z", "ch2 / CH2 Output", "王湾xy", "ch1 / CH1 External"),
]


def write_root(root: Path, mapping: dict, *, links: list | None = None, confirmed_on: str | None = "2026-12-18",
               objects: list | None = None, coils: dict | None = COILS) -> Path:
    params = root / "params"
    params.mkdir(parents=True, exist_ok=True)
    dump = lambda data: yaml.safe_dump(data, allow_unicode=True, sort_keys=False)  # noqa: E731
    (params / "devices.yaml").write_text(dump({"devices": DEVICES}), encoding="utf-8")
    (params / "mapping.yaml").write_text(dump({"schema_version": 2, "mapping": mapping}), encoding="utf-8")
    (params / "device_ports.yaml").write_text(dump(PROFILES), encoding="utf-8")
    if coils is not None:
        (params / "coils.yaml").write_text(dump(coils), encoding="utf-8")
    (params / "wiring.yaml").write_text(dump({
        "schema_version": 4, "objects": OBJECTS if objects is None else objects, "fragments": {},
        "current": {"confirmed_on": confirmed_on, "links": CURRENT_LINKS if links is None else links, "settings": []},
        "targets": {},
    }), encoding="utf-8")
    return root


FULL = {"main_magnetic_field": MAIN, "Z_magnetic_field": Z_ON_DG, "Time_sequence_2": TRIGGER,
        "X_magnetic_field": X_ON_DG, "Y_magnetic_field": Y_ON_MFLI, "lockin_demod0": DEMOD0}


def by_key(topology):
    return {item.key: item for item in topology.quantities}


def endpoint_text(endpoint) -> str:
    return f"{endpoint.device} / {endpoint.port}"


# ---------------------------------------------------------------- 对应规则


def test_endpoint_port_rules():
    assert endpoint_port_names(TopologyEndpoint(kind="channel", index=2)) == ("ch2 / CH2 Output",)
    assert endpoint_port_names(TopologyEndpoint(kind="signal_output", index=0)) == (
        "signal_output_1 / Output", "Signal Output / V")
    assert endpoint_port_names(TopologyEndpoint(kind="signal_output", index=1)) == ("signal_output_2 / Output",)
    assert endpoint_port_names(TopologyEndpoint(kind="demod", index=0)) == ()
    assert endpoint_port_names(None) == ()


def test_coil_object_rule_by_axis_main_label_and_alias():
    coils = COILS["coils"]
    assert coil_object_names(["hh-y", "cos-y"], coils) == [
        "亥姆霍兹线圈 y", "Y 小场线圈", "Y 方向线圈", "Cosine 线圈 Y"]
    assert coil_object_names(["z14"], coils) == ["Z 向小线圈（14 匝）", "Z 小场线圈", "Z 方向线圈"]
    # 主磁场线圈只对应主场对象，不按轴向落到「Z 小场线圈」。
    assert coil_object_names(["main"], coils) == ["主磁场线圈", "Z 主磁场线圈"]
    assert coil_object_names(["unknown"], coils) == []


# ---------------------------------------------------------------- 拼链与核对状态


def test_chains_for_dg_mfli_series_and_current_source(tmp_path):
    topology = resolve_topology(write_root(tmp_path, FULL))
    items = by_key(topology)
    assert topology.issues == []
    assert list(items) == list(FULL)

    x = items["X_magnetic_field"]
    assert (x.device_id, x.model, x.device_label, x.backend) == ("dg_xy", "DG4000", "王湾xy", "dg_channel")
    assert x.endpoint.model_dump() == {"kind": "channel", "index": 1}
    assert x.capabilities == ["dc", "sine", "burst", "infinite_burst", "arbitrary", "am"]
    assert [coil.label for coil in x.coils] == ["亥姆霍兹线圈 x", "Cosine 线圈 X"] and x.coil_confirmed is False
    assert x.loop.label == "X 通道 DG 驱动" and x.loop.series_ohm is None
    assert x.wiring.status == "consistent" and x.short_text == "王湾xy CH1"
    assert endpoint_text(x.wiring.port) == "王湾xy / ch1 / CH1 Output"
    assert [endpoint_text(item) for item in x.wiring.path] == ["X 小场线圈 / 驱动输入"]

    # MFLI 没有端口档案，靠接线对象的 device_id 落到「Signal Output / V」；设备库未登记 MF-MOD，不给 mfmod。
    y = items["Y_magnetic_field"]
    assert y.backend == "mfli_signal_output" and y.capabilities == ["dc", "sine"]
    assert y.aliases == ["rf_coil"] and y.endpoint_text.startswith("MFLI mfli_lab Signal Output 1")
    assert endpoint_text(y.wiring.port) == "MFLI 锁相放大器 / Signal Output / V"
    assert y.wiring.status == "consistent" and y.short_text == "MFLI 锁相放大器 输出 1"

    # Z 经阻尼电阻穿到「Z 方向线圈」；采样电阻接的示波器输入不算线圈驱动源。
    z = items["Z_magnetic_field"]
    assert [endpoint_text(item) for item in z.wiring.path] == [
        "阻尼电阻 / A（驱动侧）", "阻尼电阻 / B（线圈侧）", "Z 方向线圈 / 端 1"]
    assert z.coils[0].resistance_ohm == 0.47 and z.coil_confirmed is True
    assert z.loop.series_ohm == 70.0
    assert [endpoint_text(item) for item in z.wiring.coil_sources] == ["王湾z / ch1 / CH1 Output"]

    # GS200 没有端点：取唯一输出端口，接到「Z 主磁场线圈」；能力不在驱动层。
    main = items["main_magnetic_field"]
    assert main.endpoint is None and main.capabilities == [] and main.backend is None
    assert main.wiring.status == "consistent" and main.short_text == "GS200 主磁场电流源"
    assert endpoint_text(main.wiring.port) == "GS200 主磁场电流源 / 主场电流输出"

    trigger = items["Time_sequence_2"]
    assert trigger.capabilities is None and trigger.coils == [] and trigger.wiring.status == "consistent"
    assert trigger.wiring.expected == []

    demod = items["lockin_demod0"]
    assert demod.wiring.status == "unprofiled" and "demod/0 不对应接线端口" in demod.wiring.reason


def test_quantity_without_coil_and_without_link_is_unwired(tmp_path):
    links = [item for item in CURRENT_LINKS if item["a"] != {"device": "王湾z", "port": "ch2 / CH2 Output"}]
    trigger = by_key(resolve_topology(write_root(tmp_path, FULL, links=links)))["Time_sequence_2"]
    assert trigger.wiring.status == "unwired" and trigger.wiring.reason.endswith("没有连线")


def test_timing_names_trigger_and_clock_sources(tmp_path):
    links = [*CURRENT_LINKS, link("时钟源", "10 MHz 输出", "MFLI 锁相放大器", "参考时钟 / 10 MHz In")]
    objects = [*OBJECTS, {"name": "时钟源", "ports": ["10 MHz 输出"]}]
    items = by_key(resolve_topology(write_root(tmp_path, FULL, links=links, objects=objects)))
    [feed] = items["X_magnetic_field"].timing.trigger
    assert (feed.input, endpoint_text(feed.source), feed.key) == (
        "ch1 / CH1 External", "王湾z / ch2 / CH2 Output", "Time_sequence_2")
    assert items["X_magnetic_field"].timing.clock is None
    assert endpoint_text(items["Y_magnetic_field"].timing.clock.source) == "时钟源 / 10 MHz 输出"
    assert items["Y_magnetic_field"].timing.trigger == []


def test_coil_inventory_lists_every_registered_coil_with_state(tmp_path):
    coils = {**COILS, "coils": {**COILS["coils"], "hh-z": {
        "label": "亥姆霍兹线圈 z", "axis": "z", "shape": "helmholtz", "turns": [5, 5], "description": "z",
        "design_K": {"value": 777, "unit": "Hz/mA"}}}}
    coils["coils"]["cos-x"] = {**COILS["coils"]["cos-x"], "geometry": {"wire_angles_deg": [33.56, 60.02, 78.2]}}
    root = write_root(tmp_path, {**FULL, "X_magnetic_field": {**X_ON_DG, "coil": "cos-x"}}, coils=coils)
    (root / "research").mkdir()
    (root / "research" / "current.yaml").write_text(yaml.safe_dump({"parameters": [
        {"id": "z_r", "quantity": "回路电阻", "value": 72.8, "unit": "Ω", "status": "recorded", "coil": "z14", "loop": "old"},
        {"id": "free", "quantity": "与线圈无关", "value": 1, "unit": "Hz", "status": "recorded"},
    ]}, allow_unicode=True), encoding="utf-8")
    topology = resolve_topology(root)
    items = {item.id: item for item in topology.coils}
    assert list(items) == list(coils["coils"]) and topology.issues == []
    assert {key: item.state for key, item in items.items()} == {
        "main": "connected", "z14": "connected", "hh-x": "idle", "cos-x": "connected",
        "hh-y": "candidate", "cos-y": "candidate", "hh-z": "idle"}
    # 别名 rf_coil 并入本名，不重复列出。
    assert items["cos-y"].driven_by == ["Y_magnetic_field"]
    assert items["hh-z"].shape == "helmholtz" and items["hh-z"].turns == [5, 5] and items["hh-z"].design_K.value == 777
    assert items["cos-x"].wires == 12 and items["cos-y"].wires is None
    [parameter] = items["z14"].parameters
    assert parameter.value == 72.8 and parameter.applicable is False and "回路已改" in parameter.reason


def test_broken_research_card_only_hides_calibrations(tmp_path):
    root = write_root(tmp_path, FULL)
    (root / "research").mkdir()
    (root / "research" / "current.yaml").write_text("parameters: [", encoding="utf-8")
    topology = resolve_topology(root)
    assert len(topology.coils) == len(COILS["coils"]) and all(item.parameters == [] for item in topology.coils)
    assert any("research/current.yaml 读取失败" in issue for issue in topology.issues)


def test_wiring_that_disagrees_with_mapping_is_mismatch(tmp_path):
    topology = resolve_topology(write_root(tmp_path, {**FULL, "Y_magnetic_field": Y_ON_DG}))
    y = by_key(topology)["Y_magnetic_field"]
    assert y.wiring.status == "mismatch" and y.wiring.peers == []
    assert [endpoint_text(item) for item in y.wiring.coil_sources] == ["MFLI 锁相放大器 / Signal Output / V"]
    assert "线圈接在 MFLI 锁相放大器 / Signal Output / V" in y.wiring.reason


def test_port_connected_to_other_object_is_mismatch(tmp_path):
    links = [link("王湾xy", "ch1 / CH1 Output", "Y 小场线圈", "驱动输入")]
    x = by_key(resolve_topology(write_root(tmp_path, {"X_magnetic_field": X_ON_DG}, links=links)))["X_magnetic_field"]
    assert x.wiring.status == "mismatch"
    assert [endpoint_text(item) for item in x.wiring.peers] == ["Y 小场线圈 / 驱动输入"]


def test_mfli_without_profile_or_object_device_id_is_unprofiled(tmp_path):
    objects = [dict(item) for item in OBJECTS]
    objects[-1].pop("device_id")
    y = by_key(resolve_topology(write_root(tmp_path, FULL, objects=objects)))["Y_magnetic_field"]
    assert y.wiring.status == "unprofiled" and y.wiring.port is None
    assert "mfli_lab 没有端口档案，接线对象也未标注该 device_id" in y.wiring.reason


def test_alias_only_mapping_is_listed_under_canonical_key(tmp_path):
    items = by_key(resolve_topology(write_root(tmp_path, {"rf_coil": Y_ON_MFLI, "lockin_demod0": DEMOD0})))
    assert list(items) == ["Y_magnetic_field", "lockin_demod0"]
    assert items["Y_magnetic_field"].aliases == ["rf_coil"]


def test_unreadable_wiring_and_coils_degrade_to_issues(tmp_path):
    root = write_root(tmp_path, FULL, coils=None)
    (root / "params" / "coils.yaml").write_text("schema_version: 9\n", encoding="utf-8")
    (root / "params" / "wiring.yaml").write_text("schema_version: 2\nsite: {}\n", encoding="utf-8")
    topology = resolve_topology(root)
    assert any("线圈台账不可用" in issue for issue in topology.issues)
    assert any("接线清单读取失败" in issue for issue in topology.issues)
    x = by_key(topology)["X_magnetic_field"]
    assert x.coils[0].registered is False and x.loop.registered is False
    assert x.wiring.status == "unprofiled" and "接线清单读取失败" in x.wiring.reason


def test_broken_mapping_raises(tmp_path):
    root = write_root(tmp_path, {"X_magnetic_field": {**X_ON_DG, "device_id": "missing"}})
    with pytest.raises(SetupTopologyError, match="设备映射或设备库无法解析"):
        resolve_topology(root)


# ---------------------------------------------------------------- 预检钩子与实验可运行性


def definition(experiment_id: str, keys: tuple[str, ...], drives: dict | None = None,
               beam_geometry: str | None = None) -> ExperimentDefinition:
    return ExperimentDefinition(
        id=experiment_id, title=experiment_id, category="测试", family="测试", variant="测试", description="",
        data_type="Demo", required_devices=(), required_mapping_keys=keys, drive_requirements=drives or {},
        beam_geometry=beam_geometry,
    )


def test_wiring_reminders_cover_drive_keys_only(tmp_path):
    exp = definition("demo", ("Y_magnetic_field", "Time_sequence_2", "lockin_demod0"), {"Y_magnetic_field": {"sine"}})
    mismatch = resolve_topology(write_root(tmp_path / "a", {**FULL, "Y_magnetic_field": Y_ON_DG}))
    # 未标线圈、也没声明驱动能力的键（触发、解调器）不在核对范围内。
    [reminder] = wiring_reminders(exp, mismatch)
    assert reminder.startswith("Y_magnetic_field 接线记录与映射不一致") and "「换端口」里更新记录" in reminder

    objects = [dict(item) for item in OBJECTS]
    objects[-1].pop("device_id")
    unprofiled = resolve_topology(write_root(tmp_path / "b", FULL, objects=objects))
    [reminder] = wiring_reminders(definition("rf", ("rf_coil",)), unprofiled)
    assert reminder.startswith("Y_magnetic_field 未核对接线")
    assert wiring_reminders(exp, resolve_topology(write_root(tmp_path / "c", FULL))) == []


def test_reminder_names_a_place_where_the_record_can_be_changed(tmp_path):
    """GS200 不能在拓扑页换端口，提醒改 params/wiring.yaml。"""
    links = [item for item in CURRENT_LINKS if item["a"]["device"] != "GS200 主磁场电流源"]
    [reminder] = wiring_reminders(
        definition("main", ("main_magnetic_field",)), resolve_topology(write_root(tmp_path, FULL, links=links)))
    assert "params/wiring.yaml 的 current" in reminder and "换端口" not in reminder


def test_unchecked_keys_share_one_reminder(tmp_path):
    """接线清单读不出时只提醒一次，YAML 错误压成一行。"""
    root = write_root(tmp_path, FULL)
    (root / "params" / "wiring.yaml").write_text("current: [\n  a: {\n", encoding="utf-8")
    [reminder] = wiring_reminders(
        definition("xy", ("X_magnetic_field", "Y_magnetic_field")), resolve_topology(root))
    assert reminder.startswith("X_magnetic_field、Y_magnetic_field 未核对接线：接线清单读取失败") and "\n" not in reminder


def test_wiring_record_is_checked_only_for_its_own_setup(tmp_path):
    """接线记录只写使用 params/mapping.yaml 的装置；别的装置不核对、不提醒，也不列为问题。"""
    root = write_root(tmp_path, {**FULL, "Y_magnetic_field": Y_ON_DG})
    other = root / "params" / "setups" / "lhc" / "mapping.yaml"
    other.parent.mkdir(parents=True)
    other.write_bytes((root / "params" / "mapping.yaml").read_bytes())
    setups = {"default": {"label": "王湾装置", "mapping_file": "params/mapping.yaml"},
              "lhc": {"label": "LHC 装置", "mapping_file": "params/setups/lhc/mapping.yaml"}}
    (root / "params" / "setups.yaml").write_text(
        yaml.safe_dump({"schema_version": 1, "active": "lhc", "setups": setups}, allow_unicode=True), encoding="utf-8")
    topology = resolve_topology(root)
    assert topology.wiring_note == "接线记录写的是「王湾装置」，「LHC 装置」没有接线记录，不核对接线"
    assert topology.issues == [] and topology.wiring_revision is None
    assert {item.wiring.status for item in topology.quantities} == {"unprofiled"}
    assert by_key(topology)["Y_magnetic_field"].wiring.reason == topology.wiring_note
    assert wiring_reminders(definition("rf", ("Y_magnetic_field",)), topology) == []


def test_runnability_combines_mapping_capabilities_and_wiring(tmp_path, monkeypatch):
    root = write_root(tmp_path, FULL)
    monkeypatch.chdir(root)  # _mapping_errors 按工作目录定位项目根
    experiments = [
        definition("sine-y", ("Y_magnetic_field", "lockin_demod0"), {"Y_magnetic_field": {"sine"}}),
        definition("burst-y", ("Y_magnetic_field",), {"Y_magnetic_field": {"infinite_burst", "arbitrary"}}),
        definition("missing", ("Probe_AOM_AM",)),
    ]
    report = setup_topology_report(root, experiments)
    result = {item.id: item for item in report.experiments}
    assert result["sine-y"].runnable is True and result["sine-y"].errors == []
    assert result["sine-y"].drives[0].model_dump() == {
        "key": "Y_magnetic_field", "needs": ["sine"], "have": ["dc", "sine"], "missing": []}
    burst = result["burst-y"]
    assert burst.runnable is False
    assert burst.drives[0].missing == ["infinite_burst", "arbitrary"]
    assert any("Y_magnetic_field" in error and "改法" in error for error in burst.errors)
    assert result["missing"].errors == ["实验缺少物理量映射: Probe_AOM_AM"]
    assert report.capability_labels["mfmod"] == "MF-MOD 调相"
    assert by_key(report)["Y_magnetic_field"].capabilities == ["dc", "sine"]


def test_wiring_mismatch_is_a_reminder_and_keeps_experiment_runnable(tmp_path):
    topology = resolve_topology(write_root(tmp_path, {**FULL, "Y_magnetic_field": Y_ON_DG}))
    [item] = experiment_runnability(
        topology, [definition("sine-y", ("Y_magnetic_field",), {"Y_magnetic_field": {"sine"}})],
        mapping_errors=lambda _: [])
    assert item.runnable is True and item.errors == []
    assert item.warnings[0].startswith("Y_magnetic_field 接线记录与映射不一致")
    assert item.keys == ["Y_magnetic_field"]


def register_beam(root: Path, geometry: str | None) -> Path:
    setup = {"label": "王湾装置", "mapping_file": "params/mapping.yaml", **({"beam_geometry": geometry} if geometry else {})}
    (root / "params" / "setups.yaml").write_text(
        yaml.safe_dump({"schema_version": 1, "active": "default", "setups": {"default": setup}}, allow_unicode=True), encoding="utf-8")
    return root


def test_beam_geometry_mismatch_is_only_a_reminder(tmp_path):
    """光路不符写明要哪种、现在是哪种、在哪里改登记；任一边没登记时不提醒。"""
    root = register_beam(write_root(tmp_path, FULL), "mx")
    topology = resolve_topology(root)
    assert topology.beam_geometry == "mx"
    bell_bloom = definition("bb", ("lockin_demod0",), beam_geometry="bell-bloom")
    [item] = experiment_runnability(topology, [bell_bloom], mapping_errors=lambda _: [])
    assert item.runnable is True and item.errors == [] and item.beam_geometry == "bell-bloom"
    [warning] = item.warnings
    assert warning == bell_bloom.run_warnings(root)[0]
    assert warning.startswith("这个实验要 Bell-Bloom 光路") and "「王湾装置」登记的是 Mx 光路" in warning and "装置拓扑页" in warning
    assert run_reminders(definition("mx", ("lockin_demod0",), beam_geometry="mx"), topology) == []
    assert run_reminders(definition("any", ("lockin_demod0",)), topology) == []
    # 没有接线记录时仍核对光路；装置没登记光路时不提醒。
    (root / "params" / "wiring.yaml").unlink()
    assert bell_bloom.run_warnings(root) == [warning]
    assert bell_bloom.run_warnings(register_beam(root, None)) == []


def test_registering_beam_geometry_keeps_cached_mapping_errors(tmp_path):
    """改光路登记不重算各实验能否运行；改映射、登记坏了再修好时重算。"""
    root = register_beam(write_root(tmp_path, FULL), "mx")
    calls = []
    exp = SimpleNamespace(id="demo", _mapping_errors=lambda: calls.append(1) or [])
    cached_mapping_errors(root)(exp)
    cached_mapping_errors(register_beam(root, "bell-bloom"))(exp)
    assert len(calls) == 1
    (root / "params" / "setups.yaml").write_text("[", encoding="utf-8")
    cached_mapping_errors(root)(exp)
    cached_mapping_errors(register_beam(root, "mx"))(exp)
    assert len(calls) == 2
    os.utime(root / "params" / "mapping.yaml", ns=(1, 1))
    cached_mapping_errors(root)(exp)
    assert len(calls) == 3


def test_pump_gated_experiments_declare_their_beam_geometry():
    """用到 Pump 载波与门控的实验都要写明光路；投影噪声还没确认，确认后从名单里去掉。"""
    unconfirmed = {"projection-noise"}
    experiments = {item.id: item for item in list_experiments()}
    gated = {key for key, item in experiments.items() if {"Pump_modulation", "Time_sequence"} <= set(item.required_mapping_keys)}
    assert {key for key in gated if experiments[key].beam_geometry is None} == unconfirmed
    assert {item.beam_geometry for key, item in experiments.items() if key.startswith("mx-")} == {"mx"}


def test_definition_wiring_warnings_do_not_block_preflight(tmp_path, monkeypatch):
    """运行前提醒：接线记录与映射不一致时提醒，且不进预检错误；记录一致或没有记录时不提醒。"""
    exp = definition("demo", ("Y_magnetic_field", "Time_sequence_2", "lockin_demod0"), {"Y_magnetic_field": {"sine"}})
    moved = write_root(tmp_path / "a", {**FULL, "Y_magnetic_field": Y_ON_DG}, confirmed_on=None)
    [warning] = exp.run_warnings(moved)
    assert warning.startswith("Y_magnetic_field 接线记录与映射不一致")
    monkeypatch.chdir(moved)  # 预检按工作目录定位项目根
    assert not any("接线" in error for error in exp.preflight({}))

    assert exp.run_warnings(write_root(tmp_path / "b", FULL)) == []
    assert exp.run_warnings(tmp_path / "no_params") == []


def test_unexpected_error_while_checking_wiring_is_only_a_reminder(tmp_path, monkeypatch):
    def boom(*_args, **_kwargs):
        raise RuntimeError("意外")

    monkeypatch.setattr("lab_workflows.setup_topology.resolve_topology", boom)
    exp = definition("demo", ("Y_magnetic_field",))
    assert exp.run_warnings(write_root(tmp_path, FULL)) == ["未能核对光路与接线：意外"]
