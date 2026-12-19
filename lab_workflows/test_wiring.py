"""接线清单 v4（片段 + 目标）与 v3 兼容读取的模型、解析、差异与存储回归。"""

import hashlib
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from pydantic import ValidationError
import yaml

from lab_workflows.wiring import (
    RevisionConflict, WiringBody, WiringCurrent, WiringEndpoint, WiringFlatDocument, WiringLink, WiringObject,
    WiringPlan, WiringPortConflict, WiringResponse, WiringSetting, WiringSettingConflict, WiringSettingSpec,
    WiringStorageError, WiringTarget, build_standard_plan, compare_target_wiring, compare_wiring, describe_chain,
    diff_wiring, port_table, read_wiring, read_wiring_revision, read_wiring_snapshot, render_checklist,
    render_port_table, save_wiring, target_scope, wiring_catalog,
)


def port(port_id: str, name: str, group: str, direction: str = "out", modes: list | None = None) -> dict:
    return {
        "id": port_id, "name": name, "group": group, "signal_type": "electrical", "connector": "BNC",
        "purpose": "", "direction": direction, "modes": modes or [], "selected_mode": None,
    }


CLOCK_MODES = [
    {"id": "internal", "name": "内部参考时钟", "direction": "out"},
    {"id": "external", "name": "外部参考时钟", "direction": "in"},
]

PROFILES = {"schema_version": 1, "devices": [{
    "id": "device-source", "name": "信号源", "model": "DG4000", "device_library_id": "lib-source",
    "ports": [
        port("p-out", "CH1 Output", "ch1"),
        port("p-clock", "10 MHz", "参考时钟", "switchable", CLOCK_MODES),
        port("p-aux-in", "Aux", "辅助输入", "in"),
        port("p-aux-out", "Aux", "辅助输出"),
    ],
}]}

OBJECTS = [{"name": "线圈", "ports": ["驱动输入"], "settings": [{"name": "档位", "options": ["高", "低"]}]}]


def link(device_a: str, port_a: str, device_b: str, port_b: str, **extra) -> dict:
    return {"a": {"device": device_a, "port": port_a}, "b": {"device": device_b, "port": port_b}, **extra}


def document_data(**overrides) -> dict:
    data = {
        "schema_version": 3,
        "objects": OBJECTS,
        "current": {"links": [], "settings": []},
        "targets": {"demo": {
            "links": [link("信号源", "ch1 / CH1 Output", "线圈", "驱动输入", label="驱动")],
            "settings": [{"device": "信号源", "item": "参考时钟 / 10 MHz", "value": "外部参考时钟"}],
        }},
    }
    data.update(overrides)
    return data


def v4(data: dict) -> dict:
    """把 v3 形式的测试数据改成 v4 保存请求：没有片段，目标的连线都算本实验独有。"""
    return {**data, "schema_version": 4, "fragments": data.get("fragments", {})}


class WiringRoot:
    """临时仓库根：写入端口档案与接线清单。"""

    def __init__(self, document: dict | None = None, profiles: dict | None = None) -> None:
        self._temporary = TemporaryDirectory()
        self.root = Path(self._temporary.name)
        (self.root / "params").mkdir()
        if profiles is not None:
            (self.root / "params" / "device_ports.yaml").write_text(
                yaml.safe_dump(profiles, allow_unicode=True, sort_keys=False), encoding="utf-8")
        if document is not None:
            self.write(document)

    def write(self, document: dict) -> None:
        (self.root / "params" / "wiring.yaml").write_text(
            yaml.safe_dump(document, allow_unicode=True, sort_keys=False), encoding="utf-8")

    def close(self) -> None:
        self._temporary.cleanup()


class WiringModelTests(unittest.TestCase):
    def test_link_rejects_same_endpoint(self):
        with self.assertRaises(ValidationError):
            WiringLink(a=WiringEndpoint(device="A", port="p"), b=WiringEndpoint(device="A", port="p"))

    def test_internal_link_must_stay_inside_one_device(self):
        with self.assertRaises(ValidationError):
            WiringLink(a=WiringEndpoint(device="A", port="p"), b=WiringEndpoint(device="B", port="q"), kind="internal")

    def test_internal_link_rejects_cable(self):
        with self.assertRaises(ValidationError):
            WiringLink(a=WiringEndpoint(device="A", port="p"), b=WiringEndpoint(device="A", port="q"),
                       kind="internal", cable="C-01")

    def test_blank_cable_and_note_become_none(self):
        link_model = WiringLink(a=WiringEndpoint(device="A", port="p"), b=WiringEndpoint(device="B", port="q"),
                                cable="  ", note="")
        self.assertIsNone(link_model.cable)
        self.assertIsNone(link_model.note)
        self.assertNotIn("cable", link_model.model_dump())

    def test_object_rejects_duplicate_ports(self):
        with self.assertRaises(ValidationError):
            WiringObject(name="线圈", ports=["驱动输入", "驱动输入"])

    def test_setting_spec_rejects_duplicate_options(self):
        with self.assertRaises(ValidationError):
            WiringSettingSpec(name="档位", options=["高", "高"])


class WiringResolveTests(unittest.TestCase):
    def test_bare_port_name_is_canonicalized(self):
        root = WiringRoot(document_data(targets={"demo": {
            "links": [link("信号源", "CH1 Output", "线圈", "驱动输入")], "settings": [],
        }}), profiles=PROFILES)
        try:
            response = read_wiring(root.root)
            self.assertEqual(response.issues, [])
            self.assertEqual(response.targets["demo"].links[0].a.port, "ch1 / CH1 Output")
        finally:
            root.close()

    def test_ambiguous_bare_port_name_reports_issue(self):
        root = WiringRoot(document_data(targets={"demo": {
            "links": [link("信号源", "Aux", "线圈", "驱动输入")], "settings": [],
        }}), profiles=PROFILES)
        try:
            response = read_wiring(root.root)
            self.assertTrue(any("没有端口「Aux」" in issue for issue in response.issues))
        finally:
            root.close()

    def test_object_port_accepts_unique_short_name(self):
        root = WiringRoot(document_data(
            objects=[{"name": "示波器", "ports": ["通道 / CH3", "通道 / CH4"], "settings": []}],
            targets={"demo": {"links": [link("信号源", "ch1 / CH1 Output", "示波器", "CH3")], "settings": []}},
        ), profiles=PROFILES)
        try:
            response = read_wiring(root.root)
            self.assertEqual(response.issues, [])
            self.assertEqual(response.targets["demo"].links[0].b.port, "通道 / CH3")
        finally:
            root.close()

    def test_unknown_device_and_port_report_issues(self):
        root = WiringRoot(document_data(targets={"demo": {
            "links": [link("不存在", "x", "线圈", "y")], "settings": [],
        }}), profiles=PROFILES)
        try:
            issues = read_wiring(root.root).issues
            self.assertTrue(any("未找到器件「不存在」" in issue for issue in issues))
            self.assertTrue(any("没有端口「y」" in issue for issue in issues))
        finally:
            root.close()

    def test_invalid_mode_and_setting_values_report_issues(self):
        root = WiringRoot(document_data(targets={"demo": {
            "links": [],
            "settings": [
                {"device": "信号源", "item": "参考时钟 / 10 MHz", "value": "外部时钟"},
                {"device": "线圈", "item": "档位", "value": "中"},
            ],
        }}), profiles=PROFILES)
        try:
            issues = read_wiring(root.root).issues
            self.assertTrue(any("没有模式「外部时钟」" in issue for issue in issues))
            self.assertTrue(any("没有取值「中」" in issue for issue in issues))
        finally:
            root.close()

    def test_duplicate_link_reports_issue(self):
        root = WiringRoot(document_data(targets={"demo": {
            "links": [
                link("信号源", "ch1 / CH1 Output", "线圈", "驱动输入"),
                link("线圈", "驱动输入", "信号源", "ch1 / CH1 Output"),
            ], "settings": [],
        }}), profiles=PROFILES)
        try:
            self.assertTrue(any("连线重复" in issue for issue in read_wiring(root.root).issues))
        finally:
            root.close()

    def test_missing_file_reads_as_empty_document(self):
        root = WiringRoot(profiles=PROFILES)
        try:
            response = read_wiring(root.root)
            self.assertEqual(response.revision, hashlib.sha256(b"").hexdigest())
            self.assertEqual(response.current.links, [])
            self.assertEqual(response.targets, {})
        finally:
            root.close()

    def test_corrupt_file_raises_instead_of_empty(self):
        root = WiringRoot(profiles=PROFILES)
        try:
            (root.root / "params" / "wiring.yaml").write_text("schema_version: 2\nsite: {}\n", encoding="utf-8")
            with self.assertRaises(WiringStorageError):
                read_wiring(root.root)
        finally:
            root.close()

    def test_unreadable_port_profiles_degrade_to_issue(self):
        root = WiringRoot(document_data(), profiles=PROFILES)
        try:
            (root.root / "params" / "device_ports.yaml").write_text("devices: 5\n", encoding="utf-8")
            issues = read_wiring(root.root).issues
            self.assertTrue(any("端口档案不可用" in issue for issue in issues))
        finally:
            root.close()


class WiringStorageTests(unittest.TestCase):
    def test_save_requires_current_revision(self):
        root = WiringRoot(document_data(), profiles=PROFILES)
        try:
            with self.assertRaises(RevisionConflict):
                save_wiring(root.root, WiringBody(base_revision="stale", **v4(document_data())))
        finally:
            root.close()

    def test_save_rejects_unresolved_reference_and_keeps_file(self):
        root = WiringRoot(document_data(), profiles=PROFILES)
        try:
            before = (root.root / "params" / "wiring.yaml").read_bytes()
            body = document_data(targets={"demo": {"links": [link("信号源", "ch1 / CH1 Output", "线圈", "未知端口")], "settings": []}})
            with self.assertRaises(WiringStorageError):
                save_wiring(root.root, WiringBody(base_revision=read_wiring_revision(root.root).revision, **v4(body)))
            self.assertEqual((root.root / "params" / "wiring.yaml").read_bytes(), before)
        finally:
            root.close()

    def test_save_writes_canonical_document_and_new_revision(self):
        root = WiringRoot(document_data(), profiles=PROFILES)
        try:
            revision = read_wiring_revision(root.root).revision
            body = document_data(current={"links": [link("信号源", "CH1 Output", "线圈", "驱动输入")], "settings": []})
            response = save_wiring(root.root, WiringBody(base_revision=revision, **v4(body)))
            self.assertNotEqual(response.revision, revision)
            self.assertEqual(response.issues, [])
            self.assertEqual(response.current.links[0].a.port, "ch1 / CH1 Output")
            self.assertEqual(read_wiring_revision(root.root).revision, response.revision)
        finally:
            root.close()

    def test_snapshot_carries_document_and_revision(self):
        root = WiringRoot(document_data(), profiles=PROFILES)
        try:
            snapshot = read_wiring_snapshot(root.root)
            self.assertEqual(snapshot.schema_version, 3)
            self.assertEqual(snapshot.revision, read_wiring_revision(root.root).revision)
            self.assertEqual(list(snapshot.targets), ["demo"])
        finally:
            root.close()


class WiringFragmentTests(unittest.TestCase):
    """片段按 use 顺序展开；问题在展开后检查，快照记录展开结果。"""

    CLOCK = link("信号源", "参考时钟 / 10 MHz", "线圈", "驱动输入", label="时钟")
    DRIVE = link("信号源", "ch1 / CH1 Output", "线圈", "驱动输入", label="驱动")

    def document(self, **overrides) -> dict:
        data = {
            "schema_version": 4,
            "objects": OBJECTS,
            "fragments": {"时钟": {"links": [self.CLOCK], "settings": [
                {"device": "信号源", "item": "参考时钟 / 10 MHz", "value": "外部参考时钟"}]}},
            "current": {"links": [], "settings": []},
            "targets": {"demo": {"use": ["时钟"], "links": [self.DRIVE], "settings": []}},
        }
        data.update(overrides)
        return data

    def root(self, document: dict) -> WiringRoot:
        root = WiringRoot(document, profiles=PROFILES)
        self.addCleanup(root.close)
        return root

    def test_target_expands_fragments_in_order_then_own_part(self):
        response = read_wiring(self.root(self.document()).root)
        self.assertEqual(response.issues, [])
        self.assertEqual(response.targets["demo"].use, ["时钟"])
        self.assertEqual([item.label for item in response.targets["demo"].links], ["驱动"])
        self.assertEqual([item.label for item in response.expanded["demo"].links], ["时钟", "驱动"])
        self.assertEqual(len(response.expanded["demo"].settings), 1)

    def test_snapshot_records_expanded_targets_in_flat_shape(self):
        snapshot = read_wiring_snapshot(self.root(self.document()).root)
        self.assertEqual(snapshot.schema_version, 3)
        self.assertEqual([item.label for item in snapshot.targets["demo"].links], ["时钟", "驱动"])

    def test_missing_fragment_is_reported_and_blocks_save(self):
        data = self.document(targets={"demo": {"use": ["时钟", "温控"], "links": [], "settings": []}})
        root = self.root(self.document())
        self.assertIn("目标 demo：使用的片段「温控」不存在。", read_wiring(self.root(data).root).issues)
        with self.assertRaises(WiringStorageError):
            save_wiring(root.root, WiringBody(base_revision=read_wiring_revision(root.root).revision, **data))

    def test_duplicates_are_checked_after_expansion(self):
        data = self.document(targets={"demo": {"use": ["时钟"], "links": [self.CLOCK], "settings": []}})
        issues = read_wiring(self.root(data).root).issues
        self.assertEqual(len(issues), 1)
        self.assertTrue(issues[0].startswith("目标 demo（展开）：连线重复"))

    def test_unused_fragment_is_checked_on_its_own(self):
        data = self.document(fragments={
            "时钟": {"links": [self.CLOCK], "settings": []},
            "备用": {"links": [self.DRIVE, self.DRIVE], "settings": []},
        })
        issues = read_wiring(self.root(data).root).issues
        self.assertEqual(len(issues), 1)
        self.assertTrue(issues[0].startswith("片段 备用：连线重复"))

    def test_v3_file_reads_without_fragments_and_saves_as_v4(self):
        root = self.root(document_data())
        before = read_wiring(root.root)
        self.assertEqual((before.schema_version, before.fragments, before.targets["demo"].use), (4, {}, []))
        body = WiringBody(base_revision=before.revision, schema_version=4, objects=before.objects,
                          fragments={}, current=before.current, targets=before.targets)
        after = save_wiring(root.root, body)
        written = yaml.safe_load((root.root / "params" / "wiring.yaml").read_text(encoding="utf-8"))
        self.assertEqual(written["schema_version"], 4)
        self.assertEqual(list(written["targets"]["demo"]), ["use", "links", "settings"])
        self.assertEqual(after.expanded, before.expanded)

    def test_target_rejects_repeated_fragment(self):
        with self.assertRaises(ValidationError):
            WiringTarget(use=["时钟", "时钟"])


class WiringDiffTests(unittest.TestCase):
    def test_undirected_link_is_kept(self):
        current = WiringPlan(links=[WiringLink(a=WiringEndpoint(device="A", port="p"), b=WiringEndpoint(device="B", port="q"))])
        target = WiringPlan(links=[WiringLink(a=WiringEndpoint(device="B", port="q"), b=WiringEndpoint(device="A", port="p"))])
        diff = diff_wiring(current, target)
        self.assertEqual((diff.remove, diff.add), ([], []))
        self.assertEqual(len(diff.keep), 1)

    def test_remove_add_and_settings_are_reported(self):
        current = WiringPlan(
            links=[WiringLink(a=WiringEndpoint(device="A", port="p"), b=WiringEndpoint(device="B", port="q"))],
            settings=[WiringSetting(device="A", item="档位", value="高")],
        )
        target = WiringPlan(
            links=[WiringLink(a=WiringEndpoint(device="A", port="p"), b=WiringEndpoint(device="C", port="r"))],
            settings=[WiringSetting(device="A", item="档位", value="低"), WiringSetting(device="B", item="模式", value="门控")],
        )
        diff = diff_wiring(current, target)
        self.assertEqual([item.b.device for item in diff.remove], ["B"])
        self.assertEqual([item.b.device for item in diff.add], ["C"])
        self.assertEqual(
            [(change.item, change.current_value, change.target_value) for change in diff.settings],
            [("档位", "高", "低"), ("模式", None, "门控")],
        )

    def test_internal_links_stay_out_of_cable_lists(self):
        internal = WiringLink(a=WiringEndpoint(device="A", port="p"), b=WiringEndpoint(device="A", port="q"), kind="internal")
        diff = diff_wiring(WiringPlan(), WiringPlan(links=[internal]))
        self.assertEqual((diff.add, diff.internal_add), ([], [internal]))


class WiringTextTests(unittest.TestCase):
    def test_chain_text_groups_by_label(self):
        plan = WiringPlan(
            links=[
                WiringLink(a=WiringEndpoint(device="A", port="p"), b=WiringEndpoint(device="B", port="q"), label="时钟"),
                WiringLink(a=WiringEndpoint(device="A", port="p"), b=WiringEndpoint(device="C", port="r")),
                WiringLink(a=WiringEndpoint(device="A", port="x"), b=WiringEndpoint(device="A", port="y"), kind="internal"),
            ],
            settings=[WiringSetting(device="A", item="档位", value="高")],
        )
        text = describe_chain(plan, title="demo")
        self.assertIn("demo：2 条连线，1 项设置", text)
        self.assertIn("[时钟]", text)
        self.assertIn("[未标注]", text)
        self.assertIn("[设置]", text)
        self.assertIn("[内部信号（非线缆）]", text)
        self.assertIn("A / x → A / y", text)

    def test_checklist_text_groups_by_device(self):
        with TemporaryDirectory() as root:
            comparison = compare_wiring(
                root, [],
                WiringPlan(links=[WiringLink(a=WiringEndpoint(device="A", port="p"), b=WiringEndpoint(device="B", port="q"))]),
                WiringPlan(links=[
                    WiringLink(a=WiringEndpoint(device="A", port="p"), b=WiringEndpoint(device="C", port="r"), cable="#07"),
                    WiringLink(a=WiringEndpoint(device="A", port="x"), b=WiringEndpoint(device="A", port="y"), kind="internal"),
                ]),
            )
        text = render_checklist(comparison)
        self.assertIn("拆 1 · 接 1 · 设 0；保持不变 0 条连线", text)
        self.assertIn("[A]\n  □ 拆 p ↔ B / q\n  □ 接 p ↔ C / r · 线缆 #07", text)
        self.assertIn("[内部信号变化（不涉及插拔）]\n  新增 A / x → A / y", text)

    def test_checklist_text_reports_nothing_to_do(self):
        with TemporaryDirectory() as root:
            text = render_checklist(compare_wiring(root, [], WiringPlan(), WiringPlan()))
        self.assertIn("当前接线已满足目标，无需改动", text)


class WiringChecklistTests(unittest.TestCase):
    """清单按仪器分组：连线挂在建档仪器一侧，两端都建档时挂在输出端。"""

    def setUp(self):
        profiles = {"schema_version": 1, "devices": [
            *PROFILES["devices"],
            {"id": "device-lockin", "name": "锁相", "model": "MFLI", "device_library_id": "lib-lockin",
             "ports": [port("l-in", "V", "Signal Input", "in"), port("l-clock", "10 MHz", "参考时钟", "out")]},
        ]}
        self.wiring = WiringRoot(profiles=profiles)
        self.addCleanup(self.wiring.close)
        self.objects = [WiringObject.model_validate(item) for item in OBJECTS]

    def compare(self, current: WiringPlan, target: WiringPlan):
        return compare_wiring(self.wiring.root, self.objects, current, target)

    @staticmethod
    def plan(*links: dict, settings: list[dict] | None = None) -> WiringPlan:
        return WiringPlan.model_validate({"links": list(links), "settings": settings or []})

    def test_link_hangs_on_instrument_side(self):
        comparison = self.compare(WiringPlan(), self.plan(link("线圈", "驱动输入", "信号源", "ch1 / CH1 Output")))
        groups = comparison.checklist.groups
        self.assertEqual([group.device for group in groups], ["信号源"])
        self.assertEqual(groups[0].items[0].text, "接 ch1 / CH1 Output ↔ 线圈 / 驱动输入")
        self.assertEqual(groups[0].items[0].link.b.device, "信号源")

    def test_two_instruments_use_output_side_with_selected_mode(self):
        clock = link("信号源", "参考时钟 / 10 MHz", "锁相", "参考时钟 / 10 MHz")
        external = self.compare(WiringPlan(), self.plan(clock, settings=[
            {"device": "信号源", "item": "参考时钟 / 10 MHz", "value": "外部参考时钟"}]))
        self.assertEqual([group.device for group in external.checklist.groups], ["信号源", "锁相"])
        self.assertEqual([item.action for item in external.checklist.groups[0].items], ["set"])
        self.assertEqual(external.checklist.groups[1].items[0].text, "接 参考时钟 / 10 MHz ↔ 信号源 / 参考时钟 / 10 MHz")
        internal = self.compare(WiringPlan(), self.plan(clock, settings=[
            {"device": "信号源", "item": "参考时钟 / 10 MHz", "value": "内部参考时钟"}]))
        self.assertEqual(internal.checklist.groups[0].device, "信号源")
        self.assertEqual(internal.checklist.groups[0].items[0].action, "add")

    def test_groups_follow_catalog_order_and_actions_order_remove_add_set(self):
        old = link("线圈", "驱动输入", "信号源", "ch1 / CH1 Output")
        new = link("锁相", "Signal Input / V", "信号源", "ch1 / CH1 Output")
        comparison = self.compare(
            self.plan(old, settings=[{"device": "线圈", "item": "档位", "value": "高"}]),
            self.plan(new, settings=[{"device": "线圈", "item": "档位", "value": "低"}]),
        )
        self.assertEqual([group.device for group in comparison.checklist.groups], ["信号源", "线圈"])
        self.assertEqual([item.action for item in comparison.checklist.groups[0].items], ["remove", "add"])
        self.assertEqual(comparison.checklist.groups[1].items[0].text, "设 档位：高 → 低")
        self.assertEqual(comparison.checklist.groups[1].items[0].setting.value, "低")

    def test_settings_not_required_by_target_stay_out(self):
        comparison = self.compare(self.plan(settings=[{"device": "线圈", "item": "档位", "value": "高"}]), WiringPlan())
        self.assertEqual(len(comparison.diff.settings), 1)
        self.assertEqual(comparison.checklist.groups, [])

    def test_item_ids_ignore_endpoint_order_and_differ_by_action(self):
        forward = link("信号源", "ch1 / CH1 Output", "线圈", "驱动输入")
        backward = link("线圈", "驱动输入", "信号源", "ch1 / CH1 Output")
        add = self.compare(WiringPlan(), self.plan(forward)).checklist.groups[0].items[0]
        add_again = self.compare(WiringPlan(), self.plan(backward)).checklist.groups[0].items[0]
        remove = self.compare(self.plan(forward), WiringPlan()).checklist.groups[0].items[0]
        self.assertEqual(add.id, add_again.id)
        self.assertNotEqual(add.id, remove.id)

    def test_unreadable_port_profiles_still_group_by_a_side(self):
        (self.wiring.root / "params" / "device_ports.yaml").write_text("devices: [", encoding="utf-8")
        comparison = self.compare(WiringPlan(), self.plan(link("线圈", "驱动输入", "信号源", "CH1 Output")))
        self.assertEqual([group.device for group in comparison.checklist.groups], ["线圈"])


class WiringConfirmationTests(unittest.TestCase):
    """current.confirmed_on：日期校验、读写往返、旧文件兼容，以及保存请求不带该字段时的沿用规则。"""

    DRIVE = link("信号源", "ch1 / CH1 Output", "线圈", "驱动输入", label="驱动")

    def root(self, current: dict, **overrides) -> WiringRoot:
        data = {
            "schema_version": 4, "objects": OBJECTS,
            "fragments": {"驱动": {"links": [self.DRIVE], "settings": []}},
            "current": current, "targets": {},
        }
        data.update(overrides)
        root = WiringRoot(data, profiles=PROFILES)
        self.addCleanup(root.close)
        return root

    @staticmethod
    def written(root: WiringRoot) -> dict:
        return yaml.safe_load((root.root / "params" / "wiring.yaml").read_text(encoding="utf-8"))

    def test_date_must_be_iso_day_or_null(self):
        self.assertEqual(WiringCurrent(confirmed_on="2026-12-18").confirmed_on, "2026-12-18")
        self.assertIsNone(WiringCurrent().confirmed_on)
        for value in ("20261218", "2026-13-01", "2026-12-18T10:00", ""):
            with self.assertRaises(ValidationError):
                WiringCurrent(confirmed_on=value)

    def test_unquoted_yaml_date_reads_as_text(self):
        root = self.root({"links": [], "settings": []})
        (root.root / "params" / "wiring.yaml").write_text(
            "schema_version: 4\ncurrent:\n  confirmed_on: 2026-12-18\n  links: []\n  settings: []\n", encoding="utf-8")
        self.assertEqual(read_wiring(root.root).current.confirmed_on, "2026-12-18")

    def test_old_files_without_field_read_as_unconfirmed_and_keep_output_shape(self):
        v3 = WiringRoot(document_data(), profiles=PROFILES)
        self.addCleanup(v3.close)
        for root in (v3, self.root({"links": [], "settings": []})):
            response = read_wiring(root.root)
            self.assertIsNone(response.current.confirmed_on)
            self.assertEqual(response.model_dump(mode="json")["current"], {"links": [], "settings": []})
            snapshot = read_wiring_snapshot(root.root).model_dump(mode="json")
            self.assertEqual(snapshot["current"], {"links": [], "settings": []})

    def test_explicit_date_round_trips_and_is_written_first(self):
        root = self.root({"links": [], "settings": []})
        before = read_wiring(root.root)
        body = WiringBody(base_revision=before.revision, schema_version=4, objects=before.objects,
                          fragments=before.fragments, targets=before.targets,
                          current=WiringCurrent(links=[WiringLink.model_validate(self.DRIVE)], confirmed_on="2026-12-18"))
        response = save_wiring(root.root, body)
        self.assertEqual(response.current.confirmed_on, "2026-12-18")
        self.assertEqual(list(self.written(root)["current"]), ["confirmed_on", "links", "settings"])
        after = read_wiring(root.root)
        self.assertEqual((after.current.confirmed_on, after.revision), ("2026-12-18", response.revision))
        snapshot = read_wiring_snapshot(root.root)
        self.assertEqual(snapshot.current.confirmed_on, "2026-12-18")
        # 运行历史按 v3 扁平结构解析快照，必须接受带确认日期的 current。
        recorded = WiringFlatDocument.model_validate(snapshot.model_dump(mode="json", exclude={"revision"}))
        self.assertEqual(recorded.current.confirmed_on, "2026-12-18")

    @staticmethod
    def body(root: WiringRoot, current: dict) -> dict:
        """与 GUI 保存请求同形：整份清单，片段清空。"""
        return {"base_revision": read_wiring_revision(root.root).revision, "objects": OBJECTS,
                "fragments": {}, "current": current, "targets": {}}

    def test_unconfirmed_current_is_written_as_explicit_null(self):
        root = self.root({"links": [], "settings": []})
        save_wiring(root.root, self.body(root, {"links": [], "settings": []}))
        self.assertIn("confirmed_on", self.written(root)["current"])
        self.assertIsNone(self.written(root)["current"]["confirmed_on"])

    def test_save_without_field_keeps_date_when_current_is_unchanged(self):
        root = self.root({"confirmed_on": "2026-12-18", "links": [self.DRIVE], "settings": []})
        # 与 GUI 一样不带 confirmed_on；端口简写、换标签、改片段都不算改了当前接线。
        current = {"links": [link("线圈", "驱动输入", "信号源", "CH1 Output", label="改过的标签")], "settings": []}
        response = save_wiring(root.root, self.body(root, current))
        self.assertEqual(response.current.confirmed_on, "2026-12-18")
        # 以模型实例传入时重新校验，也不能把「未带字段」当成显式 null。
        response = save_wiring(root.root, WiringBody.model_validate(self.body(root, current)))
        self.assertEqual(response.current.confirmed_on, "2026-12-18")
        self.assertEqual(self.written(root)["current"]["confirmed_on"], "2026-12-18")

    def test_save_without_field_clears_date_when_current_changes(self):
        root = self.root({"confirmed_on": "2026-12-18", "links": [self.DRIVE], "settings": []})
        response = save_wiring(root.root, self.body(root, {
            "links": [self.DRIVE], "settings": [{"device": "线圈", "item": "档位", "value": "高"}]}))
        self.assertIsNone(response.current.confirmed_on)
        self.assertIsNone(self.written(root)["current"]["confirmed_on"])

    def test_explicit_null_clears_date(self):
        root = self.root({"confirmed_on": "2026-12-18", "links": [self.DRIVE], "settings": []})
        response = save_wiring(root.root, self.body(root, {"confirmed_on": None, "links": [self.DRIVE], "settings": []}))
        self.assertIsNone(response.current.confirmed_on)


class WiringStandardPlanTests(unittest.TestCase):
    """全部片段合并去重；跨片段的端口对端或设置取值不一致记为冲突，不替用户挑选。"""

    @staticmethod
    def document(fragments: dict) -> WiringResponse:
        return WiringResponse.model_validate({
            "schema_version": 4, "revision": "r", "fragments": fragments,
            "current": {"links": [], "settings": []}, "targets": {},
        })

    def test_merge_deduplicates_links_and_settings_in_fragment_order(self):
        clock = {"device": "信号源", "item": "参考时钟 / 10 MHz", "value": "外部参考时钟"}
        plan, conflicts = build_standard_plan(self.document({
            "驱动": {"links": [link("信号源", "ch1 / CH1 Output", "线圈", "驱动输入", label="驱动")], "settings": [clock]},
            "备份": {"links": [link("线圈", "驱动输入", "信号源", "ch1 / CH1 Output", label="另一个标签"),
                             link("线圈", "档位口", "示波器", "CH1")], "settings": [clock]},
        }))
        self.assertEqual(conflicts, [])
        self.assertEqual([item.label for item in plan.links], ["驱动", ""])
        self.assertEqual(len(plan.settings), 1)

    def test_fan_out_given_by_one_fragment_is_not_a_conflict(self):
        _, conflicts = build_standard_plan(self.document({
            "时钟分配": {"links": [link("时钟", "输出", "A", "时钟入"), link("时钟", "输出", "B", "时钟入")], "settings": []},
            "A 子系统": {"links": [link("时钟", "输出", "A", "时钟入")], "settings": []},
        }))
        self.assertEqual(conflicts, [])

    def test_port_with_different_peers_across_fragments_is_a_conflict(self):
        plan, conflicts = build_standard_plan(self.document({
            "小场线圈": {"links": [link("信号源", "ch2 / CH2 Output", "Y 线圈", "驱动输入")], "settings": []},
            "线圈驱动台": {"links": [link("信号源", "ch2 / CH2 Output", "阻尼电阻", "A")], "settings": []},
        }))
        self.assertEqual(len(plan.links), 2)
        self.assertEqual(len(conflicts), 1)
        conflict = conflicts[0]
        self.assertIsInstance(conflict, WiringPortConflict)
        self.assertEqual((conflict.port.device, conflict.port.port), ("信号源", "ch2 / CH2 Output"))
        self.assertEqual([(item.peer.device, item.fragments) for item in conflict.peers],
                         [("Y 线圈", ["小场线圈"]), ("阻尼电阻", ["线圈驱动台"])])
        self.assertIn("小场线圈", conflict.text())

    def test_setting_with_different_values_across_fragments_is_a_conflict(self):
        _, conflicts = build_standard_plan(self.document({
            "甲": {"links": [], "settings": [{"device": "线圈", "item": "档位", "value": "高"}]},
            "乙": {"links": [], "settings": [{"device": "线圈", "item": "档位", "value": "低"}]},
        }))
        self.assertEqual(len(conflicts), 1)
        self.assertIsInstance(conflicts[0], WiringSettingConflict)
        self.assertEqual([(item.value, item.fragments) for item in conflicts[0].values],
                         [("高", ["甲"]), ("低", ["乙"])])


class WiringPortTableTests(unittest.TestCase):
    """端口表按仪器分组：含未接端口，仪器之间的连线两侧各列一次，非仪器连线与内部信号单列。"""

    def setUp(self):
        profiles = {"schema_version": 1, "devices": [
            *PROFILES["devices"],
            {"id": "device-lockin", "name": "锁相", "model": "MFLI", "device_library_id": "lib-lockin",
             "ports": [port("l-in", "V", "Signal Input", "in"), port("l-out", "V", "Signal Output")]},
        ]}
        self.wiring = WiringRoot(profiles=profiles)
        self.addCleanup(self.wiring.close)
        objects = [WiringObject.model_validate(item) for item in [
            *OBJECTS, {"name": "电阻", "ports": ["A", "B"], "settings": []}]]
        self.catalog, issues = wiring_catalog(self.wiring.root, objects)
        self.assertEqual(issues, [])

    def table(self):
        plan = WiringPlan.model_validate({"links": [
            link("线圈", "驱动输入", "信号源", "ch1 / CH1 Output", label="驱动", cable="BNC"),
            link("信号源", "辅助输出 / Aux", "锁相", "Signal Input / V", label="参考"),
            link("电阻", "B", "线圈", "驱动输入", label="回路"),
            link("锁相", "Signal Input / V", "锁相", "Signal Output / V", kind="internal", label="内部"),
        ], "settings": [
            {"device": "信号源", "item": "参考时钟 / 10 MHz", "value": "外部参考时钟"},
            {"device": "线圈", "item": "档位", "value": "高"},
        ]})
        return port_table(plan, self.catalog)

    def test_groups_rows_and_side_lists(self):
        table = self.table()
        self.assertEqual([group.device for group in table.instruments], ["信号源", "锁相"])
        source = table.instruments[0]
        self.assertEqual([row.port for row in source.rows],
                         ["ch1 / CH1 Output", "参考时钟 / 10 MHz", "辅助输入 / Aux", "辅助输出 / Aux"])
        self.assertEqual((source.rows[0].peer.device, source.rows[0].label, source.rows[0].cable), ("线圈", "驱动", "BNC"))
        self.assertIsNone(source.rows[1].peer)
        self.assertEqual(source.rows[3].peer.device, "锁相")
        self.assertEqual([setting.item for setting in source.settings], ["参考时钟 / 10 MHz"])
        lockin = table.instruments[1]
        self.assertEqual([(row.port, row.peer.device if row.peer else None) for row in lockin.rows],
                         [("Signal Input / V", "信号源"), ("Signal Output / V", None)])
        self.assertEqual([item.label for item in table.others], ["回路"])
        self.assertEqual([item.text() for item in table.other_settings], ["线圈 / 档位 = 高"])
        self.assertEqual([item.label for item in table.internal], ["内部"])

    def test_markdown_rendering(self):
        text = render_port_table(self.table())
        self.assertIn("## 信号源\n\n| 端口 | 对端设备 · 端口 | 说明 | 核对 |", text)
        self.assertIn("| ch1 / CH1 Output | 线圈 · 驱动输入 | 驱动 · 线缆 BNC | □ |", text)
        self.assertIn("| 参考时钟 / 10 MHz | —（未接） |  | □ |", text)
        self.assertIn("- □ 参考时钟 / 10 MHz = 外部参考时钟", text)
        self.assertIn("## 非仪器对象（无端口档案的器件）之间的连线", text)
        self.assertIn("| 电阻 · B | 线圈 · 驱动输入 | 回路 | □ |", text)
        self.assertIn("## 内部信号（器件内部路由，不对照背板）\n\n- 锁相 / Signal Input / V → 锁相 / Signal Output / V · 内部", text)
        self.assertTrue(text.endswith("\n") and not text.endswith("\n\n"))


class WiringObjectDeviceIdTests(unittest.TestCase):
    """未建档器件可选标注设备库 ID，供装置拓扑把映射端点落到对象端口上。"""

    LOCKIN = {"name": "MFLI 锁相放大器", "ports": ["Signal Output / V"], "settings": [], "device_id": "mfli_lab"}

    def root(self, objects: list[dict]) -> WiringRoot:
        root = WiringRoot(v4(document_data(objects=objects)), profiles=PROFILES)
        self.addCleanup(root.close)
        return root

    def test_device_id_round_trips_and_is_omitted_when_absent(self):
        root = self.root([*OBJECTS, self.LOCKIN])
        response = read_wiring(root.root)
        self.assertEqual(response.issues, [])
        dumped = response.model_dump(mode="json")["objects"]
        self.assertNotIn("device_id", dumped[0])
        self.assertEqual(dumped[1]["device_id"], "mfli_lab")
        save_wiring(root.root, {"base_revision": response.revision, **v4(document_data(objects=[*OBJECTS, self.LOCKIN]))})
        written = yaml.safe_load((root.root / "params" / "wiring.yaml").read_text(encoding="utf-8"))["objects"]
        self.assertEqual(written[1]["device_id"], "mfli_lab")
        self.assertNotIn("device_id", written[0])
        catalog, _ = wiring_catalog(root.root, response.objects)
        self.assertEqual((catalog["MFLI 锁相放大器"].device_id, catalog["信号源"].device_id), ("mfli_lab", "lib-source"))

    def test_device_id_already_linked_is_an_issue_that_blocks_save(self):
        for clash in ("lib-source", "mfli_lab"):
            with self.subTest(clash=clash):
                other = {"name": "另一台", "ports": ["输出"], "settings": [], "device_id": clash}
                root = self.root([*OBJECTS, self.LOCKIN, other])
                response = read_wiring(root.root)
                self.assertTrue(any(f"device_id {clash} 已由" in issue for issue in response.issues))
                with self.assertRaises(WiringStorageError):
                    save_wiring(root.root, {"base_revision": response.revision,
                                            **v4(document_data(objects=[*OBJECTS, self.LOCKIN, other]))})


class WiringTargetScopeTests(unittest.TestCase):
    """实验目标只用部分片段时，只比较目标涉及的端口；同一分配的其他支路不要求拆除。"""

    CLOCK = "时钟源"
    FRAGMENTS = {
        "时钟分配": {"links": [link("时钟源", "10 MHz 输出", "信号源z", "10 MHz"),
                              link("时钟源", "10 MHz 输出", "信号源xy", "10 MHz")], "settings": []},
        "线圈驱动台": {"links": [link("信号源z", "CH1 Output", "阻尼电阻", "A"),
                               link("信号源z", "CH1 Output", "采样电阻", "B"),
                               link("阻尼电阻", "B", "Z 方向线圈", "端 1")], "settings": []},
        "小场线圈": {"links": [link("信号源xy", "CH1 Output", "X 小场线圈", "驱动输入")], "settings": []},
    }

    @staticmethod
    def plan(*links: dict, settings: list[dict] | None = None) -> WiringPlan:
        return WiringPlan.model_validate({"links": list(links), "settings": settings or []})

    def fragments(self) -> list[WiringPlan]:
        return [WiringPlan.model_validate(item) for item in self.FRAGMENTS.values()]

    def current(self) -> WiringPlan:
        links = [item for fragment in self.FRAGMENTS.values() for item in fragment["links"]]
        return self.plan(*links, settings=[{"device": "信号源xy", "item": "10 MHz", "value": "外部"},
                                           {"device": "信号源z", "item": "10 MHz", "value": "内部"}])

    def test_partial_target_ignores_unrelated_links_and_other_distribution_branches(self):
        target = self.plan(*self.FRAGMENTS["线圈驱动台"]["links"], link("时钟源", "10 MHz 输出", "信号源z", "10 MHz"),
                           settings=[{"device": "信号源z", "item": "10 MHz", "value": "外部"}])
        scoped = target_scope(self.current(), target, fragments=self.fragments())
        self.assertEqual(len(scoped.links), 4)
        self.assertEqual([(item.device, item.item) for item in scoped.settings], [("信号源z", "10 MHz")])
        diff = diff_wiring(scoped, target)
        self.assertEqual((diff.remove, diff.add, len(diff.keep)), ([], [], 4))
        self.assertEqual([(change.current_value, change.target_value) for change in diff.settings], [("内部", "外部")])
        # 完整比较会把时钟的另一支路和 X 线圈都列为待拆。
        self.assertEqual(len(diff_wiring(self.current(), target).remove), 2)

    def test_output_moved_to_another_load_still_requires_removal(self):
        target = self.plan(link("信号源z", "CH1 Output", "Z 小场线圈", "驱动输入"))
        diff = diff_wiring(target_scope(self.current(), target, fragments=self.fragments()), target)
        # 线圈驱动台里这两路是同一输出的芯线与屏蔽层，不是目标那一路的分配支路。
        self.assertEqual(sorted(item.b.device for item in diff.remove), ["采样电阻", "阻尼电阻"])
        self.assertEqual([item.b.device for item in diff.add], ["Z 小场线圈"])

    def test_link_between_two_target_ports_is_compared(self):
        current = self.plan(link("信号源z", "CH1 Output", "X 小场线圈", "驱动输入"))
        target = self.plan(link("信号源z", "CH1 Output", "阻尼电阻", "A"), link("信号源xy", "CH1 Output", "X 小场线圈", "驱动输入"))
        diff = diff_wiring(target_scope(current, target, fragments=self.fragments()), target)
        self.assertEqual([item.b.device for item in diff.remove], ["X 小场线圈"])

    def test_compare_target_wiring_keeps_comparison_shape(self):
        root = WiringRoot(profiles=PROFILES)
        self.addCleanup(root.close)
        target = self.plan(link("时钟源", "10 MHz 输出", "信号源z", "10 MHz"))
        comparison = compare_target_wiring(root.root, [], self.current(), target, self.fragments())
        self.assertEqual(comparison.checklist.groups, [])
        self.assertEqual(len(comparison.diff.keep), 1)
        self.assertEqual(set(comparison.model_dump()), {"diff", "checklist"})


if __name__ == "__main__":
    unittest.main()
