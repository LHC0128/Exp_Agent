"""物理量按需提取与历史参数投影的无硬件测试（无固定指标表/单位映射）。"""
import pytest

from tools import lab_metrics
from tools.lab_metrics import extract_metrics, project_extensions

STANDARD = "mx-standard-rf-phase-sensitivity"
COIL = "coil-constant-calibration"


def _compact(completion="completed", analysis="completed", criteria=None):
    return {
        "experiment_id": "demo",
        "run_id": "run1",
        "completion_status": completion,
        "analysis_status": analysis,
        "criteria_pass": criteria,
        "artifact_count": 0,
    }


def _analysis(summary, status="completed", steps=None):
    state = {
        "experiment_id": "demo",
        "run_id": "run1",
        "revision": 0,
        "status": status,
        "error": None,
        "options": {},
        "steps": (
            [{"id": "B01", "status": "completed", "error": "", "artifact_count": 0}]
            if steps is None
            else steps
        ),
    }
    return {"state": state, "summary": summary}


def test_metrics_module_has_no_fixed_catalog_or_unit_source():
    assert not hasattr(lab_metrics, "METRIC_SPECS")
    assert not hasattr(lab_metrics, "MetricSpec")
    assert not hasattr(lab_metrics, "describe_metrics")


def test_extract_metrics_explicit_paths_only_and_no_unit_catalog():
    summary = {
        "circle_fit": {"radius_v": 0.0811964},
        "nested": {"value": 12},
        "flag": True,
        "text": "x",
        "nan": float("nan"),
        "inf": float("inf"),
    }
    items = extract_metrics(
        summary,
        ["circle_fit.radius_v", "nested.value", "flag", "text", "nan", "inf", "missing"],
    )
    assert items == [
        {"path": "circle_fit.radius_v", "value": 0.0811964, "unit": None, "status": "ok"},
        {"path": "nested.value", "value": 12, "unit": None, "status": "ok"},
        {"path": "flag", "value": None, "unit": None, "status": "unavailable", "reason": "布尔值按约定排除"},
        {
            "path": "text",
            "value": None,
            "unit": None,
            "status": "unavailable",
            "reason": "值不是有限数值标量（str）",
        },
        {"path": "nan", "value": None, "unit": None, "status": "unavailable", "reason": "值不是有限数值"},
        {"path": "inf", "value": None, "unit": None, "status": "unavailable", "reason": "值不是有限数值"},
        {"path": "missing", "value": None, "unit": None, "status": "unavailable", "reason": "summary 缺少该路径"},
    ]
    assert all("unit_source" not in item and "uncertainty" not in item for item in items)


def test_native_quality_separate_from_criteria_pass():
    summary = {
        "status": "completed",
        "quality_passed": True,
        "success": False,
        "phase_referral": {"quality": "ok"},
        "other": True,
    }
    compact = _compact(criteria=None)
    extras = project_extensions(
        STANDARD,
        {"parameters": {}},
        compact,
        metrics=["band.projected"],
        analysis=_analysis(summary | {"band": {"projected": 1e-5}}),
    )
    assert extras["native_quality"] == {
        "quality_passed": True,
        "success": False,
        "phase_referral.quality": "ok",
    }
    assert "criteria_pass" not in extras
    assert compact["criteria_pass"] is None


@pytest.mark.parametrize(
    "compact, analysis, analysis_error, fragment",
    [
        (_compact(completion="running"), None, None, "completion_status"),
        (_compact(completion="failed"), None, None, "completion_status"),
        (_compact(completion="unknown"), None, None, "completion_status"),
        (_compact(analysis="stale"), None, None, "analysis_status"),
        (_compact(analysis=None), None, None, "analysis_status"),
        (_compact(), _analysis({"status": "quality_failed"}, status="quality_failed"), None, "status"),
        (_compact(), _analysis({"status": "stale"}, status="stale"), None, "status"),
        (_compact(analysis="completed"), _analysis({"status": "stale"}, status="stale"), None, "冲突"),
        (
            _compact(),
            _analysis(
                {"status": "completed"},
                steps=[
                    {"id": "B01", "status": "completed", "error": "", "artifact_count": 0},
                    {"id": "B02", "status": "failed", "error": "x", "artifact_count": 0},
                ],
            ),
            None,
            "B02=failed",
        ),
        (_compact(), None, {"status": 409, "detail": "本轮扫描仍在写入数据"}, "HTTP 409"),
        (_compact(), None, {"status": 422, "detail": "本轮采集未结束"}, "HTTP 422"),
    ],
)
def test_stale_incomplete_conflicting_states_emit_no_values_and_give_reason(
    compact, analysis, analysis_error, fragment
):
    extras = project_extensions(
        STANDARD,
        {"parameters": {"amp": 0.1}},
        compact,
        metrics=["circle_fit.radius_v"],
        parameters=["amp"],
        analysis=analysis,
        analysis_error=analysis_error,
    )
    assert extras["metrics_status"] == "blocked"
    assert fragment in extras["metrics_reason"]
    [item] = extras["metrics"]
    assert item == {
        "path": "circle_fit.radius_v",
        "value": None,
        "unit": None,
        "status": "blocked",
        "reason": extras["metrics_reason"],
    }
    assert "native_quality" not in extras
    assert extras["parameters"] == [{"name": "amp", "value": 0.1, "status": "ok"}]


@pytest.mark.parametrize("conflicting", [
    {"analysis_quality": {"status": "completed"}, "analysis_status": "stale"},
    {"analysis_status": "completed", "analysis": {"status": "quality_failed"}},
])
def test_legacy_summary_status_conflict_blocks_values(conflicting):
    extras = project_extensions(
        STANDARD,
        {**conflicting, "parameters": {"amp": 0.1}},
        _compact(),
        metrics=["circle_fit.radius_v"],
        parameters=["amp"],
        analysis=_analysis({"circle_fit": {"radius_v": 0.08}}),
    )
    assert extras["metrics_status"] == "blocked"
    assert "冲突" in extras["metrics_reason"]
    assert extras["metrics"][0]["value"] is None
    assert "native_quality" not in extras
    assert extras["parameters"][0]["value"] == 0.1


def test_nonempty_summary_analysis_error_blocks_metrics():
    extras = project_extensions(
        STANDARD,
        {"parameters": {}, "analysis_error": "旧错误尚未清除"},
        _compact(),
        metrics=["circle_fit.radius_v"],
        analysis=_analysis({"circle_fit": {"radius_v": 0.08}}),
    )
    assert extras["metrics_status"] == "blocked"
    assert "analysis_error" in extras["metrics_reason"]
    assert extras["metrics"][0]["value"] is None


def test_parameters_only_use_summary_snapshot_and_detect_missing():
    raw_summary = {"parameters": {"amp": 0.1, "nullable": None, "freqs": [10, 20]}}
    extras = project_extensions(
        COIL,
        raw_summary,
        _compact(analysis="not_started"),
        parameters=["amp", "nullable", "freqs", "missing"],
    )
    assert set(extras) == {"parameters"}
    assert extras["parameters"] == [
        {"name": "amp", "value": 0.1, "status": "ok"},
        {"name": "nullable", "value": None, "status": "ok"},
        {"name": "freqs", "value": [10, 20], "status": "ok"},
        {
            "name": "missing",
            "value": None,
            "status": "missing",
            "reason": "历史参数快照中缺少该键",
        },
    ]
    for raw in ({}, {"parameters": None}, {"parameters": []}):
        item = project_extensions(COIL, raw, _compact(), parameters=["amp"])["parameters"][0]
        assert item["status"] == "unavailable" and item["value"] is None
        assert item["reason"]


def test_field_list_validation_and_default_no_extras():
    assert project_extensions(STANDARD, {"parameters": {}}, _compact()) == {}
    for bad in ([], [""], ["a..b"], ["../escape"], [1], "a"):
        with pytest.raises(ValueError):
            lab_metrics.validate_metric_paths(bad)
    assert lab_metrics.validate_metric_paths(None) is None
    assert lab_metrics.validate_metric_paths(["circle_fit.radius_v"]) == ["circle_fit.radius_v"]
    for bad in ([], [""], ["a b"], ["a/b"], [True], "a"):
        with pytest.raises(ValueError):
            lab_metrics.validate_parameter_names(bad)
    with pytest.raises(ValueError):
        lab_metrics.validate_metric_paths(["a.b", "a.b"])
    with pytest.raises(ValueError):
        lab_metrics.validate_parameter_names(["amp", "amp"])
    with pytest.raises(ValueError):
        project_extensions(STANDARD, {}, _compact(), metrics=["a.b"], parameters=["amp", "amp"])


@pytest.mark.parametrize(
    "summary, path, expected",
    [
        ({"circle_fit": {"radius_v": 0.0811964}}, "circle_fit.radius_v", 0.0811964),
        ({"band_3_50_hz": {"static_urad_sqrt_hz": 1.5709}}, "band_3_50_hz.static_urad_sqrt_hz", 1.5709),
        ({"K_Hz_per_mA": 653.732}, "K_Hz_per_mA", 653.732),
    ],
)
def test_representative_experiments_use_explicit_paths_without_units(summary, path, expected):
    extras = project_extensions(
        STANDARD,
        {"parameters": {"amp": 0.1}},
        _compact(),
        metrics=[path],
        analysis=_analysis({"status": "completed", **summary}),
    )
    assert extras["metrics_status"] == "ok"
    assert extras["metrics"] == [
        {"path": path, "value": expected, "unit": None, "status": "ok"}
    ]
