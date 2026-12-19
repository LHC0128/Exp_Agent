"""换端口的假配置回归：可选项、校验、三份记录同步写入、失败恢复与台账注释保留；不连接仪器。"""
from __future__ import annotations

import datetime as dt
from pathlib import Path

import pytest
import yaml

from lab_workflows import drive_reassign, experiments
from lab_workflows.coil_registry import load_coil_registry
from lab_workflows.drive_reassign import (
    DriveChange, DriveChangeRejected, DriveNotReassignable, DriveReassignError, UnknownDrive, append_loop,
    apply_drive_change, drive_options, preview_drive_change,
)
from lab_workflows.instrument_config import RevisionConflict
from lab_workflows.setup_topology import resolve_topology
from lab_workflows.test_setup_topology import CURRENT_LINKS, FULL, X_ON_DG, Y_ON_DG, definition, link, write_root
from lab_workflows.wiring import WiringStorageError, diff_wiring, read_wiring

FILES = ("mapping.yaml", "coils.yaml", "wiring.yaml")
TODAY = dt.date.today()
X, Y, Z = "X_magnetic_field", "Y_magnetic_field", "Z_magnetic_field"
NEW_LOOP = {"label": "Y 通道 DG 驱动（50 Ω）", "series": [{"name": "串联电阻", "ohm": 50}, {"name": "接头", "ohm": None}],
            "note": "用户口述：换成 50 Ω"}


@pytest.fixture(autouse=True)
def registered_experiments(monkeypatch):
    """固定的实验清单：要外触发 Burst 的 Y、只要正弦的 Y、未声明能力的 X、与 Y 无关的触发。"""
    items = [
        definition("y-burst", (Y,), {Y: {"infinite_burst"}}),
        definition("y-sine", (Y,), {Y: {"sine"}}),
        definition("x-burst", (X,), {X: {"infinite_burst"}}),
        definition("x-sine", (X,), {X: {"sine"}}),
        definition("x-undeclared", (X,)),
        definition("trigger", ("Time_sequence_2",)),
    ]
    monkeypatch.setattr(experiments, "list_experiments", lambda: items)


def commented_coils(root: Path) -> bytes:
    """把台账改成带注释的 CRLF 文件，返回原字节。"""
    path = root / "params" / "coils.yaml"
    text = path.read_text(encoding="utf-8").replace("\r\n", "\n")
    text = "# 线圈台账：手写注释\n" + text.replace("loops:\n", "loops:\n  # 换电阻时新增一条\n") + "# 文件末尾注释\n"
    raw = text.replace("\n", "\r\n").encode("utf-8")
    path.write_bytes(raw)
    return raw


def snapshot(root: Path) -> dict[str, bytes]:
    return {name: (root / "params" / name).read_bytes() for name in FILES}


def change(root: Path, key: str, device: str, kind: str, index: int, **fields) -> DriveChange:
    options = drive_options(root, key)
    revisions = {name: getattr(options, name)
                 for name in ("setup_id", "mapping_revision", "wiring_revision", "coils_revision")}
    return DriveChange(**{"device_id": device, "endpoint": {"kind": kind, "index": index}, **revisions, **fields})


def to_dg(root: Path, **fields) -> DriveChange:
    """Y 从 MFLI 换到王湾xy CH2。"""
    return change(root, Y, "dg_xy", "channel", 2, **{"coil": "cos-y", "new_loop": NEW_LOOP, **fields})


def load(root: Path, name: str) -> dict:
    return yaml.safe_load((root / "params" / name).read_text(encoding="utf-8"))


def links_of(root: Path) -> list[dict]:
    return load(root, "wiring.yaml")["current"]["links"]


# ---------------------------------------------------------------- 可选项


def test_options_list_ports_coaxial_coils_loops_and_occupants(tmp_path):
    options = drive_options(write_root(tmp_path, FULL), Y)
    ports = {(item.device_id, item.endpoint.kind, item.endpoint.index): item for item in options.ports}
    assert list(ports) == [("dg_xy", "channel", 1), ("dg_xy", "channel", 2), ("dg_z", "channel", 1),
                           ("dg_z", "channel", 2), ("mfli_lab", "signal_output", 0)]
    assert [item.key for item in ports["dg_z", "channel", 2].occupied_by] == ["Time_sequence_2"]
    assert ports["dg_xy", "channel", 2].occupied_by == [] and ports["dg_xy", "channel", 2].short_text == "王湾xy CH2"
    assert "infinite_burst" in ports["dg_xy", "channel", 2].capabilities
    mfli = ports["mfli_lab", "signal_output", 0]
    assert mfli.current and mfli.occupied_by == [] and mfli.capabilities == ["dc", "sine"]
    assert {item.id: item.current for item in options.coils} == {"hh-y": True, "cos-y": True}
    assert [item.id for item in options.loops if item.current] == ["y-mfli"]
    assert next(item for item in options.loops if item.id == "z-dg").series_ohm == 70.0
    assert options.current.model_dump() == {
        "device_id": "mfli_lab", "short_text": "MFLI 锁相放大器 输出 1", "endpoint": {"kind": "signal_output", "index": 0},
        "coils": ["hh-y", "cos-y"], "loop": "y-mfli"}
    assert options.capability_labels["sine"] == "普通正弦"


def test_quantity_without_coil_has_no_coil_or_loop_options(tmp_path):
    options = drive_options(write_root(tmp_path, FULL), "Time_sequence_2")
    assert options.coils == [] and options.loops == [] and options.current.coils == []


def test_alias_resolves_to_canonical_entry(tmp_path):
    root = write_root(tmp_path, {"rf_coil": FULL[Y], "lockin_demod0": FULL["lockin_demod0"]})
    assert drive_options(root, "rf_coil").key == Y
    apply_drive_change(root, Y, to_dg(root, new_loop=None, loop="y-dg"))
    assert load(root, "mapping.yaml")["mapping"]["rf_coil"]["device_id"] == "dg_xy"


@pytest.mark.parametrize("key", ["main_magnetic_field", "lockin_demod0"])
def test_unsupported_endpoints_point_to_mapping_page(tmp_path, key):
    with pytest.raises(DriveNotReassignable, match="物理量映射"):
        drive_options(write_root(tmp_path, FULL), key)


def test_channel_of_other_instruments_is_not_reassignable(tmp_path):
    """TEC 也用 channel 端点，不能换到信号源输出上。"""
    root = write_root(tmp_path, {**FULL, "temperature": {
        "instrument": "tec_controller", "device_id": "tec", "endpoint": {"kind": "channel", "index": 1}}})
    devices = load(root, "devices.yaml")
    devices["devices"]["tec"] = {"instrument": "tec_controller", "model": "TEC", "label": "温控", "resource": "COM9"}
    (root / "params" / "devices.yaml").write_text(yaml.safe_dump(devices, allow_unicode=True), encoding="utf-8")
    with pytest.raises(DriveNotReassignable):
        drive_options(root, "temperature")


def test_unknown_key_and_unreadable_files(tmp_path):
    root = write_root(tmp_path, FULL)
    with pytest.raises(UnknownDrive):
        drive_options(root, "nope")
    (root / "params" / "wiring.yaml").write_text("schema_version: 2\n", encoding="utf-8")
    with pytest.raises(DriveReassignError, match="配置读取失败"):
        drive_options(root, Y)


# ---------------------------------------------------------------- 正常换端口


def test_change_updates_mapping_coils_and_wiring_together(tmp_path):
    root = write_root(tmp_path, FULL)
    raw = commented_coils(root)
    before, wiring_before = load(root, "mapping.yaml"), load(root, "wiring.yaml")
    request = to_dg(root)
    files = snapshot(root)
    preview = preview_drive_change(root, Y, request)
    assert preview.errors == [] and snapshot(root) == files
    loop_id = f"y-dg-{TODAY:%Y%m%d}"
    assert preview.changes == [
        "驱动端口：MFLI 锁相放大器 输出 1 → 王湾xy CH2", "线圈：候选 亥姆霍兹线圈 y、Cosine 线圈 Y，确认为 Cosine 线圈 Y",
        "回路：Y 通道 MFLI 驱动 → Y 通道 DG 驱动（50 Ω）", f"线圈台账新增回路 {loop_id}：串联电阻 50 Ω + 接头 阻值未知"]
    assert preview.unplug == ["MFLI 锁相放大器 / Signal Output / V ↔ Y 小场线圈 / 驱动输入"]
    assert preview.plug == ["王湾xy / ch2 / CH2 Output ↔ Y 小场线圈 / 驱动输入"]
    assert [item.id for item in preview.experiments_gain] == ["y-burst"] and preview.experiments_lose == []

    assert apply_drive_change(root, Y, request) == preview
    mapping = load(root, "mapping.yaml")["mapping"]
    assert mapping[Y] == {**FULL[Y], "instrument": "signal_generator", "device_id": "dg_xy",
                          "endpoint": {"kind": "channel", "index": 2}, "coil": "cos-y", "loop": loop_id}
    assert {key: value for key, value in mapping.items() if key != Y} == {
        key: value for key, value in before["mapping"].items() if key != Y}

    # 台账：原有内容（含注释与 CRLF）逐字节保留，只在 loops 末尾多出一段。
    coils = (root / "params" / "coils.yaml").read_bytes()
    tail = "# 文件末尾注释\r\n".encode()
    head = raw[:-len(tail)]
    assert coils.startswith(head) and coils.endswith(tail)
    assert b"\n" not in coils.replace(b"\r\n", b"")
    assert load_coil_registry(root)["loops"][loop_id] == {
        **NEW_LOOP, "status": "recalled", "since": TODAY.isoformat()}

    # 接线：线缆换到新端口，其余连线、片段与目标不动，旧的确认日期清掉。
    wiring = load(root, "wiring.yaml")
    assert wiring["current"]["links"][1] == link("王湾xy", "ch2 / CH2 Output", "Y 小场线圈", "驱动输入", kind="cable")
    assert len(wiring["current"]["links"]) == len(CURRENT_LINKS) and wiring["current"]["confirmed_on"] is None
    names = [[(item["name"], item.get("ports", [])) for item in document["objects"]] for document in (wiring, wiring_before)]
    assert names[0] == names[1] and wiring["targets"] == {}
    quantity = resolve_topology(root).quantity(Y)
    assert quantity.wiring.status == "consistent" and quantity.loop.id == loop_id


Y_FROM_MFLI = link("MFLI 锁相放大器", "Signal Output / V", "Y 小场线圈", "驱动输入", kind="cable")
Y_FROM_DG = link("王湾xy", "ch2 / CH2 Output", "Y 小场线圈", "驱动输入", kind="cable")
X_FROM_DG = link("王湾xy", "ch1 / CH1 Output", "X 小场线圈", "驱动输入", kind="cable")


def with_targets(root: Path) -> Path:
    """加三个实验目标：经片段接 Y、独有连线接 Y（新端口另接示波器）、与 Y 无关。"""
    own = lambda *links, use=(): {"use": list(use), "links": list(links), "settings": []}  # noqa: E731
    document = load(root, "wiring.yaml") | {
        "fragments": {"小场线圈": {"links": [X_FROM_DG, Y_FROM_MFLI], "settings": []}},
        "targets": {"shared": own(use=["小场线圈"]),
                    "own": own(Y_FROM_MFLI, link("王湾xy", "ch2 / CH2 Output", "示波器", "CH2 探头", kind="cable")),
                    "other": own(X_FROM_DG)}}
    (root / "params" / "wiring.yaml").write_text(yaml.safe_dump(document, allow_unicode=True), encoding="utf-8")
    return root


def test_experiment_targets_follow_the_new_port(tmp_path):
    """目标接线也换到新端口，否则「接线清单」会要求把线接回旧端口；无关的连线与目标不动。"""
    root = with_targets(write_root(tmp_path, FULL))
    preview = apply_drive_change(root, Y, to_dg(root))
    assert preview.changes[-1] == "实验目标接线跟着改到新端口：own、shared"
    assert [item for item in preview.warnings if "目标接线" in item] == [
        "实验 own 的目标接线里，新端口原来还接着 示波器 / CH2 探头，请核对 params/wiring.yaml"]
    saved = load(root, "wiring.yaml")
    assert saved["fragments"]["小场线圈"]["links"] == [X_FROM_DG, Y_FROM_DG]
    assert saved["targets"]["own"]["links"][0] == Y_FROM_DG and saved["targets"]["other"]["links"] == [X_FROM_DG]
    document = read_wiring(root)
    diff = diff_wiring(document.current, document.expanded["shared"])
    assert diff.add == [] and all("Y 小场线圈" not in item.text() for item in diff.remove)


def test_targets_follow_even_when_current_wiring_is_already_right(tmp_path):
    root = with_targets(write_root(tmp_path, FULL, links=[*CURRENT_LINKS[:1], Y_FROM_DG, *CURRENT_LINKS[2:]]))
    current = load(root, "wiring.yaml")["current"]["links"]
    preview = apply_drive_change(root, Y, to_dg(root))
    assert preview.unplug == preview.plug == []
    saved = load(root, "wiring.yaml")
    assert [(item["a"], item["b"]) for item in saved["current"]["links"]] == [(item["a"], item["b"]) for item in current]
    assert Y_FROM_DG in saved["fragments"]["小场线圈"]["links"]


# ---------------------------------------------------------------- 按映射补正接线记录


def same_port(root: Path, **fields) -> DriveChange:
    return change(root, X, "dg_xy", "channel", 1, **{"coil": "cos-x", "loop": "x-dg", **fields})


CONFIRMED = {**FULL, X: {**X_ON_DG, "coil": "cos-x"}}


@pytest.mark.parametrize("links, unplug", [
    (CURRENT_LINKS[1:], []),
    ([link("王湾xy", "ch2 / CH2 Output", "X 小场线圈", "驱动输入"), *CURRENT_LINKS[1:]],
     ["王湾xy / ch2 / CH2 Output ↔ X 小场线圈 / 驱动输入"]),
])
def test_mismatched_record_is_fixed_without_changing_the_port(tmp_path, links, unplug):
    """记录里缺这根线、或写在别的端口上：端口不改也能保存，只更新接线记录。"""
    root = write_root(tmp_path, CONFIRMED, links=links)
    assert drive_options(root, X).wiring_mismatch.startswith("王湾xy / ch1 / CH1 Output 没有接到X 小场线圈")
    before = snapshot(root)
    preview = apply_drive_change(root, X, same_port(root))
    assert preview.errors == [] and preview.unplug == unplug
    assert preview.plug == ["王湾xy / ch1 / CH1 Output ↔ X 小场线圈 / 驱动输入"]
    assert preview.changes == [f"接线记录按映射补正：{preview.plug[0]}"]
    assert any("请核对实物接线" in item for item in preview.warnings)
    after = snapshot(root)
    assert after["mapping.yaml"] == before["mapping.yaml"] and after["coils.yaml"] == before["coils.yaml"]
    assert resolve_topology(root).quantity(X).wiring.status == "consistent"
    assert drive_options(root, X).wiring_mismatch is None


def test_record_fix_that_cannot_be_decided_is_refused(tmp_path):
    """线圈的线写在别的物理量正在用的端口上：不自动拆，说明去哪里改。"""
    links = [link("王湾z", "ch2 / CH2 Output", "X 小场线圈", "驱动输入"), *CURRENT_LINKS[1:]]
    root = write_root(tmp_path, CONFIRMED, links=links)
    files = snapshot(root)
    [error] = preview_drive_change(root, X, same_port(root)).errors
    assert "判断不了" in error and "params/wiring.yaml" in error and "时序" not in error
    with pytest.raises(DriveChangeRejected):
        apply_drive_change(root, X, same_port(root))
    assert snapshot(root) == files


def test_port_change_adds_the_cable_missing_from_the_record(tmp_path):
    root = write_root(tmp_path, FULL, links=[CURRENT_LINKS[0], *CURRENT_LINKS[2:]])
    preview = apply_drive_change(root, Y, to_dg(root))
    assert preview.unplug == [] and preview.plug == ["王湾xy / ch2 / CH2 Output ↔ Y 小场线圈 / 驱动输入"]
    assert resolve_topology(root).quantity(Y).wiring.status == "consistent"


# ---------------------------------------------------------------- 多套装置


def add_setup(root: Path, *, active: str) -> Path:
    """登记第二套装置，映射文件与默认装置内容逐字节相同。"""
    other = root / "params" / "setups" / "lhc" / "mapping.yaml"
    other.parent.mkdir(parents=True, exist_ok=True)
    other.write_bytes((root / "params" / "mapping.yaml").read_bytes())
    (root / "params" / "setups.yaml").write_text(yaml.safe_dump({"schema_version": 1, "active": active, "setups": {
        "default": {"label": "王湾装置", "mapping_file": "params/mapping.yaml", "archived": False},
        "lhc": {"label": "LHC 装置", "mapping_file": "params/setups/lhc/mapping.yaml", "archived": False},
    }}, allow_unicode=True), encoding="utf-8")
    return other


def test_other_setup_changes_only_its_own_mapping(tmp_path):
    root = write_root(tmp_path, FULL)
    other = add_setup(root, active="lhc")
    before = snapshot(root)
    preview = apply_drive_change(root, Y, to_dg(root, new_loop=None, loop="y-dg"))
    assert preview.unplug == preview.plug == [] and any("只改映射" in item for item in preview.warnings)
    assert snapshot(root) == before
    assert yaml.safe_load(other.read_text(encoding="utf-8"))["mapping"][Y]["device_id"] == "dg_xy"


def test_request_made_for_another_setup_is_a_conflict(tmp_path):
    """两套装置的映射内容相同，修订号也相同，靠装置 ID 区分。"""
    root = write_root(tmp_path, FULL)
    add_setup(root, active="default")
    request = to_dg(root)
    other = add_setup(root, active="lhc")
    files = {**snapshot(root), "other": other.read_bytes()}
    with pytest.raises(RevisionConflict, match="当前装置已切换为「LHC 装置」"):
        apply_drive_change(root, Y, request)
    assert {**snapshot(root), "other": other.read_bytes()} == files


def test_existing_cables_on_new_port_are_unplugged_and_trigger_stays(tmp_path):
    links = [*CURRENT_LINKS, link("王湾xy", "ch2 / CH2 Output", "示波器", "CH2 探头")]
    root = write_root(tmp_path, FULL, links=links)
    preview = apply_drive_change(root, X, change(root, X, "dg_xy", "channel", 2, coil="cos-x", loop="x-dg"))
    assert preview.unplug == ["王湾xy / ch1 / CH1 Output ↔ X 小场线圈 / 驱动输入", "王湾xy / ch2 / CH2 Output ↔ 示波器 / CH2 探头"]
    assert preview.plug == ["王湾xy / ch2 / CH2 Output ↔ X 小场线圈 / 驱动输入"]
    # 外触发接在原通道的 External 上，不随输出移动，只提醒。
    assert any("ch1 / CH1 External 仍接着 Time_sequence_2" in item for item in preview.warnings)
    assert link("王湾z", "ch2 / CH2 Output", "王湾xy", "ch1 / CH1 External", kind="cable") in links_of(root)
    assert all(item["b"]["device"] != "示波器" or item["a"]["device"] == "采样电阻" for item in links_of(root))


def test_all_cables_of_a_shared_output_move(tmp_path):
    """Z 的输出口同时接阻尼电阻与返回地，两根都移到新端口。"""
    root = write_root(tmp_path, {key: value for key, value in FULL.items() if key != X}, links=CURRENT_LINKS[1:])
    preview = apply_drive_change(root, Z, change(root, Z, "dg_xy", "channel", 1, coil="z14", loop="z-dg"))
    assert len(preview.unplug) == len(preview.plug) == 2
    assert all(item.startswith("王湾xy / ch1 / CH1 Output ↔ ") for item in preview.plug)
    assert resolve_topology(root).quantity(Z).wiring.status == "consistent"


def test_moved_cable_note_is_reported(tmp_path):
    noted = [{**item, "note": "由此输出的 offset 提供偏置"} if item["a"]["device"] == "MFLI 锁相放大器" else item
             for item in CURRENT_LINKS]
    root = write_root(tmp_path, FULL, links=noted)
    preview = apply_drive_change(root, Y, to_dg(root))
    assert "连线备注随线缆照搬，请核对是否仍适用：由此输出的 offset 提供偏置" in preview.warnings
    assert [item["note"] for item in links_of(root) if item["a"]["device"] == "王湾xy" and item.get("note")]


def test_wiring_already_recorded_at_new_port_is_kept(tmp_path):
    """接线记录已经写着 MFLI → Y 线圈、映射还停在 DG 时，只改映射。"""
    root = write_root(tmp_path, {**FULL, Y: Y_ON_DG})
    wiring = (root / "params" / "wiring.yaml").read_bytes()
    preview = apply_drive_change(root, Y, change(root, Y, "mfli_lab", "signal_output", 0, coil="cos-y", loop="y-mfli"))
    assert preview.unplug == preview.plug == [] and any("新端口已经接到Y 小场线圈" in item for item in preview.warnings)
    assert (root / "params" / "wiring.yaml").read_bytes() == wiring
    assert resolve_topology(root).quantity(Y).wiring.status == "consistent"


def test_losing_capabilities_lists_declared_and_undeclared_experiments(tmp_path):
    """换到 MFLI 后缺外触发 Burst 的实验，以及未声明能力、预检只认信号源的实验都列入。"""
    root = write_root(tmp_path, {X: X_ON_DG, "lockin_demod0": FULL["lockin_demod0"]}, links=CURRENT_LINKS[:1])
    preview = preview_drive_change(root, X, change(root, X, "mfli_lab", "signal_output", 0, coil="cos-x", loop="x-dg"))
    assert preview.errors == [] and preview.experiments_gain == []
    assert [item.id for item in preview.experiments_lose] == ["x-burst", "x-undeclared"]
    assert any("信号源类型变了而回路没改" in item for item in preview.warnings)


def test_coil_only_change_lists_coil_end_and_leaves_wiring(tmp_path):
    root = write_root(tmp_path, {**FULL, X: {**X_ON_DG, "coil": "hh-x"}})
    wiring = (root / "params" / "wiring.yaml").read_bytes()
    preview = apply_drive_change(root, X, change(root, X, "dg_xy", "channel", 1, coil="cos-x", loop="x-dg"))
    assert preview.changes == ["线圈：亥姆霍兹线圈 x → Cosine 线圈 X"]
    assert (preview.unplug, preview.plug) == (["线圈端：拆下 亥姆霍兹线圈 x"], ["线圈端：接上 Cosine 线圈 X"])
    assert (root / "params" / "wiring.yaml").read_bytes() == wiring
    assert load(root, "mapping.yaml")["mapping"][X]["coil"] == "cos-x"


def test_coil_shared_with_another_source_is_reported(tmp_path):
    root = write_root(tmp_path, FULL)
    preview = preview_drive_change(root, Z, change(root, Z, "dg_z", "channel", 1, coil="main", loop=None))
    assert preview.errors == []
    assert any("主磁场线圈 同时标在 main_magnetic_field 上" in item for item in preview.warnings)
    assert any("保存后接线记录仍对不上" in item for item in preview.warnings)
    assert "回路：Z 通道 DG 直驱 → 未标" in preview.changes


# ---------------------------------------------------------------- 拒绝


def with_constraints(root: Path, **groups) -> Path:
    document = load(root, "mapping.yaml") | {"constraints": groups}
    (root / "params" / "mapping.yaml").write_text(yaml.safe_dump(document, allow_unicode=True), encoding="utf-8")
    return root


@pytest.mark.parametrize("fields, message", [
    ({"device_id": "dg_z"}, "王湾z CH2 已被 时序信号2（Time_sequence_2） 占用"),
    ({"device_id": "dg_unknown"}, "设备库里没有端口"),
    ({"endpoint": {"kind": "channel", "index": 3}}, "设备库里没有端口"),
    ({"coil": None, "new_loop": None}, "请选定所接的线圈"),
    ({"coil": "cos-x"}, "同轴"),
    ({"loop": "y-dg"}, "只能选一个"),
    ({"new_loop": None, "loop": "missing"}, "台账里没有回路 missing"),
    ({"new_loop": {**NEW_LOOP, "note": " "}}, "note"),
    ({"new_loop": {**NEW_LOOP, "series": [{"name": "串联电阻", "ohm": -1}]}}, "ohm"),
    ({"device_id": "mfli_lab", "endpoint": {"kind": "signal_output", "index": 0}, "new_loop": None, "loop": "y-mfli"},
     "没有要保存的改动"),
])
def test_invalid_changes_are_rejected_without_writing(tmp_path, fields, message):
    root = write_root(tmp_path, {**FULL, Y: {**FULL[Y], "coil": "cos-y"}})
    request = to_dg(root, **fields)
    files = snapshot(root)
    preview = preview_drive_change(root, Y, request)
    assert any(message in item for item in preview.errors), preview.errors
    assert preview.changes == preview.unplug == preview.plug == []
    with pytest.raises(DriveChangeRejected, match=message):
        apply_drive_change(root, Y, request)
    assert snapshot(root) == files


def test_group_constraints_are_enforced(tmp_path):
    shared = {"shared_channel_groups": {"trigger": ["Time_sequence_2", "Trigger_copy"]}}
    root = with_constraints(
        write_root(tmp_path / "a", {**FULL, "Trigger_copy": FULL["Time_sequence_2"]}), **shared)
    errors = preview_drive_change(root, "Time_sequence_2", change(root, "Time_sequence_2", "dg_xy", "channel", 2)).errors
    assert "共享通道组 trigger" in errors[0]
    root = with_constraints(write_root(tmp_path / "b", FULL), colocation_groups={"z": [Z, "Time_sequence_2"]})
    errors = preview_drive_change(root, "Time_sequence_2", change(root, "Time_sequence_2", "dg_xy", "channel", 2)).errors
    assert "同机组 z" in errors[0] and "物理量映射" in errors[0]


def test_coil_fields_are_refused_for_quantities_without_coil(tmp_path):
    root = write_root(tmp_path, FULL)
    request = change(root, "Time_sequence_2", "dg_xy", "channel", 2, coil="cos-x")
    assert preview_drive_change(root, "Time_sequence_2", request).errors == ["该物理量没有标线圈，不能在这里填线圈或回路"]


def test_new_port_without_profile_is_rejected(tmp_path):
    root = write_root(tmp_path, FULL)
    profiles = load(root, "device_ports.yaml")
    profiles["devices"][0]["device_library_id"] = None
    (root / "params" / "device_ports.yaml").write_text(yaml.safe_dump(profiles, allow_unicode=True), encoding="utf-8")
    [error] = preview_drive_change(root, Y, to_dg(root)).errors
    assert "dg_xy 没有端口档案" in error and "设备端口建档" in error


@pytest.mark.parametrize("name", ["mapping_revision", "wiring_revision", "coils_revision"])
def test_stale_revision_is_a_conflict(tmp_path, name):
    root = write_root(tmp_path, FULL)
    request = to_dg(root, **{name: "stale"})
    files = snapshot(root)
    for action in (preview_drive_change, apply_drive_change):
        with pytest.raises(RevisionConflict):
            action(root, Y, request)
    assert snapshot(root) == files


# ---------------------------------------------------------------- 中途失败


@pytest.mark.parametrize("target, error, raised", [
    ("save_physical_mappings", OSError("磁盘已满"), DriveReassignError),
    ("save_physical_mappings", RevisionConflict("映射被改"), RevisionConflict),
    ("save_wiring", WiringStorageError("写入失败"), DriveReassignError),
    ("save_wiring", RevisionConflict("接线被改"), RevisionConflict),
])
def test_failure_midway_restores_original_bytes(tmp_path, monkeypatch, target, error, raised):
    root = write_root(tmp_path, FULL)
    commented_coils(root)
    request = to_dg(root)
    files = snapshot(root)
    reached = []

    def fail(*_args, **_kwargs):
        # 到达失败点时，前面的文件确实已经写入。
        reached.append([name for name in FILES if (root / "params" / name).read_bytes() != files[name]])
        raise error

    monkeypatch.setattr(drive_reassign, target, fail)
    with pytest.raises(raised):
        apply_drive_change(root, Y, request)
    assert reached == [["coils.yaml"] if target == "save_physical_mappings" else ["mapping.yaml", "coils.yaml"]]
    assert snapshot(root) == files
    assert not list((root / "params").glob(".*.tmp"))


def test_restore_does_not_overwrite_a_later_edit(tmp_path, monkeypatch):
    root = write_root(tmp_path, FULL)
    request = to_dg(root)
    files = snapshot(root)
    mapping = root / "params" / "mapping.yaml"

    def edited_then_fail(*_args, **_kwargs):
        mapping.write_bytes(files["mapping.yaml"] + b"# other\n")
        raise WiringStorageError("写入失败")

    monkeypatch.setattr(drive_reassign, "save_wiring", edited_then_fail)
    with pytest.raises(DriveReassignError, match=r"mapping.yaml（已被其他操作再次修改）"):
        apply_drive_change(root, Y, request)
    assert mapping.read_bytes().endswith(b"# other\n")
    assert (root / "params" / "coils.yaml").read_bytes() == files["coils.yaml"]


# ---------------------------------------------------------------- 台账文本追加

LOOP = {"label": "新回路", "series": [], "status": "recalled", "since": TODAY, "note": "第一行\n第二行: 带冒号"}


@pytest.mark.parametrize("text", [
    "loops:\n  a:\n    label: A # 行内注释\ncoils: {}\n",
    "coils: {}\nloops:\n    a:\n        note: |\n            块文本\n            第二行\n",
    "loops:\n  a:\n    series:\n    - name: R\n      ohm: 1\n\n# 末尾说明\n",
    "loops:\n  a:\n    series: [{name: R, ohm: null}]",
    "loops:\r\n  a:\r\n    note:\r\n",
])
def test_append_loop_only_inserts_one_block(text):
    result = append_loop(text.encode(), "b", LOOP).decode()
    expected = yaml.safe_load(text)
    expected["loops"]["b"] = LOOP
    assert yaml.safe_load(result) == expected
    eol = "\r\n" if "\r\n" in text else "\n"
    original = text if text.endswith("\n") else text + eol
    start = next(index for index in range(len(original) + 1)
                 if result.endswith(original[index:]) and result.startswith(original[:index]) and
                 result[index:].lstrip(" ").startswith("b:"))
    assert len(result) > len(original) and result[:start] + result[start + len(result) - len(original):] == original


@pytest.mark.parametrize("text", ["loops: {}\n", "coils: {}\n", "loops: {a: {label: A}}\n", "loops:\n"])
def test_append_loop_refuses_layouts_it_cannot_extend(text):
    with pytest.raises(ValueError, match="手工登记"):
        append_loop(text.encode(), "b", LOOP)
