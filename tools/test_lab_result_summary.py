"""summarize_run 的纯函数测试：基于真实历史摘要结构验证据投影、判据与状态守卫。

不启动 GUI、不读运行目录、不连接硬件；所有输入均为内存中的摘要对象。
"""
from __future__ import annotations

import ast
import copy
import json
from pathlib import Path

import pytest

from tools.lab_result_summary import summarize_run

EXP = "noise-spectrum-xy-known-noise"
NOISE_EXP = "noise-spectrum-xy"
RUN = "1014_1151_noise"
OUTPUT_KEYS = {
    "experiment_id", "run_id", "completion_status",
    "analysis_status", "criteria_pass", "artifact_count",
}


def _generic_summary() -> dict:
    return {
        "run_id": RUN,
        "timestamp": "10-14 11:51:00",
        "run_tag": "noise",
        "completion_status": "completed",
        "analysis_status": "completed",
        "analysis_error": "",
        "parameters": {"RUN_TAG": "noise", "ARRAY": list(range(1000))},
        "artifacts": {
            "results/analysis_summary.json": f"/api/runs/{NOISE_EXP}/{RUN}/artifacts/analysis_summary.json",
            "results/noise_spectra.csv": f"/api/runs/{NOISE_EXP}/{RUN}/artifacts/noise_spectra.csv",
            "results/noise_spectra.png": f"/api/runs/{NOISE_EXP}/{RUN}/artifacts/noise_spectra.png",
        },
        "charts": {
            "noise_spectra": {
                "chart_id": "noise_spectra",
                "title": "噪声谱",
                "option": {"series": [{"data": list(range(1000))}]},
                "static_name": "noise_spectra.png",
                "has_png": True,
                "has_pdf": False,
            }
        },
        "unexpected_blob": "x" * 4096,
    }


def _known_noise_summary() -> dict:
    return {
        "run_id": RUN,
        "timestamp": "10-14 11:51:00",
        "run_tag": "noise",
        "completion_status": "completed",
        "analysis_status": "completed",
        "analysis_error": "",
        "analysis_quality": {
            "analysis_version": "known-noise-staged-static-gain-v6",
            "warnings": ["静磁场标定来源与本轮条件不同；允许复用，检测增益精度需实验判断。"] * 2,
            "status": "completed",
            "options": {
                "bin_width_hz": 50.0,
                "frequency_min_hz": 300.0,
                "frequency_max_hz": 50000.0,
                "fit_half_width_hz": 3000.0,
                "dispersion_source_run": "1013_115223_sens",
                "ratio_pass_low": 0.5,
                "ratio_pass_high": 2.0,
            },
            "psd": {
                "nperseg": 9375,
                "paired_points": 250,
                "raw_files": [
                    {"name": f"waveform_C{i:04d}.npy", "bytes": 1875128}
                    for i in range(20)
                ],
            },
            "fit_quality": {"both_accepted": 154, "either_rejected": 841},
            "truth_chain": {"K_Z_Hz_per_V": 5373.638, "z_calibration_source": "manual"},
            "comparison": {
                "valid_points": 154,
                "negative_differential_points": 58,
                "total_points": 995,
                "median_ratio": 0.9905617629002983,
                "pass_low": 0.5,
                "pass_high": 2.0,
                "criteria_pass": True,
                "in_band_valid_points": 31,
                "in_band_total_points": 41,
                "in_band_coverage": 0.7560975609756098,
                "minimum_criteria_coverage": 0.5,
                "ratio_quartiles": [0.9363778147750073, 1.0569255812435605],
            },
        },
        "parameters": {
            "RUN_TAG": "noise",
            "RATIO_PASS_LOW": 0.5,
            "RATIO_PASS_HIGH": 2.0,
            "NOISE_BAND_STARTS_HZ": [8000.0],
            "NOISE_BAND_STOPS_HZ": [10000.0],
        },
        "artifacts": {
            f"file{i:02d}.npz": f"/api/runs/{EXP}/{RUN}/artifacts/file{i:02d}.npz"
            for i in range(32)
        },
        "charts": {
            "measured_vs_truth": {
                "chart_id": "measured_vs_truth",
                "title": "测量与真值",
                "option": {"series": [{"data": [1, 2, 3]}]},
                "static_name": "measured_vs_truth.png",
                "has_png": True,
                "has_pdf": False,
            }
        },
    }


def test_generic_summary_projects_six_fields_and_controls_size():
    summary = _generic_summary()
    before = copy.deepcopy(summary)
    result = summarize_run(NOISE_EXP, RUN, summary)
    assert result == {
        "experiment_id": NOISE_EXP,
        "run_id": RUN,
        "completion_status": "completed",
        "analysis_status": "completed",
        "criteria_pass": None,
        "artifact_count": 3,
    }
    assert set(result) == OUTPUT_KEYS
    assert summary == before
    encoded = json.dumps(result, ensure_ascii=False)
    assert len(encoded.encode("utf-8")) < 512
    for omitted in ("parameters", "charts", "artifacts", "results/", "/api/runs", "unexpected_blob"):
        assert omitted not in encoded


@pytest.mark.parametrize("criteria", [True, False])
def test_known_noise_extracts_criteria_from_analysis_quality_comparison(criteria):
    summary = _known_noise_summary()
    summary["analysis_quality"]["comparison"]["criteria_pass"] = criteria
    result = summarize_run(EXP, RUN, summary)
    assert set(result) == OUTPUT_KEYS
    assert result["experiment_id"] == EXP
    assert result["run_id"] == RUN
    assert result["completion_status"] == "completed"
    assert result["analysis_status"] == "completed"
    assert result["criteria_pass"] is criteria
    assert result["artifact_count"] == 32
    encoded = json.dumps(result, ensure_ascii=False).encode("utf-8")
    assert len(encoded) < 512
    for omitted in (b"waveform_C", b"comparison", b"median_ratio", b"warnings"):
        assert omitted not in encoded


def test_known_noise_waiting_calibration_and_stale_criteria_are_not_pass():
    waiting = _known_noise_summary()
    waiting["analysis_status"] = "waiting_calibration"
    waiting["analysis_quality"]["status"] = "waiting_calibration"
    waiting["analysis_quality"].pop("comparison")
    result = summarize_run(EXP, RUN, waiting)
    assert result["analysis_status"] == "waiting_calibration"
    assert result["criteria_pass"] is None

    stale = _known_noise_summary()
    stale["analysis_status"] = "waiting_calibration"
    stale["analysis_quality"]["status"] = "waiting_calibration"
    # 即使残留旧判据为 True，也不能在未完成状态报通过。
    result = summarize_run(EXP, RUN, stale)
    assert result["analysis_status"] == "waiting_calibration"
    assert result["criteria_pass"] is None


@pytest.mark.parametrize(
    "status",
    ["quality_failed", "partial", "failed", "cancelled", "stale", "not_started", "running"],
)
def test_non_completed_analysis_status_never_reports_criteria(status):
    summary = _known_noise_summary()
    summary["analysis_quality"]["status"] = status
    summary["analysis_status"] = status
    result = summarize_run(EXP, RUN, summary)
    assert result["analysis_status"] == status
    assert result["criteria_pass"] is None


def test_quality_status_wins_and_conflicting_statuses_block_criteria():
    conflict = _known_noise_summary()
    conflict["analysis_status"] = "completed"
    conflict["analysis_quality"]["status"] = "quality_failed"
    result = summarize_run(EXP, RUN, conflict)
    assert result["analysis_status"] == "quality_failed"
    assert result["criteria_pass"] is None

    reverse = _known_noise_summary()
    reverse["analysis_status"] = "failed"
    reverse["analysis_quality"]["status"] = "completed"
    result = summarize_run(EXP, RUN, reverse)
    assert result["analysis_status"] == "completed"
    assert result["criteria_pass"] is None


@pytest.mark.parametrize("completion", ["running", "queued", "cancelled", "failed"])
def test_incomplete_completion_blocks_criteria(completion):
    summary = _known_noise_summary()
    summary["completion_status"] = completion
    result = summarize_run(EXP, RUN, summary)
    assert result["completion_status"] == completion
    assert result["analysis_status"] == "completed"
    assert result["criteria_pass"] is None


def test_unknown_completion_does_not_hide_completed_criteria():
    summary = _known_noise_summary()
    summary.pop("completion_status")
    result = summarize_run(EXP, RUN, summary)
    assert result["completion_status"] == "unknown"
    assert result["criteria_pass"] is True


@pytest.mark.parametrize("value", ["true", "false", 1, 0, [True], {"value": True}, None])
def test_non_bool_criteria_is_null_and_does_not_fall_back(value):
    summary = _known_noise_summary()
    summary["analysis_quality"]["comparison"]["criteria_pass"] = value
    summary["criteria_pass"] = True
    result = summarize_run(EXP, RUN, summary)
    assert result["criteria_pass"] is None


def test_quality_status_used_when_top_level_status_missing():
    summary = _known_noise_summary()
    summary.pop("analysis_status")
    result = summarize_run(EXP, RUN, summary)
    assert result["analysis_status"] == "completed"
    assert result["criteria_pass"] is True


def test_noise_spectrum_xy_completed_without_comparison_has_null_criteria():
    summary = _known_noise_summary()
    summary["analysis_quality"].pop("comparison")
    result = summarize_run(NOISE_EXP, RUN, summary)
    assert result["analysis_status"] == "completed"
    assert result["criteria_pass"] is None


def test_static_sensitivity_missing_status_is_null_without_fabricating_completion():
    summary = {
        "run_id": RUN,
        "timestamp": "11-12 17:31:42",
        "run_tag": "sens",
        "completion_status": "unknown",
        "parameters": {"RUN_TAG": "sens"},
        "analysis": {
            "fit_valid": True,
            "sensitivity_flat_fT_per_sqrt_Hz": 12.0,
            "fit_rejection_reasons": [],
        },
        "artifacts": {
            "analysis.yaml": f"/api/runs/static-sensitivity/{RUN}/artifacts/analysis.yaml"
        },
        "charts": {},
    }
    result = summarize_run("static-sensitivity", RUN, summary)
    assert result["completion_status"] == "unknown"
    assert result["analysis_status"] is None
    assert result["criteria_pass"] is None
    assert result["artifact_count"] == 1


def test_missing_fields_default_to_unknown_and_null_not_completed():
    result = summarize_run(EXP, RUN, {"run_id": RUN})
    assert result == {
        "experiment_id": EXP,
        "run_id": RUN,
        "completion_status": "unknown",
        "analysis_status": None,
        "criteria_pass": None,
        "artifact_count": 0,
    }


def test_analysis_mapping_status_and_criteria_fallback():
    summary = {
        "run_id": RUN,
        "completion_status": "completed",
        "analysis": {"status": "completed", "criteria_pass": True},
    }
    result = summarize_run("some-exp", RUN, summary)
    assert result["analysis_status"] == "completed"
    assert result["criteria_pass"] is True

    flat = {
        "run_id": RUN,
        "completion_status": "completed",
        "analysis_status": "completed",
        "criteria_pass": False,
    }
    assert summarize_run("some-exp", RUN, flat)["criteria_pass"] is False


def test_identity_mismatches_raise_value_error():
    with pytest.raises(ValueError, match="run_id"):
        summarize_run(EXP, "other_run", _generic_summary())
    mismatched_exp = _generic_summary()
    mismatched_exp["experiment_id"] = "other-exp"
    with pytest.raises(ValueError, match="experiment_id"):
        summarize_run(EXP, RUN, mismatched_exp)


def test_missing_or_invalid_identity_raises_value_error():
    for summary in ({}, {"run_id": None}, {"run_id": 123}, {"run_id": ""}, {"run_id": "  "}):
        with pytest.raises(ValueError, match="run_id"):
            summarize_run(EXP, RUN, summary)
    for bad_experiment, bad_run in (
        (None, RUN), ("", RUN), ("  ", RUN), (EXP, None), (EXP, ""), (EXP, " "),
    ):
        with pytest.raises(ValueError):
            summarize_run(bad_experiment, bad_run, _generic_summary())
    for bad_summary in (None, [], "summary", 3):
        with pytest.raises(ValueError, match="映射"):
            summarize_run(EXP, RUN, bad_summary)


def test_matching_experiment_id_is_accepted():
    summary = _generic_summary()
    summary["experiment_id"] = EXP
    assert summarize_run(EXP, RUN, summary)["experiment_id"] == EXP


@pytest.mark.parametrize(
    ("artifacts", "expected"),
    [
        ({"a": "u", "b": "u"}, 2),
        (["a", "b", "c"], 3),
        (("a",), 1),
        ({"a", "b"}, 2),
        (None, 0),
        ("abc", 0),
        (7, 0),
        (True, 0),
    ],
)
def test_artifact_count_handles_supported_container_types(artifacts, expected):
    summary = {"run_id": RUN, "artifacts": artifacts}
    assert summarize_run(EXP, RUN, summary)["artifact_count"] == expected


def test_output_size_bounded_for_large_payloads():
    summary = _known_noise_summary()
    summary["extra"] = "x" * 10000
    summary["analysis_quality"]["psd"]["raw_files"] = [
        {"name": "waveform_" + "x" * 200, "bytes": 1}
    ] * 500
    summary["parameters"]["BIG"] = list(range(10000))
    result = summarize_run(EXP, RUN, summary)
    encoded = json.dumps(result, ensure_ascii=False).encode("utf-8")
    assert len(encoded) < 512
    assert b"waveform_" not in encoded and b"BIG" not in encoded


def test_json_roundtrip_keeps_null_and_bool_types():
    for criteria in (True, False):
        summary = _known_noise_summary()
        summary["analysis_quality"]["comparison"]["criteria_pass"] = criteria
        result = json.loads(json.dumps(summarize_run(EXP, RUN, summary), ensure_ascii=False))
        assert result["criteria_pass"] is criteria

    waiting = _known_noise_summary()
    waiting["analysis_status"] = "waiting_calibration"
    waiting["analysis_quality"]["status"] = "waiting_calibration"
    waiting["analysis_quality"].pop("comparison")
    result = json.loads(json.dumps(summarize_run(EXP, RUN, waiting), ensure_ascii=False))
    assert result["criteria_pass"] is None


def test_summarize_run_does_not_touch_files(monkeypatch):
    def fail(*args, **kwargs):
        raise AssertionError("summarize_run 不应读取文件")

    monkeypatch.setattr("builtins.open", fail)
    summary = _known_noise_summary()
    assert summarize_run(EXP, RUN, summary)["criteria_pass"] is True


def test_module_only_imports_stdlib_for_pure_projection():
    source = (
        Path(__file__).resolve().parents[1] / "lab_workflows" / "agent_views.py"
    ).read_text(encoding="utf-8")
    tree = ast.parse(source)
    imports: set[str] = set()
    calls: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imports.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            imports.add(node.module.split(".")[0])
        elif isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
            calls.add(node.func.id)
    assert imports <= {"__future__", "collections", "copy", "dataclasses", "math", "re", "typing"}
    assert calls.isdisjoint({"open", "read_text", "read_bytes", "urlopen", "connect"})
