"""lab_client topology 与 MCP lab_topology 的无硬件回归：经真实路由读临时根目录的装置拓扑，核对紧凑投影。"""
from __future__ import annotations

import json

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from GUI.backend.setup_topology_api import create_router
from lab_workflows import experiments
from lab_workflows.test_setup_topology import FULL, Y_ON_DG, definition, write_root
from tools import lab_client, lab_mcp_server
from tools.lab_client import EXIT_OK, EXIT_REFUSED, LabClient, LabClientError

EXPERIMENTS = [
    definition("y-sine", ("Y_magnetic_field", "lockin_demod0"), {"Y_magnetic_field": {"sine"}}),
    definition("x-burst", ("X_magnetic_field",), {"X_magnetic_field": {"infinite_burst"}}),
    definition("missing", ("Probe_AOM_AM",)),
]


@pytest.fixture
def client(tmp_path, monkeypatch):
    root = write_root(tmp_path, {**FULL, "Y_magnetic_field": Y_ON_DG})
    monkeypatch.chdir(root)  # 映射预检按工作目录定位项目根
    monkeypatch.setattr(experiments, "list_experiments", lambda: list(EXPERIMENTS))
    app = FastAPI()
    app.include_router(create_router(lambda: root))
    with TestClient(app) as http:
        yield LabClient(http, log=lambda _: None)


@pytest.fixture
def cli(client, capsys):
    def run(*argv: str):
        try:
            code = lab_client.main(list(argv), client=client)
        except SystemExit as exc:
            code = exc.code if isinstance(exc.code, int) else EXIT_REFUSED
        captured = capsys.readouterr()
        return code, json.loads(captured.out) if captured.out.strip() else None, captured.err

    return run


def test_compact_view_lists_one_line_per_quantity_and_blocked_experiments(cli):
    code, report, _ = cli("topology")
    assert code == EXIT_OK
    assert set(report) == {"setup", "wiring_confirmed_on", "issues", "quantities", "experiments"}
    assert report["wiring_confirmed_on"] == "2026-12-18"
    lines = {item["key"]: item for item in report["quantities"]}
    assert lines["X_magnetic_field"] == {
        "key": "X_magnetic_field", "drive": "DG4000 dg_xy CH1", "port": "王湾xy / ch1 / CH1 Output",
        "caps": ["dc", "sine", "burst", "infinite_burst", "arbitrary", "am"], "coils": ["hh-x", "cos-x"],
        "loop": "x-dg", "wiring": "confirmed",
    }
    assert lines["Y_magnetic_field"]["wiring"] == "mismatch" and "不一致" in lines["Y_magnetic_field"]["reason"]
    assert "caps" not in lines["Time_sequence_2"] and "coils" not in lines["Time_sequence_2"]
    assert lines["lockin_demod0"]["wiring"] == "unprofiled" and "port" not in lines["lockin_demod0"]
    assert report["experiments"]["total"] == 3 and report["experiments"]["runnable"] == 2
    [blocked] = report["experiments"]["blocked"]
    assert blocked == {"id": "missing", "errors": ["实验缺少物理量映射: Probe_AOM_AM"]}


def test_experiment_filter_keeps_used_quantities_and_full_reasons(cli):
    code, report, _ = cli("topology", "--experiment", "y-sine")
    assert code == EXIT_OK
    assert [item["key"] for item in report["quantities"]] == ["Y_magnetic_field", "lockin_demod0"]
    assert report["experiment"]["runnable"] is True
    assert report["experiment"]["warnings"][0].startswith("Y_magnetic_field 接线与映射不一致")
    assert report["experiment"]["drives"] == [
        {"key": "Y_magnetic_field", "needs": ["sine"], "have": ["dc", "sine", "burst", "infinite_burst", "arbitrary", "am"],
         "missing": []}]
    code, report, _ = cli("topology", "--experiment", "y-sine", "--full")
    assert report["quantities"][0]["wiring"]["port"] == {"device": "王湾xy", "port": "ch2 / CH2 Output"}


def test_full_returns_api_payload(client):
    payload = client.topology(full=True)
    assert {"quantities", "experiments", "capability_labels", "wiring_revision"} <= set(payload)


def test_unknown_experiment_and_bad_payload_are_refused(client, cli, monkeypatch):
    code, report, err = cli("topology", "--experiment", "nope")
    assert (code, report) == (EXIT_REFUSED, None) and "没有实验 nope" in err
    monkeypatch.setattr(client, "get", lambda path: {"quantities": [{"key": "X"}], "experiments": []})
    with pytest.raises(LabClientError, match="返回格式不符合预期"):
        client.topology()


def test_mcp_handler_delegates_to_lab_client():
    class Fake:
        def __init__(self):
            self.calls = []

        def topology(self, **kwargs):
            self.calls.append(kwargs)
            return {"quantities": []}

    fake = Fake()
    assert lab_mcp_server.call_topology(fake, experiment_id="y-sine") == {
        "exit_code": EXIT_OK, "report": {"quantities": []}}
    assert fake.calls == [{"experiment_id": "y-sine", "full": False}]
