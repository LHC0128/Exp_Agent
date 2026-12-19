"""装置拓扑只读接口的临时根目录回归：返回形状、实验可运行性、错误码与路由注册。"""

from __future__ import annotations

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from lab_workflows import experiments
from lab_workflows.setup_topology import SetupTopologyReport
from lab_workflows.test_setup_topology import FULL, X_ON_DG, Y_ON_DG, definition, write_root

from .setup_topology_api import create_router


@pytest.fixture
def client_for(monkeypatch):
    clients = []

    def make(root, definitions=()):
        monkeypatch.chdir(root)  # 映射预检按工作目录定位项目根
        monkeypatch.setattr(experiments, "list_experiments", lambda: list(definitions))
        app = FastAPI()
        app.include_router(create_router(lambda: root))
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
    assert {"setup_id", "wiring_revision", "wiring_confirmed_on", "issues", "quantities", "experiments",
            "capability_labels"} <= set(body)
    y = next(item for item in body["quantities"] if item["key"] == "Y_magnetic_field")
    assert y["wiring"]["status"] == "mismatch"
    assert y["wiring"]["port"] == {"device": "王湾xy", "port": "ch2 / CH2 Output"}
    assert y["loop"]["id"] == "y-dg" and y["aliases"] == ["rf_coil"]
    result = {item["id"]: item for item in body["experiments"]}
    assert result["x-burst"]["runnable"] is True and result["x-burst"]["drives"][0]["missing"] == []
    assert result["y-sine"]["runnable"] is True and result["y-sine"]["errors"] == []
    assert result["y-sine"]["warnings"][0].startswith("Y_magnetic_field 接线与映射不一致")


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
