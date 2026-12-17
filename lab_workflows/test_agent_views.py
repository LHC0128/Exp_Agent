"""共享纯函数 agent_views 的无 IO 测试。"""
from __future__ import annotations

import pytest

from lab_workflows.agent_views import evaluate_run_quality


def _base(**overrides):
    summary = {
        "completion_status": "completed",
        "analysis_status": "completed",
        "criteria_pass": None,
        "native_quality": {},
    }
    summary.update(overrides)
    return summary


def test_completed_with_criteria_true_is_ok():
    verdict = evaluate_run_quality(_base(criteria_pass=True))
    assert verdict == {"status": "ok", "reasons": []}


def test_native_success_positive_depends_on_flag():
    summary = _base(criteria_pass=None, native_quality={"success": True})
    assert evaluate_run_quality(summary)["status"] == "ok"
    assert evaluate_run_quality(summary, native_counts_as_positive=False)["status"] == "unknown"


@pytest.mark.parametrize(
    "summary, fragment",
    [
        (_base(criteria_pass=False), "criteria_pass=False"),
        (_base(criteria_pass=True, native_quality={"quality_passed": False}), "显式负面"),
        (_base(criteria_pass=True, native_quality={"success": False}), "显式负面"),
        (_base(criteria_pass=True, native_quality={"phase_referral.quality": "failed"}), "显式负面"),
        (_base(criteria_pass=True, native_quality={"phase_referral.quality": "stale"}), "显式负面"),
        (_base(criteria_pass="quality_failed", native_quality={}), "criteria_pass"),
        (_base(criteria_pass=True, native_quality=[]), "native_quality"),
        (_base(completion_status="failed"), "completion_status"),
        (_base(analysis_status="stale"), "analysis_status"),
        (_base(metrics_status="blocked", metrics_reason="分析已过期 stale"), "过期"),
    ],
)
def test_explicit_failures_return_failed_with_reason(summary, fragment):
    verdict = evaluate_run_quality(summary, require_metrics="metrics_status" in summary)
    assert verdict["status"] == "failed"
    assert fragment in "；".join(verdict["reasons"])


def test_unknown_policy_is_explicit():
    summary = _base(criteria_pass=None, native_quality={})
    allowed = evaluate_run_quality(summary, unknown_policy="allow")
    assert allowed["status"] == "unknown"
    assert "质量未知" in allowed["reasons"][0]
    rejected = evaluate_run_quality(summary, unknown_policy="reject")
    assert rejected["status"] == "failed"
    assert "质量未知" in rejected["reasons"][0]


def test_invalid_unknown_policy_rejected():
    with pytest.raises(ValueError, match="unknown_policy"):
        evaluate_run_quality(_base(criteria_pass=True), unknown_policy="ignore")


def test_non_mapping_summary_is_failed():
    verdict = evaluate_run_quality(None)
    assert verdict["status"] == "failed"
    assert verdict["reasons"]


def test_markers_detect_stale_error_failed():
    assert "stale" in "；".join(evaluate_run_quality(_base(stale=True), check_markers=True)["reasons"])
    assert "错误" in "；".join(evaluate_run_quality(_base(error="boom"), check_markers=True)["reasons"])
    assert "失败" in "；".join(evaluate_run_quality(_base(failed=True), check_markers=True)["reasons"])
    assert evaluate_run_quality(_base(criteria_pass=True, stale=True))["status"] == "ok"


def test_require_metrics_checks_status_and_reason():
    assert evaluate_run_quality(_base(criteria_pass=True, metrics_status="ok"), require_metrics=True)["status"] == "ok"
    blocked = evaluate_run_quality(_base(criteria_pass=True, metrics_status="blocked", metrics_reason="stale"), require_metrics=True)
    assert blocked["status"] == "failed"
    reason_only = evaluate_run_quality(_base(criteria_pass=True, metrics_status="ok", metrics_reason="stale"), require_metrics=True)
    assert reason_only["status"] == "failed"
    assert evaluate_run_quality(_base(criteria_pass=True, metrics_status="blocked"), require_metrics=False)["status"] == "ok"


def test_require_analysis_completed_false_classifies_unknown_and_explicit_failure():
    unknown = evaluate_run_quality(
        _base(analysis_status="running", criteria_pass=True),
        require_analysis_completed=False,
        native_counts_as_positive=False,
    )
    assert unknown["status"] == "unknown"
    missing = evaluate_run_quality(
        {"completion_status": "completed", "criteria_pass": True},
        require_analysis_completed=False,
        native_counts_as_positive=False,
    )
    assert missing["status"] == "unknown"
    failed = evaluate_run_quality(
        _base(analysis_status="quality_failed", criteria_pass=None),
        require_analysis_completed=False,
        native_counts_as_positive=False,
    )
    assert failed["status"] == "failed"
    assert "quality_failed" in "；".join(failed["reasons"])
    bad_type = evaluate_run_quality(
        {"completion_status": "completed", "analysis_status": 1, "criteria_pass": True},
        require_analysis_completed=False,
        native_counts_as_positive=False,
    )
    assert bad_type["status"] == "failed"
    assert "analysis_status" in "；".join(bad_type["reasons"])


def _analysis_state(status="completed", error=None, steps=None):
    return {
        "state": {
            "status": status,
            "error": error,
            "steps": steps if steps is not None else [{"id": "B01", "status": "completed"}],
        },
        "summary": {},
    }


def test_raw_context_legacy_conflicts_and_analysis_errors():
    summary = _base(criteria_pass=True)
    conflict = evaluate_run_quality(
        summary,
        raw_summary={"analysis_status": "completed", "analysis": {"status": "quality_failed"}},
        analysis=_analysis_state(),
        check_criteria=False,
        check_native_quality=False,
    )
    assert conflict["status"] == "failed"
    assert "冲突" in "；".join(conflict["reasons"])
    http_error = evaluate_run_quality(
        summary,
        raw_summary={},
        analysis_error={"status": 409, "detail": "本轮扫描仍在写入数据"},
        check_criteria=False,
        check_native_quality=False,
    )
    assert http_error["status"] == "failed"
    assert "HTTP 409" in "；".join(http_error["reasons"])
    raw_error = evaluate_run_quality(
        summary,
        raw_summary={"analysis_error": "旧错误"},
        analysis=_analysis_state(),
        check_criteria=False,
        check_native_quality=False,
    )
    assert raw_error["status"] == "failed"
    assert "analysis_error" in "；".join(raw_error["reasons"])
    state_error = evaluate_run_quality(
        summary,
        raw_summary={},
        analysis=_analysis_state(
            status="failed",
            error="boom",
            steps=[{"id": "B01", "status": "completed"}, {"id": "B02", "status": "failed"}],
        ),
        check_criteria=False,
        check_native_quality=False,
    )
    assert state_error["status"] == "failed"
    joined = "；".join(state_error["reasons"])
    assert "status='failed'" in joined and "B02=failed" in joined and "boom" in joined


def test_raw_context_skips_criteria_and_native_checks():
    verdict = evaluate_run_quality(
        _base(criteria_pass=False, native_quality={"success": False}),
        raw_summary={},
        analysis=_analysis_state(),
        check_criteria=False,
        check_native_quality=False,
    )
    assert verdict == {"status": "ok", "reasons": []}
