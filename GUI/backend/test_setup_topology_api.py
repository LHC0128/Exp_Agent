"""装置拓扑与换端口接口的临时根目录回归：返回形状、实验可运行性、错误码、硬件占用与路由注册。"""

from __future__ import annotations

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from lab_workflows import drive_reassign, experiments
from lab_workflows.setup_topology import SetupTopologyReport
from lab_workflows.test_setup_topology import FULL, X_ON_DG, Y_ON_DG, definition, write_root

from .jobs import JobManager
from .setup_topology_api import create_router


@pytest.fixture
def client_for(monkeypatch):
    clients = []

    def make(root, definitions=(), jobs=None):
        monkeypatch.chdir(root)  # 映射预检按工作目录定位项目根
        monkeypatch.setattr(experiments, "list_experiments", lambda: list(definitions))
        app = FastAPI()
        app.include_router(create_router(lambda: root, jobs or JobManager()))
        client = TestClient(app)
        clients.append(client)
        return client

    yield make
    for client in clients:
        client.close()


def test_report_lists_chains_and_experiment_runnability(tmp_path, client_for):
    root = write_root(tmp_path, {**FULL, "Y_magnetic_field": Y_ON_DG})
    client = client_for(root, [
        definition("x-burst", ("X_magnetic_field",), {"X_magnetic_field": {"infinite_burst"}}),
        definition("y-sine", ("Y_magnetic_field",), {"Y_magnetic_field": {"sine"}}),
    ])
    response = client.get("/api/setup-topology")
    assert response.status_code == 200, response.text
    body = response.json()
    assert {"setup_id", "wiring_revision", "issues", "quantities", "coils", "experiments",
            "capability_labels"} <= set(body)
    y = next(item for item in body["quantities"] if item["key"] == "Y_magnetic_field")
    assert y["wiring"]["status"] == "mismatch"
    assert y["wiring"]["port"] == {"device": "王湾xy", "port": "ch2 / CH2 Output"}
    assert y["loop"]["id"] == "y-dg" and y["aliases"] == ["rf_coil"]
    result = {item["id"]: item for item in body["experiments"]}
    assert result["x-burst"]["runnable"] is True and result["x-burst"]["drives"][0]["missing"] == []
    assert result["y-sine"]["runnable"] is True and result["y-sine"]["errors"] == []
    assert result["y-sine"]["warnings"][0].startswith("Y_magnetic_field 接线记录与映射不一致")


def test_broken_mapping_returns_500(tmp_path, client_for):
    root = write_root(tmp_path, {"X_magnetic_field": {**X_ON_DG, "device_id": "missing"}})
    response = client_for(root).get("/api/setup-topology")
    assert response.status_code == 500
    assert "设备映射或设备库无法解析" in response.json()["detail"]


def test_route_is_registered_on_main_app_as_get_only():
    from GUI.backend import main

    # 子路由由 include_router 包装，按 OpenAPI 核对注册结果。
    item = main.app.openapi()["paths"]["/api/setup-topology"]
    assert list(item) == ["get"]
    schema = item["get"]["responses"]["200"]["content"]["application/json"]["schema"]
    assert schema == {"$ref": f"#/components/schemas/{SetupTopologyReport.__name__}"}


# ---------------------------------------------------------------- 换端口

Y = "/api/setup-topology/drives/Y_magnetic_field"
FILES = ("mapping.yaml", "coils.yaml", "wiring.yaml")


def stored(root):
    return [(root / "params" / name).read_bytes() for name in FILES]


def y_to_dg(client, **fields):
    """读可选项并拼出 Y 换到王湾xy CH2 的请求体。"""
    options = client.get(f"{Y}/options").json()
    return {"device_id": "dg_xy", "endpoint": {"kind": "channel", "index": 2}, "coil": "cos-y", "loop": "y-dg",
            "new_loop": None, **{name: options[name] for name in ("setup_id", "mapping_revision", "wiring_revision", "coils_revision")},
            **fields}


def test_drive_change_preview_then_save(tmp_path, client_for):
    root = write_root(tmp_path, FULL)
    jobs = JobManager()
    client = client_for(root, [definition("y-burst", ("Y_magnetic_field",), {"Y_magnetic_field": {"infinite_burst"}})], jobs)
    body, before = y_to_dg(client), stored(root)
    preview = client.post(f"{Y}/preview", json=body)
    assert preview.status_code == 200, preview.text
    assert preview.json()["errors"] == [] and preview.json()["experiments_gain"] == [{"id": "y-burst", "title": "y-burst"}]
    assert stored(root) == before
    saved = client.put(Y, json=body)
    assert saved.status_code == 200, saved.text
    assert saved.json() == preview.json() and stored(root) != before
    assert not jobs.hardware_lock.locked()
    y = next(item for item in client.get("/api/setup-topology").json()["quantities"] if item["key"] == "Y_magnetic_field")
    assert (y["short_text"], y["wiring"]["status"], y["loop"]["id"]) == ("王湾xy CH2", "consistent", "y-dg")
    # 同一份请求再提交一次：修订号已变。
    stale = client.put(Y, json=body)
    assert stale.status_code == 409 and stale.headers["X-Error-Code"] == "revision_conflict"
    assert client.post(f"{Y}/preview", json=body).status_code == 409


def test_occupied_port_previews_error_and_save_returns_422(tmp_path, client_for):
    root = write_root(tmp_path, FULL)
    jobs = JobManager()
    client = client_for(root, jobs=jobs)
    body, before = y_to_dg(client, device_id="dg_z"), stored(root)
    errors = client.post(f"{Y}/preview", json=body).json()["errors"]
    assert "Time_sequence_2" in errors[0]
    response = client.put(Y, json=body)
    assert response.status_code == 422 and response.json()["detail"] == errors
    assert stored(root) == before and not jobs.hardware_lock.locked()


@pytest.mark.parametrize("busy", ["running", "queued"])
def test_save_is_refused_while_hardware_is_in_use(tmp_path, client_for, busy):
    root = write_root(tmp_path, FULL)
    jobs = JobManager()
    client = client_for(root, jobs=jobs)
    body, before = y_to_dg(client), stored(root)
    if busy == "running":
        jobs.hardware_lock.acquire()
    else:
        jobs._hardware_queue.append("waiting")
    response = client.put(Y, json=body)
    assert response.status_code == 409 and response.headers["X-Error-Code"] == "hardware_busy"
    assert stored(root) == before
    # 预览与可选项只读，任务运行时照常可用。
    assert client.post(f"{Y}/preview", json=body).status_code == 200


def test_drive_error_codes(tmp_path, client_for, monkeypatch):
    root = write_root(tmp_path, FULL)
    jobs = JobManager()
    client = client_for(root, jobs=jobs)
    assert client.get("/api/setup-topology/drives/nope/options").status_code == 404
    refused = client.get("/api/setup-topology/drives/lockin_demod0/options")
    assert refused.status_code == 409 and refused.headers["X-Error-Code"] == "drive_not_reassignable"
    assert "物理量映射" in refused.json()["detail"]
    body, before = y_to_dg(client), stored(root)

    def fail(*_args, **_kwargs):
        raise OSError("磁盘已满")

    monkeypatch.setattr(drive_reassign, "save_wiring", fail)
    response = client.put(Y, json=body)
    assert response.status_code == 500 and "磁盘已满" in response.json()["detail"]
    assert stored(root) == before and not jobs.hardware_lock.locked()


def test_drive_routes_are_registered_on_main_app():
    from GUI.backend import main

    paths = main.app.openapi()["paths"]
    assert list(paths["/api/setup-topology/drives/{key}/options"]) == ["get"]
    assert list(paths["/api/setup-topology/drives/{key}/preview"]) == ["post"]
    assert list(paths["/api/setup-topology/drives/{key}"]) == ["put"]
