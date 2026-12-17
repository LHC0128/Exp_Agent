"""只读迭代建议的假客户端测试（零真实 HTTP/仪器调用）。"""
from __future__ import annotations

import math
from copy import deepcopy

import pytest

from tools import lab_iteration
from tools.lab_client import LabClientError

EXPERIMENT = "coil-constant-calibration"
PARAMETER = "AMPLIFIER_GAIN_DB"
METRIC = "K_Hz_per_mA"
UNIT = "Hz/mA"
REMOVE = object()


def make_schema(field_overrides=None, fields=None):
    field = {
        "name": PARAMETER,
        "label": "增益",
        "type": "number",
        "default": 10.0,
        "unit": "dB",
        "minimum": 0,
        "maximum": 20,
        "read_only": False,
    }
    if field_overrides:
        for key, value in field_overrides.items():
            if value is REMOVE:
                field.pop(key, None)
            else:
                field[key] = value
    return {"fields": [field] if fields is None else fields}


def make_result(
    value=12.0,
    *,
    unit=UNIT,
    criteria=True,
    native=None,
    metrics_status="ok",
    metrics_reason=None,
    completion="completed",
    analysis_status="completed",
    metric_status="ok",
    metric_reason=None,
    stale=False,
    failed=False,
    error=None,
    missing_metric=False,
    duplicate_metric=False,
):
    item = {
        "path": METRIC,
        "value": value,
        "unit": unit,
        "unit_source": "test",
        "status": metric_status,
    }
    if metric_reason is not None:
        item["reason"] = metric_reason
    metrics = [] if missing_metric else [item]
    if duplicate_metric:
        metrics.append(deepcopy(item))
    result = {
        "experiment_id": EXPERIMENT,
        "run_id": "",
        "completion_status": completion,
        "analysis_status": analysis_status,
        "criteria_pass": criteria,
        "artifact_count": 1,
        "metrics_status": metrics_status,
        "metrics_reason": metrics_reason,
        "metrics": metrics,
        "native_quality": {} if native is None else native,
    }
    if stale:
        result["stale"] = True
    if failed:
        result["failed"] = True
    if error is not None:
        result["error"] = error
    return result


class FakeSuggestClient:
    """只读建议用假客户端：schema 请求与按运行返回的结果。"""

    def __init__(self, schema=REMOVE):
        self.schema = make_schema() if schema is REMOVE else schema
        self.get_calls = []
        self.results_calls = []
        self.runs = {}
        self.results_outcomes = {}
        self.schema_error = None
        self.results_error = None

    def get(self, path):
        self.get_calls.append(path)
        if self.schema_error is not None:
            raise self.schema_error
        return deepcopy(self.schema)

    def results(self, experiment_id, run_id, *, metrics=None, parameters=None, **kwargs):
        call = {
            "experiment_id": experiment_id,
            "run_id": run_id,
            "metrics": None if metrics is None else list(metrics),
            "parameters": parameters,
        }
        self.results_calls.append(call)
        if self.results_error is not None:
            raise self.results_error
        candidate = self.runs[run_id]["candidate"]
        outcome = self.results_outcomes.get(candidate)
        if outcome is None:
            outcome = make_result(float(candidate))
        if callable(outcome):
            outcome = outcome(run_id)
        if isinstance(outcome, Exception):
            raise outcome
        result = deepcopy(outcome)
        if isinstance(result, dict):
            result["run_id"] = run_id
            result.setdefault("parameters", [{"name": PARAMETER, "status": "ok", "value": candidate}])
        return result


def _search_args(experiment_id=EXPERIMENT, **overrides):
    args = {
        "parameter": PARAMETER,
        "candidates": [10, 12, 14, 16],
        "metric": METRIC,
        "unit": UNIT,
        "target_min": 12,
        "target_max": 12,
        "direction": "increasing",
        "max_rounds": 4,
        "request_id": "req",
        "experiment_id": experiment_id,
    }
    args.update(overrides)
    return args


def run_suggest(client, **overrides):
    return lab_iteration.suggest(client, **_search_args(**overrides))


def history(client, *values):
    """按给定候选值顺序登记已完成运行并返回对应 run_id 列表。"""
    run_ids = []
    for index, candidate in enumerate(values, start=1):
        run_id = f"run-{index}"
        client.runs[run_id] = {"candidate": candidate}
        run_ids.append(run_id)
    return run_ids


def test_first_suggestion_is_middle_candidate_and_reads_one_schema():
    client = FakeSuggestClient()
    plan = run_suggest(client)
    assert plan == {
        "status": "suggested",
        "round": 1,
        "overrides": {PARAMETER: 12},
        "session_request_id": "req:1:session",
        "analysis_request_id": "req:1:analysis",
    }
    assert client.get_calls == [f"/api/experiments/{EXPERIMENT}/schema"]
    assert client.results_calls == []


def test_increasing_history_returns_higher_candidate():
    client = FakeSuggestClient()
    client.results_outcomes = {12: make_result(10)}
    run_ids = history(client, 12)
    plan = run_suggest(client, run_ids=run_ids)
    assert plan["status"] == "suggested"
    assert plan["round"] == 2
    assert plan["overrides"] == {PARAMETER: 14}
    assert plan["session_request_id"] == "req:2:session"
    assert client.results_calls == [
        {"experiment_id": EXPERIMENT, "run_id": "run-1", "metrics": [METRIC], "parameters": [PARAMETER]}
    ]


def test_decreasing_history_returns_lower_candidate():
    client = FakeSuggestClient()
    client.results_outcomes = {12: make_result(16)}
    run_ids = history(client, 12)
    plan = run_suggest(client, run_ids=run_ids, direction="decreasing")
    assert plan["overrides"] == {PARAMETER: 14}
    # decreasing 方向下测得值 16 高于目标 12，需要向更小候选移动。
    client2 = FakeSuggestClient()
    client2.results_outcomes = {12: make_result(8)}
    run_ids2 = history(client2, 12)
    plan2 = run_suggest(client2, run_ids=run_ids2, direction="decreasing")
    assert plan2["overrides"] == {PARAMETER: 10}


def test_target_boundaries_are_inclusive():
    for value in (12, 12.0):
        client = FakeSuggestClient()
        client.results_outcomes = {12: make_result(value)}
        plan = run_suggest(client, run_ids=history(client, 12))
        assert plan["status"] == "target_reached"
        assert "overrides" not in plan
        assert plan["value"] == value


def test_budget_exhausted_stops_without_repeating_candidates():
    client = FakeSuggestClient()
    client.results_outcomes = {12: make_result(10)}
    plan = run_suggest(client, run_ids=history(client, 12), max_rounds=1)
    assert plan["status"] == "budget_exhausted"
    assert "overrides" not in plan


def test_candidates_exhausted_stops():
    client = FakeSuggestClient()
    client.results_outcomes = {12: make_result(10)}
    client.results_outcomes[14] = make_result(10)
    plan = run_suggest(
        client,
        candidates=[12, 14],
        target_min=100,
        target_max=100,
        run_ids=history(client, 12, 14),
    )
    assert plan["status"] == "candidates_exhausted"


def test_decreasing_shrinks_both_sides():
    client = FakeSuggestClient()
    client.results_outcomes = {14: make_result(8)}
    plan = run_suggest(
        client,
        candidates=[10, 12, 14, 16, 18],
        target_min=12,
        target_max=12,
        direction="decreasing",
        run_ids=history(client, 14),
    )
    assert plan["overrides"] == {PARAMETER: 10}
    client2 = FakeSuggestClient()
    client2.results_outcomes = {14: make_result(20)}
    plan2 = run_suggest(
        client2,
        candidates=[10, 12, 14, 16, 18],
        target_min=12,
        target_max=12,
        direction="decreasing",
        run_ids=history(client2, 14),
    )
    assert plan2["overrides"] == {PARAMETER: 16}


@pytest.mark.parametrize(
    "quality_change, expected",
    [
        ({"criteria": None, "native": {}}, "质量未知"),
        ({"criteria": None, "native": {"phase_referral.quality": "ok"}}, "质量未知"),
        ({"criteria": False, "native": {"success": True}}, "质量显式失败"),
        ({"criteria": True, "native": {"quality_passed": False}}, "显式负面"),
        ({"criteria": True, "native": {"success": False}}, "显式负面"),
        ({"criteria": True, "native": {"phase_referral.quality": "failed"}}, "显式负面"),
    ],
)
def test_quality_unknown_or_explicit_negative_stops_suggestion(quality_change, expected):
    client = FakeSuggestClient()
    client.results_outcomes = {12: make_result(12.0, **quality_change)}
    plan = run_suggest(client, run_ids=history(client, 12))
    assert plan["status"] == "stopped"
    assert expected in plan["stop_reason"]
    assert plan["round"] == 1
    assert plan["value"] == 12.0


@pytest.mark.parametrize(
    "native",
    [
        {"success": True},
        {"quality_passed": True},
        {"success": True, "quality_passed": True},
        {"success": True, "phase_referral.quality": "ok"},
    ],
)
def test_native_quality_true_without_negative_accepts_metric(native):
    client = FakeSuggestClient()
    client.results_outcomes = {12: make_result(12.0, criteria=None, native=native)}
    plan = run_suggest(client, run_ids=history(client, 12), target_min=12, target_max=12)
    assert plan["status"] == "target_reached"


def test_criteria_pass_true_without_native_quality_accepts_metric():
    client = FakeSuggestClient()
    client.results_outcomes = {12: make_result(12.0, criteria=True, native={})}
    plan = run_suggest(client, run_ids=history(client, 12), target_min=12, target_max=12)
    assert plan["status"] == "target_reached"


@pytest.mark.parametrize(
    "payload, expected",
    [
        (make_result(12.0, analysis_status="stale"), "stale"),
        (make_result(12.0, completion="failed"), "采集状态"),
        (make_result(12.0, metrics_status="blocked", metrics_reason="分析已过期 stale"), "过期"),
        (make_result(12.0, stale=True), "stale"),
        (make_result(12.0, failed=True), "失败"),
        (make_result(12.0, error="analysis failed"), "错误"),
        (make_result(12.0, missing_metric=True), "缺失"),
        (make_result(12.0, duplicate_metric=True), "重复"),
        (make_result(12.0, metric_status="blocked", metric_reason="stale"), "不可用"),
        (make_result(12.0, metric_reason="stale cached"), "原因"),
    ],
)
def test_stale_or_explicit_failure_results_stop(payload, expected):
    client = FakeSuggestClient()
    client.results_outcomes = {12: payload}
    plan = run_suggest(client, run_ids=history(client, 12))
    assert plan["status"] == "stopped"
    assert expected in plan["stop_reason"]
    assert plan["value"] is None


@pytest.mark.parametrize("value", [math.nan, math.inf, -math.inf, True, "12", None])
def test_nonfinite_or_non_numeric_metric_value_stops(value):
    client = FakeSuggestClient()
    client.results_outcomes = {12: make_result(value)}
    plan = run_suggest(client, run_ids=history(client, 12))
    assert plan["status"] == "stopped"
    assert plan["value"] is None


def test_metric_unit_mismatch_stops_before_target_check():
    client = FakeSuggestClient()
    client.results_outcomes = {12: make_result(12.0, unit="Hz/A")}
    plan = run_suggest(client, run_ids=history(client, 12))
    assert plan["status"] == "stopped"
    assert "单位" in plan["stop_reason"]


def test_history_parameter_snapshot_must_match_candidate():
    client = FakeSuggestClient()
    client.runs["run-1"] = {"candidate": 10}
    client.results_outcomes[12] = make_result(12.0)
    plan = run_suggest(client, run_ids=["run-1"], candidates=[12, 14], target_min=12, target_max=12)
    assert plan["status"] == "stopped"
    assert "快照" in plan["stop_reason"]


def test_direction_contradiction_stops_suggestion():
    client = FakeSuggestClient()
    client.results_outcomes = {12: make_result(8), 14: make_result(6)}
    plan = run_suggest(
        client,
        candidates=[10, 12, 14, 16],
        target_min=100,
        target_max=100,
        direction="increasing",
        max_rounds=4,
        run_ids=history(client, 12, 14),
    )
    assert plan["status"] == "stopped"
    assert "单调方向" in plan["stop_reason"]


@pytest.mark.parametrize(
    "overrides, fragment",
    [
        ({"direction": "up"}, "direction"),
        ({"parameter": ""}, "parameter"),
        ({"metric": ""}, "metric"),
        ({"unit": ""}, "unit"),
        ({"max_rounds": 0}, "max_rounds"),
        ({"max_rounds": True}, "max_rounds"),
        ({"candidates": []}, "candidates"),
        ({"candidates": [10, 10]}, "升序"),
        ({"candidates": [12, 10]}, "升序"),
        ({"candidates": [10, True]}, "bool"),
        ({"candidates": [10, math.inf]}, "有限"),
        ({"target_min": 20, "target_max": 10}, "target_min"),
        ({"unit": "Hz/A"}, "单位"),
        ({"metric": "unknown.path"}, "未登记"),
        ({"metric": "bad path"}, "路径"),
        ({"run_ids": ["a", "a"]}, "重复"),
        ({"run_ids": ["a", "a", "a", "a", "a"]}, "有序列表"),
        ({"run_ids": ["../x"]}, "路径段"),
        ({"experiment_id": "../bad"}, "路径段"),
        ({"request_id": ""}, "request_id"),
        ({"request_id": "a b"}, "request_id"),
        ({"request_id": "x" * 130}, "request_id"),
    ],
)
def test_invalid_inputs_rejected_before_any_client_call(overrides, fragment):
    client = FakeSuggestClient()
    # run_ids 合法性与 schema 读取顺序以具体用例为准，但任何拒绝都不得调用 results。
    try:
        run_suggest(client, **overrides)
    except LabClientError as exc:
        assert fragment in str(exc), str(exc)
    else:  # pragma: no cover - 失败时给出明确断言
        pytest.fail("预期 LabClientError")
    assert client.results_calls == []


def test_request_id_derived_key_length_validated_before_http():
    client = FakeSuggestClient()
    with pytest.raises(LabClientError, match="request_id"):
        run_suggest(client, request_id="r" * 125, max_rounds=2)
    assert client.get_calls == []


@pytest.mark.parametrize(
    "schema, message",
    [
        ({"fields": "bad"}, "schema"),
        ({"fields": [{"name": PARAMETER, "type": "number", "read_only": True}]}, "只读"),
        ({"fields": [{"name": PARAMETER, "type": "string"}]}, "数值"),
        ({"fields": [{"name": PARAMETER}]}, "type"),
        ({"fields": [{"name": PARAMETER, "type": "number", "minimum": 13}]}, "minimum"),
        ({"fields": [{"name": PARAMETER, "type": "number", "maximum": 11}]}, "maximum"),
        ({"fields": [{"name": PARAMETER, "type": "number", "options": [{"value": 10}]}]}, "options"),
        ({"fields": []}, "不在目标 schema"),
    ],
)
def test_schema_validation_rejects_before_results(schema, message):
    client = FakeSuggestClient(schema)
    with pytest.raises(LabClientError) as excinfo:
        run_suggest(client)
    assert message in str(excinfo.value) or "schema" in str(excinfo.value)
    assert client.get_calls == [f"/api/experiments/{EXPERIMENT}/schema"]
    assert client.results_calls == []


def test_fractional_candidate_rejected_for_integer_parameter():
    client = FakeSuggestClient(make_schema({"type": "integer"}))
    with pytest.raises(LabClientError, match="整数"):
        run_suggest(client, candidates=[10, 12.5, 14])
    assert client.results_calls == []


def test_schema_accepts_numeric_bounds_and_declared_options():
    client = FakeSuggestClient(
        make_schema({"options": [{"value": 10}, {"value": 12}, {"value": 14}, {"value": 16}]})
    )
    plan = run_suggest(client)
    assert plan["status"] == "suggested"


def test_schema_read_failure_is_wrapped_with_request_context():
    import httpx
    from tools.lab_client import LabApiError

    client = FakeSuggestClient()
    client.schema_error = LabApiError("GET", f"/api/experiments/{EXPERIMENT}/schema", 500, "boom")
    with pytest.raises(LabClientError, match="request_id=req"):
        run_suggest(client)
    assert isinstance(client.schema_error, httpx.HTTPError) is False


def test_module_exports_only_suggest_and_imports_without_side_effects():
    assert lab_iteration.__all__ == ["suggest"]
    assert not hasattr(lab_iteration, "iterate")


def _search_args_cli():
    return [EXPERIMENT, "--parameter", PARAMETER, "--candidate", "10", "--candidate", "12",
            "--candidate", "14", "--metric", METRIC, "--unit", UNIT, "--target-min", "14",
            "--target-max", "15", "--direction", "increasing", "--max-rounds", "2", "--request-id", "s"]


def test_cli_suggest_follows_same_path_without_writes():
    from tools.lab_client import execute

    client = FakeSuggestClient()
    code, plan = execute(["suggest", *_search_args_cli()], client)
    assert code == 0 and plan["overrides"] == {PARAMETER: 12}
    client.runs["first"] = {"candidate": 12}
    client.results_outcomes[12] = make_result(12)
    history_args = ["--run-id", "first"]
    _, plan = execute(["suggest", *_search_args_cli(), *history_args], client)
    assert plan["overrides"] == {PARAMETER: 14} and plan["session_request_id"] == "s:2:session"
    client.runs["last"] = {"candidate": 14}
    client.results_outcomes[14] = make_result(14)
    _, plan = execute(["suggest", *_search_args_cli(), *history_args, "--run-id", "last"], client)
    assert plan["status"] == "target_reached" and "overrides" not in plan
    _, plan = execute(["suggest", *_search_args_cli(), "--run-id", "last"], client)
    assert plan["status"] == "stopped" and "overrides" not in plan
    assert client.results_calls


def test_cli_iterate_command_is_removed():
    from tools.lab_client import build_parser

    with pytest.raises(SystemExit):
        build_parser().parse_args(["iterate", EXPERIMENT])
