"""接线清单 API 的无硬件、临时根目录定向回归。"""

from contextlib import ExitStack
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest

import yaml
from fastapi.testclient import TestClient
from unittest.mock import patch

from GUI.backend import main, schemas
from lab_workflows.wiring import (
    WiringBody, WiringComparison, WiringDiff, WiringDiffBody, WiringResponse, WiringRevision,
)


def port(port_id: str, name: str, group: str, direction: str = "out", modes: list | None = None) -> dict:
    return {
        "id": port_id, "name": name, "group": group, "signal_type": "electrical", "connector": "BNC",
        "purpose": "", "direction": direction, "modes": modes or [], "selected_mode": None,
    }


PROFILES = {"schema_version": 1, "devices": [{
    "id": "device-source", "name": "信号源", "model": "DG4000", "device_library_id": "lib-source",
    "ports": [port("p-out", "CH1 Output", "ch1")],
}]}

OBJECTS = [{"name": "线圈", "ports": ["驱动输入"], "settings": []}]


def link(device_a: str, port_a: str, device_b: str, port_b: str, **extra) -> dict:
    return {"a": {"device": device_a, "port": port_a}, "b": {"device": device_b, "port": port_b}, **extra}


def document(**overrides) -> dict:
    data = {
        "schema_version": 4,
        "objects": OBJECTS,
        "fragments": {},
        "current": {"links": [link("信号源", "ch1 / CH1 Output", "线圈", "驱动输入", label="驱动")], "settings": []},
        "targets": {"demo": {"use": [], "links": [link("信号源", "CH1 Output", "线圈", "驱动输入")], "settings": []}},
    }
    data.update(overrides)
    return data


class WiringAPITests(unittest.TestCase):
    def setUp(self):
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.root = Path(self.stack.enter_context(TemporaryDirectory()))
        self.stack.enter_context(patch.object(main, "ROOT", self.root))
        self.client = TestClient(main.app)
        self.addCleanup(self.client.close)

    def write_params(self, wiring: dict | None = None, profiles: dict | None = PROFILES) -> None:
        params = self.root / "params"
        params.mkdir(exist_ok=True)
        if profiles is not None:
            (params / "device_ports.yaml").write_text(
                yaml.safe_dump(profiles, allow_unicode=True, sort_keys=False), encoding="utf-8")
        if wiring is not None:
            (params / "wiring.yaml").write_text(
                yaml.safe_dump(wiring, allow_unicode=True, sort_keys=False), encoding="utf-8")

    def test_schemas_are_shared_and_routes_have_response_models(self):
        for name, model in (("WiringBody", WiringBody), ("WiringDiffBody", WiringDiffBody),
                            ("WiringDiff", WiringDiff), ("WiringComparison", WiringComparison),
                            ("WiringResponse", WiringResponse),
                            ("WiringRevision", WiringRevision)):
            self.assertIs(getattr(schemas, name), model)
        paths = {(route.path, method): route.response_model for route in main.app.routes
                 if getattr(route, "path", None) in {"/api/wiring", "/api/wiring/diff", "/api/wiring/revision",
                                                     "/api/experiments/{experiment_id}/wiring-diff"}
                 for method in route.methods}
        self.assertEqual(paths, {
            ("/api/wiring", "GET"): WiringResponse,
            ("/api/wiring", "PUT"): WiringResponse,
            ("/api/wiring/revision", "GET"): WiringRevision,
            ("/api/wiring/diff", "POST"): WiringComparison,
            ("/api/experiments/{experiment_id}/wiring-diff", "GET"): schemas.ExperimentWiringDiff,
        })

    def test_get_missing_document_and_diff_create_no_files(self):
        response = self.client.get("/api/wiring")
        self.assertEqual(response.status_code, 200, response.text)
        body = response.json()
        self.assertEqual(set(body), {
            "schema_version", "revision", "objects", "fragments", "current", "targets", "issues", "expanded",
        })
        self.assertEqual(body["schema_version"], 4)
        self.assertEqual(body["current"], {"links": [], "settings": []})
        self.assertEqual(body["targets"], {})
        diff = self.client.post("/api/wiring/diff", json={
            "current": {"links": [link("A", "p", "B", "q")], "settings": []},
            "target": {"links": [link("A", "p", "C", "r")], "settings": []},
        })
        self.assertEqual(diff.status_code, 200, diff.text)
        self.assertEqual([item["b"]["device"] for item in diff.json()["diff"]["remove"]], ["B"])
        self.assertEqual([item["b"]["device"] for item in diff.json()["diff"]["add"]], ["C"])
        self.assertEqual([group["device"] for group in diff.json()["checklist"]["groups"]], ["A"])
        self.assertFalse((self.root / "params").exists())

    def test_diff_checklist_uses_posted_objects_and_port_profiles(self):
        self.write_params()
        response = self.client.post("/api/wiring/diff", json={
            "current": {"links": [], "settings": []},
            "target": {"links": [link("线圈", "驱动输入", "信号源", "ch1 / CH1 Output")],
                       "settings": [{"device": "线圈", "item": "档位", "value": "高"}]},
            "objects": [{"name": "线圈", "ports": ["驱动输入"], "settings": [{"name": "档位", "options": ["高"]}]}],
        })
        self.assertEqual(response.status_code, 200, response.text)
        groups = response.json()["checklist"]["groups"]
        self.assertEqual([group["device"] for group in groups], ["信号源", "线圈"])
        self.assertEqual(groups[0]["items"][0]["text"], "接 ch1 / CH1 Output ↔ 线圈 / 驱动输入")
        self.assertEqual(groups[1]["items"][0]["setting"], {"device": "线圈", "item": "档位", "value": "高"})

    def test_get_canonicalizes_and_reports_unresolved_references(self):
        self.write_params(document(targets={"demo": {
            "links": [link("信号源", "CH1 Output", "线圈", "未知端口")], "settings": [],
        }}))
        body = self.client.get("/api/wiring").json()
        self.assertEqual(body["current"]["links"][0]["a"]["port"], "ch1 / CH1 Output")
        self.assertTrue(any("没有端口「未知端口」" in issue for issue in body["issues"]))

    def test_put_saves_canonical_document_and_returns_new_revision(self):
        self.write_params(document())
        revision = self.client.get("/api/wiring").json()["revision"]
        saved = self.client.put("/api/wiring", json={"base_revision": revision, **document()})
        self.assertEqual(saved.status_code, 200, saved.text)
        self.assertNotEqual(saved.json()["revision"], revision)
        self.assertEqual(self.client.get("/api/wiring/revision").json()["revision"], saved.json()["revision"])

    def test_put_with_stale_revision_conflicts(self):
        self.write_params(document())
        response = self.client.put("/api/wiring", json={"base_revision": "stale", **document()})
        self.assertEqual(response.status_code, 409, response.text)

    def test_put_with_unresolved_reference_is_rejected_and_keeps_file(self):
        self.write_params(document())
        path = self.root / "params" / "wiring.yaml"
        before = path.read_bytes()
        revision = self.client.get("/api/wiring").json()["revision"]
        body = document(targets={"demo": {"links": [link("信号源", "ch1 / CH1 Output", "线圈", "未知端口")], "settings": []}})
        response = self.client.put("/api/wiring", json={"base_revision": revision, **body})
        self.assertEqual(response.status_code, 422, response.text)
        self.assertIn("没有端口「未知端口」", response.json()["detail"])
        self.assertEqual(path.read_bytes(), before)

    def test_read_failure_returns_500(self):
        self.write_params()
        (self.root / "params" / "wiring.yaml").write_text("schema_version: 2\nsite: {}\n", encoding="utf-8")
        for response in (self.client.get("/api/wiring"), self.client.get("/api/wiring/revision")):
            self.assertEqual(response.status_code, 500, response.text)

    def test_experiment_diff_reports_plan_against_current(self):
        self.write_params(document())
        with patch.object(main, "get_experiment", lambda experiment_id: SimpleNamespace(
            id=experiment_id, wiring_target="demo",
        )):
            body = self.client.get("/api/experiments/demo/wiring-diff").json()
        self.assertTrue(body["available"])
        self.assertEqual(body["target_id"], "demo")
        self.assertEqual(body["diff"]["add"], [])
        self.assertEqual(body["diff"]["remove"], [])
        self.assertEqual(body["checklist"], {"groups": []})

    def test_experiment_diff_compares_expanded_target(self):
        fragment = {"links": [link("信号源", "ch1 / CH1 Output", "线圈", "驱动输入")], "settings": []}
        self.write_params(document(
            fragments={"驱动": fragment}, current={"links": [], "settings": []},
            targets={"demo": {"use": ["驱动"], "links": [], "settings": []}},
        ))
        with patch.object(main, "get_experiment", lambda experiment_id: SimpleNamespace(
            id=experiment_id, wiring_target="demo",
        )):
            body = self.client.get("/api/experiments/demo/wiring-diff").json()
        self.assertTrue(body["available"])
        self.assertEqual([item["b"]["device"] for item in body["diff"]["add"]], ["线圈"])

    def test_experiment_diff_carries_checklist_grouped_by_instrument(self):
        self.write_params(document(current={"links": [], "settings": []}))
        with patch.object(main, "get_experiment", lambda experiment_id: SimpleNamespace(
            id=experiment_id, wiring_target="demo",
        )):
            body = self.client.get("/api/experiments/demo/wiring-diff").json()
        self.assertEqual([group["device"] for group in body["checklist"]["groups"]], ["信号源"])
        self.assertEqual(body["checklist"]["groups"][0]["items"][0]["action"], "add")

    def test_experiment_diff_only_compares_ports_the_target_uses(self):
        drive = link("信号源", "ch1 / CH1 Output", "线圈", "驱动输入")
        unrelated = link("温控", "输出", "加热器", "输入")
        objects = [*OBJECTS, {"name": "温控", "ports": ["输出"]}, {"name": "加热器", "ports": ["输入"]}]
        self.write_params(document(
            objects=objects, current={"links": [drive, unrelated], "settings": []},
            fragments={"驱动": {"links": [drive], "settings": []}},
            targets={"demo": {"use": ["驱动"], "links": [], "settings": []}},
        ))
        with patch.object(main, "get_experiment", lambda experiment_id: SimpleNamespace(
            id=experiment_id, wiring_target="demo",
        )):
            body = self.client.get("/api/experiments/demo/wiring-diff").json()
        self.assertEqual((body["diff"]["remove"], body["diff"]["add"], len(body["diff"]["keep"])), ([], [], 1))
        self.assertEqual(body["checklist"], {"groups": []})

    def test_posted_diff_can_be_scoped_to_target_with_fragments(self):
        self.write_params()
        clock = [link("时钟", "输出", "信号源", "ch1 / CH1 Output"), link("时钟", "输出", "线圈", "驱动输入")]
        payload = {
            "current": {"links": clock, "settings": []},
            "target": {"links": clock[:1], "settings": []},
            "objects": [*OBJECTS, {"name": "时钟", "ports": ["输出"]}],
        }
        full = self.client.post("/api/wiring/diff", json=payload).json()
        self.assertEqual(len(full["diff"]["remove"]), 1)
        scoped = self.client.post("/api/wiring/diff", json={
            **payload, "scope": "target", "fragments": {"时钟分配": {"links": clock, "settings": []}}}).json()
        self.assertEqual((scoped["diff"]["remove"], len(scoped["diff"]["keep"])), ([], 1))

    def test_experiment_diff_explains_missing_target(self):
        self.write_params(document())
        with patch.object(main, "get_experiment", lambda experiment_id: SimpleNamespace(
            id=experiment_id, wiring_target=None,
        )):
            without = self.client.get("/api/experiments/demo/wiring-diff").json()
        self.assertFalse(without["available"])
        self.assertIn("未声明目标接线", without["reason"])
        with patch.object(main, "get_experiment", lambda experiment_id: SimpleNamespace(
            id=experiment_id, wiring_target="missing",
        )):
            missing = self.client.get("/api/experiments/demo/wiring-diff").json()
        self.assertFalse(missing["available"])
        self.assertIn("没有目标 missing", missing["reason"])


if __name__ == "__main__":
    unittest.main()
