"""原始输入、局部诊断与二维分析接线；科学算法保持原实现。"""
from __future__ import annotations
from dataclasses import fields
import hashlib
import json
import math
import os
import matplotlib
matplotlib.use(os.environ.get("MPLBACKEND", "Agg"))
from pathlib import Path
from typing import Any
import numpy as np
import yaml
from scipy import signal as scipy_signal
from ...analysis.noise_spectrum_separation import NoiseSeparationResult, fit_noise_separation
from ...experiment_runtime import check_cancelled
from ...plotting import set_plot_style
from .global_analysis import assess_global_noise_accuracy, fit_global_noise_separation, project_global_noise_separation
from .models import MxMainFieldScopeNoiseSpectrumParams
from .stages import ANALYSIS_KEYS
from . import run_format
from .analysis_plotting import (
    _plot_control_axis,
    _plot_psd_matrix,
    _plot_extracted_spectra,
    _plot_fit_parameters,
    _select_example_indices,
    _plot_fit_examples,
    _plot_global_2d_spectra,
    _plot_global_2d_background,
    _plot_global_2d_residual,
    _plot_global_2d_accuracy,
    _plot_global_2d_examples
)

from .analysis_global_fit import (
    _fit_global_models,
    _global_diagnostics,
    _global_frequency_bands,
    _global_representative_points,
    _save_global_arrays,
)
from .analysis_global_report import (
    _fit_global,
    _global_accuracy_payload,
    _global_background_payload,
    _global_payload_head,
    _plot_global_figures,
    _write_global_reports,
)
from .analysis_inputs import (
    AnalysisQualityError,
    _builtin,
    _load_params,
    _load_waveforms,
    contained,
    fingerprint,
    load_config,
    load_inputs,
    plain,
    resolve_options,
    signature,
)
from .analysis_point_fit import _compute_psd_matrix, _fit_local

def _scan_arrays(
    records: list[dict[str, Any]],
    params: MxMainFieldScopeNoiseSpectrumParams,
) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    """提取扫描点索引与实测数组，并校验保存的主场标定与频率轴。"""
    point_indices = np.asarray([record["point_index"] for record in records], dtype=int)
    saved_control_hz = np.asarray(
        [record["control_frequency_hz"] for record in records], dtype=float
    )
    saved_larmor_hz = np.asarray(
        [record["larmor_frequency_hz"] for record in records], dtype=float
    )
    main_field_current_ma = np.asarray(
        [record["main_field_current_ma"] for record in records], dtype=float
    )
    actual_rate_sa_s = np.asarray(
        [record["actual_rate_sa_s"] for record in records], dtype=float
    )
    scale_used_v_div = np.asarray(
        [record["scale_used_v_div"] for record in records], dtype=float
    )
    calibrated_control_hz = (
        params.main_field_calibration_hz_per_ma * main_field_current_ma
        + params.main_field_calibration_intercept_hz
    )
    if not np.allclose(calibrated_control_hz, saved_control_hz, rtol=0.0, atol=1e-6):
        raise ValueError("原始数据中的主场电流不满足保存的外推标定式")
    if not np.allclose(saved_larmor_hz, saved_control_hz, rtol=0.0, atol=1e-9):
        raise ValueError("原始数据中的 Larmor 频率与控制频率不一致")
    if np.any(np.diff(calibrated_control_hz) <= 0.0):
        raise ValueError("主场控制频率轴必须严格递增")
    return (
        point_indices,
        calibrated_control_hz,
        main_field_current_ma,
        actual_rate_sa_s,
        scale_used_v_div,
    )

def _compute_and_save_psd(
    records: list[dict[str, Any]],
    params: MxMainFieldScopeNoiseSpectrumParams,
    results_dir: Path,
    point_indices: np.ndarray,
    calibrated_control_hz: np.ndarray,
    main_field_current_ma: np.ndarray,
    actual_rate_sa_s: np.ndarray,
    scale_used_v_div: np.ndarray,
) -> tuple[np.ndarray, np.ndarray]:
    """计算 Welch PSD 矩阵并写入 ``psd_matrix.npz``。"""
    frequency_axis_hz, psd_matrix = _compute_psd_matrix(
        records, params.welch_nperseg
    )
    np.savez(
        results_dir / "psd_matrix.npz",
        psd_matrix=psd_matrix,
        frequency_axis_hz=frequency_axis_hz,
        control_frequency_hz=calibrated_control_hz,
        larmor_frequency_hz=calibrated_control_hz,
        main_field_current_ma=main_field_current_ma,
        point_index=point_indices,
        actual_rate_sa_s=actual_rate_sa_s,
        scale_used_v_div=scale_used_v_div,
        welch_nperseg=np.int64(params.welch_nperseg),
    )
    return frequency_axis_hz, psd_matrix

def _plot_primary_figures(
    results_dir: Path,
    params: MxMainFieldScopeNoiseSpectrumParams,
    main_field_current_ma: np.ndarray,
    calibrated_control_hz: np.ndarray,
    frequency_axis_hz: np.ndarray,
    psd_matrix: np.ndarray,
    fit_frequency_axis_hz: np.ndarray,
    fit: NoiseSeparationResult,
) -> list[str]:
    """绘制控制轴、PSD 矩阵、提取谱与拟合参数图，返回文件名单。"""
    return [
        _plot_control_axis(
            results_dir, main_field_current_ma, calibrated_control_hz
        ),
        _plot_psd_matrix(
            results_dir,
            frequency_axis_hz,
            calibrated_control_hz,
            psd_matrix,
            params.control_frequency_stop_hz,
        ),
        _plot_extracted_spectra(
            results_dir, fit_frequency_axis_hz, fit.s_beta, fit.n_s1
        ),
        _plot_fit_parameters(results_dir, fit_frequency_axis_hz, fit),
    ]

def _plot_example_figures(
    results_dir: Path,
    params: MxMainFieldScopeNoiseSpectrumParams,
    calibrated_control_hz: np.ndarray,
    fit_frequency_axis_hz: np.ndarray,
    fit_psd_matrix: np.ndarray,
    fit: NoiseSeparationResult,
) -> list[str]:
    """清理上一轮示例图后按当前频点绘制拟合示例，返回文件名单。"""
    # fit_example 名称随频点变化：先清掉上一轮的全部同名族（PNG/PDF/交互数据），避免残留。
    for stale_example in results_dir.glob("fit_example_*.*"):
        stale_example.unlink()
    return _plot_fit_examples(
        results_dir,
        calibrated_control_hz,
        fit_frequency_axis_hz,
        fit_psd_matrix,
        fit,
        params.fit_example_plot_count,
        params.fit_half_width_hz,
    )
    files.extend(example_files)

def _build_payload(
    run_dir: Path,
    config: dict[str, Any],
    params: MxMainFieldScopeNoiseSpectrumParams,
    records: list[dict[str, Any]],
    calibrated_control_hz: np.ndarray,
    main_field_current_ma: np.ndarray,
    actual_rate_sa_s: np.ndarray,
    frequency_axis_hz: np.ndarray,
    fit_frequency_axis_hz: np.ndarray,
    fit: NoiseSeparationResult,
    fitted_count: int,
    interpolated_count: int,
    example_files: list[str],
    global_payload: dict[str, Any],
    files: list[str],
) -> dict[str, Any]:
    """组装分析输出的兼容负载。"""
    return {
        "success": fitted_count > 0,
        "experiment_id": config.get(
            "experiment_id", "mx-main-field-scope-noise-spectrum"
        ),
        "run_dir": str(run_dir),
        "acquisition_signal": "SDS CH1 PD voltage",
        "control_model": (
            "control_Hz = Larmor_Hz = "
            "K_f_Hz_per_mA * current_mA + f_0mA_Hz"
        ),
        "main_field_calibration": {
            "source_run": params.main_field_calibration_source_run,
            "slope_hz_per_ma": params.main_field_calibration_hz_per_ma,
            "intercept_hz": params.main_field_calibration_intercept_hz,
            "extrapolation_enabled": True,
        },
        "scan": {
            "completed_points": len(records),
            "target_points": params.control_frequency_points,
            "control_start_hz": float(calibrated_control_hz[0]),
            "control_stop_hz": float(calibrated_control_hz[-1]),
            "main_field_current_start_ma": float(main_field_current_ma[0]),
            "main_field_current_stop_ma": float(main_field_current_ma[-1]),
        },
        "welch": {
            "nperseg": params.welch_nperseg,
            "actual_rate_min_sa_s": float(np.min(actual_rate_sa_s)),
            "actual_rate_max_sa_s": float(np.max(actual_rate_sa_s)),
            "frequency_start_hz": float(frequency_axis_hz[0]),
            "frequency_stop_hz": float(frequency_axis_hz[-1]),
        },
        "fit": {
            "model": (
                "D + A*(gamma^2+w^2) / "
                "((gamma^2-w^2+(Omega+dw)^2)^2+4*w^2*gamma^2)"
            ),
            "dc_excluded": True,
            "control_frequency_half_width_hz": params.fit_half_width_hz,
            "frequency_min_hz": float(fit_frequency_axis_hz[0]),
            "frequency_max_hz": float(fit_frequency_axis_hz[-1]),
            "fitted_frequency_points": fitted_count,
            "interpolated_frequency_points": interpolated_count,
            "eligible_frequency_points": int(fit_frequency_axis_hz.size),
            "example_plot_target_count": params.fit_example_plot_count,
            "example_plot_created_count": len(example_files),
        },
        "global_2d_fit": global_payload,
        "files": files,
    }

def _write_reports(results_dir: Path, serializable: dict[str, Any]) -> None:
    """把分析负载同时写成 YAML 与 JSON。"""
    with (results_dir / "analysis.yaml").open("w", encoding="utf-8") as stream:
        yaml.safe_dump(serializable, stream, allow_unicode=True, sort_keys=False)
    with (results_dir / "analysis.json").open("w", encoding="utf-8") as stream:
        json.dump(serializable, stream, ensure_ascii=False, indent=2)

def evaluate(run_dir: Path, params=None) -> dict[str, Any]:
    """只读取指定运行目录中的 PD 原始波形并写入 ``results/``。"""
    set_plot_style("paper")
    run_dir = Path(run_dir).resolve()
    saved_params, config = _load_params(run_dir)
    params = params or saved_params
    raw_dir = run_dir / "raw"
    results_dir = run_dir / "results"
    results_dir.mkdir(parents=True, exist_ok=True)
    records = _load_waveforms(raw_dir)

    (
        point_indices,
        calibrated_control_hz,
        main_field_current_ma,
        actual_rate_sa_s,
        scale_used_v_div,
    ) = _scan_arrays(records, params)
    frequency_axis_hz, psd_matrix = _compute_and_save_psd(
        records,
        params,
        results_dir,
        point_indices,
        calibrated_control_hz,
        main_field_current_ma,
        actual_rate_sa_s,
        scale_used_v_div,
    )
    fit_frequency_axis_hz, fit_psd_matrix, fit = _fit_local(
        params, results_dir, frequency_axis_hz, psd_matrix, calibrated_control_hz, main_field_current_ma)
    global_files, global_payload = _fit_global(
        params, results_dir, records, frequency_axis_hz, psd_matrix, calibrated_control_hz)

    files = [
        "psd_matrix.npz",
        "popt_fit.npz",
        "noise_spectra.npz",
        "noise_spectra.csv",
        "lorentzian_fit_parameters.csv",
    ]
    files.extend(
        _plot_primary_figures(
            results_dir,
            params,
            main_field_current_ma,
            calibrated_control_hz,
            frequency_axis_hz,
            psd_matrix,
            fit_frequency_axis_hz,
            fit,
        )
    )
    files.extend(global_files)
    example_files = _plot_example_figures(
        results_dir,
        params,
        calibrated_control_hz,
        fit_frequency_axis_hz,
        fit_psd_matrix,
        fit,
    )
    files.extend(example_files)

    fitted_count = int(np.count_nonzero(fit.fit_mask))
    interpolated_count = int(np.count_nonzero(fit.interpolated_mask))
    payload = _build_payload(
        run_dir,
        config,
        params,
        records,
        calibrated_control_hz,
        main_field_current_ma,
        actual_rate_sa_s,
        frequency_axis_hz,
        fit_frequency_axis_hz,
        fit,
        fitted_count,
        interpolated_count,
        example_files,
        global_payload,
        files,
    )
    payload["files"].extend(["analysis.yaml", "analysis.json"])
    serializable = _builtin(payload)
    with (results_dir / "analysis.yaml").open("w", encoding="utf-8") as stream:
        yaml.safe_dump(serializable, stream, allow_unicode=True, sort_keys=False)
    with (results_dir / "analysis.json").open("w", encoding="utf-8") as stream:
        json.dump(serializable, stream, ensure_ascii=False, indent=2)
    print(
        f"Mx 主场示波器噪声谱分析完成: {len(records)} 个主场点，"
        f"{fitted_count}/{fit_frequency_axis_hz.size} 个频率点直接拟合成功，"
        f"输出 {len(example_files)} 张示例拟合图"
    )
    return serializable
