"""独立分析、历史兼容、产物指纹和阶段重算。"""
from pathlib import Path
from dataclasses import replace
import json
import os
import subprocess
import sys
from types import SimpleNamespace
import numpy as np
import pytest
import yaml

from test_support import scaled_timeout
from . import workflow, analysis, analysis_steps, run_format
from .analysis_plotting import _plot_full_analysis
from .models import MxYRFParams
from .stages import ANALYSIS, definition
from .test_workflow import rig


REGRESSION_CASES = {
    "mx-y-rf-sensitivity": {
        "analysis": {
            "sources": [
                "lab_workflows/experiment_modules/mx_y_rf_sensitivity/analysis.py"
            ],
            "tests": [
                "test_full_and_stage_analysis_use_same_numbers_and_archive_only_dependants",
                "test_fingerprint_missing_files_and_legacy_format",
                "test_fit_quality_failure_saves_diagnostics_and_blocks_report",
                "test_analysis_real_module_entrypoint_writes_results_and_rejects_unknown_override",
                "test_real_module_outside_repository_uses_explicit_run",
                "test_analysis_model_bounds_without_hardware_revalidation",
                "test_real_caller_config_failure_preserves_bytes_and_original_error"
            ]
        }
    }
}


def _assert_chart(directory, name):
    """结果图带同名交互数据：Schema v1、静态名指向真实 PNG、series 非空。"""
    stem = Path(name).stem
    chart_path = directory / "results" / (stem + run_format.CHART_SUFFIX)
    assert chart_path.is_file(), f"缺少交互数据 {chart_path.name}"
    chart = json.loads(chart_path.read_text(encoding="utf-8"))
    assert chart["schema_version"] == 1
    assert chart["chart_id"] == stem
    assert chart["static_name"] == name
    assert (directory / "results" / chart["static_name"]).is_file()
    assert chart["option"]["series"]


@pytest.mark.parametrize("linewidth_mode", ["amplitude_equivalent", "frequency_sweep"])
def test_full_and_stage_analysis_use_same_numbers_and_archive_only_dependants(rig, linewidth_mode):
    rig.params = replace(rig.params, linewidth_mode=linewidth_mode, frequency_start_hz=9000,
        frequency_stop_hz=11000, frequency_points=9)
    if linewidth_mode == "frequency_sweep":
        rig.params = replace(rig.params, noise_n_avg=12, noise_duration_s=4.096)
    directory = workflow.run(rig.params)
    original_parameters = yaml.safe_load((directory / "experiment_config.yaml").read_text(encoding="utf-8"))["parameters"]
    full = analysis.analyze(directory)
    with np.load(directory / "results/sensitivity.npz") as data:
        expected = data["corrected_vpp_per_sqrt_hz"].copy()
    ctx = analysis.AnalysisWorkflow(directory)
    ctx.execute(["B01", "B02"])
    evaluation = (directory / "results/evaluation.json").read_bytes()
    ctx.execute(["B03"])
    assert (directory / "results/evaluation.json").read_bytes() == evaluation
    with np.load(directory / "results/sensitivity.npz") as data:
        np.testing.assert_allclose(data["corrected_vpp_per_sqrt_hz"], expected)
    assert full["response_fit"] == ctx.summary["response_fit"]
    assert full["response_signal"] == full["noise_signal"] == "R"
    assert full["zero_point_method"]["name"] == "adaptive_zero_point_absolute_linear"
    with np.load(directory / "results/response_fit.npz") as data:
        assert data["primary_slope_v_per_vpp"] == full["primary_slope_v_per_vpp"]
        assert data["zero_point_slope_v_per_vpp"] == full["zero_point_method"]["slope_v_per_vpp"]
    for stem in ("amplitude_response", "noise_psd", "full_analysis", "full_analysis_zero_point"):
        assert (directory / f"results/{stem}.png").is_file()
        assert (directory / f"results/{stem}.pdf").is_file()
        _assert_chart(directory, f"{stem}.png")
    if linewidth_mode == "frequency_sweep":
        gate = yaml.safe_load((directory / "results/frequency_gate.yaml").read_text(encoding="utf-8"))
        assert gate["success"] and gate["parameters"][1] == pytest.approx(300, rel=1e-5)
        assert gate["model_type"] == "sqrt_lorentzian_amplitude"
        assert gate["gamma_definition"] == "power_hwhm_and_amplitude_3db_half_width"
        assert (directory / "results/frequency_linewidth.png").is_file()
        assert (directory / "results/frequency_linewidth.pdf").is_file()
        _assert_chart(directory, "frequency_linewidth.png")
    override = analysis.AnalysisWorkflow(directory, {"LOW_FREQ_SKIP_HZ": 7})
    assert override.states["B01"]["status"] == "completed"
    assert override.states["B02"]["status"] == "stale"
    assert override.states["B03"]["status"] == "stale"
    assert set(definition()["parameter_impacts"]["analysis"]["LOW_FREQ_SKIP_HZ"]) == {"B02", "B03"}
    override.execute(["B02", "B03"])
    config = yaml.safe_load((directory / "experiment_config.yaml").read_text(encoding="utf-8"))
    assert config["parameters"] == original_parameters
    assert config["parameters"]["LOW_FREQ_SKIP_HZ"] != override.options["LOW_FREQ_SKIP_HZ"]
    assert list((directory / "results").glob("before_*/analysis.yaml"))


def test_fingerprint_missing_files_and_legacy_format(rig):
    directory = workflow.run(rig.params)
    config_path = directory / "experiment_config.yaml"
    config = yaml.safe_load(config_path.read_text(encoding="utf-8"))
    config.pop("raw_format_version")
    config["schema_version"] = 2
    config_path.write_text(yaml.safe_dump(config, allow_unicode=True), encoding="utf-8")
    ctx = analysis.AnalysisWorkflow(directory)
    ctx.execute(["B01", "B02"])
    (directory / "results/evaluation.json").unlink()
    refreshed = analysis.AnalysisWorkflow(directory)
    assert refreshed.states["B02"]["status"] == "stale"
    path = directory / "raw/noise_001.npz"
    path.unlink()
    refreshed = analysis.AnalysisWorkflow(directory)
    assert refreshed.states["B01"]["status"] == "stale"
    with pytest.raises(FileNotFoundError, match="noise_001"):
        refreshed.execute(["B01"])
    with pytest.raises(ValueError, match="缺少前置"):
        refreshed.execute(["B02"])


def test_fit_quality_failure_saves_diagnostics_and_blocks_report(rig):
    directory = workflow.run(rig.params)
    path = directory / "raw/amplitude_scan.npz"
    with np.load(path) as data:
        values = {key: data[key] for key in data.files}
    values["r_mean_v"] = np.full_like(values["r_mean_v"], 0.2)
    np.savez(path, **values)
    ctx = analysis.AnalysisWorkflow(directory)
    with pytest.raises(analysis_steps.AnalysisQualityError):
        ctx.execute(["B01", "B02", "B03"])
    assert ctx.states["B02"]["status"] == "quality_failed"
    assert (directory / "results/evaluation_diagnostics.yaml").is_file()
    assert (directory / "results/amplitude_response.png").is_file()
    _assert_chart(directory, "amplitude_response.png")
    with pytest.raises(ValueError, match="缺少前置"):
        ctx.execute(["B03"])


def test_analysis_real_module_entrypoint_writes_results_and_rejects_unknown_override(rig):
    directory = workflow.run(rig.params)
    environment = os.environ.copy()
    environment.update(LAB_RUN_DIR=str(directory), LAB_TYPED_PARAMETERS="{}", MPLBACKEND="Agg", PYTHONUTF8="1")
    completed = subprocess.run([sys.executable, "-m", "lab_workflows.experiment_modules.mx_y_rf_sensitivity.analysis"],
        env=environment, capture_output=True, text=True, encoding="utf-8", timeout=scaled_timeout(50))
    assert completed.returncode == 0, completed.stdout + completed.stderr
    assert (directory / "results/analysis.json").is_file()
    assert (directory / "results/amplitude_response.png").is_file()
    assert json.loads((directory / "analysis_state.json").read_text(encoding="utf-8"))["summary"]["status"] == "completed"
    with pytest.raises(ValueError, match="不支持"):
        analysis.AnalysisWorkflow(directory, {"NOISE_N_AVG": 99})
    with pytest.raises(ValueError, match="有限"):
        analysis.AnalysisWorkflow(directory, {"LOW_FREQ_SKIP_HZ": float("nan")})


@pytest.mark.parametrize("mode", ["explicit", "missing", "nonexistent"])
def test_real_module_outside_repository_uses_explicit_run(rig, mode):
    from lab_workflows.experiments.test_analysis_imports import check_real_analysis_module

    run = workflow.run(rig.params)
    check_real_analysis_module(run, __package__ + ".analysis", "sensitivity.npz", mode)


@pytest.mark.parametrize("bound", ["minimum", "maximum"])
def test_analysis_model_bounds_without_hardware_revalidation(rig, monkeypatch, bound):
    from dataclasses import fields

    run = workflow.run(rig.params)
    path = run / "experiment_config.yaml"
    config = yaml.safe_load(path.read_text(encoding="utf-8"))
    ctx = analysis.AnalysisWorkflow(run)
    params_type = type(ctx.params)
    assert params_type.from_external(config["parameters"]).validate(Path(__file__).resolve().parents[3]) == []
    config["parameters"]["FIXED_PARAMS.temperature"] = 1000.0
    assert params_type.from_external(config["parameters"]).validate(Path(__file__).resolve().parents[3])
    path.write_text(yaml.safe_dump(config, allow_unicode=True), encoding="utf-8")
    before = path.read_bytes()
    item = next(f for f in fields(ctx.params) if f.metadata.get("external_name") == "FIT_R_SQUARED_MIN")
    endpoint = item.metadata[bound]

    def forbidden(*args, **kwargs):
        raise AssertionError("离线分析不能重新执行完整硬件预检")

    monkeypatch.setattr(params_type, "validate", forbidden)
    assert analysis.AnalysisWorkflow(run, {"FIT_R_SQUARED_MIN": endpoint}).options["FIT_R_SQUARED_MIN"] == endpoint
    with pytest.raises(ValueError, match="FIT_R_SQUARED_MIN"):
        analysis.AnalysisWorkflow(run, {"FIT_R_SQUARED_MIN": endpoint + (-1 if bound == "minimum" else 1)})
    assert path.read_bytes() == before


@pytest.mark.parametrize("fault", ["write", "replace"])
@pytest.mark.parametrize("original_error", [False, True])
def test_real_caller_config_failure_preserves_bytes_and_original_error(rig, monkeypatch, fault, original_error):
    from lab_workflows.experiments.test_analysis_imports import check_real_caller_config_failure
    from . import analysis_steps

    run = workflow.run(rig.params)
    check_real_caller_config_failure(analysis.AnalysisWorkflow(run), analysis_steps, monkeypatch, fault, original_error)


def _full_analysis_arrays():
    """完整分析图直接调用所需的最小合成输入。"""
    params = replace(MxYRFParams(), y_rf_nt_per_vpp=10.0)
    amplitude = np.array([-2.0, -1.0, 0.0, 1.0, 2.0])
    r_mean = np.array([0.3, 0.6, 0.1, 0.7, 0.4])
    fit_mask = np.array([True, True, False, True, True])
    bad_point_mask = np.array([False, False, True, False, True])
    frequency_hz = np.array([0.0, 1.0, 10.0, 100.0, 1000.0])
    sensitivity = dict(
        corrected_ft_per_sqrt_hz=np.array([np.nan, 8.0, 7.0, 9.0, 12.0]),
        raw_ft_per_sqrt_hz=np.array([np.nan, 9.0, 8.0, 10.0, 13.0]),
        flat_mask=np.array([False, True, True, False, False]),
        flat_median_ft_per_sqrt_hz=7.5,
    )
    response_fit = SimpleNamespace(parameters=(0.5, 1.0, 0.2, 0.05), r_squared=0.98, center=0.1)
    return dict(params=params, amplitude_vpp=amplitude, r_mean_v=r_mean, fit_mask=fit_mask,
        bad_point_mask=bad_point_mask, frequency_hz=frequency_hz, sensitivity=sensitivity,
        response_fit=response_fit, primary_slope=0.001, hwhm_hz=50.0)


def test_plot_full_analysis_characterizes_series_and_early_exit(tmp_path):
    """锁定完整分析图的双面板序列、坐标轴与缺键早退。"""
    inputs = _full_analysis_arrays()
    local_slope_fit = dict(success=True, mask=np.array([True, True, False, True]), slope=2.0,
                           intercept=1.0, r_squared=0.9)
    name = _plot_full_analysis(results_dir=tmp_path, **inputs, local_slope_fit=local_slope_fit,
        slope_method_label="Zero-point slope", title="Custom title")
    assert name == "full_analysis.png"
    assert sorted(path.name for path in tmp_path.iterdir()) == [
        "full_analysis.chart.json", "full_analysis.pdf", "full_analysis.png"]
    chart = json.loads((tmp_path / "full_analysis.chart.json").read_text(encoding="utf-8"))
    assert chart["chart_id"] == "full_analysis" and chart["static_name"] == "full_analysis.png"
    assert chart["title"] == "Custom title"
    option = chart["option"]
    assert [series["name"] for series in option["series"]] == [
        "Data", "Excluded", "Fit ($R^2$=0.980)", "Local data ($R^2$=0.900)", "axis 1",
        "Corrected", "Flat: 1-10 Hz", "axis 2", "Sensitivity (flat median): 7.5 fT/√Hz", "Raw",
        "Gamma (3 dB half-width): 50 Hz"]
    field_nt = inputs["amplitude_vpp"] * inputs["params"].y_rf_nt_per_vpp
    np.testing.assert_allclose(np.asarray(option["series"][0]["data"], dtype=float),
        np.c_[field_nt[inputs["fit_mask"]], inputs["r_mean_v"][inputs["fit_mask"]]], rtol=0, atol=0)
    positive = inputs["frequency_hz"] > 0
    np.testing.assert_allclose(np.asarray(option["series"][5]["data"], dtype=float),
        np.c_[inputs["frequency_hz"][positive],
              inputs["sensitivity"]["corrected_ft_per_sqrt_hz"][positive]], rtol=0, atol=0)
    assert option["xAxis"][0]["name"] == "Signed Y RF field amplitude (nT)"
    assert option["yAxis"][0]["name"] == "Demod R (V)"
    assert option["xAxis"][1]["name"] == "Frequency (Hz)"
    assert option["yAxis"][1]["name"] == "Sensitivity (fT/√Hz)"
    assert option["yAxis"][1]["type"] == "log" and len(option["grid"]) == 2
    missing = tmp_path / "missing"
    missing.mkdir()
    assert _plot_full_analysis(results_dir=missing, **(inputs | {"sensitivity": {}})) is None
    assert not list(missing.iterdir())


def test_plot_full_analysis_defaults_without_local_fit_hwhm_or_median(tmp_path):
    """无局部拟合、HWHM 与有效平坦中位数时仍按默认标题出图，少画对应曲线。"""
    inputs = _full_analysis_arrays()
    sensitivity = dict(inputs["sensitivity"], flat_median_ft_per_sqrt_hz=float("nan"))
    name = _plot_full_analysis(results_dir=tmp_path, **(inputs | {"sensitivity": sensitivity,
        "bad_point_mask": np.zeros_like(inputs["bad_point_mask"]), "hwhm_hz": None}))
    assert name == "full_analysis.png"
    chart = json.loads((tmp_path / "full_analysis.chart.json").read_text(encoding="utf-8"))
    assert chart["title"] == "Field sensitivity: amplitude response and noise spectrum"
    assert [series["name"] for series in chart["option"]["series"]] == [
        "Data", "Fit ($R^2$=0.980)", "axis 1", "Corrected", "Flat: 1-10 Hz", "axis 2", "Raw"]
