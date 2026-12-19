"""运行记录接线快照接口的只读、兼容与损坏回归。"""

from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml
from fastapi.testclient import TestClient

from GUI.backend import main
from lab_workflows.wiring import read_wiring_snapshot

EXPERIMENT_ID = "demo-wiring"
DATA_TYPE = "DemoWiring"
NOTE = "运行记录中的接线快照，不代表当时硬件实际状态或安全校验"


@pytest.fixture
def root(tmp_path, monkeypatch):
    monkeypatch.setattr(main, "ROOT", tmp_path)

    def get_experiment(experiment_id):
        if experiment_id != EXPERIMENT_ID:
            raise KeyError(experiment_id)
        return SimpleNamespace(id=EXPERIMENT_ID, data_type=DATA_TYPE)

    monkeypatch.setattr(main, "get_experiment", get_experiment)
    return tmp_path


@pytest.fixture
def client():
    test_client = TestClient(main.app)
    yield test_client
    test_client.close()


def plan(label: str = "") -> dict:
    return {
        "links": [{"a": {"device": "线圈", "port": "驱动输入"}, "b": {"device": "信号源", "port": "输出"},
                   "label": label}],
        "settings": [],
    }


def write_wiring(root: Path, targets=(EXPERIMENT_ID,), corrupt: bool = False) -> None:
    params = root / "params"
    params.mkdir(exist_ok=True)
    if corrupt:
        (params / "wiring.yaml").write_text("schema_version: 1\nsite: not-a-graph\ntargets: {}\n", encoding="utf-8")
        return
    document = {
        "schema_version": 3,
        "objects": [{"name": "线圈", "ports": ["驱动输入"]}, {"name": "信号源", "ports": ["输出"]}],
        "current": {"links": [], "settings": []},
        "targets": {key: plan(key) for key in targets},
    }
    (params / "wiring.yaml").write_text(yaml.safe_dump(document, allow_unicode=True, sort_keys=False), encoding="utf-8")


def create_run(root: Path, name: str, config: dict) -> Path:
    run = root / "data" / DATA_TYPE / name
    run.mkdir(parents=True)
    (run / "experiment_config.yaml").write_text(
        yaml.safe_dump(config, allow_unicode=True, sort_keys=False), encoding="utf-8",
    )
    return run


def recorded_config(root: Path, revision: str, snapshot: dict | None) -> dict:
    return {
        "experiment_type": DATA_TYPE,
        "schema_version": 1,
        "experiment_id": EXPERIMENT_ID,
        "timestamp": "1001_120000",
        "parameters": {},
        "wiring_revision": revision,
        "wiring_snapshot": snapshot,
        "wiring_snapshot_error": None,
    }


def snapshot_payload(snapshot) -> dict:
    return snapshot.model_dump(mode="json", exclude={"revision"})


def files(directory: Path) -> dict[str, bytes]:
    return {
        path.relative_to(directory).as_posix(): path.read_bytes()
        for path in directory.rglob("*") if path.is_file()
    }


def test_recorded_snapshot_is_returned_and_matches_live_wiring(root, client):
    write_wiring(root, targets=(EXPERIMENT_ID, "another-experiment"))
    snapshot = read_wiring_snapshot(root)
    run = create_run(root, "1001_120000_first", recorded_config(
        root, snapshot.revision, snapshot_payload(snapshot),
    ))
    before = files(run)

    response = client.get(f"/api/runs/{EXPERIMENT_ID}/{run.name}/wiring")
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["available"] is True
    assert body["recorded_revision"] == snapshot.revision == body["live_revision"]
    assert body["matches_live"] is True
    assert body["recorded_at"] == "1001_120000"
    assert body["current"] == {"links": [], "settings": []}
    assert body["targets"][EXPERIMENT_ID]["links"][0]["label"] == EXPERIMENT_ID
    assert body["current_error"] is None and body["reason"] is None
    assert body["note"] == NOTE
    assert files(run) == before


def test_recorded_confirmation_date_is_returned(root, client):
    write_wiring(root)
    snapshot = read_wiring_snapshot(root)
    payload = snapshot_payload(snapshot)
    payload["current"]["confirmed_on"] = "2026-12-18"
    run = create_run(root, "1001_120000_confirmed", recorded_config(root, snapshot.revision, payload))

    body = client.get(f"/api/runs/{EXPERIMENT_ID}/{run.name}/wiring").json()
    assert body["available"] is True
    assert body["current"] == {"confirmed_on": "2026-12-18", "links": [], "settings": []}


def test_changed_live_wiring_reports_mismatch_and_keeps_recorded_snapshot(root, client):
    write_wiring(root, targets=(EXPERIMENT_ID,))
    snapshot = read_wiring_snapshot(root)
    run = create_run(root, "1001_120000_changed", recorded_config(
        root, snapshot.revision, snapshot_payload(snapshot),
    ))
    write_wiring(root, targets=(EXPERIMENT_ID, "new-experiment"))

    body = client.get(f"/api/runs/{EXPERIMENT_ID}/{run.name}/wiring").json()
    assert body["available"] is True
    assert body["matches_live"] is False
    assert body["live_revision"] != body["recorded_revision"]
    assert set(body["targets"]) == {EXPERIMENT_ID}
    assert body["recorded_at"] == "1001_120000"


def test_recorded_empty_plan_is_available_not_missing(root, client):
    write_wiring(root, targets=())
    snapshot = read_wiring_snapshot(root)
    run = create_run(root, "1001_120000_empty", recorded_config(
        root, snapshot.revision, snapshot_payload(snapshot),
    ))
    body = client.get(f"/api/runs/{EXPERIMENT_ID}/{run.name}/wiring").json()
    assert body["available"] is True
    assert body["current"] == {"links": [], "settings": []}
    assert body["targets"] == {}
    assert body["matches_live"] is True


def test_old_run_is_unavailable_and_bytes_are_untouched(root, client):
    run = create_run(root, "1001_120000_old", {
        "experiment_type": DATA_TYPE, "schema_version": 1, "experiment_id": EXPERIMENT_ID,
        "timestamp": "1001_120000", "parameters": {},
    })
    before = files(run)
    body = client.get(f"/api/runs/{EXPERIMENT_ID}/{run.name}/wiring").json()
    assert body["available"] is False
    assert "早于接线快照记录" in body["reason"]
    assert body["current"] is None and body["targets"] is None
    assert body["matches_live"] is None
    assert body["recorded_at"] == "1001_120000"
    assert body["note"] == NOTE
    assert files(run) == before


def test_legacy_snapshot_is_reported_instead_of_parsed(root, client):
    write_wiring(root, targets=(EXPERIMENT_ID,))
    legacy = {"schema_version": 1, "site": {"nodes": [], "edges": []}, "targets": {}}
    run = create_run(root, "1001_120000_legacy", recorded_config(root, "old-revision", deepcopy(legacy)))
    body = client.get(f"/api/runs/{EXPERIMENT_ID}/{run.name}/wiring").json()
    assert body["available"] is False
    assert "旧版接线图" in body["reason"]
    assert body["recorded_revision"] == "old-revision"


def test_failed_snapshot_recording_explains_recorded_error(root, client):
    config = recorded_config(root, None, None)
    config["wiring_snapshot_error"] = "接线清单损坏或结构非法：bad"
    run = create_run(root, "1001_120000_failed", config)
    body = client.get(f"/api/runs/{EXPERIMENT_ID}/{run.name}/wiring").json()
    assert body["available"] is False
    assert "未能记录接线快照" in body["reason"]
    assert "接线清单损坏或结构非法" in body["reason"]


def test_identity_mismatch_and_cross_directory_are_404(root, client):
    config = recorded_config(root, None, None)
    config["experiment_id"] = "other-experiment"
    mismatched = create_run(root, "1001_120000_other", config)
    assert client.get(f"/api/runs/{EXPERIMENT_ID}/{mismatched.name}/wiring").status_code == 404

    other_base = root / "data" / "OtherData" / "1001_120000_elsewhere"
    other_base.mkdir(parents=True)
    (other_base / "experiment_config.yaml").write_text("experiment_id: demo-wiring\n", encoding="utf-8")
    assert client.get(f"/api/runs/{EXPERIMENT_ID}/{other_base.name}/wiring").status_code == 404


def test_corrupt_live_wiring_keeps_recorded_snapshot_and_error(root, client):
    write_wiring(root, targets=(EXPERIMENT_ID,))
    snapshot = read_wiring_snapshot(root)
    run = create_run(root, "1001_120000_corrupt", recorded_config(
        root, snapshot.revision, snapshot_payload(snapshot),
    ))
    write_wiring(root, corrupt=True)

    body = client.get(f"/api/runs/{EXPERIMENT_ID}/{run.name}/wiring").json()
    assert body["available"] is True
    assert body["recorded_revision"] == snapshot.revision
    assert set(body["targets"]) == {EXPERIMENT_ID}
    assert body["live_revision"] is None
    assert body["matches_live"] is None
    assert "接线清单" in body["current_error"]


def test_view_never_writes_params_or_run_config(root, client):
    write_wiring(root, targets=(EXPERIMENT_ID,))
    snapshot = read_wiring_snapshot(root)
    run = create_run(root, "1001_120000_readonly", recorded_config(
        root, snapshot.revision, snapshot_payload(snapshot),
    ))
    before = files(root)
    assert client.get(f"/api/runs/{EXPERIMENT_ID}/{run.name}/wiring").status_code == 200
    assert files(root) == before


def test_route_response_model_is_documented():
    schema = main.app.openapi()
    path = "/api/runs/{experiment_id}/{run_id}/wiring"
    assert path in schema["paths"]
    response = schema["paths"][path]["get"]["responses"]["200"]["content"]["application/json"]["schema"]
    assert response == {"$ref": "#/components/schemas/RunWiringResponse"}
