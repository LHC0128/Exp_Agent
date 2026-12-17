"""有界离散二分自主迭代的假客户端测试（零真实 HTTP/仪器调用）。"""
from __future__ import annotations

import math
from copy import deepcopy

import pytest

from tools import lab_iteration
from tools.lab_client import (
    CleanupUnconfirmed,
    LabClient,
    LabClientError,
    ParamBound,
    WaitTimeout,
)
from tools.lab_iteration import iterate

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


class FakeIterationClient:
    _guarded = LabClient._guarded
    log = staticmethod(lambda message: None)

    def __init__(self, schema=REMOVE):
        self.schema = make_schema() if schema is REMOVE else schema
        self.get_calls = []
        self.find_jobs_calls = []
        self.submit_calls = []
        self.wait_calls = []
        self.analysis_state_calls = []
        self.analyze_calls = []
        self.results_calls = []
        self.cancel_calls = []
        self.jobs = {}
        self.runs = {}
        self.existing_jobs = {}
        self.results_outcomes = {}
        self.revisions = {}
        self.default_revision = 0
        self.session_status = {}
        self.session_results = {}
        self.analysis_status = {}
        self.wait_error = None
        self.wait_error_kind = None
        self.cancel_error = None
        self.find_jobs_error = None
        self.find_jobs_hook = None
        self.submit_error = None
        self.malformed_submit = False
        self.analyze_error = None
        self.malformed_analyze = False
        self.analysis_state_error = None
        self.results_error = None
        self.schema_error = None
        self._submit_index = 0
        self._analysis_index = 0

    def get(self, path):
        self.get_calls.append(path)
        if self.schema_error is not None:
            raise self.schema_error
        return deepcopy(self.schema)

    def find_jobs(self, *, request_id=None, limit=20, offset=0):
        self.find_jobs_calls.append(
            {"request_id": request_id, "limit": limit, "offset": offset}
        )
        if self.find_jobs_error is not None:
            raise self.find_jobs_error
        if self.find_jobs_hook is not None:
            hooked = self.find_jobs_hook(request_id)
            if hooked is not None:
                return deepcopy(hooked)
        return deepcopy(self.existing_jobs.get(request_id, []))

    def submit(
        self,
        experiment_id,
        *,
        allowed_experiments,
        bounds,
        overrides,
        steps=None,
        dry_run=False,
        request_id=None,
    ):
        call = {
            "experiment_id": experiment_id,
            "allowed_experiments": list(allowed_experiments),
            "bounds": list(bounds),
            "overrides": dict(overrides),
            "steps": None if steps is None else list(steps),
            "dry_run": dry_run,
            "request_id": request_id,
        }
        self.submit_calls.append(call)
        if self.submit_error is not None:
            raise self.submit_error
        if self.malformed_submit:
            return {}
        self._submit_index += 1
        number = self._submit_index
        candidate = overrides.get(PARAMETER)
        job_id = f"session-job-{number}"
        run_id = f"run-{number}"
        self.jobs[job_id] = {
            "kind": "session",
            "candidate": candidate,
            "run_id": run_id,
            "request_id": request_id,
        }
        self.runs[run_id] = {"candidate": candidate, "job_id": job_id}
        return {"session_id": f"session-{number}", "job_id": job_id}

    def wait_job_summary(self, job_id, timeout=3600.0, *, compact=False):
        job = self.jobs[job_id]
        self.wait_calls.append(
            {"job_id": job_id, "kind": job["kind"], "timeout": timeout, "compact": compact}
        )
        if self.wait_error is not None and (
            self.wait_error_kind is None or self.wait_error_kind == job["kind"]
        ):
            raise self.wait_error
        candidate = job["candidate"]
        if job["kind"] == "session":
            status = self.session_status.get(candidate, "completed")
            result = {
                "session_id": f"session-{job_id}",
                "job_id": job_id,
                "status": "closed",
                "error": None,
                "run_id": job["run_id"],
                "safety_shutdown": {"completed": True},
            }
            if candidate in self.session_results:
                override = self.session_results[candidate]
                if override is None:
                    result = None
                elif callable(override):
                    result = override(job)
                else:
                    for key, value in override.items():
                        if value is REMOVE:
                            result.pop(key, None)
                        else:
                            result[key] = value
            return {"id": job_id, "status": status, "result": result}
        status = self.analysis_status.get(candidate, "completed")
        return {"id": job_id, "status": status, "result": None}

    def cancel_and_wait(self, job_id, cleanup_timeout):
        self.cancel_calls.append(
            {"job_id": job_id, "cleanup_timeout": cleanup_timeout}
        )
        if self.cancel_error is not None:
            raise self.cancel_error
        return {"id": job_id, "status": "cancelled", "result": None}

    def analysis_state(self, experiment_id, run_id):
        self.analysis_state_calls.append(
            {"experiment_id": experiment_id, "run_id": run_id}
        )
        if self.analysis_state_error is not None:
            raise self.analysis_state_error
        candidate = self.runs[run_id]["candidate"]
        revision = self.revisions.get(candidate, self.default_revision)
        return {
            "experiment_id": experiment_id,
            "run_id": run_id,
            "revision": revision,
            "status": "completed",
            "error": None,
            "options": {},
            "steps": [],
        }

    def analyze(
        self,
        experiment_id,
        run_id,
        *,
        revision,
        steps,
        analysis_parameters=None,
        request_id=None,
    ):
        call = {
            "experiment_id": experiment_id,
            "run_id": run_id,
            "revision": revision,
            "steps": list(steps),
            "analysis_parameters": analysis_parameters,
            "request_id": request_id,
        }
        self.analyze_calls.append(call)
        if self.analyze_error is not None:
            raise self.analyze_error
        if self.malformed_analyze:
            return {}
        self._analysis_index += 1
        analysis_job_id = f"analysis-job-{self._analysis_index}"
        candidate = self.runs[run_id]["candidate"]
        self.jobs[analysis_job_id] = {
            "kind": "analysis",
            "candidate": candidate,
            "run_id": run_id,
            "request_id": request_id,
        }
        return {"job_id": analysis_job_id, "run_id": run_id, "status": "queued"}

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


class GuardedFakeClient(FakeIterationClient):
    def __init__(self, schema=REMOVE):
        super().__init__(schema)
        self.guarded_calls = []

    def _guarded(self, action, job_id, cleanup_timeout, report):
        self.guarded_calls.append(job_id)
        try:
            return action()
        except WaitTimeout:
            report["interrupted"] = "timeout"
            return self.cancel_and_wait(job_id, cleanup_timeout)


def _defaults(**overrides):
    params = {
        "allowed_experiments": [EXPERIMENT],
        "bounds": [ParamBound(PARAMETER, minimum=0, maximum=20)],
        "overrides": {},
        "steps": ["A01", "A02"],
        "analysis_steps": ["B01", "B02"],
        "request_id": "req",
        "parameter": PARAMETER,
        "candidates": [10, 12, 14, 16],
        "metric": METRIC,
        "unit": UNIT,
        "target_min": 12,
        "target_max": 12,
        "direction": "increasing",
        "max_rounds": 4,
        "timeout": 30.0,
        "cleanup_timeout": 5.0,
    }
    params.update(overrides)
    return params


def run_iter(client, **overrides):
    experiment_id = overrides.pop("experiment_id", EXPERIMENT)
    return iterate(client, experiment_id, **_defaults(**overrides))


def test_increasing_search_hits_target_and_uses_expected_protocol():
    client = FakeIterationClient()
    values = {0: 0, 4: 4, 8: 8, 12: 12, 16: 16, 20: 20}
    client.results_outcomes = {key: make_result(value) for key, value in values.items()}
    report = run_iter(
        client,
        candidates=[0, 4, 8, 12, 16, 20],
        target_min=11,
        target_max=13,
        max_rounds=6,
    )
    assert report["status"] == "target_reached"
    assert "命中目标区间" in report["stop_reason"]
    assert [entry["parameter"] for entry in report["rounds"]] == [8, 16, 12]
    assert all(entry["value"] == entry["parameter"] for entry in report["rounds"])
    assert [entry["job_id"] for entry in report["rounds"]] == [
        "session-job-1",
        "session-job-2",
        "session-job-3",
    ]
    assert [entry["run_id"] for entry in report["rounds"]] == ["run-1", "run-2", "run-3"]
    assert [entry["analysis_job_id"] for entry in report["rounds"]] == [
        "analysis-job-1",
        "analysis-job-2",
        "analysis-job-3",
    ]
    assert client.get_calls == [f"/api/experiments/{EXPERIMENT}/schema"]
    assert len(client.find_jobs_calls) == 6
    assert [call["request_id"] for call in client.find_jobs_calls] == [
        "req:1:session",
        "req:1:analysis",
        "req:2:session",
        "req:2:analysis",
        "req:3:session",
        "req:3:analysis",
    ]
    assert all(call["limit"] == 1 for call in client.find_jobs_calls)
    assert [call["request_id"] for call in client.submit_calls] == [
        "req:1:session",
        "req:2:session",
        "req:3:session",
    ]
    assert [call["overrides"][PARAMETER] for call in client.submit_calls] == [8, 16, 12]
    assert all(call["dry_run"] is False for call in client.submit_calls)
    assert all(call["allowed_experiments"] == [EXPERIMENT] for call in client.submit_calls)
    assert all(call["steps"] == ["A01", "A02"] for call in client.submit_calls)
    assert [call["request_id"] for call in client.analyze_calls] == [
        "req:1:analysis",
        "req:2:analysis",
        "req:3:analysis",
    ]
    assert all(call["steps"] == ["B01", "B02"] for call in client.analyze_calls)
    assert [call["metrics"] for call in client.results_calls] == [
        [METRIC],
        [METRIC],
        [METRIC],
    ]
    assert [call["timeout"] for call in client.wait_calls] == [30.0] * 6
    assert client.cancel_calls == []
    entry = report["rounds"][-1]
    assert entry["stop_reason"] == report["stop_reason"]
    assert entry["unit"] == UNIT
    assert set(entry) == {
        "round",
        "parameter",
        "job_id",
        "run_id",
        "analysis_job_id",
        "value",
        "unit",
        "session_request_id",
        "analysis_request_id",
        "stop_reason",
    }


def test_decreasing_search_hits_target():
    client = FakeIterationClient()
    values = {0: 20, 4: 16, 8: 12, 12: 8, 16: 4, 20: 0}
    client.results_outcomes = {key: make_result(value) for key, value in values.items()}
    report = run_iter(
        client,
        candidates=[0, 4, 8, 12, 16, 20],
        direction="decreasing",
        target_min=3,
        target_max=5,
        max_rounds=6,
    )
    assert report["status"] == "target_reached"
    assert [entry["parameter"] for entry in report["rounds"]] == [8, 16]
    assert [entry["value"] for entry in report["rounds"]] == [12, 4]


def test_decreasing_search_shrinks_both_sides_and_exhausts_candidates():
    client = FakeIterationClient()
    values = {0: 20, 4: 16, 8: 12}
    client.results_outcomes = {key: make_result(value) for key, value in values.items()}
    report = run_iter(
        client,
        candidates=[0, 4, 8],
        direction="decreasing",
        target_min=18,
        target_max=18,
        max_rounds=5,
    )
    # 4→16 低于目标，decreasing 下向更低候选收缩到 0；0→20 高于目标后又回到高侧，已无候选。
    assert [entry["parameter"] for entry in report["rounds"]] == [4, 0]
    assert report["status"] == "candidates_exhausted"
    assert "候选耗尽" in report["stop_reason"]
    assert client.submit_calls[-1]["overrides"][PARAMETER] == 0


def test_budget_exhausted_stops_without_repeating_candidates():
    client = FakeIterationClient()
    client.results_outcomes = {
        candidate: make_result(float(candidate)) for candidate in [0, 4, 8, 12, 16, 20]
    }
    report = run_iter(
        client,
        candidates=[0, 4, 8, 12, 16, 20],
        target_min=100,
        target_max=200,
        max_rounds=2,
    )
    assert report["status"] == "budget_exhausted"
    assert "轮数预算耗尽" in report["stop_reason"]
    assert [entry["parameter"] for entry in report["rounds"]] == [8, 16]
    assert len({entry["parameter"] for entry in report["rounds"]}) == 2
    assert len(client.submit_calls) == 2
    assert len(client.results_calls) == 2


def test_candidates_exhausted_stops():
    client = FakeIterationClient()
    client.results_outcomes = {0: make_result(0), 4: make_result(4)}
    report = run_iter(
        client,
        candidates=[0, 4],
        target_min=100,
        target_max=200,
        max_rounds=9,
    )
    assert report["status"] == "candidates_exhausted"
    assert [entry["parameter"] for entry in report["rounds"]] == [0, 4]
    assert len(client.submit_calls) == 2


def test_target_boundaries_are_inclusive():
    client = FakeIterationClient()
    client.results_outcomes = {12: make_result(12)}
    report = run_iter(client, candidates=[10, 12, 14], target_min=12, target_max=12)
    assert report["status"] == "target_reached"
    assert len(report["rounds"]) == 1


def test_explicit_overrides_and_authorized_bounds_preserved():
    client = FakeIterationClient(
        make_schema(
            fields=[
                make_schema()["fields"][0],
                {
                    "name": "OTHER",
                    "type": "number",
                    "minimum": 0,
                    "maximum": 50,
                    "read_only": False,
                },
            ]
        )
    )
    client.results_outcomes = {12: make_result(12)}
    report = run_iter(
        client,
        bounds=[
            ParamBound(PARAMETER, minimum=0, maximum=20),
            ParamBound("OTHER", minimum=0, maximum=50),
        ],
        overrides={"OTHER": 5},
    )
    assert report["status"] == "target_reached"
    overrides = client.submit_calls[0]["overrides"]
    assert overrides == {PARAMETER: 12, "OTHER": 5}
    assert [bound.name for bound in client.submit_calls[0]["bounds"]] == [PARAMETER, "OTHER"]


def test_analysis_uses_state_revision_explicit_steps_and_declares_revision():
    client = FakeIterationClient()
    client.default_revision = 7
    client.results_outcomes = {12: make_result(12)}
    report = run_iter(client)
    assert report["status"] == "target_reached"
    assert client.analysis_state_calls == [
        {"experiment_id": EXPERIMENT, "run_id": "run-1"}
    ]
    assert client.analyze_calls == [
        {
            "experiment_id": EXPERIMENT,
            "run_id": "run-1",
            "revision": 7,
            "steps": ["B01", "B02"],
            "analysis_parameters": None,
            "request_id": "req:1:analysis",
        }
    ]


@pytest.mark.parametrize(
    "quality_change, expected",
    [
        (
            {"criteria": None, "native": {}},
            "质量未知",
        ),
        (
            {"criteria": None, "native": {"phase_referral.quality": "ok"}},
            "质量未知",
        ),
        (
            {"criteria": False, "native": {"success": True}},
            "质量显式失败",
        ),
        (
            {"criteria": True, "native": {"quality_passed": False}},
            "显式负面",
        ),
        (
            {"criteria": True, "native": {"success": False}},
            "显式负面",
        ),
        (
            {"criteria": True, "native": {"phase_referral.quality": "failed"}},
            "显式负面",
        ),
    ],
)
def test_quality_unknown_or_explicit_negative_stops_iteration(quality_change, expected):
    client = FakeIterationClient()
    client.results_outcomes = {12: make_result(12.0, **quality_change)}
    report = run_iter(
        client,
        candidates=[10, 12, 14, 16],
        target_min=0,
        target_max=100,
        max_rounds=4,
    )
    assert report["status"] == "stopped"
    assert expected in report["stop_reason"]
    assert len(report["rounds"]) == 1
    assert report["rounds"][0]["value"] == 12.0
    assert report["rounds"][0]["stop_reason"] == report["stop_reason"]
    assert len(client.submit_calls) == 1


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
    client = FakeIterationClient()
    client.results_outcomes = {12: make_result(12.0, criteria=None, native=native)}
    report = run_iter(client, target_min=12, target_max=12)
    assert report["status"] == "target_reached"
    assert len(report["rounds"]) == 1


def test_criteria_pass_true_without_native_quality_accepts_metric():
    client = FakeIterationClient()
    client.results_outcomes = {12: make_result(12.0, criteria=True, native={})}
    report = run_iter(client, target_min=12, target_max=12)
    assert report["status"] == "target_reached"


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
    client = FakeIterationClient()
    client.results_outcomes = {12: payload}
    report = run_iter(client, candidates=[10, 12, 14], target_min=12, target_max=12)
    assert report["status"] == "stopped"
    assert expected in report["stop_reason"]
    assert report["rounds"][0]["value"] is None
    assert len(client.results_calls) == 1
    assert len(client.submit_calls) == 1


@pytest.mark.parametrize("value", [math.nan, math.inf, -math.inf, True, "12", None])
def test_nonfinite_or_non_numeric_metric_value_stops(value):
    client = FakeIterationClient()
    client.results_outcomes = {12: make_result(value)}
    report = run_iter(client, candidates=[10, 12, 14], target_min=0, target_max=100)
    assert report["status"] == "stopped"
    assert "非有限" in report["stop_reason"]
    assert report["rounds"][0]["value"] is None
    assert len(client.submit_calls) == 1


def test_metric_unit_mismatch_stops_before_target_check():
    client = FakeIterationClient()
    client.results_outcomes = {12: make_result(12.0, unit="V")}
    report = run_iter(client, candidates=[10, 12, 14], target_min=12, target_max=12)
    assert report["status"] == "stopped"
    assert "单位不符" in report["stop_reason"]
    assert "Hz/mA" in report["stop_reason"] and "V" in report["stop_reason"]
    assert report["rounds"][0]["value"] is None


# ---------------------------------------------------------------------------
# 输入、授权与 schema 校验
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "overrides, fragment",
    [
        ({"allowed_experiments": []}, "allowed_experiments"),
        ({"allowed_experiments": ["other"]}, "授权"),
        ({"allowed_experiments": "coil-constant-calibration"}, "allowed_experiments"),
        ({"allowed_experiments": [1]}, "allowed_experiments"),
        ({"direction": "up"}, "direction"),
        ({"direction": ""}, "direction"),
        ({"direction": "Increasing"}, "direction"),
        ({"metric": "bad..path"}, "metric"),
        ({"metric": "NOT_REGISTERED"}, "未登记"),
        ({"unit": "V"}, "单位不符"),
        ({"unit": ""}, "unit"),
        ({"target_min": 2, "target_max": 1}, "target_min"),
        ({"target_min": math.nan}, "target_min"),
        ({"target_max": math.inf}, "target_max"),
        ({"target_min": True}, "target_min"),
        ({"candidates": []}, "candidates"),
        ({"candidates": [10, 10]}, "升序"),
        ({"candidates": [12, 10]}, "升序"),
        ({"candidates": [10, True]}, "candidates"),
        ({"candidates": [10, math.nan]}, "candidates"),
        ({"candidates": [10, math.inf]}, "candidates"),
        ({"candidates": "10,12"}, "candidates"),
        ({"parameter": ""}, "parameter"),
        ({"parameter": "NOT_IN_BOUNDS"}, "授权"),
        ({"bounds": "AMPLIFIER_GAIN_DB=0:20"}, "bounds"),
        (
            {"bounds": [ParamBound(PARAMETER, minimum=0, maximum=20)] * 2},
            "重复",
        ),
        ({"overrides": {PARAMETER: 12}}, "重复覆盖"),
        ({"overrides": {"UNAUTHORIZED": 1}}, "授权"),
        ({"overrides": "bad"}, "overrides"),
        ({"candidates": [10, 30]}, "授权"),  # 候选超出显式 bounds 0:20
        ({"steps": []}, "steps"),
        ({"steps": ["A01", "A01"]}, "steps"),
        ({"steps": ["A01", ""]}, "steps"),
        ({"steps": "A01,A02"}, "steps"),
        ({"analysis_steps": []}, "analysis_steps"),
        ({"analysis_steps": ["B01", "B01"]}, "analysis_steps"),
        ({"analysis_steps": "B01,B02"}, "analysis_steps"),
        ({"request_id": ""}, "request_id"),
        ({"request_id": "bad id"}, "request_id"),
        ({"request_id": "é"}, "request_id"),
        ({"request_id": "A" * 128}, "request_id"),
        ({"max_rounds": 0}, "max_rounds"),
        ({"max_rounds": -1}, "max_rounds"),
        ({"max_rounds": True}, "max_rounds"),
        ({"max_rounds": 1.5}, "max_rounds"),
        ({"timeout": 0}, "timeout"),
        ({"timeout": -1}, "timeout"),
        ({"timeout": math.nan}, "timeout"),
        ({"timeout": math.inf}, "timeout"),
        ({"timeout": True}, "timeout"),
        ({"cleanup_timeout": 0}, "cleanup_timeout"),
        ({"cleanup_timeout": math.inf}, "cleanup_timeout"),
        ({"cleanup_timeout": False}, "cleanup_timeout"),
    ],
)
def test_invalid_inputs_rejected_before_any_client_call(overrides, fragment):
    client = FakeIterationClient()
    with pytest.raises(LabClientError) as raised:
        run_iter(client, **overrides)
    assert fragment in str(raised.value)
    assert client.get_calls == []
    assert client.find_jobs_calls == []
    assert client.submit_calls == []
    assert client.analyze_calls == []
    assert client.results_calls == []


def test_bounds_choices_and_request_id_derived_length_validated_before_http():
    client = FakeIterationClient()
    with pytest.raises(LabClientError):
        run_iter(
            client,
            bounds=[ParamBound(PARAMETER, choices=(10, 12))],
            candidates=[10, 14],
        )
    assert client.get_calls == []

    client = FakeIterationClient()
    # 基础 request_id 合法但派生键超过 128 字符，必须预先拒绝。
    with pytest.raises(LabClientError):
        run_iter(client, request_id="A" * 120, candidates=[10, 12, 14])
    assert client.get_calls == []

    # 基础键 118 字符时第 1 轮键正好 128 合法；119 字符则派生键超长，预先拒绝。
    client = FakeIterationClient()
    with pytest.raises(LabClientError):
        run_iter(client, request_id="A" * 119, candidates=[10, 12, 14], max_rounds=10)
    assert client.get_calls == []


@pytest.mark.parametrize(
    "schema",
    [
        None,
        {},
        {"fields": []},
        {"fields": [{"name": "OTHER", "type": "number"}]},
        make_schema({"read_only": True}),
        make_schema({"type": "string"}),
        make_schema({"type": REMOVE}),
        make_schema({"minimum": 15, "maximum": 20}),  # 候选中 12 小于下限
        make_schema({"minimum": 0, "maximum": 5}),  # 候选中 12 大于上限
        make_schema({"minimum": 20, "maximum": 0}),
        make_schema({"minimum": "0"}),
        make_schema({"read_only": "false"}),
        make_schema({"options": [{"value": 10}, {"value": 14}]}),
        make_schema({"options": "bad"}),
        make_schema({"options": [{"label": "no value"}]}),
        make_schema(fields=[{"name": PARAMETER, "type": "number"}] * 2),
        make_schema(fields=["not-object"]),
    ],
)
def test_schema_validation_rejects_before_any_write(schema):
    client = FakeIterationClient(schema=schema)
    with pytest.raises(LabClientError):
        run_iter(client)
    assert client.get_calls == [f"/api/experiments/{EXPERIMENT}/schema"]
    assert client.find_jobs_calls == []
    assert client.submit_calls == []
    assert client.analyze_calls == []


def test_schema_accepts_numeric_bounds_and_declared_options():
    client = FakeIterationClient(
        make_schema({"options": [{"value": 10}, {"value": 12}, {"value": 14}]})
    )
    client.results_outcomes = {12: make_result(12)}
    report = run_iter(client, candidates=[10, 12, 14])
    assert report["status"] == "target_reached"

    client = FakeIterationClient(make_schema({"minimum": 0, "maximum": 20, "read_only": False}))
    client.results_outcomes = {12: make_result(12)}
    assert run_iter(client)["status"] == "target_reached"


# ---------------------------------------------------------------------------
# 同键已有任务：停止、不接管、不取消、不重发
# ---------------------------------------------------------------------------


def test_existing_session_job_stops_and_reports_recovery_ids():
    client = FakeIterationClient()
    client.existing_jobs = {
        "req:1:session": [{"id": "old-session-job", "status": "running"}],
    }
    report = run_iter(client)
    assert report["status"] == "stopped"
    assert "old-session-job" in report["stop_reason"]
    assert "req:1:session" in report["stop_reason"]
    assert "req" in report["stop_reason"]
    entry = report["rounds"][0]
    assert entry["job_id"] == "old-session-job"
    assert entry["analysis_job_id"] is None
    assert entry["stop_reason"] == report["stop_reason"]
    assert [call["request_id"] for call in client.find_jobs_calls] == [
        "req:1:session",
        "req:1:analysis",
    ]
    assert client.submit_calls == []
    assert client.wait_calls == []
    assert client.analysis_state_calls == []
    assert client.analyze_calls == []
    assert client.results_calls == []
    assert client.cancel_calls == []


def test_existing_analysis_job_stops_without_touching_it():
    client = FakeIterationClient()
    client.existing_jobs = {
        "req:1:analysis": [{"id": "old-analysis-job", "status": "failed"}],
    }
    report = run_iter(client)
    assert report["status"] == "stopped"
    assert "old-analysis-job" in report["stop_reason"]
    assert "req:1:analysis" in report["stop_reason"]
    assert report["rounds"][0]["analysis_job_id"] == "old-analysis-job"
    assert report["rounds"][0]["job_id"] is None
    assert client.submit_calls == []
    assert client.analyze_calls == []
    assert client.cancel_calls == []
    assert client.wait_calls == []


def test_existing_job_in_later_round_stops_without_resuming_or_cancelling():
    client = FakeIterationClient()
    client.results_outcomes = {
        candidate: make_result(float(candidate)) for candidate in [10, 12, 14, 16]
    }

    def hook(request_id):
        if request_id == "req:2:analysis":
            return [{"id": "old-analysis-2", "status": "running"}]
        return None

    client.find_jobs_hook = hook
    report = run_iter(
        client,
        candidates=[10, 12, 14, 16],
        target_min=16,
        target_max=16,
        max_rounds=4,
    )
    # 第一轮测 12（低于 16），第二轮启动前发现 analysis 键已有任务即停止。
    assert [entry["parameter"] for entry in report["rounds"]] == [12, 14]
    assert report["status"] == "stopped"
    assert "old-analysis-2" in report["stop_reason"]
    assert "req:2:analysis" in report["stop_reason"]
    assert report["rounds"][-1]["stop_reason"] == report["stop_reason"]
    assert len(client.submit_calls) == 1
    assert len(client.analyze_calls) == 1
    assert len(client.results_calls) == 1
    assert client.cancel_calls == []
    assert [call["request_id"] for call in client.find_jobs_calls[-2:]] == [
        "req:2:session",
        "req:2:analysis",
    ]


def test_find_jobs_failure_stops_before_submit_with_request_ids():
    client = FakeIterationClient()
    client.find_jobs_error = LabClientError("旧服务不支持任务筛选查询")
    with pytest.raises(LabClientError) as raised:
        run_iter(client)
    message = str(raised.value)
    assert "旧服务" in message
    assert "req" in message
    assert "req:1:session" in message
    assert "req:1:analysis" in message
    assert client.submit_calls == []
    assert client.analyze_calls == []


# ---------------------------------------------------------------------------
# 未知提交响应、失败、失联与取消收尾
# ---------------------------------------------------------------------------


def test_unknown_submit_response_stops_without_retry_or_wait():
    client = FakeIterationClient()
    client.submit_error = LabClientError("后台提交结果未知：连接中断")
    with pytest.raises(LabClientError) as raised:
        run_iter(client)
    message = str(raised.value)
    assert "后台提交结果未知" in message
    assert "request_id=req" in message
    assert "session_request_id=req:1:session" in message
    assert client.submit_calls and len(client.submit_calls) == 1
    assert client.wait_calls == []
    assert client.analysis_state_calls == []
    assert client.analyze_calls == []
    assert client.results_calls == []
    assert client.cancel_calls == []


def test_malformed_submit_response_stops_without_retry():
    client = FakeIterationClient()
    client.malformed_submit = True
    with pytest.raises(LabClientError) as raised:
        run_iter(client)
    assert "提交响应无法确认" in str(raised.value)
    assert "req:1:session" in str(raised.value)
    assert len(client.submit_calls) == 1
    assert client.wait_calls == []
    assert client.analyze_calls == []


def test_analysis_state_failure_stops_with_job_and_run_context():
    client = FakeIterationClient()
    client.analysis_state_error = LabClientError("分析状态 409 run_busy")
    with pytest.raises(LabClientError) as raised:
        run_iter(client)
    message = str(raised.value)
    assert "run_busy" in message
    assert "job_id=session-job-1" in message
    assert "run_id=run-1" in message
    assert "req:1:session" in message
    assert len(client.submit_calls) == 1
    assert client.analyze_calls == []
    assert client.cancel_calls == []


def test_invalid_analysis_revision_stops_before_analyze():
    for revision in (-1, True, 1.5, "0", None):
        client = FakeIterationClient()
        client.default_revision = revision
        with pytest.raises(LabClientError) as raised:
            run_iter(client)
        assert "revision" in str(raised.value)
        assert "run_id=run-1" in str(raised.value)
        assert client.analyze_calls == []
        assert client.results_calls == []


def test_unknown_analyze_response_stops_without_wait_or_retry():
    client = FakeIterationClient()
    client.malformed_analyze = True
    with pytest.raises(LabClientError) as raised:
        run_iter(client)
    message = str(raised.value)
    assert "分析提交响应无法确认" in message
    assert "run_id=run-1" in message
    assert "analysis_request_id=req:1:analysis" in message
    assert len(client.analyze_calls) == 1
    # 只等待过采集任务，未等待分析任务
    assert [call["kind"] for call in client.wait_calls] == ["session"]
    assert client.results_calls == []


def test_analyze_error_stops_with_request_context():
    client = FakeIterationClient()
    client.analyze_error = LabClientError("分析提交 409 analysis_running")
    with pytest.raises(LabClientError) as raised:
        run_iter(client)
    message = str(raised.value)
    assert "analysis_running" in message
    assert "req:1:analysis" in message
    assert "job_id=session-job-1" in message
    assert len(client.analyze_calls) == 1
    assert client.results_calls == []
    assert [call["kind"] for call in client.wait_calls] == ["session"]


def test_results_error_stops_with_all_ids_and_no_retry():
    client = FakeIterationClient()
    client.results_error = LabClientError("结果接口断线")
    with pytest.raises(LabClientError) as raised:
        run_iter(client)
    message = str(raised.value)
    assert "结果接口断线" in message
    assert "job_id=session-job-1" in message
    assert "run_id=run-1" in message
    assert "analysis_job_id=analysis-job-1" in message
    assert "req:1:session" in message and "req:1:analysis" in message
    assert len(client.results_calls) == 1
    assert len(client.submit_calls) == 1
    assert len(client.analyze_calls) == 1


@pytest.mark.parametrize("error", [WaitTimeout("等待超时"), OSError("连接中断"), RuntimeError("读取失败")])
def test_session_wait_interruption_cancels_only_own_job_and_stops(error):
    client = FakeIterationClient()
    client.wait_error = error
    client.wait_error_kind = "session"
    report = run_iter(client)
    assert report["status"] == "stopped"
    assert "采集等待中断" in report["stop_reason"]
    assert "status=cancelled" in report["stop_reason"]
    assert client.cancel_calls == [
        {"job_id": "session-job-1", "cleanup_timeout": 5.0}
    ]
    assert client.analysis_state_calls == []
    assert client.analyze_calls == []
    assert client.results_calls == []
    assert len(client.submit_calls) == 1
    assert report["rounds"][0]["job_id"] == "session-job-1"


def test_analysis_wait_timeout_cancels_analysis_job_and_stops_without_results():
    client = GuardedFakeClient()
    client.wait_error = WaitTimeout("等待超时")
    client.wait_error_kind = "analysis"
    report = run_iter(client)
    assert report["status"] == "stopped"
    assert "分析等待中断" in report["stop_reason"]
    assert client.guarded_calls == ["session-job-1", "analysis-job-1"]
    assert client.cancel_calls == [
        {"job_id": "analysis-job-1", "cleanup_timeout": 5.0}
    ]
    assert client.results_calls == []
    assert report["rounds"][0]["analysis_job_id"] == "analysis-job-1"


def test_cleanup_unconfirmed_raises_with_request_ids_and_stops():
    client = FakeIterationClient()
    client.wait_error = WaitTimeout("等待超时")
    client.wait_error_kind = "session"
    client.cancel_error = CleanupUnconfirmed("安全收尾未确认")
    with pytest.raises(CleanupUnconfirmed) as raised:
        run_iter(client)
    message = str(raised.value)
    assert "安全收尾未确认" in message
    assert "request_id=req" in message
    assert "session_request_id=req:1:session" in message
    assert "job_id=session-job-1" in message
    assert client.cancel_calls == [
        {"job_id": "session-job-1", "cleanup_timeout": 5.0}
    ]
    assert client.analyze_calls == []
    assert client.results_calls == []


def test_cancel_failure_after_interruption_maps_to_cleanup_unconfirmed():
    client = FakeIterationClient()
    client.wait_error = OSError("连接中断")
    client.wait_error_kind = "session"
    client.cancel_error = RuntimeError("取消失败")
    with pytest.raises(CleanupUnconfirmed) as raised:
        run_iter(client)
    message = str(raised.value)
    assert "取消失败" in message
    assert "安全收尾未确认" in message
    assert "job_id=session-job-1" in message
    assert "req:1:session" in message


# ---------------------------------------------------------------------------
# 采集/分析终态与安全条件
# ---------------------------------------------------------------------------


def test_session_job_not_completed_stops_before_analysis():
    client = FakeIterationClient()
    client.session_status[12] = "failed"
    report = run_iter(client)
    assert report["status"] == "stopped"
    assert "采集任务未完成" in report["stop_reason"]
    assert "failed" in report["stop_reason"]
    assert client.analysis_state_calls == []
    assert client.analyze_calls == []
    assert client.results_calls == []


@pytest.mark.parametrize(
    "result_override, expected",
    [
        ({"status": "waiting"}, "会话未确认结束"),
        ({"error": "步骤失败"}, "会话报告错误"),
        ({"run_id": None}, "run_id 不合法"),
        ({"run_id": "bad/run"}, "run_id 不合法"),
        ({"run_id": 123}, "run_id 不合法"),
    ],
)
def test_invalid_session_result_stops_without_analysis(result_override, expected):
    client = FakeIterationClient()
    client.session_results[12] = result_override
    report = run_iter(client)
    assert report["status"] == "stopped"
    assert expected in report["stop_reason"]
    assert report["rounds"][0]["job_id"] == "session-job-1"
    assert report["rounds"][0]["run_id"] is None
    assert client.analysis_state_calls == []
    assert client.analyze_calls == []
    assert client.results_calls == []


@pytest.mark.parametrize(
    "safety",
    [
        REMOVE,
        None,
        False,
        {},
        {"completed": False},
        {"completed": 1},
        {"completed": "true"},
    ],
)
def test_unconfirmed_session_safety_shutdown_raises_cleanup_unconfirmed(safety):
    client = FakeIterationClient()
    override = {"safety_shutdown": safety} if safety is not REMOVE else {"safety_shutdown": REMOVE}
    client.session_results[12] = override
    with pytest.raises(CleanupUnconfirmed) as raised:
        run_iter(client)
    message = str(raised.value)
    assert "安全收尾未确认" in message
    assert "job_id=session-job-1" in message
    assert "run_id=run-1" in message
    assert "request_id=req" in message
    assert client.analysis_state_calls == []
    assert client.analyze_calls == []
    assert client.results_calls == []


@pytest.mark.parametrize("analysis_status", ["failed", "cancelled"])
def test_analysis_job_not_completed_stops_without_results(analysis_status):
    client = FakeIterationClient()
    client.analysis_status[12] = analysis_status
    report = run_iter(client)
    assert report["status"] == "stopped"
    assert "分析任务未完成" in report["stop_reason"]
    assert analysis_status in report["stop_reason"]
    assert report["rounds"][0]["value"] is None
    assert report["rounds"][0]["analysis_job_id"] == "analysis-job-1"
    assert client.results_calls == []


def test_module_exports_iterate_and_imports_without_client_side_effects():
    assert lab_iteration.__all__ == ["iterate", "suggest"]
    assert callable(iterate)


def test_iteration_uses_client_guarded_when_available():
    client = GuardedFakeClient()
    client.wait_error = WaitTimeout("等待超时")
    client.wait_error_kind = "session"
    report = run_iter(client)
    assert report["status"] == "stopped"
    assert client.guarded_calls == ["session-job-1"]
    assert client.cancel_calls == [
        {"job_id": "session-job-1", "cleanup_timeout": 5.0}
    ]
    assert client.analyze_calls == []

def _search_args():
    return [EXPERIMENT, "--parameter", PARAMETER, "--candidate", "10", "--candidate", "12",
            "--candidate", "14", "--metric", METRIC, "--unit", UNIT, "--target-min", "14",
            "--target-max", "15", "--direction", "increasing", "--max-rounds", "2", "--request-id", "s"]


def test_cli_suggest_follows_same_path_without_writes():
    from tools.lab_client import execute

    client = FakeIterationClient()
    code, plan = execute(["suggest", *_search_args()], client)
    assert code == 0 and plan["overrides"] == {PARAMETER: 12}
    client.runs["first"] = {"candidate": 12}
    history = ["--run-id", "first"]
    _, plan = execute(["suggest", *_search_args(), *history], client)
    assert plan["overrides"] == {PARAMETER: 14} and plan["session_request_id"] == "s:2:session"
    client.runs["last"] = {"candidate": 14}
    _, plan = execute(["suggest", *_search_args(), *history, "--run-id", "last"], client)
    assert plan["status"] == "target_reached" and "overrides" not in plan
    _, plan = execute(["suggest", *_search_args(), "--run-id", "last"], client)
    assert plan["status"] == "stopped" and "overrides" not in plan
    assert not client.submit_calls and not client.analyze_calls and not client.cancel_calls


def test_cli_iterate_explicit_authorization_and_stop_codes():
    from tools.lab_client import execute

    args = ["iterate", *_search_args(), "--allow", EXPERIMENT, "--allow-param", PARAMETER + "=10:14",
            "--steps", "A01", "--analysis-steps", "B01"]
    client = FakeIterationClient()
    code, report = execute(args, client)
    assert code == 0 and [entry["parameter"] for entry in report["rounds"]] == [12, 14]
    client = FakeIterationClient()
    client.results_outcomes[12] = make_result(12, criteria=None)
    code, report = execute(args, client)
    assert code == 1 and report["status"] == "stopped" and len(client.submit_calls) == 1


@pytest.mark.parametrize("key", ["metrics_status", "completion_status", "analysis_status"])
def test_missing_status_stops_before_another_round(key):
    client = FakeIterationClient()
    data = make_result(10)
    del data[key]
    client.results_outcomes[12] = data
    assert run_iter(client)["status"] == "stopped"
    assert len(client.submit_calls) == 1


def test_direction_contradiction_stops_before_another_submission():
    client = FakeIterationClient()
    client.results_outcomes = {12: make_result(7), 14: make_result(6)}
    report = run_iter(client)
    assert report["status"] == "stopped" and "单调方向" in report["stop_reason"]
    assert len(client.submit_calls) == 2

@pytest.mark.parametrize("name,value", [("metrics_status", "stale"), ("native_quality", {"phase_referral.quality": "advisory"})])
def test_conflicting_evidence_never_advances(name, value):
    client = FakeIterationClient()
    data = make_result(8)
    data[name] = value
    client.results_outcomes[12] = data
    assert run_iter(client)["status"] == "stopped"
    assert len(client.submit_calls) == 1


def test_session_missing_result_requires_cleanup_confirmation():
    client = FakeIterationClient()
    client.session_results[12] = None
    with pytest.raises(CleanupUnconfirmed):
        run_iter(client)
    assert not client.analyze_calls


def test_real_client_two_rounds_through_mock_transport():
    """合成单调响应只用来验证调用协议，不对实验物理关系作假设。"""
    import json
    import httpx
    from tools.lab_client import execute

    jobs, runs, keys = {}, {}, []
    base = f"/api/experiments/{EXPERIMENT}"

    def handle(request):
        path = request.url.path
        if request.method == "POST":
            body = json.loads(request.content)
            if path == base + "/preflight":
                return httpx.Response(200, json={"ok": True})
            key = body["request_id"]
            assert key not in keys
            keys.append(key)
            job_id = f"job{len(keys)}"
            if path == base + "/sessions":
                run = f"run{len(runs) + 1}"
                runs[run] = body["parameters"][PARAMETER]
                result = dict(status="closed", run_id=run, error=None, safety_shutdown={"completed": True})
                jobs[job_id] = dict(id=job_id, status="completed", result=result)
                return httpx.Response(200, json=dict(job_id=job_id, session_id="s-" + run))
            assert path.endswith("/analysis") and body["revision"] == 0
            jobs[job_id] = dict(id=job_id, status="completed")
            return httpx.Response(200, json=jobs[job_id])
        if path == "/api/jobs":
            return httpx.Response(200, json=[], headers={"X-Lab-Job-Query": "1"})
        if path.startswith("/api/jobs/"):
            return httpx.Response(200, json=jobs[path.split("/")[-1]])
        if "/runs/" in path:
            run = path.split("/")[-2]
            if path.endswith("/summary"):
                return httpx.Response(200, json=dict(run_id=run, parameters={PARAMETER: runs[run]},
                                      completion_status="completed", analysis_status="completed"))
            return httpx.Response(200, json=dict(run_id=run, revision=0, options={}, fingerprint={},
                                  steps={"B01": dict(status="completed", error="", artifacts=[])},
                                  summary={"status": "completed", "success": True, METRIC: runs[run]}))
        return httpx.Response(200, json={
            "/api/health": {"runtime_mode": "lab"},
            base: {"data_type": "demo"},
            base + "/schema": make_schema(),
            base + "/workflow": {"acquisition": [{"id": "A01"}], "finish_step_id": "A02"},
        }[path])

    with httpx.Client(transport=httpx.MockTransport(handle), base_url="http://fake") as http:
        lab = LabClient(http)
        code, report = execute(["iterate", *_search_args(), "--allow", EXPERIMENT, "--allow-param",
                                PARAMETER + "=10:14", "--steps", "A01", "--analysis-steps", "B01"], lab)
        assert code == 0 and report["status"] == "target_reached"
        assert keys == ["s:1:session", "s:1:analysis", "s:2:session", "s:2:analysis"]
        assert list(runs.values()) == [12, 14]
        _, replay = execute(["suggest", *_search_args(), "--run-id", "run1", "--run-id", "run2"], lab)
        assert replay["status"] == report["status"] and len(keys) == 4


def test_fractional_candidate_rejected_for_integer_parameter():
    client = FakeIterationClient(make_schema({"type": "integer"}))
    with pytest.raises(LabClientError, match="整数"):
        run_iter(client, candidates=[10, 12.5, 14])
    assert not client.submit_calls and not client.find_jobs_calls


def test_analysis_poll_omits_large_result_and_session_keeps_receipt():
    client = FakeIterationClient()
    run_iter(client)
    assert [call["compact"] for call in client.wait_calls] == [False, True]
