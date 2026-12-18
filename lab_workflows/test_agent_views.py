"""共享纯函数 agent_views 的无 IO 测试。"""
from __future__ import annotations

import pytest

from lab_workflows.agent_views import (
    AGENT_API_VERSION,
    AGENT_CAPABILITIES,
    READOUT_CAPABILITY,
    analysis_block_reason,
    brief_readout,
    format_readout_line,
    format_table_lines,
    require_capabilities,
    validate_analysis_compact,
    validate_readout_description,
    CleanupUnconfirmed,
    EXIT_CLEANUP_UNCONFIRMED,
    EXIT_REFUSED,
    JOB_COMPACT_HELP,
    OLD_GUI_MESSAGE,
    LabClientError,
    evaluate_run_quality,
    exception_outcome,
    project_analysis_payload,
    project_cancel_result,
    project_compare_item,
    project_experiment_catalog,
    project_job_summary,
    project_run_list_entry,
    project_run_list_response,
    project_run_summary,
    project_show,
    validate_agent_health,
    validate_job_summary_projection,
    validate_run_summary_projection,
    validate_show_projection,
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
        "description": "说明",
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


# ---------------------------------------------------------------- A4 紧凑视图投影与校验


def test_validate_agent_health_accepts_current_and_rejects_old():
    validate_agent_health(
        {"agent_api_version": AGENT_API_VERSION, "agent_capabilities": list(AGENT_CAPABILITIES)}
    )
    validate_agent_health(
        {"agent_api_version": AGENT_API_VERSION + 1, "agent_capabilities": list(AGENT_CAPABILITIES)}
    )
    for bad in (
        {},
        [],
        {"agent_api_version": 0, "agent_capabilities": list(AGENT_CAPABILITIES)},
        {"agent_api_version": True, "agent_capabilities": list(AGENT_CAPABILITIES)},
        {"agent_api_version": "1", "agent_capabilities": list(AGENT_CAPABILITIES)},
        {"agent_api_version": AGENT_API_VERSION, "agent_capabilities": []},
        {"agent_api_version": AGENT_API_VERSION, "agent_capabilities": "compact_views"},
        {"agent_api_version": AGENT_API_VERSION, "agent_capabilities": [1]},
        {"agent_api_version": AGENT_API_VERSION},
    ):
        with pytest.raises(ValueError, match=OLD_GUI_MESSAGE):
            validate_agent_health(bad)


def test_project_experiment_catalog_filters_and_trims():
    items = [
        {
            "id": "a", "title": "Alpha", "description": "噪声谱 Laser",
            "category": "measurement", "category_label": "测量", "data_type": "A",
            "archived": False, "can_analyze": True, "extra": "drop",
        },
        {
            "id": "b", "title": "Beta", "description": "older laser",
            "category": "legacy", "category_label": "旧", "data_type": "B",
            "archived": True, "can_analyze": False,
        },
    ]
    assert project_experiment_catalog(items) == [{
        "id": "a", "title": "Alpha", "category": "measurement",
        "category_label": "测量", "data_type": "A", "archived": False, "can_analyze": True,
    }]
    assert [row["id"] for row in project_experiment_catalog(items, include_archived=True)] == ["a", "b"]
    assert [row["id"] for row in project_experiment_catalog(items, include_archived=True, query="LASER")] == ["a", "b"]
    assert project_experiment_catalog(items, query="a") == [project_experiment_catalog(items)[0]]
    for bad in (
        "not-list",
        [None],
        [{"id": "x"}],
        [{**items[0], "archived": 0}],
        [{**items[0], "description": 1}],
    ):
        with pytest.raises(ValueError):
            project_experiment_catalog(bad)
    with pytest.raises(ValueError):
        project_experiment_catalog(items, include_archived="yes")
    with pytest.raises(ValueError):
        project_experiment_catalog(items, query=1)


def test_project_run_list_entry_and_response():
    raw = {
        "runs": [
            {
                "run_id": "r1", "timestamp": "t", "run_tag": "tag",
                "completion_status": "completed", "analysis_status": "completed",
                "artifacts": ["a.json"], "starred": True, "huge": "x" * 100,
            },
            {"run_id": "r2"},
        ],
        "total": 5,
    }
    assert project_run_list_entry(raw["runs"][0]) == {
        "run_id": "r1", "timestamp": "t", "run_tag": "tag",
        "completion_status": "completed", "analysis_status": "completed",
        "artifact_count": 1,
    }
    compact = project_run_list_response(raw, experiment_id="exp", limit=2, offset=1)
    assert compact == {
        "experiment_id": "exp",
        "total": 5,
        "limit": 2,
        "offset": 1,
        "runs": [
            {
                "run_id": "r1", "timestamp": "t", "run_tag": "tag",
                "completion_status": "completed", "analysis_status": "completed",
                "artifact_count": 1,
            },
            {"run_id": "r2"},
        ],
    }
    # 客户端校验紧凑响应：artifact_count 原样保留，投影幂等。
    assert project_run_list_response(compact, experiment_id="exp", limit=2, offset=1) == compact


def test_project_run_list_entry_keeps_parameter_values():
    entry = {"run_id": "r1", "parameters": {"FREQUENCIES_HZ": [5000.0]}, "parameters_missing": ["X"]}
    assert project_run_list_entry(entry) == entry
    assert project_run_list_entry({"run_id": "r1", "parameters_error": "读不出"}) == {
        "run_id": "r1", "parameters_error": "读不出"}
    for bad in ({"parameters": [1]}, {"parameters_missing": []}, {"parameters_error": ""}):
        with pytest.raises(ValueError, match="parameters"):
            project_run_list_entry({"run_id": "r1", **bad})


def test_project_run_list_entry_keeps_valid_duration():
    assert project_run_list_entry({"run_id": "r1", "duration_s": 961}) == {"run_id": "r1", "duration_s": 961}
    for bad in (-1, float("nan"), True, "961"):
        with pytest.raises(ValueError, match="duration_s"):
            project_run_list_entry({"run_id": "r1", "duration_s": bad})
    projected = project_run_list_response(
        {"experiment_id": "exp", "runs": [], "total": 0},
        experiment_id="exp", limit=20, offset=0,
    )
    assert projected["runs"] == []
    # 分析版本：条目的 analysis_version 与顶层当前版本都原样保留，投影幂等。
    versioned = project_run_list_response(
        {"analysis_version_current": "v2", "total": 1,
         "runs": [{"run_id": "r1", "analysis_status": "completed", "analysis_version": "v1"}]},
        experiment_id="exp", limit=1, offset=0,
    )
    assert versioned == {
        "experiment_id": "exp", "analysis_version_current": "v2", "total": 1, "limit": 1, "offset": 0,
        "runs": [{"run_id": "r1", "analysis_status": "completed", "analysis_version": "v1"}],
    }
    assert project_run_list_response(versioned, experiment_id="exp", limit=1, offset=0) == versioned
    for bad in (
        [],
        {},
        {"runs": [], "total": 0, "analysis_version_current": ""},
        {"runs": [], "total": 0, "analysis_version_current": 2},
        {"runs": [{"run_id": "r", "analysis_version": 1}], "total": 1},
        {"runs": [], "total": -1},
        {"runs": [], "total": True},
        {"runs": "x", "total": 0},
        {"runs": [{}], "total": 1},
        {"runs": [{"run_id": "r", "timestamp": 1}], "total": 1},
        {"runs": [{"run_id": "r", "artifacts": "x"}], "total": 1},
        {"runs": [{"run_id": "r", "artifact_count": -1}], "total": 1},
        {"runs": [{"run_id": "r", "artifact_count": True}], "total": 1},
        {"experiment_id": "other", "runs": [], "total": 0},
    ):
        with pytest.raises(ValueError):
            project_run_list_response(bad, experiment_id="exp", limit=1, offset=0)


def test_project_analysis_payload_shared_validation():
    raw = {
        "run_id": "r1",
        "revision": 2,
        "options": {"amp": 0.1, "flag": True, "none": None},
        "steps": {
            "B01": {"status": "completed", "error": "", "artifacts": ["a", "b"], "files": {"a": [1]}},
            "B02": {"status": "failed", "error": "bad", "artifacts": []},
        },
        "summary": {"status": "partial", "error": "bad", "extra": "keep"},
    }
    projected, summary = project_analysis_payload("exp", "r1", raw)
    assert projected == {
        "experiment_id": "exp",
        "run_id": "r1",
        "revision": 2,
        "status": "partial",
        "error": "bad",
        "options": {"amp": 0.1, "flag": True, "none": None},
        "steps": [
            {"id": "B01", "status": "completed", "error": "", "artifact_count": 2},
            {"id": "B02", "status": "failed", "error": "bad", "artifact_count": 0},
        ],
    }
    assert summary == {"status": "partial", "error": "bad", "extra": "keep"}
    for bad in (
        [],
        {**raw, "run_id": "other"},
        {**raw, "revision": True},
        {**raw, "options": {"a": ["x"]}},
        {**raw, "summary": []},
        {**raw, "steps": {"B01": {"status": 1, "error": "", "artifacts": []}}},
        {**raw, "steps": {"B01": {"status": "ok", "error": "", "artifacts": [1]}}},
    ):
        with pytest.raises(ValueError):
            project_analysis_payload("exp", "r1", bad)


def test_validate_show_projection_and_job_projection():
    _, schema, flow = _show_inputs()
    experiment = {"id": "exp", "title": "标题", "description": "说明", "data_type": "demo"}
    baseline = project_show(experiment, schema, flow, experiment_id="exp")
    full = project_show(experiment, schema, flow, experiment_id="exp", full=True)
    assert validate_show_projection(baseline, experiment_id="exp") == baseline
    assert validate_show_projection(full, experiment_id="exp", full=True) == full
    job = project_show(experiment, schema, None, experiment_id="exp", full=True)
    assert validate_show_projection(job, experiment_id="exp", full=True) == job
    for bad, full_flag in (
        ([], False),
        ({**baseline, "experiment_id": "other"}, False),
        ({**baseline, "mode": "other"}, False),
        ({**baseline, "fields": "x"}, False),
        ({**baseline, "steps": "x"}, False),
        ({k: v for k, v in baseline.items() if k != "steps"}, False),
        ({k: v for k, v in full.items() if k != "analysis_steps"}, True),
        ({k: v for k, v in full.items() if k != "metrics"}, True),
    ):
        with pytest.raises(ValueError):
            validate_show_projection(bad, experiment_id="exp", full=full_flag)

    raw_job = {
        "id": "j1", "kind": "experiment:demo", "status": "completed",
        "stage": "complete", "percent": 100, "message": "完成",
        "result": {"run_dir": "/data/r1"}, "events": [{"stage": "start"}],
    }
    non_compact = project_job_summary(raw_job, job_id="j1")
    assert validate_job_summary_projection(non_compact, job_id="j1") == non_compact
    compact = project_job_summary(raw_job, job_id="j1", compact=True)
    assert validate_job_summary_projection(compact, job_id="j1", compact=True) == compact
    for bad in (
        [],
        {**compact, "job_id": "other"},
        {k: v for k, v in compact.items() if k != "status"},
        {**compact, "events": []},
        {**compact, "result": None},
        {**compact, "run_dir": None},
    ):
        with pytest.raises(ValueError):
            validate_job_summary_projection(bad, job_id="j1", compact=True)
    for bad in (
        [],
        {**non_compact, "job_id": "other"},
        {k: v for k, v in non_compact.items() if k != "status"},
        {**non_compact, "events": []},
        {k: v for k, v in non_compact.items() if k != "result"},
        {**non_compact, "run_dir": 1},
    ):
        with pytest.raises(ValueError):
            validate_job_summary_projection(bad, job_id="j1")


def test_validate_run_summary_projection_core_and_extensions():
    core = {
        "experiment_id": "exp",
        "run_id": "r1",
        "completion_status": "completed",
        "analysis_status": "completed",
        "criteria_pass": True,
        "artifact_count": 2,
    }
    assert validate_run_summary_projection(core, experiment_id="exp", run_id="r1") == core
    with_params = {
        **core,
        "parameters": [
            {"name": "amp", "value": 0.1, "status": "ok"},
            {"name": "missing", "value": None, "status": "missing", "reason": "缺键"},
        ],
        "metrics": [],
    }
    assert validate_run_summary_projection(
        with_params, experiment_id="exp", run_id="r1", parameters_requested=True
    ) == {**core, "parameters": with_params["parameters"]}
    with_metrics = {
        **core,
        "metrics": [
            {"path": "a.b", "value": 1.5, "unit": None, "status": "ok", "ignored": "drop"},
            {"path": "bad", "value": None, "unit": None, "status": "unavailable", "reason": "非有限"},
        ],
        "metrics_status": "ok",
        "metrics_reason": None,
        "native_quality": {"success": True},
        "unexpected": "drop",
    }
    validated = validate_run_summary_projection(
        with_metrics, experiment_id="exp", run_id="r1", metrics_requested=True
    )
    assert set(validated) == {
        "experiment_id", "run_id", "completion_status", "analysis_status",
        "criteria_pass", "artifact_count", "metrics", "metrics_status",
        "metrics_reason", "native_quality",
    }
    assert validated["metrics"] == [
        {"path": "a.b", "value": 1.5, "unit": None, "status": "ok"},
        {"path": "bad", "value": None, "unit": None, "status": "unavailable", "reason": "非有限"},
    ]
    blocked = {
        **core,
        "metrics": [{"path": "a", "value": None, "unit": None,
                     "status": "blocked", "reason": "过期"}],
        "metrics_status": "blocked",
        "metrics_reason": "过期",
    }
    assert validate_run_summary_projection(
        blocked, experiment_id="exp", run_id="r1", metrics_requested=True
    )["metrics_status"] == "blocked"
    for bad in (
        [],
        {**core, "experiment_id": "other"},
        {**core, "run_id": "other"},
        {**core, "completion_status": None},
        {**core, "analysis_status": 1},
        {**core, "criteria_pass": 1},
        {**core, "artifact_count": -1},
        {**core, "artifact_count": True},
    ):
        with pytest.raises(ValueError):
            validate_run_summary_projection(bad, experiment_id="exp", run_id="r1")
    for bad in (
        {**with_params, "parameters": "x"},
        {**with_params, "parameters": [{"name": "amp"}]},
        {**with_params, "parameters": [{"name": "amp", "value": 1, "status": "ok", "reason": 1}]},
    ):
        with pytest.raises(ValueError):
            validate_run_summary_projection(
                bad, experiment_id="exp", run_id="r1", parameters_requested=True
            )
    for bad in (
        {**with_metrics, "metrics_status": "other"},
        {**with_metrics, "metrics_status": "blocked", "native_quality": {}},
        {**with_metrics, "native_quality": None},
        {k: v for k, v in with_metrics.items() if k != "native_quality"},
        {**with_metrics, "metrics": [{"path": "a"}]},
        {**with_metrics, "metrics": [{"path": "a", "value": True, "unit": None, "status": "ok"}]},
        {**with_metrics, "metrics": [{"path": "a", "value": float("inf"), "unit": None, "status": "ok"}]},
        {**with_metrics, "metrics_reason": 1},
    ):
        with pytest.raises(ValueError):
            validate_run_summary_projection(
                bad, experiment_id="exp", run_id="r1", metrics_requested=True
            )


# ---------------------------------------------------------------- 结果读回（readout）与紧凑分析视图

READOUT_DESCRIPTION = {
    "metrics": [{"name": "best", "unit": "µrad/√Hz", "meaning": "最低底噪",
                 "source": "min(points.floor) mode=sine"}],
    "tables": [{"name": "points", "path": "points", "columns": ["vpp", "floor"],
                "units": {"vpp": "Vpp"}, "meaning": "逐点"}],
}
READOUT_ITEMS = [
    {"name": "best", "value": 1.6, "unit": "µrad/√Hz", "meaning": "最低底噪",
     "source": "min(points.floor) mode=sine", "status": "ok", "at": {"vpp": 1.0}},
    {"name": "coef", "value": None, "unit": "mVpp·µrad", "meaning": "系数", "source": "fit.coef",
     "status": "unavailable", "reason": "summary 缺少该路径"},
]


def test_health_returns_declared_capabilities_and_requires_selected_ones():
    declared = validate_agent_health(
        {"agent_api_version": AGENT_API_VERSION, "agent_capabilities": list(AGENT_CAPABILITIES)}
    )
    assert declared == AGENT_CAPABILITIES and READOUT_CAPABILITY in declared
    old = {"agent_api_version": 1, "agent_capabilities": ["compact_views"]}
    assert validate_agent_health(old) == ("compact_views",)
    with pytest.raises(ValueError, match=OLD_GUI_MESSAGE):
        validate_agent_health(old, required=(READOUT_CAPABILITY,))
    require_capabilities(declared, (READOUT_CAPABILITY,))
    with pytest.raises(ValueError, match=f"{OLD_GUI_MESSAGE}.*readout"):
        require_capabilities(("compact_views",), (READOUT_CAPABILITY,))


def test_show_carries_readout_description_only_when_declared():
    experiment, schema, flow = _show_inputs()
    assert "readout" not in project_show({**experiment, "readout": None}, schema, flow, experiment_id="exp")
    shown = project_show({**experiment, "readout": READOUT_DESCRIPTION}, schema, flow, experiment_id="exp")
    assert shown["readout"] == READOUT_DESCRIPTION
    assert validate_show_projection(shown, experiment_id="exp")["readout"] == READOUT_DESCRIPTION
    for bad in (
        [],
        {"metrics": [], "tables": "x"},
        {"metrics": [{"name": "a"}], "tables": []},
        {"metrics": [], "tables": [{**READOUT_DESCRIPTION["tables"][0], "columns": [1]}]},
    ):
        with pytest.raises(ValueError):
            validate_readout_description(bad)
        with pytest.raises(ValueError):
            validate_show_projection({**shown, "readout": bad}, experiment_id="exp")
    versioned = {**READOUT_DESCRIPTION, "analysis_version": "v2", "rerun_steps": ["B01"]}
    assert validate_readout_description(versioned) == versioned
    for bad in ({**versioned, "analysis_version": ""}, {**versioned, "rerun_steps": "B01"}):
        with pytest.raises(ValueError):
            validate_readout_description(bad)


def _compact_analysis(**extra):
    return {
        "experiment_id": "exp", "run_id": "r1", "revision": 2, "status": "completed", "error": None,
        "options": {"A": 1, "B": None},
        "steps": [{"id": "B01", "status": "completed", "error": "", "artifact_count": 3}],
        "summary": {"status": "completed", "points": {"_table": 9, "columns": ["vpp", "floor"]}},
        **extra,
    }


def test_validate_analysis_compact_keeps_known_fields_and_checks_table():
    payload = _compact_analysis(readout=READOUT_ITEMS, fingerprint={"drop": 1})
    validated = validate_analysis_compact(payload, experiment_id="exp", run_id="r1")
    assert "fingerprint" not in validated
    assert validated["readout"] == READOUT_ITEMS and validated["summary"] == payload["summary"]
    table = {"name": "points", "path": "points", "columns": ["vpp", "floor"], "units": {"vpp": "Vpp"},
             "total": 9, "offset": 1, "rows": [[0.1, 20.0], [1.0, None]]}
    with_table = validate_analysis_compact(
        _compact_analysis(table=table), experiment_id="exp", run_id="r1", table_requested=True)
    assert with_table["table"] == table
    for bad, requested in (
        ([], False),
        (_compact_analysis(run_id="r2"), False),
        (_compact_analysis(experiment_id="other"), False),
        (_compact_analysis(revision=-1), False),
        (_compact_analysis(steps={"B01": {}}), False),
        (_compact_analysis(steps=[{"id": "B01", "status": "ok", "error": "", "artifact_count": True}]), False),
        (_compact_analysis(summary=[]), False),
        (_compact_analysis(options={"A": [1]}), False),
        (_compact_analysis(readout=[{**READOUT_ITEMS[0], "value": None}]), False),
        (_compact_analysis(readout=[{**READOUT_ITEMS[1], "value": 1.0}]), False),
        (_compact_analysis(readout=[{**READOUT_ITEMS[0], "value": float("nan")}]), False),
        (_compact_analysis(readout=[{**READOUT_ITEMS[0], "status": "maybe"}]), False),
        (_compact_analysis(readout=[{**READOUT_ITEMS[0], "at_edge": ["freq"]}]), False),
        (_compact_analysis(readout=[{**READOUT_ITEMS[0], "at_edge": []}]), False),
        (_compact_analysis(), True),
        (_compact_analysis(table=table), False),
        (_compact_analysis(table={**table, "rows": [[1.0]]}), True),
        (_compact_analysis(table={**table, "total": -1}), True),
    ):
        with pytest.raises(ValueError):
            validate_analysis_compact(bad, experiment_id="exp", run_id="r1", table_requested=requested)


def test_run_summary_projection_and_compare_keep_readout():
    core = {
        "experiment_id": "exp", "run_id": "r1", "completion_status": "completed",
        "analysis_status": "completed", "criteria_pass": None, "artifact_count": 2,
    }
    blocked = [{**READOUT_ITEMS[0], "value": None, "status": "blocked", "reason": "过期"}]
    outdated = [{**READOUT_ITEMS[1], "status": "outdated", "reason": "分析版本 v1 与当前 v2 不同"},
                {**READOUT_ITEMS[0], "at_edge": ["vpp"]}]
    for readout in (READOUT_ITEMS, blocked, outdated):
        validated = validate_run_summary_projection(
            {**core, "readout": readout}, experiment_id="exp", run_id="r1")
        assert validated["readout"] == readout
        assert project_compare_item(validated)["readout"] == readout
    assert "readout" not in validate_run_summary_projection(core, experiment_id="exp", run_id="r1")
    with pytest.raises(ValueError):
        validate_run_summary_projection({**core, "readout": {"a": 1}}, experiment_id="exp", run_id="r1")
    # 精简形（带取表或历史参数）没有 meaning/source，同样通过校验并保持键序。
    brief = brief_readout(outdated)
    assert [list(item) for item in brief] == [
        ["name", "value", "unit", "status", "reason"], ["name", "value", "unit", "at", "at_edge", "status"]]
    validated = validate_run_summary_projection({**core, "readout": brief}, experiment_id="exp", run_id="r1")
    assert validated["readout"] == brief and brief_readout(brief) == brief
    with pytest.raises(ValueError):
        validate_run_summary_projection(
            {**core, "readout": [{**brief[0], "meaning": 1}]}, experiment_id="exp", run_id="r1")


def test_readout_and_table_text_lines_use_four_significant_digits():
    assert format_readout_line({**READOUT_ITEMS[0], "value": 1.234567}) == "best = 1.235 µrad/√Hz (at vpp=1)"
    assert format_readout_line({"name": "n", "value": 1422.5483, "unit": "", "status": "ok"}) == "n = 1423"
    assert format_readout_line(READOUT_ITEMS[1]) == "coef: unavailable（summary 缺少该路径）"
    assert format_readout_line({**READOUT_ITEMS[0], "at_edge": ["vpp"]}) == (
        "best = 1.6 µrad/√Hz (at vpp=1) [vpp 在扫描网格端点，极值可能在网格外]")
    table = {"name": "points", "columns": ["mode", "vpp"], "units": {"vpp": "Vpp"},
             "total": 9, "offset": 2, "rows": [["sine", 0.123456], ["standard", None]]}
    assert format_table_lines(table) == [
        "table points（第 3–4 行，共 9 行）", "mode\tvpp [Vpp]", "sine\t0.1235", "standard\tnull",
    ]


def test_analysis_block_reason_is_the_metrics_gate():
    ok_summary = {"completion_status": "completed", "analysis_status": "completed"}
    analysis = {"state": {"status": "completed", "error": None, "steps": []}, "summary": {}}
    assert analysis_block_reason(ok_summary, raw_summary={}, analysis=analysis, analysis_error=None) is None
    reason = analysis_block_reason(
        ok_summary, raw_summary={}, analysis=None,
        analysis_error={"status": 409, "detail": "本轮扫描仍在写入数据"},
    )
    assert "HTTP 409" in reason and "本轮扫描仍在写入数据" in reason
