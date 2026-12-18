"""agent 结果读出：声明指标求值、记录表取列与 summary 紧凑化。"""

import math

import pytest

from lab_workflows.agent_readout import (
    compact_analysis, compact_summary, describe_readout, evaluate_metrics, extract_table, run_readout,
)
from lab_workflows.agent_views import project_analysis_payload, project_extensions
from lab_workflows.experiments.contracts import AgentReadout, ReadoutMetric, ReadoutTable

SUMMARY = {
    "status": "completed",
    "quality_passed": True,
    "inverse_fit": {"coefficient_mvpp_urad": 1422.5, "log_se": 0.0146},
    "points": [
        {"mode": "standard", "vpp": 0.1, "floor_urad": 20.0, "slope_v_per_rad": 0.5},
        {"mode": "sine", "vpp": 0.1, "floor_urad": 15.0, "slope_v_per_rad": 0.6},
        {"mode": "sine", "vpp": 1.0, "floor_urad": 1.6, "slope_v_per_rad": 3.1},
        {"mode": "sine", "vpp": 2.0, "floor_urad": float("nan"), "slope_v_per_rad": 3.4},
        {"mode": "standard", "vpp": 1.0, "floor_urad": 2.2, "slope_v_per_rad": 2.4},
    ],
}

READOUT = AgentReadout(
    tables=(ReadoutTable("points", "points", ("mode", "vpp", "floor_urad"), "逐点结果",
                         units=(("vpp", "Vpp"), ("floor_urad", "µrad/√Hz"))),),
    metrics=(
        ReadoutMetric("coef", "mVpp·µrad", "反比系数", path="inverse_fit.coefficient_mvpp_urad"),
        ReadoutMetric("best_sine_floor", "µrad/√Hz", "正弦最低底噪", table="points",
                      column="floor_urad", reduce="min", where=(("mode", "sine"),), at=("vpp",)),
        ReadoutMetric("max_sine_slope", "V/rad", "正弦最大斜率", table="points",
                      column="slope_v_per_rad", reduce="max", where=(("mode", "sine"),), at=("vpp",)),
        ReadoutMetric("missing", "V", "不存在", path="nope.value"),
        ReadoutMetric("no_rows", "V", "无满足行", table="points", column="floor_urad",
                      reduce="first", where=(("mode", "pi"),)),
    ),
)


def test_metrics_reduce_over_filtered_rows_and_report_selected_row():
    items = {item["name"]: item for item in evaluate_metrics(READOUT, SUMMARY)}
    assert items["coef"] == {"name": "coef", "value": 1422.5, "unit": "mVpp·µrad",
                                   "meaning": "反比系数", "source": "inverse_fit.coefficient_mvpp_urad",
                                   "status": "ok"}
    assert (items["best_sine_floor"]["value"], items["best_sine_floor"]["at"]) == (1.6, {"vpp": 1.0})
    assert (items["max_sine_slope"]["value"], items["max_sine_slope"]["at"]) == (3.4, {"vpp": 2.0})
    assert items["missing"]["status"] == "unavailable" and items["missing"]["value"] is None
    assert items["no_rows"]["status"] == "unavailable" and "reason" in items["no_rows"]
    old_summary = {key: value for key, value in SUMMARY.items() if key != "points"}
    missing_table = {item["name"]: item for item in evaluate_metrics(READOUT, old_summary)}
    assert missing_table["best_sine_floor"]["reason"] == "summary 没有 points 表"
    assert evaluate_metrics(None, SUMMARY) == []


def test_scale_converts_path_and_table_metrics_to_declared_unit():
    scaled = AgentReadout(
        tables=(ReadoutTable("points", "points", ("vpp",), "逐点"),),
        metrics=(ReadoutMetric("coef", "Vpp·µrad", "系数", path="inverse_fit.coefficient_mvpp_urad", scale=1e-3),
                 ReadoutMetric("floor", "nrad/√Hz", "底噪", table="points", column="floor_urad",
                               reduce="min", scale=1e3),
                 ReadoutMetric("text", "1", "文本", path="status", scale=2.0)))
    items = {item["name"]: item for item in evaluate_metrics(scaled, SUMMARY)}
    assert items["coef"]["value"] == pytest.approx(1.4225)
    assert items["floor"]["value"] == pytest.approx(1600.0)
    assert items["text"]["status"] == "unavailable"
    assert items["coef"]["source"] == "inverse_fit.coefficient_mvpp_urad ×0.001"


def test_declarations_reject_ambiguous_sources_and_unknown_tables():
    with pytest.raises(ValueError):
        ReadoutMetric("x", "V", "m", path="a", table="points", column="c", reduce="min")
    with pytest.raises(ValueError):
        ReadoutMetric("x", "V", "m")
    with pytest.raises(ValueError):
        AgentReadout(metrics=(ReadoutMetric("x", "V", "m", table="other", column="c", reduce="min"),))
    with pytest.raises(ValueError):
        AgentReadout(metrics=(ReadoutMetric("x", "V", "m", path="a"),
                              ReadoutMetric("x", "V", "m", path="b")))


def test_table_by_declared_name_or_path_with_columns_and_paging():
    table = extract_table(SUMMARY, "points", readout=READOUT, limit=2, offset=1)
    assert table["columns"] == ["mode", "vpp", "floor_urad"]
    assert table["units"] == {"vpp": "Vpp", "floor_urad": "µrad/√Hz"}
    assert (table["total"], table["offset"]) == (5, 1)
    assert table["rows"] == [["sine", 0.1, 15.0], ["sine", 1.0, 1.6]]
    nan_row = extract_table(SUMMARY, "points", columns=["floor_urad"], offset=3, limit=1)
    assert nan_row["rows"] == [[None]] and nan_row["units"] == {}
    undeclared = extract_table(SUMMARY, "points")
    assert undeclared["columns"] == ["mode", "vpp", "floor_urad", "slope_v_per_rad"]


@pytest.mark.parametrize("kwargs, error", [
    ({"table": "inverse_fit"}, LookupError),
    ({"table": "points", "columns": ["nope"]}, LookupError),
    ({"table": "../raw"}, ValueError),
    ({"table": "points", "limit": 0}, ValueError),
    ({"table": "points", "columns": ["mode", "mode"]}, ValueError),
])
def test_table_query_errors(kwargs, error):
    with pytest.raises(error):
        extract_table(SUMMARY, **kwargs)


def test_compact_summary_folds_record_lists_and_keeps_scalars():
    compact = compact_summary(SUMMARY | {"long": list(range(100)), "tags": ["a", "b"],
                                         "bad": math.inf, "deep": {"a": {"b": {"c": 1}}}})
    assert compact["points"] == {"_table": 5, "columns": ["mode", "vpp", "floor_urad", "slope_v_per_rad"]}
    assert compact["inverse_fit"] == SUMMARY["inverse_fit"]
    assert compact["long"] == {"_list": 100} and compact["tags"] == ["a", "b"]
    assert compact["bad"] is None and compact["deep"] == {"a": {"b": {"_keys": 1}}}


def test_describe_readout_lists_metrics_and_tables():
    described = describe_readout(READOUT)
    assert [m["name"] for m in described["metrics"]][:2] == ["coef", "best_sine_floor"]
    assert described["metrics"][1]["source"] == "min(points.floor_urad) mode=sine"
    assert described["tables"][0]["units"]["vpp"] == "Vpp"
    assert describe_readout(None) is None


def test_missing_table_lists_available_tables():
    with pytest.raises(LookupError, match="可取的表：points"):
        extract_table(SUMMARY, "inverse_fit", readout=READOUT)
    nested = {"fit": {"rows": [{"a": 1}]}, "points": [{"b": 2}]}
    with pytest.raises(LookupError, match="fit.rows、points"):
        extract_table(nested, "nope")


SNAPSHOT = {
    "run_id": "r1",
    "revision": 4,
    "options": {"FIT_MIN_VPP": 0.01},
    "steps": {"B01": {"status": "completed", "error": "", "artifacts": ["a.png", "b.json"],
                      "input_fingerprint": {"raw/x.npz": [1, "f" * 64]}}},
    "fingerprint": {"raw/x.npz": [1, "f" * 64]},
    "summary": SUMMARY,
}


def test_compact_analysis_projects_identity_summary_readout_and_table():
    projected, summary = project_analysis_payload("exp", "r1", SNAPSHOT)
    compact = compact_analysis(projected, summary, readout=READOUT)
    assert list(compact) == ["experiment_id", "run_id", "revision", "status", "error", "options",
                             "steps", "summary", "readout"]
    assert compact["steps"] == [{"id": "B01", "status": "completed", "error": "", "artifact_count": 2}]
    assert compact["summary"]["points"] == {"_table": 5, "columns": ["mode", "vpp", "floor_urad",
                                                                     "slope_v_per_rad"]}
    assert compact["readout"] == evaluate_metrics(READOUT, SUMMARY)
    assert "fingerprint" not in compact and "table" not in compact
    assert "readout" not in compact_analysis(projected, summary)
    with_table = compact_analysis(projected, summary, readout=READOUT, table="points",
                                  columns=["vpp"], limit=2, offset=3)
    assert with_table["table"]["rows"] == [[2.0], [1.0]]
    with pytest.raises(LookupError):
        compact_analysis(projected, summary, table="points", columns=["nope"])


def test_run_readout_uses_the_metrics_gate():
    run_summary = {"experiment_id": "exp", "run_id": "r1", "completion_status": "completed",
                   "analysis_status": "completed", "criteria_pass": None, "artifact_count": 0}
    projected, summary = project_analysis_payload("exp", "r1", SNAPSHOT)
    analysis = {"state": projected, "summary": summary}
    assert run_readout(READOUT, run_summary, {}, analysis=analysis, analysis_error=None) == (
        evaluate_metrics(READOUT, SUMMARY))
    error = {"status": 409, "detail": "本轮扫描仍在写入数据", "error_code": "run_busy"}
    blocked = run_readout(READOUT, run_summary, {}, analysis=None, analysis_error=error)
    metrics = project_extensions("exp", {}, run_summary, metrics=["inverse_fit.log_se"],
                                 analysis=None, analysis_error=error)
    assert [item["status"] for item in blocked] == ["blocked"] * len(READOUT.metrics)
    assert all(item["value"] is None and item["reason"] == metrics["metrics_reason"] for item in blocked)
    assert blocked[0]["unit"] == "mVpp·µrad" and blocked[1]["source"] == "min(points.floor_urad) mode=sine"
    stale = run_readout(READOUT, {**run_summary, "analysis_status": "stale"}, {},
                        analysis=analysis, analysis_error=None)
    assert {item["status"] for item in stale} == {"blocked"}
