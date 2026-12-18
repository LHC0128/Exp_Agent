"""跨实验值事实聚合的无硬件测试（不做单位/质量/约束策略判断）。"""
from __future__ import annotations

import copy
import json

import httpx
import pytest

from tools import lab_client, lab_composition, lab_mcp_server
from tools.lab_client import EXIT_OK, LabClient

SOURCE = "coil-constant-calibration"
RUN = "run-coil-1"
TARGET = "pi-width-scan"
SUMMARY_PATH = f"/api/experiments/{SOURCE}/runs/{RUN}/summary"
SOURCE_SCHEMA_PATH = f"/api/experiments/{SOURCE}/schema"
TARGET_SCHEMA_PATH = f"/api/experiments/{TARGET}/schema"

SOURCE_SCHEMA = {
    "schema_version": 1,
    "fields": [
        {
            "name": "INITIAL_HZ_PER_MA",
            "type": "number",
            "default": 602.0,
            "unit": "Hz/mA",
            "minimum": 0.001,
            "maximum": None,
            "read_only": False,
        },
        {
            "name": "BIDIRECTIONAL_SCAN",
            "type": "boolean",
            "default": True,
            "unit": "",
            "read_only": False,
        },
    ],
}

TARGET_SCHEMA = {
    "schema_version": 1,
    "fields": [
        {
            "name": "COIL_CONSTANT_HZ_PER_MA",
            "type": "number",
            "default": 653.79,
            "unit": "Hz/mA",
            "minimum": 1e-6,
            "maximum": 2000.0,
            "read_only": False,
        },
        {
            "name": "INT_FIELD",
            "type": "integer",
            "default": 1,
            "unit": "",
            "minimum": 0,
            "maximum": 10,
            "read_only": False,
        },
        {
            "name": "IC_MODE",
            "type": "string",
            "default": "a",
            "unit": "",
            "options": [{"value": "a", "label": "A"}, {"value": "b", "label": "B"}],
            "read_only": False,
        },
        {
            "name": "READ_ONLY_FIELD",
            "type": "number",
            "default": 1.0,
            "unit": "Hz/mA",
            "read_only": True,
        },
    ],
}


def test_parse_mapping_items_and_mapping_inputs_structural():
    assert lab_composition.parse_mapping_items(None, "--metric") is None
    assert lab_composition.parse_mapping_items([], "--parameter") is None
    assert lab_composition.parse_mapping_items(["A=path", "B=path"], "--metric") == {
        "A": "path",
        "B": "path",
    }
    for bad in (["A=x", "A=y"], ["bad"], ["=x"], ["A="]):
        with pytest.raises(ValueError):
            lab_composition.parse_mapping_items(bad, "--metric")
    assert lab_composition.validate_mapping_inputs({"A": "x"}, None) == ({"A": "x"}, None)
    for args in (
        (None, None),
        ({}, None),
        ({"A": ""}, None),
        ({"A": "x"}, {"A": "y"}),
        ("not-map", None),
        ({"": "x"}, None),
    ):
        with pytest.raises(ValueError):
            lab_composition.validate_mapping_inputs(*args)


def test_build_plan_outputs_facts_without_policy_verdict():
    summary = {
        "completion_status": "completed",
        "analysis_status": "quality_failed",
        "criteria_pass": False,
        "native_quality": {"success": True},
        "metrics_status": "blocked",
        "metrics_reason": "分析已过期",
        "metrics": [
            {"path": "K_Hz_per_mA", "value": 650.5, "unit": None, "status": "ok"},
            {
                "path": "blocked_path",
                "value": None,
                "unit": None,
                "status": "blocked",
                "reason": "分析已过期",
            },
        ],
        "parameters": [
            {"name": "INITIAL_HZ_PER_MA", "value": 612.5, "status": "ok"},
            {"name": "MISSING_PARAM", "value": None, "status": "missing", "reason": "缺键"},
        ],
    }
    # 目标字段故意同时存在只读、单位空、范围与度量不一致，验证不会拒绝，只输出事实。
    plan = lab_composition.build_plan(
        SOURCE,
        RUN,
        summary,
        copy.deepcopy(SOURCE_SCHEMA),
        TARGET,
        copy.deepcopy(TARGET_SCHEMA),
        metrics={
            "COIL_CONSTANT_HZ_PER_MA": "K_Hz_per_mA",
            "READ_ONLY_FIELD": "blocked_path",
            "NO_SUCH_FIELD": "missing_path",
        },
        parameters={
            "IC_MODE": "INITIAL_HZ_PER_MA",
            "INT_FIELD": "MISSING_PARAM",
        },
    )
    assert plan["quality"] == {
        "completion_status": "completed",
        "analysis_status": "quality_failed",
        "criteria_pass": False,
        "native_quality": {"success": True},
        "metrics_status": "blocked",
        "metrics_reason": "分析已过期",
    }
    assert "status" not in plan["quality"]
    metric_by_target = {item["target"]: item for item in plan["metrics"]}
    ok_entry = metric_by_target["COIL_CONSTANT_HZ_PER_MA"]
    assert ok_entry["source"] == "K_Hz_per_mA"
    assert ok_entry["value"] == 650.5 and ok_entry["unit"] is None and ok_entry["status"] == "ok"
    assert ok_entry["target_field"] == {
        "name": "COIL_CONSTANT_HZ_PER_MA",
        "type": "number",
        "unit": "Hz/mA",
        "read_only": False,
        "minimum": 1e-6,
        "maximum": 2000.0,
    }
    blocked_entry = metric_by_target["READ_ONLY_FIELD"]
    assert blocked_entry["value"] is None and blocked_entry["status"] == "blocked"
    assert blocked_entry["reason"] == "分析已过期"
    assert blocked_entry["target_field"]["read_only"] is True
    missing_target = metric_by_target["NO_SUCH_FIELD"]
    assert missing_target["status"] == "missing"
    assert missing_target["reason"] == "源运行结果缺少指标：missing_path"
    assert missing_target["target_field"] is None
    param_by_target = {item["target"]: item for item in plan["parameters"]}
    mode_entry = param_by_target["IC_MODE"]
    assert mode_entry["source"] == "INITIAL_HZ_PER_MA"
    assert mode_entry["value"] == 612.5
    assert mode_entry["unit"] == "Hz/mA"
    assert mode_entry["source_field"]["unit"] == "Hz/mA"
    assert mode_entry["target_field"]["type"] == "string"
    assert mode_entry["target_field"]["options"] == [
        {"value": "a", "label": "A"},
        {"value": "b", "label": "B"},
    ]
    missing_param = param_by_target["INT_FIELD"]
    assert missing_param["status"] == "missing"
    assert missing_param["reason"] == "缺键"
    # overrides 只收集 status=ok 的事实值；其余留给调用方依据事实判断。
    assert plan["overrides"] == {
        "COIL_CONSTANT_HZ_PER_MA": 650.5,
        "IC_MODE": 612.5,
    }


def test_build_plan_missing_summary_arrays_and_source_schema_are_facts():
    plan = lab_composition.build_plan(
        SOURCE,
        RUN,
        {
            "completion_status": "failed",
            "analysis_status": None,
            "criteria_pass": None,
        },
        None,
        TARGET,
        {"fields": [
            {"name": "FIELD_M", "type": "number", "unit": "V"},
            {"name": "FIELD_P", "type": "number", "unit": "V"},
        ]},
        metrics={"FIELD_M": "x.y"},
        parameters={"FIELD_P": "P"},
    )
    assert plan["quality"] == {
        "completion_status": "failed",
        "analysis_status": None,
        "criteria_pass": None,
    }
    assert plan["metrics"][0]["status"] == "unavailable"
    assert plan["metrics"][0]["reason"] == "源运行结果缺少有效 metrics 数组"
    assert plan["metrics"][0]["target_field"] == {
        "name": "FIELD_M",
        "type": "number",
        "unit": "V",
    }
    assert plan["parameters"][0]["status"] == "unavailable"
    assert plan["parameters"][0]["reason"] == "源运行结果缺少有效 parameters 数组"
    assert plan["parameters"][0]["source_field"] is None
    assert plan["parameters"][0]["target_field"] == {
        "name": "FIELD_P",
        "type": "number",
        "unit": "V",
    }
    assert plan["overrides"] == {}
    assert "status" not in plan["quality"]


@pytest.mark.parametrize(
    "schema",
    [
        {"fields": "not-a-list"},
        {"fields": [None]},
        {"fields": [{"name": ""}]},
        {"fields": [{"name": "A"}, {"name": "A"}]},
    ],
)
def test_build_plan_rejects_malformed_schema_structure(schema):
    with pytest.raises(ValueError):
        lab_composition.build_plan(
            SOURCE, RUN, {}, None, TARGET, schema, metrics={"A": "x"}
        )


def _transport(backend: dict):
    requests: list[httpx.Request] = []

    def handle(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        path = request.url.path
        if path == "/api/health":
            return httpx.Response(
                200,
                json={
                    "status": "ok",
                    "runtime_mode": "lab",
                    "agent_api_version": 1,
                    "agent_capabilities": ["compact_views"],
                },
            )
        if path == SUMMARY_PATH:
            requested_metrics = request.url.params.get_list("metrics")
            requested_params = request.url.params.get_list("parameters")
            payload = {
                "experiment_id": SOURCE,
                "run_id": RUN,
                "completion_status": backend.get("completion_status", "completed"),
                "analysis_status": backend.get("analysis_status", "completed"),
                "criteria_pass": backend.get("criteria_pass"),
                "artifact_count": 0,
            }
            if requested_metrics:
                payload["metrics"] = [
                    {
                        "path": name,
                        "value": backend["metrics"].get(name),
                        "unit": None,
                        "status": "ok",
                    }
                    for name in requested_metrics
                ]
                payload["metrics_status"] = "ok"
                payload["metrics_reason"] = None
                payload["native_quality"] = {"success": True}
            if requested_params:
                payload["parameters"] = [
                    {
                        "name": name,
                        "value": backend["parameters"].get(name),
                        "status": "ok",
                    }
                    for name in requested_params
                ]
            return httpx.Response(200, json=payload)
        if path == SOURCE_SCHEMA_PATH:
            return httpx.Response(200, json=backend["source_schema"])
        if path == TARGET_SCHEMA_PATH:
            return httpx.Response(200, json=backend["target_schema"])
        return httpx.Response(404, json={"detail": path})

    http = httpx.Client(
        base_url="http://lab.test",
        transport=httpx.MockTransport(handle),
        trust_env=False,
    )
    return http, requests


def _backend() -> dict:
    return {
        "metrics": {"K_Hz_per_mA": 650.5},
        "parameters": {"INITIAL_HZ_PER_MA": 612.5},
        "source_schema": copy.deepcopy(SOURCE_SCHEMA),
        "target_schema": copy.deepcopy(TARGET_SCHEMA),
    }


def test_compose_http_facts_and_request_counts(capsys):
    backend = _backend()
    http, requests = _transport(backend)
    try:
        client = LabClient(http, log=lambda _: None)
        plan = client.compose(
            SOURCE, RUN, TARGET, metrics={"COIL_CONSTANT_HZ_PER_MA": "K_Hz_per_mA"}
        )
        assert plan["overrides"] == {"COIL_CONSTANT_HZ_PER_MA": 650.5}
        assert plan["metrics"][0]["target_field"]["unit"] == "Hz/mA"
        assert plan["quality"]["criteria_pass"] is None
        assert [request.url.path for request in requests] == [
            "/api/health",
            SUMMARY_PATH,
            TARGET_SCHEMA_PATH,
        ]
        assert requests[1].url.params.get_list("metrics") == ["K_Hz_per_mA"]

        requests.clear()
        same = client.compose(
            SOURCE,
            RUN,
            SOURCE,
            parameters={"INITIAL_HZ_PER_MA": "INITIAL_HZ_PER_MA"},
        )
        assert same["overrides"] == {"INITIAL_HZ_PER_MA": 612.5}
        assert same["parameters"][0]["source_field"]["unit"] == "Hz/mA"
        assert same["parameters"][0]["target_field"]["unit"] == "Hz/mA"
        assert [request.url.path for request in requests] == [
            SUMMARY_PATH,
            SOURCE_SCHEMA_PATH,
        ]
        assert requests[0].url.params.get_list("parameters") == ["INITIAL_HZ_PER_MA"]

        requests.clear()
        combined = client.compose(
            SOURCE,
            RUN,
            TARGET,
            metrics={"COIL_CONSTANT_HZ_PER_MA": "K_Hz_per_mA"},
            parameters={"INITIAL_HZ_PER_MA": "INITIAL_HZ_PER_MA"},
        )
        assert combined["overrides"] == {
            "COIL_CONSTANT_HZ_PER_MA": 650.5,
            "INITIAL_HZ_PER_MA": 612.5,
        }
        assert [request.url.path for request in requests] == [
            SUMMARY_PATH,
            SOURCE_SCHEMA_PATH,
            TARGET_SCHEMA_PATH,
        ]

        # 质量失败与布尔/单位事实不阻止 compose；只原样输出事实。
        backend["criteria_pass"] = False
        backend["analysis_status"] = "quality_failed"
        base = client.compose(
            SOURCE, RUN, TARGET, metrics={"COIL_CONSTANT_HZ_PER_MA": "K_Hz_per_mA"}
        )
        assert base["quality"]["criteria_pass"] is False
        assert base["quality"]["analysis_status"] == "quality_failed"
        assert base["overrides"] == {"COIL_CONSTANT_HZ_PER_MA": 650.5}

        # CLI / MCP 复用同一事实结果。
        backend["analysis_status"] = "completed"
        backend["criteria_pass"] = None
        code = lab_client.main(
            [
                "compose",
                SOURCE,
                RUN,
                TARGET,
                "--metric",
                "COIL_CONSTANT_HZ_PER_MA=K_Hz_per_mA",
            ],
            client=client,
        )
        captured = capsys.readouterr()
        assert code == EXIT_OK
        assert json.loads(captured.out)["overrides"] == {"COIL_CONSTANT_HZ_PER_MA": 650.5}
        assert captured.err == ""
        mcp_result = lab_mcp_server.call_compose(
            client,
            SOURCE,
            RUN,
            TARGET,
            metrics={"COIL_CONSTANT_HZ_PER_MA": "K_Hz_per_mA"},
        )
        assert mcp_result["exit_code"] == EXIT_OK
        assert mcp_result["report"]["overrides"] == {"COIL_CONSTANT_HZ_PER_MA": 650.5}
    finally:
        http.close()
