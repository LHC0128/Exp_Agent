"""接线清单 v3 的模型、解析、差异与存储回归。"""

import hashlib
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from pydantic import ValidationError
import yaml

from lab_workflows.wiring import (
    RevisionConflict, WiringBody, WiringEndpoint, WiringLink, WiringObject, WiringPlan, WiringSetting,
    WiringSettingSpec, WiringStorageError, describe_chain, diff_wiring, read_wiring, read_wiring_revision,
    read_wiring_snapshot, render_diff, save_wiring,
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
                save_wiring(root.root, WiringBody(base_revision="stale", **document_data()))
        finally:
            root.close()

    def test_save_rejects_unresolved_reference_and_keeps_file(self):
        root = WiringRoot(document_data(), profiles=PROFILES)
        try:
            before = (root.root / "params" / "wiring.yaml").read_bytes()
            body = document_data(targets={"demo": {"links": [link("信号源", "ch1 / CH1 Output", "线圈", "未知端口")], "settings": []}})
            with self.assertRaises(WiringStorageError):
                save_wiring(root.root, WiringBody(base_revision=read_wiring_revision(root.root).revision, **body))
            self.assertEqual((root.root / "params" / "wiring.yaml").read_bytes(), before)
        finally:
            root.close()

    def test_save_writes_canonical_document_and_new_revision(self):
        root = WiringRoot(document_data(), profiles=PROFILES)
        try:
            revision = read_wiring_revision(root.root).revision
            body = document_data(current={"links": [link("信号源", "CH1 Output", "线圈", "驱动输入")], "settings": []})
            response = save_wiring(root.root, WiringBody(base_revision=revision, **body))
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

    def test_diff_text_lists_three_sections(self):
        diff = diff_wiring(
            WiringPlan(links=[WiringLink(a=WiringEndpoint(device="A", port="p"), b=WiringEndpoint(device="B", port="q"))]),
            WiringPlan(links=[WiringLink(a=WiringEndpoint(device="A", port="p"), b=WiringEndpoint(device="C", port="r"))]),
        )
        text = render_diff(diff)
        self.assertIn("拆（1）", text)
        self.assertIn("接（1）", text)
        self.assertIn("设（0）", text)
        self.assertIn("保持不变：0 条连线", text)


if __name__ == "__main__":
    unittest.main()
