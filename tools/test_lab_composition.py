from __future__ import annotations

import copy
import json
import math

import httpx
import pytest

from tools import lab_client, lab_composition, lab_mcp_server
from tools.lab_client import EXIT_OK, EXIT_REFUSED, LabClient, LabClientError

SOURCE = "coil-constant-calibration"
RUN = "run-coil-1"
TARGET = "pi-width-scan"

SUMMARY = {
    "run_id": RUN,
    "timestamp": "2026-12-16 10:00:00",
    "run_tag": "coil",
    "completion_status": "completed",
    "analysis_status": "completed",
    "criteria_pass": True,
    "parameters": {
        "INITIAL_HZ_PER_MA": 612.5,
        "BIDIRECTIONAL_SCAN": True,
        "SOURCE_TAG": "a",
    },
    "artifacts": {},
    "analysis": {"status": "completed"},
}

ANALYSIS = {
    "run_id": RUN,
    "revision": 1,
    "options": {},
    "steps": {"B01": {"status": "completed", "error": "", "artifacts": []}},
    "summary": {
        "status": "completed",
        "K_Hz_per_mA": 650.5,
        "K_uncertainty_Hz_per_mA": 2.5,
        "quality_passed": True,
    },
    "fingerprint": {},
}

SOURCE_SCHEMA = {
    "schema_version": 1,
    "fields": [
        {
            "name": "INITIAL_HZ_PER_MA",
            "label": "预测频率斜率",
            "type": "number",
            "default": 602.0,
            "unit": "Hz/mA",
            "minimum": 0.001,
            "maximum": None,
            "read_only": False,
        },
        {
            "name": "BIDIRECTIONAL_SCAN",
            "label": "正反向",
            "type": "boolean",
            "default": True,
            "unit": "",
            "read_only": False,
        },
        {
            "name": "SOURCE_TAG",
            "label": "标签",
            "type": "string",
            "default": "a",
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
            "label": "Z 线圈常数",
            "type": "number",
            "default": 653.79,
            "unit": "Hz/mA",
            "minimum": 1e-6,
            "maximum": 2000.0,
            "read_only": False,
        },
        {
            "name": "COIL_CONSTANT_ALT_HZ_PER_MA",
            "label": "Z 线圈常数副本",
            "type": "number",
            "default": 653.79,
            "unit": "Hz/mA",
            "minimum": 1e-6,
            "maximum": None,
            "read_only": False,
        },
        {
            "name": "INT_FIELD",
            "label": "整数",
            "type": "integer",
            "default": 1,
            "unit": "",
            "minimum": 0,
            "maximum": 10,
            "read_only": False,
        },
        {
            "name": "IC_MODE",
            "label": "模式",
            "type": "string",
            "default": "a",
            "unit": "",
            "options": [{"value": "a", "label": "A"}, {"value": "b", "label": "B"}],
            "read_only": False,
        },
        {
            "name": "READ_ONLY_FIELD",
            "label": "只读字段",
            "type": "number",
            "default": 1.0,
            "unit": "Hz/mA",
            "read_only": True,
        },
        {
            "name": "ZERO_MIN_FIELD",
            "label": "零下限",
            "type": "number",
            "default": 0.2,
            "unit": "",
            "minimum": 0.0,
            "read_only": False,
        },
        {
            "name": "NO_UNIT_FIELD",
            "label": "无单位",
            "type": "number",
            "default": 1.0,
            "unit": "",
            "read_only": False,
        },
        {
            "name": "EMPTY_OPTIONS_FIELD",
            "label": "空枚举",
            "type": "string",
            "default": "x",
            "unit": "",
            "options": [],
            "read_only": False,
        },
        {
            "name": "STRING_HZ_FIELD",
            "label": "字符串同单位",
            "type": "string",
            "default": "",
            "unit": "Hz/mA",
            "read_only": False,
        },
        {
            "name": "BOOL_HZ_FIELD",
            "label": "布尔同单位",
            "type": "boolean",
            "default": False,
            "unit": "Hz/mA",
            "read_only": False,
        },
        {
            "name": "INT_HZ_FIELD",
            "label": "整数同单位",
            "type": "integer",
            "default": 0,
            "unit": "Hz/mA",
            "read_only": False,
        },
    ],
}

SUMMARY_PATH = f"/api/experiments/{SOURCE}/runs/{RUN}/summary"
ANALYSIS_PATH = f"/api/experiments/{SOURCE}/runs/{RUN}/analysis"
SOURCE_SCHEMA_PATH = f"/api/experiments/{SOURCE}/schema"
TARGET_SCHEMA_PATH = f"/api/experiments/{TARGET}/schema"


class FakeComposeBackend:
    def __init__(self) -> None:
        self.requests: list[tuple[str, str, bytes]] = []
        self.raw_routes: dict[str, bytes] = {}
        self.routes: dict[str, dict] = {
            SUMMARY_PATH: copy.deepcopy(SUMMARY),
            ANALYSIS_PATH: copy.deepcopy(ANALYSIS),
            SOURCE_SCHEMA_PATH: copy.deepcopy(SOURCE_SCHEMA),
            TARGET_SCHEMA_PATH: copy.deepcopy(TARGET_SCHEMA),
        }

    def _raw(self, path: str) -> dict:
        if path in self.raw_routes:
            return json.loads(self.raw_routes[path].decode("utf-8"))
        return copy.deepcopy(self.routes[path])

    def _compact_summary(self, request: httpx.Request) -> httpx.Response:
        views = lab_client._agent_views
        params = request.url.params
        metrics = params.get_list("metrics") or None
        parameters = params.get_list("parameters") or None
        analysis = None
        if metrics is not None:
            if ANALYSIS_PATH not in self.routes and ANALYSIS_PATH not in self.raw_routes:
                return httpx.Response(404, json={"detail": "未知分析路径"})
            try:
                projected, inner = views.project_analysis_payload(
                    SOURCE, RUN, self._raw(ANALYSIS_PATH)
                )
            except ValueError as exc:
                return httpx.Response(500, json={"detail": f"分析状态投影失败：{exc}"})
            analysis = {"state": projected, "summary": inner}
        try:
            content = views.project_run_summary(
                SOURCE, RUN, copy.deepcopy(self.routes[SUMMARY_PATH]),
                metrics=metrics, parameters=parameters, analysis=analysis,
            )
        except ValueError as exc:
            return httpx.Response(500, json={"detail": f"运行摘要投影失败：{exc}"})
        return httpx.Response(200, json=content)

    def handle(self, request: httpx.Request) -> httpx.Response:
        self.requests.append((request.method, request.url.path, request.content))
        if request.method != "GET":
            return httpx.Response(405, json={"detail": "测试只接受 GET"})
        if request.url.path == "/api/health":
            return httpx.Response(200, json={
                "status": "ok", "runtime_mode": "lab",
                "agent_api_version": 1, "agent_capabilities": ["compact_views"],
            })
        if request.url.path == SUMMARY_PATH and request.url.params.get("view") == "compact":
            return self._compact_summary(request)
        if request.url.path not in self.routes:
            return httpx.Response(404, json={"detail": "未配置的假路径"})
        if request.url.path in self.raw_routes:
            return httpx.Response(
                200,
                content=self.raw_routes[request.url.path],
                headers={"content-type": "application/json"},
            )
        return httpx.Response(200, json=copy.deepcopy(self.routes[request.url.path]))


@pytest.fixture
def backend():
    return FakeComposeBackend()


@pytest.fixture
def client(backend):
    http = httpx.Client(
        base_url="http://lab.test",
        transport=httpx.MockTransport(backend.handle),
        trust_env=False,
    )
    lab = LabClient(http, log=lambda _: None)
    lab._negotiate_agent_api()
    backend.requests.clear()
    yield lab
    http.close()


def _run_cli(client, capsys, argv):
    code = lab_client.main(argv, client=client)
    captured = capsys.readouterr()
    payload = json.loads(captured.out) if captured.out else None
    return code, payload, captured.err, captured.out


def _paths(backend):
    return [(method, path) for method, path, _ in backend.requests]


def _assert_all_get_no_body(backend):
    assert backend.requests
    assert all(method == "GET" for method, _, _ in backend.requests)
    assert all(content in (b"", "") for _, _, content in backend.requests)


def test_compose_coil_metric_to_pi_width_cli_mcp_sdk_share_shape(client, backend, capsys):
    expected = {
        "source_experiment_id": SOURCE,
        "run_id": RUN,
        "target_experiment_id": TARGET,
        "quality": {
            "status": "passed",
            "completion_status": "completed",
            "analysis_status": "completed",
            "criteria_pass": True,
            "native_quality": {"quality_passed": True},
            "metrics_status": "ok",
        },
        "metrics": [
            {
                "target": "COIL_CONSTANT_HZ_PER_MA",
                "source": "K_Hz_per_mA",
                "value": 650.5,
                "unit": "Hz/mA",
                "unit_source": (
                    "lab_workflows/experiment_modules/"
                    "coil_constant_calibration/analysis_steps.py"
                ),
            }
        ],
        "parameters": [],
        "overrides": {"COIL_CONSTANT_HZ_PER_MA": 650.5},
    }
    expected_requests = [
        ("GET", SUMMARY_PATH),
        ("GET", TARGET_SCHEMA_PATH),
    ]

    assert (
        client.compose(
            SOURCE,
            RUN,
            TARGET,
            metrics={"COIL_CONSTANT_HZ_PER_MA": "K_Hz_per_mA"},
        )
        == expected
    )
    assert _paths(backend) == expected_requests
    _assert_all_get_no_body(backend)

    backend.requests.clear()
    result = lab_mcp_server.call_compose(
        client,
        SOURCE,
        RUN,
        TARGET,
        metrics={"COIL_CONSTANT_HZ_PER_MA": "K_Hz_per_mA"},
    )
    assert result == {"exit_code": EXIT_OK, "report": expected}
    assert _paths(backend) == expected_requests
    _assert_all_get_no_body(backend)

    backend.requests.clear()
    code, payload, err, out = _run_cli(
        client,
        capsys,
        [
            "compose",
            SOURCE,
            RUN,
            TARGET,
            "--metric",
            "COIL_CONSTANT_HZ_PER_MA=K_Hz_per_mA",
        ],
    )
    assert code == EXIT_OK, err
    assert payload == expected
    assert json.loads(out) == expected
    assert err == ""
    assert _paths(backend) == expected_requests
    _assert_all_get_no_body(backend)


def test_compose_parameters_use_snapshot_and_source_target_schema(
    client, backend, capsys
):
    expected = {
        "source_experiment_id": SOURCE,
        "run_id": RUN,
        "target_experiment_id": TARGET,
        "quality": {
            "status": "passed",
            "completion_status": "completed",
            "analysis_status": "completed",
            "criteria_pass": True,
        },
        "metrics": [],
        "parameters": [
            {
                "target": "COIL_CONSTANT_HZ_PER_MA",
                "source": "INITIAL_HZ_PER_MA",
                "value": 612.5,
                "unit": "Hz/mA",
            }
        ],
        "overrides": {"COIL_CONSTANT_HZ_PER_MA": 612.5},
    }
    code, payload, err, _ = _run_cli(
        client,
        capsys,
        [
            "compose",
            SOURCE,
            RUN,
            TARGET,
            "--parameter",
            "COIL_CONSTANT_HZ_PER_MA=INITIAL_HZ_PER_MA",
        ],
    )
    assert code == EXIT_OK, err
    assert payload == expected
    expected_requests = [
        ("GET", SUMMARY_PATH),
        ("GET", SOURCE_SCHEMA_PATH),
        ("GET", TARGET_SCHEMA_PATH),
    ]
    assert _paths(backend) == expected_requests
    _assert_all_get_no_body(backend)
    assert expected["overrides"]["COIL_CONSTANT_HZ_PER_MA"] != 653.79


def test_compose_metrics_and_parameters_combined_and_duplicate_sources(client, backend):
    assert client.compose(
        SOURCE,
        RUN,
        TARGET,
        metrics={
            "COIL_CONSTANT_HZ_PER_MA": "K_Hz_per_mA",
            "COIL_CONSTANT_ALT_HZ_PER_MA": "K_Hz_per_mA",
        },
    )["overrides"] == {
        "COIL_CONSTANT_HZ_PER_MA": 650.5,
        "COIL_CONSTANT_ALT_HZ_PER_MA": 650.5,
    }
    assert _paths(backend) == [
        ("GET", SUMMARY_PATH),
        ("GET", TARGET_SCHEMA_PATH),
    ]

    backend.requests.clear()
    plan = client.compose(
        SOURCE,
        RUN,
        TARGET,
        metrics={"COIL_CONSTANT_HZ_PER_MA": "K_Hz_per_mA"},
        parameters={"COIL_CONSTANT_ALT_HZ_PER_MA": "INITIAL_HZ_PER_MA"},
    )
    assert plan["overrides"] == {
        "COIL_CONSTANT_HZ_PER_MA": 650.5,
        "COIL_CONSTANT_ALT_HZ_PER_MA": 612.5,
    }
    assert [item["target"] for item in plan["metrics"]] == ["COIL_CONSTANT_HZ_PER_MA"]
    assert [item["target"] for item in plan["parameters"]] == [
        "COIL_CONSTANT_ALT_HZ_PER_MA"
    ]
    assert _paths(backend) == [
        ("GET", SUMMARY_PATH),
        ("GET", SOURCE_SCHEMA_PATH),
        ("GET", TARGET_SCHEMA_PATH),
    ]
    _assert_all_get_no_body(backend)


@pytest.mark.parametrize(
    "argv",
    [
        ("compose", SOURCE, RUN, TARGET),
        ("compose", SOURCE, RUN, TARGET, "--metric", "NO_ASSIGN"),
        ("compose", SOURCE, RUN, TARGET, "--metric", "=K_Hz_per_mA"),
        ("compose", SOURCE, RUN, TARGET, "--metric", "COIL_CONSTANT_HZ_PER_MA="),
        (
            "compose",
            SOURCE,
            RUN,
            TARGET,
            "--metric",
            "COIL_CONSTANT_HZ_PER_MA=K_Hz_per_mA",
            "--metric",
            "COIL_CONSTANT_HZ_PER_MA=K_Hz_per_mA",
        ),
        (
            "compose",
            SOURCE,
            RUN,
            TARGET,
            "--metric",
            "COIL_CONSTANT_HZ_PER_MA=K_Hz_per_mA",
            "--parameter",
            "COIL_CONSTANT_HZ_PER_MA=INITIAL_HZ_PER_MA",
        ),
        (
            "compose",
            "../escape",
            RUN,
            TARGET,
            "--metric",
            "COIL_CONSTANT_HZ_PER_MA=K_Hz_per_mA",
        ),
    ],
)
def test_compose_cli_invalid_mapping_rejected_before_http(client, backend, capsys, argv):
    code, payload, err, out = _run_cli(client, capsys, argv)
    assert code == EXIT_REFUSED and payload is None and out == "" and err
    assert not backend.requests


def test_compose_sdk_invalid_mapping_types_rejected_before_http(client, backend):
    invalid_cases = [
        {"metrics": {}},
        {"parameters": {}},
        {"metrics": {"X": ""}},
        {"metrics": {"": "K_Hz_per_mA"}},
        {"metrics": ["K_Hz_per_mA"]},
        {"parameters": {"X": 1}},
        {"metrics": {"X": "K_Hz_per_mA"}, "parameters": {"X": "INITIAL_HZ_PER_MA"}},
        {"metrics": {"X": "K_Hz_per_mA"}, "parameters": {}},
    ]
    for kwargs in invalid_cases:
        with pytest.raises(LabClientError):
            client.compose(SOURCE, RUN, TARGET, **kwargs)
    assert not backend.requests


def _set_summary(backend, **changes):
    backend.routes[SUMMARY_PATH].update(changes)


def _set_analysis(backend, **changes):
    backend.routes[ANALYSIS_PATH]["summary"].update(changes)


def test_compose_quality_rejections_and_unknown_label(client, backend, capsys):
    # 未知质量允许生成计划，但必须明确标为 unknown 而非 passed。
    backend.routes[SUMMARY_PATH].pop("criteria_pass")
    _set_analysis(backend, quality_passed=None)
    backend.routes[ANALYSIS_PATH]["summary"].pop("quality_passed")
    plan = client.compose(
        SOURCE,
        RUN,
        TARGET,
        parameters={"COIL_CONSTANT_HZ_PER_MA": "INITIAL_HZ_PER_MA"},
    )
    assert plan["quality"] == {
        "status": "unknown",
        "completion_status": "completed",
        "analysis_status": "completed",
        "criteria_pass": None,
    }
    assert plan["overrides"] == {"COIL_CONSTANT_HZ_PER_MA": 612.5}

    # 明确失败质量（criteria_pass=false）。
    _set_summary(backend, criteria_pass=False)
    backend.requests.clear()
    code, payload, err, out = _run_cli(
        client,
        capsys,
        [
            "compose",
            SOURCE,
            RUN,
            TARGET,
            "--parameter",
            "COIL_CONSTANT_HZ_PER_MA=INITIAL_HZ_PER_MA",
        ],
    )
    assert code == EXIT_REFUSED and payload is None and out == ""
    assert "质量" in err or "criteria_pass" in err
    _assert_all_get_no_body(backend)

    # 明确失败质量（native_quality.quality_passed=false，指标路径）。
    _set_summary(backend, criteria_pass=True)
    backend.routes[ANALYSIS_PATH]["summary"]["quality_passed"] = False
    backend.requests.clear()
    result = lab_mcp_server.call_compose(
        client,
        SOURCE,
        RUN,
        TARGET,
        metrics={"COIL_CONSTANT_HZ_PER_MA": "K_Hz_per_mA"},
    )
    assert result["exit_code"] == EXIT_REFUSED and "report" not in result
    assert "质量" in result["error"] or "quality_passed" in result["error"]

    # 不完整采集拒绝。
    backend.routes[ANALYSIS_PATH]["summary"]["quality_passed"] = True
    _set_summary(backend, completion_status="failed")
    backend.requests.clear()
    with pytest.raises(LabClientError):
        client.compose(
            SOURCE,
            RUN,
            TARGET,
            parameters={"COIL_CONSTANT_HZ_PER_MA": "INITIAL_HZ_PER_MA"},
        )
    assert _paths(backend) == [
        ("GET", SUMMARY_PATH),
        ("GET", SOURCE_SCHEMA_PATH),
        ("GET", TARGET_SCHEMA_PATH),
    ]


def test_compose_rejects_explicit_failed_analysis_status(client, backend):
    _set_summary(backend, analysis_status="quality_failed", criteria_pass=None)
    with pytest.raises(LabClientError) as excinfo:
        client.compose(
            SOURCE,
            RUN,
            TARGET,
            parameters={"COIL_CONSTANT_HZ_PER_MA": "INITIAL_HZ_PER_MA"},
        )
    assert "质量" in str(excinfo.value) or "quality_failed" in str(excinfo.value)
    assert _paths(backend) == [
        ("GET", SUMMARY_PATH),
        ("GET", SOURCE_SCHEMA_PATH),
        ("GET", TARGET_SCHEMA_PATH),
    ]


def test_compose_rejects_blocked_and_unavailable_metrics(client, backend):
    backend.routes[ANALYSIS_PATH]["summary"]["status"] = "quality_failed"
    backend.requests.clear()
    with pytest.raises(LabClientError) as excinfo:
        client.compose(
            SOURCE,
            RUN,
            TARGET,
            metrics={"COIL_CONSTANT_HZ_PER_MA": "K_Hz_per_mA"},
        )
    assert "metrics_status" in str(excinfo.value) or "指标" in str(excinfo.value)
    assert _paths(backend) == [
        ("GET", SUMMARY_PATH),
        ("GET", TARGET_SCHEMA_PATH),
    ]

    backend.routes[ANALYSIS_PATH]["summary"]["status"] = "completed"
    backend.routes[ANALYSIS_PATH]["summary"].pop("K_Hz_per_mA")
    backend.requests.clear()
    with pytest.raises(LabClientError) as excinfo:
        client.compose(
            SOURCE,
            RUN,
            TARGET,
            metrics={"COIL_CONSTANT_HZ_PER_MA": "K_Hz_per_mA"},
        )
    assert "K_Hz_per_mA" in str(excinfo.value)
    assert _paths(backend) == [
        ("GET", SUMMARY_PATH),
        ("GET", TARGET_SCHEMA_PATH),
    ]

    backend.routes[ANALYSIS_PATH]["summary"]["K_Hz_per_mA"] = 650.5
    nan_payload = copy.deepcopy(backend.routes[ANALYSIS_PATH])
    nan_payload["summary"]["K_Hz_per_mA"] = float("nan")
    backend.raw_routes[ANALYSIS_PATH] = json.dumps(nan_payload, allow_nan=True).encode(
        "utf-8"
    )
    with pytest.raises(LabClientError):
        client.compose(
            SOURCE,
            RUN,
            TARGET,
            metrics={"COIL_CONSTANT_HZ_PER_MA": "K_Hz_per_mA"},
        )


def test_compose_rejects_unit_missing_or_mismatch_without_conversion(client, backend):
    for metric_path in ("K_Hz_per_mA",):
        backend.routes[TARGET_SCHEMA_PATH]["fields"][0]["unit"] = "Hz/A"
        with pytest.raises(LabClientError) as excinfo:
            client.compose(
                SOURCE,
                RUN,
                TARGET,
                metrics={"COIL_CONSTANT_HZ_PER_MA": metric_path},
            )
        assert "单位" in str(excinfo.value) and "不" in str(excinfo.value)

        backend.routes[TARGET_SCHEMA_PATH]["fields"][0]["unit"] = ""
        with pytest.raises(LabClientError) as excinfo:
            client.compose(
                SOURCE,
                RUN,
                TARGET,
                metrics={"COIL_CONSTANT_HZ_PER_MA": metric_path},
            )
        assert "单位" in str(excinfo.value)
        backend.routes[TARGET_SCHEMA_PATH]["fields"][0]["unit"] = "Hz/mA"

    # 源指标无已核实单位时也拒绝（不猜测）。
    backend.routes[ANALYSIS_PATH]["summary"]["pressure_pa"] = 1.25
    backend.requests.clear()
    with pytest.raises(LabClientError) as excinfo:
        client.compose(
            SOURCE,
            RUN,
            TARGET,
            metrics={"COIL_CONSTANT_HZ_PER_MA": "pressure_pa"},
        )
    assert "单位" in str(excinfo.value)
    assert _paths(backend) == [
        ("GET", SUMMARY_PATH),
        ("GET", TARGET_SCHEMA_PATH),
    ]


def test_compose_parameter_snapshot_missing_or_unavailable_no_default(client, backend):
    # 快照缺失时绝不回填 schema 默认值。
    backend.routes[SUMMARY_PATH]["parameters"].pop("INITIAL_HZ_PER_MA")
    with pytest.raises(LabClientError) as excinfo:
        client.compose(
            SOURCE,
            RUN,
            TARGET,
            parameters={"COIL_CONSTANT_HZ_PER_MA": "INITIAL_HZ_PER_MA"},
        )
    assert "INITIAL_HZ_PER_MA" in str(excinfo.value)
    assert "默认" in str(excinfo.value) or "missing" in str(excinfo.value)
    assert _paths(backend) == [
        ("GET", SUMMARY_PATH),
        ("GET", SOURCE_SCHEMA_PATH),
        ("GET", TARGET_SCHEMA_PATH),
    ]

    backend.routes[SUMMARY_PATH].pop("parameters")
    with pytest.raises(LabClientError) as excinfo:
        client.compose(
            SOURCE,
            RUN,
            TARGET,
            parameters={"COIL_CONSTANT_HZ_PER_MA": "INITIAL_HZ_PER_MA"},
        )
    assert "INITIAL_HZ_PER_MA" in str(excinfo.value)


def test_compose_rejects_schema_units_types_bounds_options_and_readonly(client, backend):
    backend.routes[SUMMARY_PATH]["parameters"]["INITIAL_HZ_PER_MA"] = 612.5

    # read_only 目标字段。
    with pytest.raises(LabClientError) as excinfo:
        client.compose(
            SOURCE,
            RUN,
            TARGET,
            parameters={"READ_ONLY_FIELD": "INITIAL_HZ_PER_MA"},
        )
    assert "只读" in str(excinfo.value)

    # 低于/高于 minimum/maximum（含 minimum=0 严格启用）。
    backend.routes[SUMMARY_PATH]["parameters"]["INITIAL_HZ_PER_MA"] = -1.0
    with pytest.raises(LabClientError) as excinfo:
        client.compose(
            SOURCE,
            RUN,
            TARGET,
            parameters={"COIL_CONSTANT_HZ_PER_MA": "INITIAL_HZ_PER_MA"},
        )
    assert "minimum" in str(excinfo.value) or "低于" in str(excinfo.value)

    backend.routes[SUMMARY_PATH]["parameters"]["INITIAL_HZ_PER_MA"] = 2001.0
    with pytest.raises(LabClientError):
        client.compose(
            SOURCE,
            RUN,
            TARGET,
            parameters={"COIL_CONSTANT_HZ_PER_MA": "INITIAL_HZ_PER_MA"},
        )

    backend.routes[SUMMARY_PATH]["parameters"]["INITIAL_HZ_PER_MA"] = 612.5

    # 参数目标枚举校验（IC_MODE 只允许 a/b）。
    backend.routes[SUMMARY_PATH]["parameters"]["SOURCE_TAG"] = "not-an-option"
    with pytest.raises(LabClientError) as excinfo:
        client.compose(
            SOURCE,
            RUN,
            TARGET,
            parameters={"IC_MODE": "SOURCE_TAG"},
        )
    assert "options" in str(excinfo.value) or "枚举" in str(excinfo.value)
    backend.routes[SUMMARY_PATH]["parameters"]["SOURCE_TAG"] = "b"
    assert client.compose(
        SOURCE,
        RUN,
        TARGET,
        parameters={"IC_MODE": "SOURCE_TAG"},
    )["overrides"] == {"IC_MODE": "b"}

    # 类型不匹配：源/目标 schema 声明或快照值不符。
    backend.routes[SUMMARY_PATH]["parameters"]["SOURCE_TAG"] = "a"
    with pytest.raises(LabClientError) as excinfo:
        client.compose(
            SOURCE,
            RUN,
            TARGET,
            parameters={"INT_FIELD": "SOURCE_TAG"},
        )
    assert "类型" in str(excinfo.value)

    # 单位不一致。
    with pytest.raises(LabClientError) as excinfo:
        client.compose(
            SOURCE,
            RUN,
            TARGET,
            parameters={"COIL_CONSTANT_HZ_PER_MA": "BIDIRECTIONAL_SCAN"},
        )
    assert "单位" in str(excinfo.value) or "类型" in str(excinfo.value)

    # 指标映射到布尔/字符串/整数目标字段被类型校验拒绝（单位一致以验证类型）。
    for target_field in ("INT_HZ_FIELD", "STRING_HZ_FIELD", "BOOL_HZ_FIELD"):
        with pytest.raises(LabClientError) as excinfo:
            client.compose(
                SOURCE,
                RUN,
                TARGET,
                metrics={target_field: "K_Hz_per_mA"},
            )
        assert "类型" in str(excinfo.value)

    # 指标路径同样校验目标 read_only 与 maximum。
    with pytest.raises(LabClientError) as excinfo:
        client.compose(
            SOURCE,
            RUN,
            TARGET,
            metrics={"READ_ONLY_FIELD": "K_Hz_per_mA"},
        )
    assert "只读" in str(excinfo.value)
    backend.routes[TARGET_SCHEMA_PATH]["fields"][0]["maximum"] = 600.0
    with pytest.raises(LabClientError) as excinfo:
        client.compose(
            SOURCE,
            RUN,
            TARGET,
            metrics={"COIL_CONSTANT_HZ_PER_MA": "K_Hz_per_mA"},
        )
    assert "maximum" in str(excinfo.value) or "高于" in str(excinfo.value)
    backend.routes[TARGET_SCHEMA_PATH]["fields"][0]["maximum"] = 2000.0

    # 不存在的目标字段。
    with pytest.raises(LabClientError) as excinfo:
        client.compose(
            SOURCE,
            RUN,
            TARGET,
            metrics={"NO_SUCH_FIELD": "K_Hz_per_mA"},
        )
    assert "NO_SUCH_FIELD" in str(excinfo.value)


def test_compose_target_schema_malformed_and_source_schema_missing(client, backend):
    # 源 schema 缺少历史参数字段。
    backend.routes[SOURCE_SCHEMA_PATH]["fields"] = [
        item
        for item in backend.routes[SOURCE_SCHEMA_PATH]["fields"]
        if item["name"] != "INITIAL_HZ_PER_MA"
    ]
    with pytest.raises(LabClientError) as excinfo:
        client.compose(
            SOURCE,
            RUN,
            TARGET,
            parameters={"COIL_CONSTANT_HZ_PER_MA": "INITIAL_HZ_PER_MA"},
        )
    assert "INITIAL_HZ_PER_MA" in str(excinfo.value)

    backend.routes[SOURCE_SCHEMA_PATH] = copy.deepcopy(SOURCE_SCHEMA)
    backend.routes[TARGET_SCHEMA_PATH] = {"fields": "not-a-list"}
    with pytest.raises(LabClientError) as excinfo:
        client.compose(
            SOURCE,
            RUN,
            TARGET,
            metrics={"COIL_CONSTANT_HZ_PER_MA": "K_Hz_per_mA"},
        )
    assert "fields" in str(excinfo.value)


def test_compose_batch_error_has_no_partial_overrides_or_stdout(client, backend, capsys):
    # 同一参数值在第二个目标上越界，整批失败且不输出任何 overrides。
    code, payload, err, out = _run_cli(
        client,
        capsys,
        [
            "compose",
            SOURCE,
            RUN,
            TARGET,
            "--metric",
            "COIL_CONSTANT_HZ_PER_MA=K_Hz_per_mA",
            "--parameter",
            "INT_FIELD=INITIAL_HZ_PER_MA",
        ],
    )
    assert code == EXIT_REFUSED and payload is None and out == ""
    assert "单位" in err or "类型" in err or "INT_FIELD" in err
    result = lab_mcp_server.call_compose(
        client,
        SOURCE,
        RUN,
        TARGET,
        metrics={"COIL_CONSTANT_HZ_PER_MA": "K_Hz_per_mA"},
        parameters={"INT_FIELD": "INITIAL_HZ_PER_MA"},
    )
    assert result["exit_code"] == EXIT_REFUSED and "report" not in result
    assert "overrides" not in result
    with pytest.raises(LabClientError):
        client.compose(
            SOURCE,
            RUN,
            TARGET,
            metrics={"COIL_CONSTANT_HZ_PER_MA": "K_Hz_per_mA"},
            parameters={"INT_FIELD": "INITIAL_HZ_PER_MA"},
        )


def test_compose_pure_mapping_and_nonfinite_guard():
    assert lab_composition.parse_mapping_items(None, "--metric") is None
    assert lab_composition.parse_mapping_items([], "--parameter") is None
    assert lab_composition.parse_mapping_items(
        ["A=path", "B=path"], "--metric"
    ) == {"A": "path", "B": "path"}
    with pytest.raises(ValueError):
        lab_composition.parse_mapping_items(["A=x", "A=y"], "--metric")
    with pytest.raises(ValueError):
        lab_composition.parse_mapping_items(["bad"], "--metric")

    summary = {
        "completion_status": "completed",
        "analysis_status": "completed",
        "criteria_pass": None,
        "metrics_status": "ok",
        "metrics": [
            {
                "path": "K_Hz_per_mA",
                "status": "ok",
                "value": math.inf,
                "unit": "Hz/mA",
                "unit_source": "x",
            }
        ],
    }
    with pytest.raises(ValueError):
        lab_composition.build_plan(
            SOURCE,
            RUN,
            summary,
            None,
            TARGET,
            copy.deepcopy(TARGET_SCHEMA),
            metrics={"COIL_CONSTANT_HZ_PER_MA": "K_Hz_per_mA"},
        )


def test_same_experiment_reuses_one_schema(client, backend):
    plan = client.compose(SOURCE, RUN, SOURCE, parameters={"INITIAL_HZ_PER_MA": "INITIAL_HZ_PER_MA"})
    assert plan["overrides"] == {"INITIAL_HZ_PER_MA": 612.5}
    assert [path for _, path, _ in backend.requests] == [SUMMARY_PATH, SOURCE_SCHEMA_PATH]


def test_empty_options_keep_type_checks(client, backend):
    field = next(f for f in backend.routes[TARGET_SCHEMA_PATH]["fields"] if f["name"] == "IC_MODE")
    field["options"] = []
    backend.routes[SUMMARY_PATH]["parameters"]["SOURCE_TAG"] = "other"
    mapping = {"IC_MODE": "SOURCE_TAG"}
    assert client.compose(SOURCE, RUN, TARGET, parameters=mapping)["overrides"] == {"IC_MODE": "other"}
    backend.routes[SUMMARY_PATH]["parameters"]["SOURCE_TAG"] = False
    with pytest.raises(LabClientError, match="类型不符"):
        client.compose(SOURCE, RUN, TARGET, parameters=mapping)


@pytest.mark.parametrize("field, key", [("metrics", "path"), ("parameters", "name")])
def test_duplicate_projection_rejected(field, key):
    summary = dict(completion_status="completed", analysis_status="completed", metrics_status="ok")
    summary[field] = [{key: "x"}, {key: "x"}]
    with pytest.raises(ValueError, match="重复"):
        lab_composition.build_plan(SOURCE, RUN, summary, SOURCE_SCHEMA, TARGET, TARGET_SCHEMA,
                                   **{field: {"COIL_CONSTANT_HZ_PER_MA": "x"}})
