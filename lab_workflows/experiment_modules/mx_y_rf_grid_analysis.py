"""Mx Y RF 二维工作点优化的轴参数化离线分析。"""

from __future__ import annotations

from dataclasses import dataclass
import json
import os
from pathlib import Path
from typing import Any, Callable, TypeVar

import matplotlib
import numpy as np
import yaml

from ..experiment_params import ExperimentParams
from ..plotting import format_axis, new_figure, save_figure, set_plot_style

matplotlib.use(os.environ.get("MPLBACKEND", "Agg"))


ParamsT = TypeVar("ParamsT", bound=ExperimentParams)


@dataclass(frozen=True, slots=True)
class GridAxisSpec:
    """二维结果矩阵一条轴的外部数据契约。"""

    manifest_key: str
    index_key: str
    coordinate_key: str
    axis_label: str
    point_label: str


@dataclass(frozen=True, slots=True)
class GridAnalysisSpec:
    """一个 Mx Y RF 二维优化实验的分析契约。"""

    experiment_id: str
    outer: GridAxisSpec
    inner: GridAxisSpec
    point_record_fields: tuple[str, ...] = ()


def _builtin(value: Any) -> Any:
    if isinstance(value, dict):
        return {str(key): _builtin(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_builtin(item) for item in value]
    if isinstance(value, np.ndarray):
        return value.tolist()
    if isinstance(value, np.generic):
        return value.item()
    return value


def _load_params(
    run_dir: Path,
    params_type: type[ParamsT],
) -> tuple[ParamsT, dict[str, Any]]:
    config_path = run_dir / "experiment_config.yaml"
    if not config_path.exists():
        raise FileNotFoundError(f"未找到实验配置: {config_path}")
    with config_path.open(encoding="utf-8") as stream:
        config = yaml.safe_load(stream) or {}
    params = params_type.from_external(
        config.get("parameters", {}),
        schema_version=int(config.get("schema_version", 1)),
    )
    return params, config


def _plot_heatmap(
    path: Path,
    *,
    inner_axis: np.ndarray,
    outer_axis: np.ndarray,
    values: np.ndarray,
    inner_label: str,
    outer_label: str,
    colorbar_label: str,
) -> None:
    set_plot_style("paper")
    fig, ax = new_figure()
    masked = np.ma.masked_invalid(values)
    image = ax.pcolormesh(
        inner_axis,
        outer_axis,
        masked,
        shading="nearest",
        cmap="viridis", rasterized=True)
    colorbar = fig.colorbar(image, ax=ax)
    colorbar.set_label(colorbar_label)
    format_axis(ax, xlabel=inner_label, ylabel=outer_label)
    if not np.any(np.isfinite(values)):
        ax.text(
            0.5,
            0.5,
            "No valid data",
            transform=ax.transAxes,
            ha="center",
            va="center",
        )
    save_figure(fig, path)


def _point_summary(
    *,
    key: str,
    record: dict[str, Any],
    spec: GridAnalysisSpec,
    evaluation: dict[str, Any] | None,
    analysis_error: str | None,
) -> dict[str, Any]:
    summary: dict[str, Any] = {
        "key": key,
        spec.outer.index_key: int(record[spec.outer.index_key]),
        spec.inner.index_key: int(record[spec.inner.index_key]),
        spec.outer.coordinate_key: float(
            record[spec.outer.coordinate_key]
        ),
        spec.inner.coordinate_key: float(
            record[spec.inner.coordinate_key]
        ),
        "acquisition_status": record.get("status"),
        "valid": False,
        "invalid_reasons": [],
        "warnings": [],
    }
    for field in spec.point_record_fields:
        if record.get(field) is not None:
            summary[field] = _builtin(record[field])
    if analysis_error is not None:
        summary["invalid_reasons"] = [analysis_error]
        return summary
    assert evaluation is not None
    summary["valid"] = bool(evaluation["valid"])
    summary["invalid_reasons"] = list(evaluation["invalid_reasons"])
    summary["warnings"] = list(evaluation["warnings"])
    response_fit = evaluation["response_fit"]
    summary["response_fit"] = evaluation["response_result"]
    zero_point_linear = evaluation.get("zero_point_linear")
    if zero_point_linear is not None:
        summary["zero_point_local_linear_fit"] = {
            name: value
            for name, value in zero_point_linear.items()
            if name != "mask"
        }
        summary["zero_point_valid"] = bool(
            evaluation["zero_point_valid"]
        )
        summary["zero_point_invalid_reasons"] = list(
            evaluation["zero_point_invalid_reasons"]
        )
        if zero_point_linear["success"]:
            summary["zero_point_slope_v_per_vpp"] = float(
                evaluation["zero_point_slope"]
            )
        zero_point_sensitivity = evaluation.get(
            "zero_point_sensitivity"
        )
        if zero_point_sensitivity is not None:
            zero_flat_success = bool(
                zero_point_sensitivity["flat_detection_success"]
            )
            summary["zero_point_flat_detection"] = {
                "success": zero_flat_success,
                "reason": str(
                    zero_point_sensitivity["flat_detection_reason"]
                ),
                "flat_band_hz": (
                    _builtin(zero_point_sensitivity["flat_band_hz"])
                    if zero_flat_success
                    else None
                ),
            }
            summary[
                "zero_point_flat_median_ft_per_sqrt_hz"
            ] = (
                float(
                    zero_point_sensitivity[
                        "flat_median_ft_per_sqrt_hz"
                    ]
                )
                if evaluation["zero_point_valid"]
                else None
            )
    if response_fit.success:
        summary["primary_slope_v_per_vpp"] = float(
            evaluation["primary_slope"]
        )
        summary["amplitude_equivalent_hwhm_hz"] = (
            float(evaluation["hwhm_hz"])
            if evaluation["hwhm_hz"] is not None
            else None
        )
        sensitivity = evaluation["sensitivity"]
        summary["flat_detection"] = {
            "success": bool(sensitivity["flat_detection_success"]),
            "reason": str(sensitivity["flat_detection_reason"]),
            "flat_band_hz": (
                _builtin(sensitivity["flat_band_hz"])
                if bool(sensitivity["flat_detection_success"])
                else None
            ),
        }
        summary["flat_median_ft_per_sqrt_hz"] = (
            float(sensitivity["flat_median_ft_per_sqrt_hz"])
            if evaluation["valid"]
            else None
        )
    return summary


def _ranking_item(
    summary: dict[str, Any],
    spec: GridAnalysisSpec,
    *,
    zero_point: bool,
) -> dict[str, Any]:
    item = {
        "key": summary["key"],
        spec.outer.coordinate_key: summary[spec.outer.coordinate_key],
        spec.inner.coordinate_key: summary[spec.inner.coordinate_key],
    }
    for field in spec.point_record_fields:
        if field in summary:
            item[field] = summary[field]
    if zero_point:
        item["zero_point_slope_v_per_vpp"] = summary[
            "zero_point_slope_v_per_vpp"
        ]
        item["flat_median_ft_per_sqrt_hz"] = summary[
            "zero_point_flat_median_ft_per_sqrt_hz"
        ]
    else:
        item["flat_median_ft_per_sqrt_hz"] = summary[
            "flat_median_ft_per_sqrt_hz"
        ]
    return item


def _load_grid_axes(
    run_dir: Path,
    params_type: type[ParamsT],
    spec: GridAnalysisSpec,
) -> tuple[ParamsT, dict[str, Any], dict[str, Any], np.ndarray, np.ndarray]:
    """读取运行参数与点清单，返回两条坐标轴。"""
    params, config = _load_params(run_dir, params_type)
    manifest_path = run_dir / "raw" / "point_manifest.yaml"
    if not manifest_path.exists():
        raise FileNotFoundError(f"缺少点状态清单: {manifest_path}")
    with manifest_path.open(encoding="utf-8") as stream:
        manifest = yaml.safe_load(stream) or {}
    outer_axis = np.asarray(
        manifest[spec.outer.manifest_key],
        dtype=float,
    )
    inner_axis = np.asarray(
        manifest[spec.inner.manifest_key],
        dtype=float,
    )
    return params, config, manifest, outer_axis, inner_axis


def _new_grid_matrices(
    spec: GridAnalysisSpec,
    shape: tuple[int, int],
) -> dict[str, Any]:
    """创建结果矩阵、验收掩码与逐点字段矩阵。"""
    return {
        "sensitivity": np.full(shape, np.nan, dtype=float),
        "slope": np.full(shape, np.nan, dtype=float),
        "zero_point_sensitivity": np.full(shape, np.nan, dtype=float),
        "zero_point_slope": np.full(shape, np.nan, dtype=float),
        "hwhm": np.full(shape, np.nan, dtype=float),
        "valid": np.zeros(shape, dtype=bool),
        "zero_point_valid": np.zeros(shape, dtype=bool),
        "status": np.full(shape, "pending", dtype="<U32"),
        "extra": {
            field: np.full(shape, np.nan, dtype=float)
            for field in spec.point_record_fields
        },
    }


def _fill_point_record(
    matrices: dict[str, Any],
    spec: GridAnalysisSpec,
    record: dict[str, Any],
    outer_index: int,
    inner_index: int,
    status: str,
) -> None:
    """把点清单中的采集状态与附加字段写入矩阵。"""
    matrices["status"][outer_index, inner_index] = status
    for field, matrix in matrices["extra"].items():
        value = record.get(field)
        if isinstance(value, (int, float)):
            matrix[outer_index, inner_index] = float(value)


def _has_complete_point_files(
    point_raw: Path,
    params: ExperimentParams,
) -> bool:
    """判断单点原始幅度扫描与全部噪声文件是否齐全。"""
    return (
        (point_raw / "amplitude_scan.npz").exists()
        and all(
            (point_raw / f"noise_{index:03d}.npz").exists()
            for index in range(params.noise_n_avg)
        )
    )


def _evaluate_grid_point(
    point_raw: Path,
    params: ExperimentParams,
    record: dict[str, Any],
    status: str,
    *,
    evaluate_point: Callable[..., dict[str, Any]],
) -> tuple[dict[str, Any] | None, str | None]:
    """计算单点评价；采集未完成时给出无效原因。"""
    evaluation = None
    analysis_error = None
    if status == "completed" or _has_complete_point_files(point_raw, params):
        try:
            evaluation = evaluate_point(
                point_raw,
                params,
                include_rejected_fit_diagnostics=True,
            )
        except Exception as exc:
            analysis_error = f"单点分析失败: {exc}"
    else:
        analysis_error = (
            str(record.get("reason"))
            if record.get("reason")
            else f"采集状态为 {status}"
        )
    return evaluation, analysis_error


def _write_grid_point_plot(
    results_dir: Path,
    point_dir: Path,
    params: ExperimentParams,
    spec: GridAnalysisSpec,
    key: str,
    evaluation: dict[str, Any],
    summary: dict[str, Any],
    plot_full_analysis: Callable[..., str | None],
) -> str | None:
    """按单点评价画完整分析图并返回相对路径。"""
    if not (
        "sensitivity" in evaluation
        and "corrected_ft_per_sqrt_hz" in evaluation["sensitivity"]
    ):
        return None
    quality_label = (
        "VALID"
        if evaluation["valid"]
        else "DIAGNOSTIC ONLY - INVALID"
    )
    point_plot = plot_full_analysis(
        results_dir=point_dir,
        params=params,
        amplitude_vpp=evaluation["amplitude_vpp"],
        r_mean_v=evaluation["r_mean_v"],
        fit_mask=evaluation["fit_mask"],
        bad_point_mask=evaluation["bad_point_mask"],
        response_fit=evaluation["response_fit"],
        primary_slope=evaluation["primary_slope"],
        frequency_hz=evaluation["frequency_hz"],
        sensitivity=evaluation["sensitivity"],
        hwhm_hz=evaluation["hwhm_hz"],
        filename="full_analysis.png",
        title=(
            f"{spec.outer.point_label} "
            f"{summary[spec.outer.coordinate_key]:.3f} V, "
            f"{spec.inner.point_label} "
            f"{summary[spec.inner.coordinate_key]:.3f} V | "
            f"{quality_label}"
        ),
    )
    if not point_plot:
        return None
    relative_plot = f"points/{key}/{point_plot}"
    summary["full_analysis_file"] = relative_plot
    return relative_plot


def _update_grid_matrices(
    matrices: dict[str, Any],
    evaluation: dict[str, Any] | None,
    outer_index: int,
    inner_index: int,
) -> None:
    """把已成功响应拟合的单点结果填入矩阵；其余点保持 NaN。"""
    if evaluation is None or not evaluation["response_fit"].success:
        return
    matrices["slope"][outer_index, inner_index] = float(
        evaluation["primary_slope"]
    )
    if evaluation["hwhm_hz"] is not None:
        matrices["hwhm"][outer_index, inner_index] = float(
            evaluation["hwhm_hz"]
        )
    if evaluation["valid"]:
        value = float(
            evaluation["sensitivity"]["flat_median_ft_per_sqrt_hz"]
        )
        if np.isfinite(value):
            matrices["sensitivity"][outer_index, inner_index] = value
            matrices["valid"][outer_index, inner_index] = True
    zero_point_linear = evaluation.get("zero_point_linear")
    if zero_point_linear and zero_point_linear["success"]:
        matrices["zero_point_slope"][outer_index, inner_index] = float(
            evaluation["zero_point_slope"]
        )
    if evaluation.get("zero_point_valid"):
        zero_point_value = float(
            evaluation["zero_point_sensitivity"][
                "flat_median_ft_per_sqrt_hz"
            ]
        )
        if np.isfinite(zero_point_value):
            matrices["zero_point_sensitivity"][
                outer_index,
                inner_index,
            ] = zero_point_value
            matrices["zero_point_valid"][outer_index, inner_index] = True


def _analyze_grid_points(
    raw_dir: Path,
    point_results_dir: Path,
    params: ExperimentParams,
    spec: GridAnalysisSpec,
    manifest: dict[str, Any],
    matrices: dict[str, Any],
    *,
    evaluate_point: Callable[..., dict[str, Any]],
    plot_full_analysis: Callable[..., str | None],
) -> tuple[list[dict[str, Any]], dict[str, dict[str, Any]], list[str]]:
    """逐点评价、画图并落盘单点分析，返回汇总与矩阵更新所需结果。"""
    summaries: list[dict[str, Any]] = []
    evaluations: dict[str, dict[str, Any]] = {}
    point_full_analysis_files: list[str] = []
    for key, record in manifest.get("points", {}).items():
        outer_index = int(record[spec.outer.index_key])
        inner_index = int(record[spec.inner.index_key])
        status = str(record.get("status", "pending"))
        _fill_point_record(
            matrices,
            spec,
            record,
            outer_index,
            inner_index,
            status,
        )
        point_raw = raw_dir / "points" / key
        evaluation, analysis_error = _evaluate_grid_point(
            point_raw,
            params,
            record,
            status,
            evaluate_point=evaluate_point,
        )
        if evaluation is not None:
            evaluations[key] = evaluation
        summary = _point_summary(
            key=key,
            record=record,
            spec=spec,
            evaluation=evaluation,
            analysis_error=analysis_error,
        )
        summaries.append(summary)
        point_dir = point_results_dir / key
        point_dir.mkdir(parents=True, exist_ok=True)
        if evaluation is not None:
            relative_plot = _write_grid_point_plot(
                point_results_dir.parent,
                point_dir,
                params,
                spec,
                key,
                evaluation,
                summary,
                plot_full_analysis,
            )
            if relative_plot:
                point_full_analysis_files.append(relative_plot)
        (point_dir / "analysis.yaml").write_text(
            yaml.safe_dump(
                _builtin(summary),
                allow_unicode=True,
                sort_keys=False,
            ),
            encoding="utf-8",
        )
        _update_grid_matrices(
            matrices,
            evaluation,
            outer_index,
            inner_index,
        )
    return summaries, evaluations, point_full_analysis_files


def _grid_rankings(
    summaries: list[dict[str, Any]],
    spec: GridAnalysisSpec,
) -> tuple[
    list[dict[str, Any]],
    dict[str, Any] | None,
    list[dict[str, Any]],
    dict[str, Any] | None,
]:
    """按平坦中位灵敏度排序普通与零点两套候选。"""
    ranking = sorted(
        (
            _ranking_item(item, spec, zero_point=False)
            for item in summaries
            if item["valid"]
            and item.get("flat_median_ft_per_sqrt_hz") is not None
        ),
        key=lambda item: item["flat_median_ft_per_sqrt_hz"],
    )
    zero_point_ranking = sorted(
        (
            _ranking_item(item, spec, zero_point=True)
            for item in summaries
            if item.get("zero_point_valid")
            and item.get(
                "zero_point_flat_median_ft_per_sqrt_hz"
            ) is not None
        ),
        key=lambda item: item["flat_median_ft_per_sqrt_hz"],
    )
    return (
        ranking,
        ranking[0] if ranking else None,
        zero_point_ranking,
        zero_point_ranking[0] if zero_point_ranking else None,
    )


def _save_grid_results(
    results_dir: Path,
    spec: GridAnalysisSpec,
    outer_axis: np.ndarray,
    inner_axis: np.ndarray,
    matrices: dict[str, Any],
) -> list[str]:
    """保存优化矩阵与五张热图，返回热图文件名清单。"""
    np.savez(
        results_dir / "optimization.npz",
        **{
            spec.outer.manifest_key: outer_axis,
            spec.inner.manifest_key: inner_axis,
            "flat_median_ft_per_sqrt_hz": matrices["sensitivity"],
            "primary_slope_v_per_vpp": matrices["slope"],
            "zero_point_flat_median_ft_per_sqrt_hz": (
                matrices["zero_point_sensitivity"]
            ),
            "zero_point_slope_v_per_vpp": matrices["zero_point_slope"],
            "amplitude_equivalent_hwhm_hz": matrices["hwhm"],
            "valid_mask": matrices["valid"],
            "zero_point_valid_mask": matrices["zero_point_valid"],
            "acquisition_status": matrices["status"],
            **matrices["extra"],
        },
    )
    heatmaps = (
        (
            "sensitivity_heatmap.png",
            matrices["sensitivity"],
            "Sensitivity (fT/√Hz)",
        ),
        (
            "slope_heatmap.png",
            matrices["slope"],
            "Response slope (V/Vpp)",
        ),
        (
            "zero_point_sensitivity_heatmap.png",
            matrices["zero_point_sensitivity"],
            "Zero-point sensitivity (fT/√Hz)",
        ),
        (
            "zero_point_slope_heatmap.png",
            matrices["zero_point_slope"],
            "Zero-point data slope (V/Vpp)",
        ),
        (
            "hwhm_heatmap.png",
            matrices["hwhm"],
            "Amplitude-equivalent HWHM (Hz)",
        ),
    )
    for filename, values, colorbar_label in heatmaps:
        _plot_heatmap(
            results_dir / filename,
            inner_axis=inner_axis,
            outer_axis=outer_axis,
            values=values,
            inner_label=spec.inner.axis_label,
            outer_label=spec.outer.axis_label,
            colorbar_label=colorbar_label,
        )
    return [filename for filename, _, _ in heatmaps]


def _plot_grid_best_points(
    results_dir: Path,
    params: ExperimentParams,
    evaluations: dict[str, dict[str, Any]],
    best: dict[str, Any] | None,
    zero_point_best: dict[str, Any] | None,
    plot_full_analysis: Callable[..., str | None],
) -> tuple[str | None, str | None]:
    """画最优点与零点最优点完整分析图。"""
    best_plot = None
    if best is not None:
        evaluation = evaluations[best["key"]]
        best_plot = plot_full_analysis(
            results_dir=results_dir,
            params=params,
            amplitude_vpp=evaluation["amplitude_vpp"],
            r_mean_v=evaluation["r_mean_v"],
            fit_mask=evaluation["fit_mask"],
            bad_point_mask=evaluation["bad_point_mask"],
            response_fit=evaluation["response_fit"],
            primary_slope=evaluation["primary_slope"],
            frequency_hz=evaluation["frequency_hz"],
            sensitivity=evaluation["sensitivity"],
            hwhm_hz=evaluation["hwhm_hz"],
            filename="best_point_full_analysis.png",
        )
    zero_point_best_plot = None
    if zero_point_best is not None:
        evaluation = evaluations[zero_point_best["key"]]
        zero_point_best_plot = plot_full_analysis(
            results_dir=results_dir,
            params=params,
            amplitude_vpp=evaluation["amplitude_vpp"],
            r_mean_v=evaluation["r_mean_v"],
            fit_mask=evaluation["fit_mask"],
            bad_point_mask=evaluation["bad_point_mask"],
            response_fit=evaluation["response_fit"],
            primary_slope=evaluation["zero_point_slope"],
            frequency_hz=evaluation["frequency_hz"],
            sensitivity=evaluation["zero_point_sensitivity"],
            hwhm_hz=evaluation["hwhm_hz"],
            filename="best_zero_point_full_analysis.png",
            title="Best point | Zero-point measured-data slope method",
            slope_method_label="Zero-point slope",
            local_slope_fit=evaluation["zero_point_linear"],
        )
    return best_plot, zero_point_best_plot


def _grid_result_payload(
    run_dir: Path,
    config: dict[str, Any],
    spec: GridAnalysisSpec,
    matrices: dict[str, Any],
    best: dict[str, Any] | None,
    ranking: list[dict[str, Any]],
    zero_point_best: dict[str, Any] | None,
    zero_point_ranking: list[dict[str, Any]],
    summaries: list[dict[str, Any]],
    point_full_analysis_files: list[str],
    heatmap_files: list[str],
    best_plot: str | None,
    zero_point_best_plot: str | None,
) -> dict[str, Any]:
    """组装优化结果载荷；文件清单与排序保持原顺序。"""
    return {
        "success": best is not None,
        "experiment_id": config.get(
            "experiment_id",
            spec.experiment_id,
        ),
        "run_dir": str(run_dir),
        "objective": "minimize flat_median_ft_per_sqrt_hz",
        "valid_point_count": int(
            np.count_nonzero(matrices["valid"])
        ),
        "total_point_count": int(matrices["valid"].size),
        "best_point": best,
        "ranking": ranking,
        "zero_point_method": {
            "name": "adaptive_zero_point_absolute_linear",
            "description": (
                "Global dispersive fit locates V0; the slope is regressed "
                "from at least five nearest measured R-versus-|V-V0| points "
                "with at least two points on each side."
            ),
            "objective": "minimize flat_median_ft_per_sqrt_hz",
            "success": zero_point_best is not None,
            "valid_point_count": int(
                np.count_nonzero(matrices["zero_point_valid"])
            ),
            "best_point": zero_point_best,
            "ranking": zero_point_ranking,
        },
        "points": summaries,
        "point_full_analysis_files": point_full_analysis_files,
        "plot_profile": "paper",
        "files": [
            "optimization.npz",
            *heatmap_files,
            *point_full_analysis_files,
            *([best_plot] if best_plot else []),
            *(
                [zero_point_best_plot]
                if zero_point_best_plot
                else []
            ),
        ],
    }


def analyze_mx_y_rf_grid(
    run_dir: Path,
    *,
    params_type: type[ParamsT],
    spec: GridAnalysisSpec,
    evaluate_point: Callable[..., dict[str, Any]],
    plot_full_analysis: Callable[..., str | None],
) -> dict[str, Any]:
    """分析任意两条控制轴组成的 Mx Y RF 完整灵敏度网格。"""
    run_dir = Path(run_dir).resolve()
    results_dir = run_dir / "results"
    results_dir.mkdir(parents=True, exist_ok=True)
    point_results_dir = results_dir / "points"
    point_results_dir.mkdir(parents=True, exist_ok=True)
    params, config, manifest, outer_axis, inner_axis = _load_grid_axes(
        run_dir, params_type, spec
    )
    matrices = _new_grid_matrices(spec, (len(outer_axis), len(inner_axis)))
    summaries, evaluations, point_full_analysis_files = (
        _analyze_grid_points(
            run_dir / "raw",
            point_results_dir,
            params,
            spec,
            manifest,
            matrices,
            evaluate_point=evaluate_point,
            plot_full_analysis=plot_full_analysis,
        )
    )
    ranking, best, zero_point_ranking, zero_point_best = _grid_rankings(
        summaries,
        spec,
    )
    heatmap_files = _save_grid_results(
        results_dir,
        spec,
        outer_axis,
        inner_axis,
        matrices,
    )
    best_plot, zero_point_best_plot = _plot_grid_best_points(
        results_dir,
        params,
        evaluations,
        best,
        zero_point_best,
        plot_full_analysis,
    )
    result = _grid_result_payload(
        run_dir,
        config,
        spec,
        matrices,
        best,
        ranking,
        zero_point_best,
        zero_point_ranking,
        summaries,
        point_full_analysis_files,
        heatmap_files,
        best_plot,
        zero_point_best_plot,
    )
    serializable = _builtin(result)
    (results_dir / "optimization.yaml").write_text(
        yaml.safe_dump(serializable, allow_unicode=True, sort_keys=False),
        encoding="utf-8",
    )
    (results_dir / "optimization.json").write_text(
        json.dumps(serializable, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    if best is None:
        raise RuntimeError(
            "未找到可用最优点；请查看 optimization.yaml 中的无效原因"
        )
    return result
