"""主场扫描的离线算法：逐点复用 rf-phase-sensitivity 分析、底噪口径、最优点与汇总出图。

底噪口径固定：把该点的相位灵敏度谱（µrad/√Hz，取全频段 √Lorentzian 回补列）在 1–1000 Hz
内按 1 Hz 一格合并，格内先对 ASD 平方取平均再开方，取数值最低的 100 格（不足时取全部有限格），
报其中位数与基于 MAD 的中位数标准误，与探索脚本 ``scripts/_shared/rf_amplitude_scan_common.py``
的 ``floor_median`` 同一口径。本模块不连接仪器；采集进程内与离线分析调用同一套函数。
"""
from __future__ import annotations

from typing import Any

import csv
import hashlib
import json
import math
from pathlib import Path
import shutil
import time
from uuid import uuid4

import numpy as np

from ...analysis_execution import file_signature as signature
from ...experiment_runtime import check_cancelled, report_runtime_progress
from ...workflow_state import write_state
from ..rf_phase_sensitivity import analysis_steps as point_analysis
from ..rf_phase_sensitivity import run_format as point_format
from . import run_format

ANALYSIS_VERSION = "rf-phase-sensitivity-main-field-scan-v1"
SUMMARY = run_format.SUMMARY
POINT_TABLE = run_format.POINT_TABLE
FLOOR_PLOT = run_format.FLOOR_PLOT
ARTIFACTS = run_format.ARTIFACTS

# 底噪口径：1–1000 Hz、1 Hz 一格、最低 100 格。
FLOOR_LOW_HZ = 1.0
FLOOR_HIGH_HZ = 1000.0
FLOOR_BIN_HZ = 1.0
FLOOR_BIN_COUNT = 100
# 正态下中位数的渐近标准误系数 sqrt(π/2)。
MEDIAN_SE_FACTOR = math.sqrt(math.pi / 2)
# 正态下 MAD 到标准差的换算系数。
MAD_TO_SIGMA = 1.4826
# 点级相位灵敏度谱的列：全频段 √Lorentzian 回补，保证 1–1000 Hz 都有值。
ASD_COLUMN = "phase_asd_lorentzian_urad_per_sqrt_hz"
FREQUENCY_COLUMN = "frequency_hz"

FRAME_ERRORS = (OSError, ValueError, TypeError, KeyError, EOFError)


def output_path(run_dir, name):
    """拒绝越界路径以及原始或派生文件途经的目录联接。"""
    root = Path(run_dir).resolve()
    relative = Path(name)
    path = root / relative
    if relative.anchor or ".." in relative.parts or path.resolve() != path:
        raise ValueError(f"路径越出运行目录或经过联接：{name}")
    return path


def load_config(run_dir):
    config = run_format.read_config(output_path(run_dir, "experiment_config.yaml"))
    if reason := run_format.analysis_block_reason(config):
        raise ValueError(reason)
    return config, run_format.parameters(config)


def resolve_options(base, options):
    """分析使用实验保存的参数快照，不支持覆盖。"""
    if options:
        raise ValueError("离线分析不支持覆盖参数：" + "、".join(sorted(options)))
    return base


def fingerprint(run_dir):
    """按语义绑定整轮配置与全部扫描点的原始输入；忽略分析回写与派生结果。"""
    root = Path(run_dir).resolve()
    config = run_format.read_config(output_path(root, "experiment_config.yaml"))
    if not isinstance(config, dict):
        raise ValueError("运行配置无法读取为 YAML 映射")
    source = {key: value for key, value in config.items() if key not in ("analysis_status", "analysis_error")}
    config_sha = hashlib.sha256(json.dumps(source, sort_keys=True, ensure_ascii=False, default=str).encode()).hexdigest()
    inputs = {}
    for point in run_format.point_directories(root):
        relative = point.relative_to(root).as_posix()
        inputs[f"{relative}/{run_format.POINT_CONFIG}"] = signature(point / run_format.POINT_CONFIG)
        for frame in sorted((point / "raw").glob("*.npz")):
            inputs[f"{relative}/raw/{frame.name}"] = signature(frame)
    return dict(analysis_version=ANALYSIS_VERSION, config_sha256=config_sha, inputs=inputs)


def read_phase_spectrum(point_dir) -> tuple[np.ndarray, np.ndarray]:
    """读取点级相位灵敏度谱（µrad/√Hz）；缺列或无数值时不伪造曲线。"""
    table = Path(point_dir) / "results" / point_format.NOISE_TABLE
    frequency, asd = [], []
    with table.open(encoding="utf-8", newline="") as stream:
        reader = csv.DictReader(stream)
        missing = {FREQUENCY_COLUMN, ASD_COLUMN} - set(reader.fieldnames or ())
        if missing:
            raise ValueError(f"相位灵敏度谱缺少列：{', '.join(sorted(missing))}")
        for row in reader:
            try:
                f_hz, value = float(row[FREQUENCY_COLUMN]), float(row[ASD_COLUMN])
            except (TypeError, ValueError):
                continue
            if math.isfinite(f_hz) and math.isfinite(value):
                frequency.append(f_hz)
                asd.append(value)
    return np.asarray(frequency, dtype=float), np.asarray(asd, dtype=float)


def binned_floor(frequency, asd, *, low_hz=FLOOR_LOW_HZ, high_hz=FLOOR_HIGH_HZ,
                 bin_hz=FLOOR_BIN_HZ, count=FLOOR_BIN_COUNT) -> dict | None:
    """按 1 Hz 合并后取最低 ``count`` 格（不足时取全部有效格）的中位数与中位数标准误。

    标准误用 MAD 估计离散度（1.4826 × MAD），再按 1.2533 σ/√N 折算：谱随频率有系统变化，
    样本标准差会把这部分当成误差。没有任何有效格时不报底噪。
    """
    values = np.asarray(asd, dtype=float)
    freqs = np.asarray(frequency, dtype=float)
    if values.shape != freqs.shape or not values.size:
        return None
    keep = np.isfinite(values) & np.isfinite(freqs) & (values > 0) & (freqs >= low_hz) & (freqs <= high_hz)
    if not keep.any():
        return None
    indices = np.floor((freqs[keep] - low_hz) / bin_hz).astype(int)
    squared = values[keep] ** 2
    bins = np.unique(indices)
    merged = np.sqrt(np.array([squared[indices == index].mean() for index in bins]))
    merged = merged[np.isfinite(merged)]
    if not merged.size:
        return None
    chosen = np.sort(merged)[:count]
    median = float(np.median(chosen))
    mad = float(np.median(np.abs(chosen - median)))
    return dict(median_urad_per_sqrt_hz=median,
                median_se_urad_per_sqrt_hz=MEDIAN_SE_FACTOR * MAD_TO_SIGMA * mad / math.sqrt(chosen.size),
                bins=int(merged.size), used_bins=int(chosen.size),
                lowest_bin_hz=low_hz, highest_bin_hz=low_hz + bin_hz * int(bins.max()) + bin_hz,
                median_of_bins_urad_per_sqrt_hz=float(np.median(merged)))


def analyze_point(point_dir) -> dict:
    """在点目录内重跑 rf-phase-sensitivity 分析并给出底噪与 K₀；帧与输入错误记为资格原因。"""
    root = Path(point_dir).resolve()
    record: dict[str, Any] = dict(point_dir="", directory=str(root),
                  current_ma=None, k0_v_per_rad=None, k0_se_v_per_rad=None,
                  floor_urad_per_sqrt_hz=None, floor_se_urad_per_sqrt_hz=None,
                  floor_bins=None, result_status=None, quality_passed=False, accepted=False, reasons=[])
    config = run_format.read_config(root / run_format.POINT_CONFIG)
    try:
        if reason := point_format.analysis_block_reason(config):
            raise ValueError(reason)
        params = point_format.parameters(config)
        record["current_ma"] = float(params.main_field_current_ma)
        summary = point_analysis.analyze_frames(root, config, params, point_analysis.fingerprint(root))
        record["result_status"] = summary.get("result_status")
        record["quality_passed"] = bool(summary.get("quality_passed"))
        record["warnings"] = list(summary.get("advisory_warnings") or [])
        calibration = summary.get("calibration") or {}
        record["k0_v_per_rad"] = calibration.get("k0_v_per_rad")
        record["k0_se_v_per_rad"] = calibration.get("k0_se_v_per_rad")
        if summary.get("referral_available") is not True:
            record["reasons"].append("相位灵敏度折算不可用")
        else:
            floor = binned_floor(*read_phase_spectrum(root))
            if floor is None:
                record["reasons"].append(f"1–{FLOOR_HIGH_HZ:g} Hz 内没有有限的相位灵敏度格"
                                         "（失谐点 |H|≈0 时回补列为 NaN）")
            else:
                record.update(floor_urad_per_sqrt_hz=floor["median_urad_per_sqrt_hz"],
                              floor_se_urad_per_sqrt_hz=floor["median_se_urad_per_sqrt_hz"],
                              floor_bins=floor["used_bins"], floor_detail=floor)
        if record["result_status"] != "complete":
            record["reasons"].append(f"点级分析未完整：{record['result_status']}")
        if record["k0_v_per_rad"] is None:
            record["reasons"].append("缺少可用 K₀")
        record["accepted"] = (record["result_status"] == "complete" and summary.get("referral_available") is True
                             and record["floor_urad_per_sqrt_hz"] is not None)
    except FRAME_ERRORS as exc:
        record["reasons"].append(f"点级分析失败：{exc}")
        record["result_status"] = record["result_status"] or "failed"
    return record


def select_optimum(points) -> dict | None:
    """底噪最低且分析质量通过的电流；没有合格点返回 None。

    质量通过按点级分析口径：``result_status == complete``（全部配置频点合格且采集完整）
    且相位灵敏度折算可用；单点实验的 advisory 告警只记录，不否决。
    """
    candidates = [item for item in points or ()
                  if item.get("accepted") and isinstance(item.get("floor_urad_per_sqrt_hz"), (int, float))
                  and math.isfinite(item["floor_urad_per_sqrt_hz"])]
    if not candidates:
        return None
    best = min(candidates, key=lambda item: item["floor_urad_per_sqrt_hz"])
    return {key: best.get(key) for key in ("current_ma", "floor_urad_per_sqrt_hz", "floor_se_urad_per_sqrt_hz",
                                           "k0_v_per_rad", "floor_bins", "point_dir")} | {"candidates": len(candidates)}


POINT_COLUMNS = ("index", "point_dir", "current_ma", "accepted", "result_status", "quality_passed",
                 "floor_urad_per_sqrt_hz", "floor_se_urad_per_sqrt_hz", "floor_bins",
                 "k0_v_per_rad", "k0_se_v_per_rad", "reasons", "warnings")


def analyze_points(run_dir, config, params) -> dict:
    """逐点重算相位灵敏度、底噪与 K₀，并写出点汇总表。"""
    root = Path(run_dir).resolve()
    directories = run_format.point_directories(root)
    if not directories:
        raise ValueError("运行目录内没有任何扫描点，无法重算")
    points = []
    start = time.monotonic()
    for index, directory in enumerate(directories):
        check_cancelled()
        record = analyze_point(directory)
        record.update(index=index, point_dir=f"{run_format.POINTS_PARENT}/{directory.name}",
                      reasons="；".join(record.get("reasons") or ()))
        points.append(record)
        done = index + 1
        report_runtime_progress("B01", f"逐点重算 {done}/{len(directories)}：{record['current_ma']} mA",
                                10 + 85 * done / len(directories),
                                estimated_remaining_seconds=(time.monotonic() - start) / done
                                * (len(directories) - done),
                                data={"eta_scope": "当前主场点重算"})
    table = output_path(root, f"results/{POINT_TABLE}")
    _save_point_table(table, points)
    return dict(points=points, optimum=select_optimum(points),
                configured_currents_ma=[float(value) for value in params.main_field_currents_ma])


def _save_point_table(path: Path, points) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="") as stream:
        writer = csv.writer(stream)
        writer.writerow(POINT_COLUMNS)
        for item in points:
            row = []
            for key in POINT_COLUMNS:
                value = item.get(key)
                if isinstance(value, (list, tuple)):
                    value = "；".join(str(entry) for entry in value)
                row.append(value)
            writer.writerow(row)


def floor_figure(points, optimum, *, title="Phase sensitivity floor vs main field current"):
    """画底噪（含中位数标准误）与 K₀ 随主磁场电流的变化；图中文字用英文。"""
    from matplotlib.backends.backend_agg import FigureCanvasAgg
    from matplotlib.figure import Figure

    from ...plotting import figure_size, plot_style_context

    with plot_style_context("paper"):
        fig = Figure(figsize=figure_size("wide", height_mm=88), layout="constrained")
        FigureCanvasAgg(fig)
        ax = fig.add_subplot(111)
        ax_k0 = ax.twinx()
        rows = [item for item in points if isinstance(item.get("current_ma"), (int, float))]
        if not rows:
            ax.text(0.5, 0.5, "No usable scan points", ha="center", va="center", transform=ax.transAxes)
        else:
            current = np.array([item["current_ma"] for item in rows], dtype=float)
            order = np.argsort(current)
            current = current[order]
            rows = [rows[index] for index in order]
            floor = np.array([item.get("floor_urad_per_sqrt_hz") if item.get("floor_urad_per_sqrt_hz") is not None
                              else np.nan for item in rows], dtype=float)
            se = np.array([item.get("floor_se_urad_per_sqrt_hz") if item.get("floor_se_urad_per_sqrt_hz") is not None
                           else np.nan for item in rows], dtype=float)
            k0 = np.array([item.get("k0_v_per_rad") if item.get("k0_v_per_rad") is not None
                           else np.nan for item in rows], dtype=float)
            ax_k0.plot(current, k0, "s--", color="#1f77b4", lw=1.0, ms=4, label="K0 (right axis)")
            ax_k0.set_ylabel("K0 (V/rad)", color="#1f77b4")
            ax_k0.tick_params(axis="y", colors="#1f77b4")
            finite = np.isfinite(floor)
            if finite.any():
                ax.errorbar(current[finite], floor[finite], yerr=se[finite], fmt="o-", color="#d55e00",
                            lw=1.2, ms=4, capsize=2.5, label="Phase sensitivity floor")
            if any(not value for value in finite):
                ax.plot(current[~finite], np.full(int((~finite).sum()), np.nan), "x", color="#999999")
            if optimum and isinstance(optimum.get("current_ma"), (int, float)):
                ax.axvline(optimum["current_ma"], color="#2ca02c", ls=":", lw=1.1)
                ax.annotate(f"optimum {optimum['current_ma']:+.3f} mA\n"
                            f"{optimum['floor_urad_per_sqrt_hz']:.3g} urad/sqrt(Hz)",
                            xy=(optimum["current_ma"], optimum["floor_urad_per_sqrt_hz"]),
                            xytext=(6, 10), textcoords="offset points", fontsize=7, color="#2ca02c")
            # 小范围 K₀ 波动容易触发科学计数偏移，两个纵轴都固定为普通小数。
            for axis in (ax, ax_k0):
                axis.ticklabel_format(axis="y", useOffset=False, style="plain")
            ax.set_xlabel("Main field current (mA)")
            ax.set_ylabel("Phase sensitivity floor (urad/sqrt(Hz))", color="#d55e00")
            ax.tick_params(axis="y", colors="#d55e00")
            ax.grid(alpha=0.3, lw=0.5)
            handles, labels = ax.get_legend_handles_labels()
            handles2, labels2 = ax_k0.get_legend_handles_labels()
            ax.legend(handles + handles2, labels + labels2, fontsize=7.5, loc="best")
        ax.set_title(title, fontsize=9)
        return fig


def publish_summary(run_dir, config, params, result, *, expected_fingerprint) -> dict:
    """原子发布整轮汇总 JSON 与底噪图；输入在计算期间变化时拒绝覆盖。"""
    root = Path(run_dir).resolve()
    points, optimum = result["points"], result["optimum"]
    status = config.get("completion_status")
    accepted = [item for item in points if item.get("accepted")]
    summary = dict(
        experiment_id=run_format.EXPERIMENT_ID, data_type=run_format.DATA_TYPE, analysis_version=ANALYSIS_VERSION,
        input_fingerprint=expected_fingerprint, acquisition_status=status,
        acquisition_failure_reason=config.get("failure_reason"),
        result_status="complete" if optimum else ("partial" if points else "no_usable_data"),
        quality_passed=optimum is not None,
        configured_currents_ma=result["configured_currents_ma"],
        point_count=len(points), accepted_point_count=len(accepted),
        optimum=optimum,
        floor_definition=dict(frequency_range_hz=[FLOOR_LOW_HZ, FLOOR_HIGH_HZ], bin_width_hz=FLOOR_BIN_HZ,
                              lowest_bins=FLOOR_BIN_COUNT, median_se_factor=MEDIAN_SE_FACTOR,
                              mad_to_sigma=MAD_TO_SIGMA, spectrum_column=ASD_COLUMN,
                              aggregation="sqrt(mean(ASD^2)) per 1 Hz bin, then median of the lowest 100 finite "
                                          "bins (all finite bins when fewer); SE = 1.2533 * 1.4826 * MAD / sqrt(n)"),
        points=[{key: item.get(key) for key in POINT_COLUMNS} for item in points],
        method_notes=[
            "每个电流点都重做 rf-phase-sensitivity 的 A03–A06（整周扫描与工作点、局部 K₀、基带频响、无调制噪声），"
            "点级分析与底噪在采集进程内完成，离线分析只读同一个点目录重算。",
            "底噪取全频段 √Lorentzian 回补的相位灵敏度谱：基带频响只在 PM_FREQUENCIES_HZ 覆盖到的频段内插值，"
            "1–1000 Hz 全频段由零频 √Lorentzian 模型回补，因此底噪是含模型回补的口径而不是纯实测值。",
            "最优点要求该点结果完整（result_status == complete）、相位灵敏度折算可用且底噪为有限值；"
            "rf-phase-sensitivity 的 advisory 告警（音调信噪比、低频闭合等）照原样记录，不单独否决最优点。",
        ],
    )
    results = output_path(root, "results")
    results.mkdir(exist_ok=True)
    staging = results / f".main-field-analysis-{uuid4().hex[:8]}"
    staging.mkdir()
    try:
        from ...plotting import save_figure_chart

        write_state(staging / SUMMARY, summary)
        fig = floor_figure(points, optimum)
        axes = [ax for ax in fig.axes if ax.get_visible() and ax.has_data()
                and getattr(ax, "_colorbar", None) is None]
        save_figure_chart(fig, staging / FLOOR_PLOT,
                          title="Phase sensitivity floor and K0 versus main field current",
                          interactive=bool(axes))
        check_cancelled()
        if fingerprint(root) != expected_fingerprint:
            raise ValueError("离线分析期间输入发生变化，请重新执行 B01")
        generated_chart = (staging / run_format.FLOOR_CHART).is_file()
        for name in (*ARTIFACTS, *((run_format.FLOOR_CHART,) if generated_chart else ())):
            if (staging / name).is_file():
                (staging / name).replace(output_path(root, f"results/{name}"))
        # 本次没有可画数据时删除上次分析的交互数据，避免与最新 PNG 不一致。
        if not generated_chart:
            output_path(root, f"results/{run_format.FLOOR_CHART}").unlink(missing_ok=True)
    finally:
        shutil.rmtree(staging, ignore_errors=True)
    return {key: value for key, value in summary.items() if key != "input_fingerprint"}
