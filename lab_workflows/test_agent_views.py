"""共享纯函数 agent_views 的无 IO 测试。"""
from __future__ import annotations

import pytest

from lab_workflows.agent_views import (
    CleanupUnconfirmed,
    EXIT_CLEANUP_UNCONFIRMED,
    EXIT_REFUSED,
    JOB_COMPACT_HELP,
    LabClientError,
    evaluate_run_quality,
    exception_outcome,
    project_cancel_result,
    project_compare_item,
    project_job_summary,
    project_run_summary,
    project_show,
    wait_error_message,
)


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


def test_exception_outcome_maps_exit_codes_and_text():
    code, text = exception_outcome(CleanupUnconfirmed("任务 j 未结束"), base_url="http://lab")
    assert code == EXIT_CLEANUP_UNCONFIRMED
    assert "安全收尾未确认" in text and "立即停止后续上机" in text and "不要重试" in text
    code, text = exception_outcome(KeyboardInterrupt(), base_url="http://lab")
    assert code == EXIT_CLEANUP_UNCONFIRMED and "安全收尾未确认" in text
    code, text = exception_outcome(LabClientError("参数非法"), base_url="http://lab")
    assert code == EXIT_REFUSED and text == "拒绝：参数非法"
    code, text = exception_outcome(OSError("连接失败"), base_url="http://lab", transport=True)
    assert code == EXIT_REFUSED and text == "无法连接运行目录 GUI（http://lab）：连接失败"
    assert exception_outcome(OSError("连接失败"), base_url="http://lab") is None


def test_wait_error_message_shared():
    assert (
        wait_error_message("job-1")
        == "等待超时：任务 job-1 未请求取消，可再次 wait 或 cancel"
    )
    assert (
        wait_error_message("job-1", interrupted=True)
        == "等待已中断：任务 job-1 未请求取消，可再次 wait 或 cancel"
    )


def test_project_job_summary_compact_and_full():
    payload = {
        "id": "job-1",
        "kind": "experiment:demo",
        "status": "failed",
        "stage": "analysis",
        "percent": 100,
        "error": "boom",
        "result": {"run_directory": "D:/data/run1"},
        "events": [{"stage": "start"}],
    }
    full = project_job_summary(payload, job_id="job-1")
    assert full["job_id"] == "job-1"
    assert full["status"] == "failed"
    assert full["result"] == payload["result"]
    assert full["run_dir"] == "D:/data/run1"
    assert "events" not in full
    compact = project_job_summary(payload, job_id="job-1", compact=True)
    assert set(compact) == {
        "job_id", "kind", "setup_id", "status", "stage", "percent",
        "estimated_remaining_seconds", "message", "created_at", "started_at",
        "finished_at", "error",
    }
    assert "result" not in compact and "run_dir" not in compact
    with pytest.raises(ValueError, match="不一致"):
        project_job_summary(payload, job_id="other")
    with pytest.raises(ValueError, match="任务状态"):
        project_job_summary({"id": "job-1"})
    with pytest.raises(ValueError, match="对象"):
        project_job_summary([])


def test_project_cancel_result():
    assert project_cancel_result("j1", {"status": "cancelled", "message": "已收尾"}) == {
        "job_id": "j1",
        "status": "cancelled",
        "message": "已收尾",
    }
    with pytest.raises(ValueError):
        project_cancel_result("j1", None)


def _show_inputs():
    experiment = {"id": "exp", "title": "标题", "description": "说明", "data_type": "demo"}
    schema = {
        "fields": [
            {
                "name": "amp",
                "default": 0.1,
                "label": "幅度",
                "unit": "V",
                "type": "number",
                "read_only": False,
                "minimum": 0,
                "maximum": 1,
                "min": 0,
                "max": 1,
                "options": [{"value": 0.1}],
                "description": "不进入投影",
            }
        ]
    }
    flow = {
        "acquisition": [
            {"id": "A01", "title": "准备", "dependencies": [], "extra": "x"},
            {"id": "A02", "title": "安全结束", "dependencies": ["A01"]},
        ],
        "finish_step_id": "A02",
        "analysis": [
            {
                "id": "B01",
                "title": "拟合",
                "dependencies": [],
                "artifacts": ["fit.json"],
                "quality_gates": [],
                "parameters": ["amp"],
                "display_parameters": [],
            }
        ],
    }
    return experiment, schema, flow


def test_project_show_baseline_full_and_job_mode():
    experiment, schema, flow = _show_inputs()
    baseline = project_show(experiment, schema, flow, experiment_id="exp")
    assert baseline == {
        "experiment_id": "exp",
        "title": "标题",
        "data_type": "demo",
        "mode": "session",
        "fields": [
            {"name": "amp", "default": 0.1, "label": "幅度", "unit": "V", "min": 0, "max": 1}
        ],
        "steps": [
            {"id": "A01", "title": "准备", "dependencies": []},
            {"id": "A02", "title": "安全结束", "dependencies": ["A01"]},
        ],
        "finish_step_id": "A02",
    }
    full = project_show(experiment, schema, flow, experiment_id="exp", full=True)
    assert full["description"] == "说明"
    assert full["fields"][0]["type"] == "number"
    assert full["fields"][0]["read_only"] is False
    assert full["fields"][0]["minimum"] == 0 and full["fields"][0]["maximum"] == 1
    assert full["fields"][0]["options"] == [{"value": 0.1}]
    assert "description" not in full["fields"][0]
    assert full["analysis_steps"] == [
        {
            "id": "B01",
            "title": "拟合",
            "dependencies": [],
            "artifacts": ["fit.json"],
            "parameters": ["amp"],
        }
    ]
    assert full["metrics"] == []
    job = project_show(experiment, schema, None, experiment_id="exp", full=True)
    assert job["mode"] == "job"
    assert "steps" not in job and "analysis_steps" not in job and "finish_step_id" not in job
    assert job["metrics"] == []
    with pytest.raises(ValueError):
        project_show(experiment, [], flow, experiment_id="exp")


def test_project_run_summary_and_compare_item():
    payload = {
        "run_id": "run-1",
        "completion_status": "completed",
        "analysis_status": "completed",
        "criteria_pass": True,
        "artifacts": {"a.json": "/a"},
        "parameters": {"amp": 0.1},
    }
    summary = project_run_summary("exp", "run-1", payload, parameters=["amp"])
    assert summary == {
        "experiment_id": "exp",
        "run_id": "run-1",
        "completion_status": "completed",
        "analysis_status": "completed",
        "criteria_pass": True,
        "artifact_count": 1,
        "parameters": [{"name": "amp", "value": 0.1, "status": "ok"}],
    }
    item = project_compare_item(summary)
    assert set(item) == {
        "run_id", "completion_status", "analysis_status", "criteria_pass",
        "artifact_count", "parameters",
    }
    with pytest.raises(ValueError, match="不一致"):
        project_run_summary("exp", "run-2", payload)
    assert JOB_COMPACT_HELP
