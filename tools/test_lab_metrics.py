"""物理量映射、提取与历史参数投影的无硬件测试。"""
import json
import math

import httpx
import pytest

from tools import lab_client, lab_mcp_server, lab_metrics
from tools.lab_metrics import MetricSpec, describe_metrics, extract_metrics, project_extensions

STANDARD = "mx-standard-rf-phase-sensitivity"
SINE = "mx-sine-control-rf-phase-sensitivity"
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


STANDARD_SUMMARY = {
    "status": "completed",
    "circle_fit": {
        "center_x_v": -3.4892e-05,
        "center_y_v": 0.00023553,
        "radius_v": 0.0811964,
        "rms_residual_v": 0.00024616,
        "max_abs_residual_v": 0.00057044,
    },
    "diagram": {
        "tangent_median_v_per_rad": 0.0811938,
        "tangent_relative_spread": 0.0095223,
        "tangent_over_radius": 0.999968,
        "accepted_count": 24,
        "accepted_total": 24,
        "step_deg_median": 14.994,
    },
    "working_point": {
        "command_deg": 162.0,
        "coarse_phasor_angle_deg": 2.5356,
        "noise_phasor_angle_deg": -0.47427,
        "noise_slope_v_per_rad": 0.0811936,
        "first_point_drift_v": 0.00047078,
        "warmup_delta_v": 0.00083613,
    },
    "band_3_50_hz": {
        "theta_rad_per_sqrt_hz": 6.41748e-05,
        "y_over_slope_rad_per_sqrt_hz": 6.33451e-05,
        "projected_rad_per_sqrt_hz": 6.32417e-05,
        "theta_over_y_route_ratio": 1.0162,
        "mains_theta_rad_per_sqrt_hz": 9.9739e-05,
    },
    "segments": 4,
    "rate_sa_s": 53571.4286,
    "demod_dynamic": True,
    "measurement_route": "y_tangent_projection",
    "theta_diagnostic": {
        "available": True,
        "wrap_spread_rad": 0.0069633,
        "ratio_band": 1.0162,
        "lowpass_hz": 1200.0,
    },
    "transfer": {
        "configured_points": 37,
        "accepted_points": 37,
        "clean_points": 37,
        "bands_hz": [[3.0, 1000.0]],
        "h0_v_per_rad": 0.0773231,
        "fc_hz": 141.398,
        "h0_to_k0_ratio": 0.949441,
        "k0_closure": {"frequency_hz": 3.0, "normalized_gain": 1.00549, "passed": True},
        "lorentzian_available": True,
    },
    "phase_referral": {
        "available": True,
        "quality": "ok",
        "reasons": [],
        "median_urad_per_sqrt_hz": [215.723],
        "lorentzian_full_band": True,
    },
}

SINE_TANGENT_SUMMARY = {
    "status": "completed",
    "experiment_id": "mx-sine-control-rf-phase-sensitivity",
    "analysis_version": "sine-tangent-v1",
    "working_point": {
        "best_index": 32,
        "command_deg": 151.0,
        "coarse_command_deg": 150.0,
        "kx_v_per_rad": -3.1265,
        "ky_v_per_rad": -4.4483,
        "slope_v_per_rad": 5.4371,
        "residual_v": 0.0049845,
        "first_point_drift_v": 0.00086426,
        "center_drift_v": 0.00090166,
        "tangent_x": -0.57503,
        "tangent_y": -0.81813,
    },
    "measurement_route": "xy_tangent_projection",
    "quality_passed": True,
    "advisory_warnings": [],
    "referral_available": True,
    "segments": 8,
    "response_fc_hz": 130.0,
    "transfer_skipped": True,
    "response_model": "default_fc_lorentzian",
    "rate_sa_s": 53571.4286,
    "resolution_hz": 0.25,
    "segment_duration_s": 4.0,
    "band_3_50_hz": {
        "min_hz": 3.25,
        "max_hz": 50.0,
        "bins": 188,
        "output_v_sqrt_hz": 8.5412e-06,
        "static_urad_sqrt_hz": 1.5709,
        "model_urad_sqrt_hz": 1.6161,
    },
    "band_3_49_hz_open": {
        "min_hz": 3.25,
        "max_hz": 49.0,
        "bins": 184,
        "output_v_sqrt_hz": 1.2e-05,
        "static_urad_sqrt_hz": 1.5,
        "model_urad_sqrt_hz": 1.6,
    },
    "mains_50_hz": {
        "min_hz": 50.0,
        "max_hz": 50.0,
        "bins": 1,
        "output_v_sqrt_hz": 1.6e-03,
        "static_urad_sqrt_hz": 322.0,
        "model_urad_sqrt_hz": 345.0,
    },
}

COIL_SUMMARY = {
    "status": "completed",
    "scan_entry_count": 9,
    "total_curve_count": 9,
    "accepted_curve_count": 8,
    "success": True,
    "K_Hz_per_mA": 653.732,
    "K_B_nT_per_mA": 93.3903,
    "I0_ma": -2.03387,
    "rejection_reasons": [],
}


def test_describe_metrics_covers_three_first_batch_experiments():
    standard = {item["path"]: item for item in describe_metrics(STANDARD)}
    assert standard["circle_fit.radius_v"]["unit"] == "V"
    assert standard["band_3_50_hz.projected_rad_per_sqrt_hz"]["unit"] == "rad/√Hz"
    assert standard["transfer.h0_v_per_rad"]["unit"] == "V/rad"
    assert standard["transfer.fc_hz"]["unit"] == "Hz"
    assert all(item["unit_source"] for item in standard.values())
    assert "uncertainty_path" not in standard["circle_fit.radius_v"]

    sine = {item["path"]: item for item in describe_metrics(SINE)}
    assert sine["working_point.slope_v_per_rad"]["unit"] == "V/rad"
    assert sine["band_3_50_hz.static_urad_sqrt_hz"]["unit"] == "µrad/√Hz"
    assert sine["band_3_50_hz.output_v_sqrt_hz"]["unit"] == "V/√Hz"
    assert sine["band_3_50_hz.projected_rad_per_sqrt_hz"]["unit"] == "rad/√Hz"
    assert sine["resolution_hz"]["unit"] == "Hz"

    coil = {item["path"]: item for item in describe_metrics(COIL)}
    assert set(coil) == {"K_Hz_per_mA", "K_B_nT_per_mA", "I0_ma"}
    assert coil["K_Hz_per_mA"]["unit"] == "Hz/mA"
    assert coil["K_B_nT_per_mA"]["unit"] == "nT/mA"
    assert coil["I0_ma"]["unit"] == "mA"
    assert describe_metrics("other-experiment") == []


@pytest.mark.parametrize(
    "experiment_id, summary, path, expected, unit",
    [
        (STANDARD, STANDARD_SUMMARY, "circle_fit.radius_v", 0.0811964, "V"),
        (
            STANDARD,
            STANDARD_SUMMARY,
            "band_3_50_hz.projected_rad_per_sqrt_hz",
            6.32417e-05,
            "rad/√Hz",
        ),
        (STANDARD, STANDARD_SUMMARY, "transfer.fc_hz", 141.398, "Hz"),
        (SINE, SINE_TANGENT_SUMMARY, "working_point.slope_v_per_rad", 5.4371, "V/rad"),
        (SINE, SINE_TANGENT_SUMMARY, "band_3_50_hz.static_urad_sqrt_hz", 1.5709, "µrad/√Hz"),
        (SINE, SINE_TANGENT_SUMMARY, "band_3_50_hz.output_v_sqrt_hz", 8.5412e-06, "V/√Hz"),
        (COIL, COIL_SUMMARY, "K_Hz_per_mA", 653.732, "Hz/mA"),
        (COIL, COIL_SUMMARY, "K_B_nT_per_mA", 93.3903, "nT/mA"),
        (COIL, COIL_SUMMARY, "I0_ma", -2.03387, "mA"),
    ],
)
def test_representative_metrics_keep_original_path_and_unit(
    experiment_id, summary, path, expected, unit
):
    extras = project_extensions(
        experiment_id,
        {"parameters": {}},
        _compact(),
        metrics=[path],
        analysis=_analysis(summary),
    )
    assert extras["metrics_status"] == "ok"
    assert extras["metrics_reason"] is None
    [item] = extras["metrics"]
    assert item["path"] == path
    assert item["value"] == pytest.approx(expected)
    assert item["unit"] == unit
    assert item["unit_source"]
    assert item["status"] == "ok"
    assert "reason" not in item


def test_unknown_paths_are_explicit_null_unit_and_non_scalars_excluded():
    summary = {
        "status": "completed",
        "nested": {"value": 1.25, "flag": True, "text": "x", "none": None, "nan": math.nan},
        "list_value": [1, 2],
        "count": 3,
        "phase_referral": {"quality": "ok", "median_urad_per_sqrt_hz": [215.7]},
    }
    paths = [
        "nested.value",
        "count",
        "nested.flag",
        "nested.text",
        "nested.none",
        "nested.nan",
        "list_value",
        "missing.path",
    ]
    extras = project_extensions(
        "other-experiment", {"parameters": {}}, _compact(), metrics=paths, analysis=_analysis(summary)
    )
    assert extras["metrics_status"] == "ok"
    by_path = {item["path"]: item for item in extras["metrics"]}
    assert by_path["nested.value"]["value"] == pytest.approx(1.25)
    assert by_path["nested.value"]["unit"] is None
    assert by_path["nested.value"]["unit_source"] is None
    assert by_path["nested.value"]["status"] == "ok"
    assert by_path["count"]["value"] == 3 and by_path["count"]["unit"] is None
    for path in (
        "nested.flag",
        "nested.text",
        "nested.none",
        "nested.nan",
        "list_value",
        "missing.path",
    ):
        assert by_path[path]["value"] is None
        assert by_path[path]["status"] == "unavailable"
        assert by_path[path]["reason"]
    assert "布尔" in by_path["nested.flag"]["reason"]
    assert extras["native_quality"] == {"phase_referral.quality": "ok"}


def test_same_source_uncertainty_attached_only_when_explicit_and_finite():
    specs = {
        "demo": (
            MetricSpec(
                path="value_v",
                unit="V",
                unit_source="spec.py:1",
                uncertainty_path="se_v",
                uncertainty_unit_source="spec.py:2",
            ),
            MetricSpec(path="other", unit="V", unit_source="spec.py:3"),
        )
    }
    with_uncertainty = extract_metrics(
        "demo", {"value_v": 1.5, "se_v": 0.1, "other": 2.0}, ["value_v"], catalog=specs
    )
    assert with_uncertainty[0]["uncertainty"] == {
        "path": "se_v",
        "value": 0.1,
        "unit": "V",
        "unit_source": "spec.py:2",
    }
    for bad in ({"value_v": 1.5}, {"value_v": 1.5, "se_v": True}, {"value_v": 1.5, "se_v": math.inf}):
        item = extract_metrics("demo", bad, ["value_v"], catalog=specs)[0]
        assert item["status"] == "ok" and "uncertainty" not in item
    without = extract_metrics("demo", {"other": 2.0}, ["other"], catalog=specs)[0]
    assert "uncertainty" not in without


def test_native_quality_separate_from_criteria_pass():
    summary = {
        "status": "completed",
        "quality_passed": True,
        "success": False,
        "phase_referral": {"quality": "ok"},
    }
    compact = _compact(criteria=None)
    extras = project_extensions(
        STANDARD,
        {"parameters": {}},
        compact,
        metrics=["band_3_50_hz.projected_rad_per_sqrt_hz"],
        analysis=_analysis(summary | {"band_3_50_hz": {"projected_rad_per_sqrt_hz": 1e-5}}),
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
    assert extras["metrics_reason"]
    [item] = extras["metrics"]
    assert item["value"] is None and item["status"] == "blocked"
    assert item["reason"] == extras["metrics_reason"]
    assert "native_quality" not in extras
    # 历史参数来自独立 /summary 快照，不受指标阻塞影响。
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
        analysis=_analysis(STANDARD_SUMMARY),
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
        analysis=_analysis(STANDARD_SUMMARY),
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
    "experiment_id, summary, path, expected, unit",
    [
        (STANDARD, STANDARD_SUMMARY, "circle_fit.radius_v", 0.0811964, "V"),
        (SINE, SINE_TANGENT_SUMMARY, "band_3_50_hz.static_urad_sqrt_hz", 1.5709, "µrad/√Hz"),
        (COIL, COIL_SUMMARY, "K_Hz_per_mA", 653.732, "Hz/mA"),
    ],
)
def test_three_representative_experiments_share_cli_mcp_sdk_projection(
    capsys, experiment_id, summary, path, expected, unit
):
    requests: list[tuple[str, str]] = []
    raw_summary = {
        "run_id": "run1",
        "timestamp": "2026-12-16 10:00:00",
        "run_tag": "tag",
        "completion_status": "completed",
        "analysis_status": "completed",
        "parameters": {"amp": 0.1},
        "artifacts": {},
    }
    analysis_payload = {
        "run_id": "run1",
        "revision": 1,
        "options": {},
        "steps": {"B01": {"status": "completed", "error": "", "artifacts": []}},
        "summary": summary,
        "fingerprint": {},
    }

    def handle(request: httpx.Request) -> httpx.Response:
        requests.append((request.method, request.url.path))
        base = f"/api/experiments/{experiment_id}/runs/run1"
        if request.url.path == "/api/health":
            return httpx.Response(200, json={
                "status": "ok", "runtime_mode": "lab",
                "agent_api_version": 1, "agent_capabilities": ["compact_views"],
            })
        if request.url.path == f"{base}/summary":
            params = request.url.params
            if params.get("view") == "compact":
                metrics = params.get_list("metrics") or None
                parameters = params.get_list("parameters") or None
                analysis = None
                if metrics is not None:
                    projected, inner = lab_metrics._agent_views.project_analysis_payload(
                        experiment_id, "run1", analysis_payload
                    )
                    analysis = {"state": projected, "summary": inner}
                content = lab_metrics._agent_views.project_run_summary(
                    experiment_id, "run1", raw_summary,
                    metrics=metrics, parameters=parameters, analysis=analysis,
                )
                return httpx.Response(200, json=content)
            return httpx.Response(200, json=raw_summary)
        if request.url.path == f"{base}/analysis":
            return httpx.Response(200, json=analysis_payload)
        return httpx.Response(404, json={"detail": "未知路径"})

    http = httpx.Client(
        base_url="http://lab.test", transport=httpx.MockTransport(handle), trust_env=False
    )
    client = lab_client.LabClient(http, log=lambda _: None)
    client._negotiate_agent_api()
    requests.clear()
    try:
        expected_report = {
            "experiment_id": experiment_id,
            "run_id": "run1",
            "completion_status": "completed",
            "analysis_status": "completed",
            "criteria_pass": None,
            "artifact_count": 0,
            "parameters": [{"name": "amp", "value": 0.1, "status": "ok"}],
            "metrics": [
                {
                    "path": path,
                    "value": expected,
                    "unit": unit,
                    "unit_source": next(
                        spec.unit_source
                        for spec in lab_metrics.metric_specs(experiment_id)
                        if spec.path == path
                    ),
                    "status": "ok",
                }
            ],
            "metrics_status": "ok",
            "metrics_reason": None,
            "native_quality": lab_metrics.native_quality(summary),
        }
        expected_requests = [
            ("GET", f"/api/experiments/{experiment_id}/runs/run1/summary"),
        ]

        report = client.results(experiment_id, "run1", metrics=[path], parameters=["amp"])
        assert report == expected_report
        assert requests == expected_requests

        requests.clear()
        code = lab_client.main(
            [
                "results",
                experiment_id,
                "run1",
                "--metric",
                path,
                "--parameter",
                "amp",
            ],
            client=client,
        )
        captured = capsys.readouterr()
        assert code == 0 and json.loads(captured.out) == expected_report
        assert requests == expected_requests

        requests.clear()
        result = lab_mcp_server.call_results(
            client, experiment_id, "run1", metrics=[path], parameters=["amp"]
        )
        assert result == {"exit_code": 0, "report": expected_report}
        assert requests == expected_requests
    finally:
        http.close()
