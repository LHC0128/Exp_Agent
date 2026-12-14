"""离线合成回归：底噪口径、最优点选择、点配置键集与真实子进程产物。"""
import csv
import math
from dataclasses import fields as dataclass_fields
from pathlib import Path

import numpy as np
import pytest
import yaml

from ..rf_phase_sensitivity import run_format as point_format
from . import analysis, analysis_steps as steps, run_format, stages
from .definition import ADAPTER
from .models import DEFAULT_MAIN_FIELD_CURRENTS_MA, RfPhaseSensitivityMainFieldScanParams

ROOT = Path(__file__).resolve().parents[3]
REGRESSION_CASES = {
    "rf-phase-sensitivity-main-field-scan": {
        "analysis": {
            "sources": [
                "lab_workflows/experiment_modules/rf_phase_sensitivity_main_field_scan/analysis.py",
                "lab_workflows/experiment_modules/rf_phase_sensitivity_main_field_scan/analysis_steps.py",
                "lab_workflows/experiment_modules/rf_phase_sensitivity_main_field_scan/run_format.py",
                "experiments/RfPhaseSensitivityMainFieldScan_plot.py",
            ],
            "tests": ["test_binned_floor_merges_squared_asd_per_hz_bin",
                      "test_binned_floor_uses_all_finite_bins_when_fewer_than_100",
                      "test_binned_floor_se_uses_mad_not_sample_sigma",
                      "test_select_optimum_requires_accepted_and_finite_floor",
                      "test_read_phase_spectrum_rejects_missing_column"],
        },
        "parameters": {
            "sources": ["lab_workflows/experiment_modules/rf_phase_sensitivity_main_field_scan/models.py",
                        "params/experiments/rf-phase-sensitivity-main-field-scan.yaml"],
            "tests": ["test_defaults_match_param_model_and_scan_axis",
                      "test_point_params_keep_single_point_key_set",
                      "test_stage_keys_cover_visible_parameters"],
        },
    }
}


def test_binned_floor_merges_squared_asd_per_hz_bin():
    # 1–1000 Hz 每 0.25 Hz 一格：每 1 Hz 格 4 个点，格值 = sqrt(mean(ASD^2))。
    frequency = np.arange(1.0, 1000.25, 0.25)
    asd = np.full(frequency.shape, 10.0)
    # 前 100 个 1 Hz 格统一抬到 40，最低 100 格就应当是其余格的 10。
    asd[frequency < 101.0] = 40.0
    floor = steps.binned_floor(frequency, asd)
    assert floor is not None
    assert floor["used_bins"] == steps.FLOOR_BIN_COUNT
    assert floor["median_urad_per_sqrt_hz"] == pytest.approx(10.0)
    assert floor["median_se_urad_per_sqrt_hz"] == pytest.approx(0.0, abs=1e-9)

    # 格内先取平方平均再开方：同一 1 Hz 格内一半 10、一半 30 → sqrt((100+900)/2)。
    half = np.arange(1.0, 1000.5, 0.5)
    mixed = np.where(np.isclose(half * 2 % 2, 1.0), 30.0, 10.0)
    floor = steps.binned_floor(half, mixed)
    assert floor["used_bins"] == steps.FLOOR_BIN_COUNT
    assert floor["median_urad_per_sqrt_hz"] == pytest.approx(math.sqrt(500.0))

    # 范围内的 NaN 与越界频点不参与，也不伪造补齐。
    holey = asd.copy()
    holey[(frequency >= 500.0) & (frequency < 600.0)] = np.nan
    outside = steps.binned_floor(np.concatenate((frequency, [0.5, 1200.0])),
                                 np.concatenate((holey, [1e9, 1e9])))
    assert outside["used_bins"] == steps.FLOOR_BIN_COUNT
    assert outside["median_urad_per_sqrt_hz"] == pytest.approx(10.0)


def test_binned_floor_uses_all_finite_bins_when_fewer_than_100():
    # 只有 1–50 Hz 有值：取全部 49 个有限格，不外推。
    frequency = np.arange(1.0, 50.25, 0.25)
    short = steps.binned_floor(frequency, np.full(frequency.shape, 5.0))
    assert short["used_bins"] == 50 and short["median_urad_per_sqrt_hz"] == pytest.approx(5.0)
    assert steps.binned_floor(np.array([]), np.array([])) is None
    # 失谐点：回补列整列 NaN，不报底噪。
    assert steps.binned_floor(frequency, np.full(frequency.shape, np.nan)) is None


def test_binned_floor_se_uses_mad_not_sample_sigma():
    # 最低 100 格里有一个远离中位数的格：MAD 不受它影响，样本标准差会被拉大。
    frequency = np.arange(1.0, 1001.0, 1.0)
    asd = np.full(frequency.shape, 50.0)
    asd[:100] = np.linspace(9.0, 11.0, 100)
    asd[0] = 0.1
    floor = steps.binned_floor(frequency, asd)
    chosen = np.sort(asd)[:100]
    mad = np.median(np.abs(chosen - np.median(chosen)))
    assert floor["median_se_urad_per_sqrt_hz"] == pytest.approx(
        steps.MEDIAN_SE_FACTOR * steps.MAD_TO_SIGMA * mad / 10.0)
    assert floor["median_se_urad_per_sqrt_hz"] < steps.MEDIAN_SE_FACTOR * np.std(chosen, ddof=1) / 10.0


def test_select_optimum_requires_accepted_and_finite_floor():
    points = [
        dict(current_ma=-0.068, accepted=True, floor_urad_per_sqrt_hz=9.0, floor_se_urad_per_sqrt_hz=0.4,
             k0_v_per_rad=0.1, floor_bins=100, point_dir="raw/p00"),
        dict(current_ma=-0.058, accepted=False, floor_urad_per_sqrt_hz=1.0, floor_se_urad_per_sqrt_hz=0.1,
             k0_v_per_rad=0.1, floor_bins=100, point_dir="raw/p01"),
        dict(current_ma=-0.048, accepted=True, floor_urad_per_sqrt_hz=float("nan"), floor_se_urad_per_sqrt_hz=None,
             k0_v_per_rad=0.1, floor_bins=100, point_dir="raw/p02"),
        dict(current_ma=-0.038, accepted=True, floor_urad_per_sqrt_hz=12.0, floor_se_urad_per_sqrt_hz=0.5,
             k0_v_per_rad=0.1, floor_bins=100, point_dir="raw/p03"),
    ]
    best = steps.select_optimum(points)
    assert best["current_ma"] == pytest.approx(-0.068) and best["candidates"] == 2
    assert best["floor_urad_per_sqrt_hz"] == pytest.approx(9.0)
    assert steps.select_optimum([]) is None
    assert steps.select_optimum([points[2]]) is None


def test_read_phase_spectrum_rejects_missing_column(tmp_path):
    (tmp_path / "results").mkdir()
    table = tmp_path / "results" / point_format.NOISE_TABLE
    with table.open("w", encoding="utf-8", newline="") as stream:
        writer = csv.writer(stream)
        writer.writerow(["frequency_hz", "detector_y_asd_v_per_sqrt_hz"])
        writer.writerow([1.0, 1e-6])
    with pytest.raises(ValueError, match="缺少列"):
        steps.read_phase_spectrum(tmp_path)

    with table.open("w", encoding="utf-8", newline="") as stream:
        writer = csv.writer(stream)
        writer.writerow(["frequency_hz", steps.ASD_COLUMN])
        writer.writerow([1.0, 7.0])
        writer.writerow([1.25, "NaN"])
    frequency, asd = steps.read_phase_spectrum(tmp_path)
    assert frequency.tolist() == [1.0] and asd.tolist() == [7.0]


def test_defaults_match_param_model_and_scan_axis(mod_mapping):
    saved = yaml.safe_load((ROOT / "params/experiments/rf-phase-sensitivity-main-field-scan.yaml")
                           .read_text(encoding="utf-8"))
    params = RfPhaseSensitivityMainFieldScanParams()
    assert params.skip_frequency_response is True
    assert saved["schema_version"] == params.schema_version == 1
    assert saved["parameters"] == params.to_external()
    assert params.main_field_currents_ma == [float(value) for value in DEFAULT_MAIN_FIELD_CURRENTS_MA]
    assert len(params.main_field_currents_ma) == 9
    assert params.main_field_currents_ma[0] == pytest.approx(-0.068)
    assert params.main_field_currents_ma[-1] == pytest.approx(0.012)
    # 本实验要求固定的每点参数。
    assert params.y_rf_vpp == pytest.approx(0.150) and params.x_bias_v == pytest.approx(0.0)
    assert params.y_bias_v == pytest.approx(0.105)
    assert params.pm_frequencies_hz == [10.0, 103.0, 203.0]
    assert params.pm_tone_duration_s == pytest.approx(1.2)
    assert params.validate_model() == []
    assert ADAPTER.preflight({}) == []
    # 旧快照没有继承自单点实验的两个跳过频响键时，按默认值补齐后仍可读取。
    legacy = params.to_external()
    for key in ("SKIP_FREQUENCY_RESPONSE", "DEFAULT_RESPONSE_FC_HZ"):
        legacy.pop(key)
    legacy_config = run_format.initial_metadata(params) | {
        "completion_status": "completed", "schema_version": params.schema_version, "parameters": legacy}
    assert run_format.format_block_reason(legacy_config) == ""
    restored = run_format.parameters(legacy_config)
    assert restored.skip_frequency_response is False
    assert restored.default_response_fc_hz == pytest.approx(130.0)
    # 扫描轴自身的拒绝条件。
    assert ADAPTER.preflight({"MAIN_FIELD_CURRENTS_MA": []})
    assert ADAPTER.preflight({"MAIN_FIELD_CURRENTS_MA": [-0.06, -0.06]})
    assert ADAPTER.preflight({"MAIN_FIELD_CURRENTS_MA": [25.0]})            # 超过 ±20 mA 限值
    assert ADAPTER.preflight({"MAIN_FIELD_SETTLE_S": -1.0})


def test_point_params_keep_single_point_key_set():
    params = RfPhaseSensitivityMainFieldScanParams()
    point = params.point_params(-0.058)
    assert set(point.to_external()) == set(point_format.RfPhaseSensitivityParams.external_names())
    assert point.main_field_current_ma == pytest.approx(-0.058)
    assert point.y_rf_vpp == pytest.approx(0.150) and point.y_bias_v == pytest.approx(0.105)
    assert point.schema_version == point_format.RfPhaseSensitivityParams.schema_version
    # 点级运行配置能被单点实验自己的分析入口接受。
    state = run_format.point_state(params, -0.058)
    config = {"experiment_type": point_format.DATA_TYPE, "schema_version": point.schema_version,
              "parameters": point.to_external(), **state, "completion_status": "completed"}
    assert point_format.analysis_block_reason(config) == ""
    assert point_format.parameters(config).main_field_current_ma == pytest.approx(-0.058)
    assert state["predicted"]["pm_sweep_order_hz"] == [10.0, 103.0, 203.0]


def test_stage_keys_cover_visible_parameters():
    params = RfPhaseSensitivityMainFieldScanParams()
    shown = {str(field.metadata["external_name"]) for field in dataclass_fields(params)
             if field.metadata.get("visible", True)}
    displayed = {key for stage in stages.ACQUISITION for key in
                 (stage.parameters if stage.display_parameters is None else stage.display_parameters)}
    assert shown <= displayed
    assert set(stages.MEASUREMENT_KEYS) == set(params.external_names()) - {"RUN_TAG"}
    assert stages.ACQUISITION[-1].dependencies == () and stages.ACQUISITION[-1].id == stages.FINISH_ID
    assert analysis.AnalysisWorkflow.final_id == stages.ANALYSIS[-1].id


def test_analyze_rejects_running_directory(tmp_path):
    params = RfPhaseSensitivityMainFieldScanParams()
    config = run_format.initial_metadata(params) | {"schema_version": params.schema_version,
                                                    "run_tag": params.run_tag,
                                                    "parameters": params.to_external()}
    (tmp_path / "experiment_config.yaml").write_text(yaml.safe_dump(config), encoding="utf-8")
    assert run_format.analysis_block_reason(config) != ""
    with pytest.raises(ValueError, match="未结束"):
        analysis.analyze(tmp_path)
    (tmp_path / "experiment_config.yaml").write_text(
        yaml.safe_dump(config | {"completion_status": "completed"}), encoding="utf-8")
    with pytest.raises(ValueError, match="没有任何扫描点"):
        analysis.analyze(tmp_path)
