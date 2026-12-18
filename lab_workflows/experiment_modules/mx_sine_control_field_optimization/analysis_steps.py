"""Mx 正弦控制场最优幅度扫描的离线算法；不连接仪器，不改写 raw。

A03 的圆拟合、工作点选择与 A04 的 |dY/dphi| 回归同时用作采集期判据；分析阶段从原始帧重算
每个 (频率, Vpp) 的斜率，挑出每频率最优点，再用最小二乘把最优幅度拟合成

    V_opt = k_vpp_per_khz · f[kHz] + b_vpp

运行时记录值只作交叉核对，不直接当结论。帧体检、圆拟合、切线指标、细扫斜率与锁相回读
校验与标准 Mx 实验共用 z_chain_common.mx_phase；本实验的细扫斜率取指令相位口径（对圆心
漂移不敏感），标准 Mx 取实测相位口径。绘图与标准 Mx 共用 lab_workflows.plotting 的样式，
图中文字用英文。

以上是快速模式。完整相图模式只核验帧，并按探索档相位整流分析的口径给出逐幅度表
（整周三分量、周期差分最大斜率、细扫 ±2° 局部斜率），不推断最优幅度。
"""
from __future__ import annotations

import hashlib
import json
import math
from pathlib import Path
from typing import Any

import numpy as np
import yaml

from ...experiment_runtime import check_cancelled
from ..z_chain_common import mx_phase
from .models import FINE_SPAN_DEG, FINE_STEP_DEG
from .run_format import (AMPLITUDE_COLUMNS, AMPLITUDE_TABLE, OPTIMUM_PLOT, SLOPE_PLOT, SUMMARY,
                         parameters, read_frame, require_raw_format)

# 帧体检、圆拟合、逐段切线指标与锁相回读校验与标准 Mx 实验共用 z_chain_common.mx_phase；
# 模块级别名保持既有导入路径不变。
frame_quality = mx_phase.frame_quality
circle_fit = mx_phase.circle_fit
phasor_angles_deg = mx_phase.phasor_angles_deg
diagram_metrics = mx_phase.diagram_metrics
choose_working_point = mx_phase.choose_working_point
as_phasors = mx_phase.as_phasors
frame_phasors = mx_phase.frame_phasors
_lockin_state = mx_phase._lockin_state


def fine_offsets() -> np.ndarray:
    """工作点附近等步长细扫的偏移序列（默认 ±5°、步长 1°，共 11 点）。"""
    return mx_phase.fine_offsets(FINE_SPAN_DEG, FINE_STEP_DEG)


def fine_scan_slope(commands_deg, phasors, fit: dict) -> dict:
    """用细扫**指令相位**差回归 |dY/dphi|，并给出最接近切向沿 Y 的那个点。

    回归自变量取指令相位而不是由固定圆心算出的实测相位角：逐幅度点的圆心/相位可能随控制场
    幅度漂移，实测角会把漂移混进斜率；指令相位差对圆心漂移不敏感。实测相位角仍用于选择工作
    点切向点、给出局部切线幅值并与 A03 圆模型互校。
    """
    return mx_phase.fine_scan_slope(commands_deg, phasors, fit, basis="command")


def load_frames(run_dir: Path, labels) -> list[dict]:
    """按标签读取原始 XY 帧并体检；任一帧不合格即中止。"""
    return mx_phase.load_frames(run_dir, labels, read_frame=read_frame)


# 运行时记录斜率与重算斜率相对偏差超过该值即给出告警（不阻止结果出图）。
RUNTIME_SLOPE_RTOL = 0.05
# 同一频率内工作点实测相位角随幅度漂移的告警阈值（度）。
WORKING_POINT_ANGLE_SPREAD_DEG = 2.0
# v2：完整模式 summary 新增逐幅度表 amplitudes；快速模式的算法与输出不变。
ANALYSIS_VERSION = "mx-sine-control-field-optimization-v2"
# 细扫局部斜率的复线性拟合半宽（度）与相位比较容差，取探索档 fine_grid 的口径。
LOCAL_FIT_HALF_DEG = 2.0
_PHASE_EPS_DEG = 1e-7
FRAME_ERRORS = (OSError, ValueError, TypeError, KeyError, EOFError, np.linalg.LinAlgError)


def output_path(run_dir, name):
    """运行目录内的产物路径；越界即拒绝。"""
    root = Path(run_dir).resolve()
    path = (root / name).resolve()
    if path != root and root not in path.parents:
        raise ValueError("输入或产物路径越出运行目录")
    return path


def load_config(run_dir: Path):
    """读取本轮 experiment_config.yaml 与参数快照，不使用当前默认值代替。"""
    with output_path(run_dir, "experiment_config.yaml").open(encoding="utf-8") as stream:
        config = yaml.safe_load(stream)
    require_raw_format(config)
    if config.get("completion_status") == "running":
        raise ValueError("本轮采集仍在写入")
    return config, parameters(config)


def resolve_options(base, options):
    """本实验没有分析覆盖参数；传入任何覆盖值都拒绝。"""
    if options:
        raise ValueError("不支持的分析覆盖值：" + "、".join(sorted(options)))
    return type(base).from_external(base.to_external())


def signature(path):
    return [path.stat().st_size, hashlib.sha256(path.read_bytes()).hexdigest()] if path.is_file() else None


def fingerprint(run_dir):
    """分析输入指纹：运行配置与全部原始帧的大小与摘要。"""
    root = Path(run_dir)
    paths = [output_path(root, "experiment_config.yaml"), *sorted(output_path(root, "raw").glob("*.npz"))]
    return {p.relative_to(root).as_posix(): signature(p) for p in paths}


def _number(value) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    try:
        value = float(value)
    except OverflowError:
        return None
    return value if math.isfinite(value) else None


def _mapping(value):
    return value if isinstance(value, dict) else {}


def _text(value):
    return value if isinstance(value, str) and value.strip() else None


def _labels(values) -> list[str]:
    return [label for label in (_text(item) for item in values or ()) if label]


def _frequency_records(config: dict) -> list[dict]:
    records = []
    for position, item in enumerate(config.get("frequencies") or ()):
        record = _mapping(item)
        frequency = _number(record.get("frequency_hz"))
        labels = _labels(record.get("labels"))
        if frequency is None or not labels:
            continue
        records.append(dict(record, position=position, frequency_hz=frequency, labels=labels))
    return records


def recompute_diagram(run_dir: Path, record: dict) -> dict:
    """从该频率的相图帧重算圆心、半径、切线指标与工作点相位。"""
    frames = load_frames(run_dir, record["labels"])
    phasors = frame_phasors(frames)
    fit = circle_fit(np.real(phasors), np.imag(phasors))
    metrics = diagram_metrics(phasors, fit)
    grid = [float(value) for value in record.get("grid_deg") or ()]
    if len(grid) != phasors.size:
        raise ValueError(f"{record['frequency_hz']:g} Hz 的相位网格与相图帧数不一致")
    chosen = choose_working_point(np.asarray(grid, dtype=float), phasors, fit)
    runtime = _mapping(record.get("working_point"))
    command_deg = _number(runtime.get("command_deg"))
    working_deg = chosen["command_deg"] if command_deg is None else command_deg
    return dict(phasors=phasors, fit=fit, metrics=metrics, grid=grid, chosen=chosen,
                working_command_deg=float(working_deg),
                runtime_working_point=dict(runtime))


def recompute_point(run_dir: Path, row: dict, diagram: dict) -> dict:
    """从该 (频率, Vpp) 的细扫帧重算 |dY/dphi|，并与运行时记录值交叉核对。"""
    labels = _labels(row.get("labels"))
    vpp = _number(row.get("vpp"))
    base = dict(amplitude_index=row.get("amplitude_index"), vpp=vpp, available=False)
    if not labels:
        return dict(base, reason="缺少细扫帧标签")
    if vpp is None:
        return dict(base, reason="缺少有效的幅度设定值")
    try:
        phasors = frame_phasors(load_frames(run_dir, labels))
        commands = [float(value) for value in row.get("commands_deg") or ()]
        if len(commands) != phasors.size:
            raise ValueError("细扫指令相位与帧数不一致")
        slope = fine_scan_slope(commands, phasors, diagram["fit"])
    except FRAME_ERRORS as exc:
        return dict(amplitude_index=row.get("amplitude_index"), vpp=_number(row.get("vpp")),
                    available=False, reason=str(exc))
    runtime = _number(row.get("slope_v_per_rad"))
    runtime_abs = abs(runtime) if runtime is not None else None
    delta = (None if runtime_abs is None
             else float(slope["abs_slope_v_per_rad"] - runtime_abs))
    if delta is None or runtime_abs is None or runtime_abs == 0:
        runtime_consistent = None
    else:
        runtime_consistent = abs(delta) / runtime_abs <= RUNTIME_SLOPE_RTOL
    return dict(amplitude_index=row.get("amplitude_index"), vpp=vpp,
                available=True, reason="", labels=len(labels),
                slope_v_per_rad=slope["slope_v_per_rad"],
                abs_slope_v_per_rad=slope["abs_slope_v_per_rad"],
                residual_v=slope["residual_v"],
                best_phasor_angle_deg=slope["best_phasor_angle_deg"],
                best_cos_phi=slope["best_cos_phi"],
                analytic_v_per_rad=slope["analytic_v_per_rad"],
                runtime_abs_slope_v_per_rad=runtime_abs,
                slope_delta_v_per_rad=delta,
                runtime_consistent=runtime_consistent)


def _working_point_angle_spread(points) -> float | None:
    """同一频率各幅度点工作点实测相位角的圆统计散布（度）；点数不足时不给值。"""
    angles = []
    for point in points:
        if not point.get("available"):
            continue
        angle = _number(point.get("best_phasor_angle_deg"))
        if angle is not None:
            angles.append(angle)
    if len(angles) < 2:
        return None
    radians = np.radians(np.asarray(angles, dtype=float))
    resultant = float(np.hypot(np.mean(np.cos(radians)), np.mean(np.sin(radians))))
    if resultant <= 0:
        return 180.0
    return float(np.degrees(np.sqrt(max(0.0, -2.0 * np.log(resultant)))))


def _conclusion(fit: dict, optima) -> str:
    """把最优幅度-频率的拟合结果写成结论句；拟合不可用时明确说明。"""
    if not fit.get("available"):
        return "有效最优点不足 2 个，无法拟合最优幅度与射频频率的线性关系。"
    slope = float(fit["k_vpp_per_khz"])
    r2 = fit.get("r2")
    if slope <= 0:
        trend = "未观察到最优幅度随频率增长（拟合斜率为负或零）"
    elif r2 is not None and r2 < 0.5:
        trend = "最优幅度随频率的增长关系线性度偏低"
    else:
        trend = "最优幅度随射频频率线性增长"
    edge = any(bool(item.get("available")) and item.get("at_grid_edge") for item in optima)
    edge_text = "；有频点的最优点落在幅度网格边界，需扩大 AMP_STEPS_EACH_SIDE 后复测" if edge else ""
    r2_text = "R² 不可估" if r2 is None else f"R² = {r2:.4f}"
    return (f"{trend}：V_opt = {slope:.5g} Vpp/kHz × f + {float(fit['b_vpp']):.5g} Vpp"
            f"（{r2_text}，{int(fit['points'])} 个频点）{edge_text}。")


def choose_optimum(points, record: dict) -> dict:
    """在该频率的幅度网格上取 |K| 最大的点；落在网格首末点即标记 at_grid_edge。"""
    usable = [point for point in points if point.get("available") and point.get("abs_slope_v_per_rad") is not None]
    base = dict(frequency_hz=float(record["frequency_hz"]),
                sine_vpp_at_diagram=_number(record.get("sine_vpp_target")),
                main_field_current_ma=_number(record.get("main_field_current_ma")),
                points=len(usable))
    if not usable:
        return dict(base, available=False, reason="该频率没有可用的幅度点")
    best = max(usable, key=lambda point: point["abs_slope_v_per_rad"])
    ordered = sorted(usable, key=lambda point: point["vpp"])
    position = next(index for index, point in enumerate(ordered) if point is best)
    at_edge = position in (0, len(ordered) - 1)
    # 最优点结构固定用 frequency_hz / optimum_vpp / slope_v_per_rad / abs_slope_v_per_rad /
    # at_grid_edge 这套键，斜率与采集侧同一算法（fine_scan_slope）算出的同一个值。
    return dict(base, available=True, reason="", optimum_vpp=float(best["vpp"]),
                slope_v_per_rad=best["slope_v_per_rad"],
                abs_slope_v_per_rad=best["abs_slope_v_per_rad"],
                amplitude_index=best.get("amplitude_index"),
                vpp_position=position, vpp_count=len(ordered),
                grid_position=float(position / (len(ordered) - 1)) if len(ordered) > 1 else 0.5,
                at_grid_edge=bool(at_edge),
                neighbour_slopes_v_per_rad=[float(point["abs_slope_v_per_rad"]) for point in ordered])


def fit_optimum_line(optima, params) -> dict:
    """用最优点拟合 V_opt = k·f[kHz] + b，报标准误、R² 与估计值对照。"""
    usable = [item for item in optima
              if item.get("available") and _number(item.get("optimum_vpp")) is not None]
    comparison: dict[str, Any] = dict(est_slope_vpp_per_khz=float(params.est_slope_vpp_per_khz),
                                      est_intercept_vpp=float(params.est_intercept_vpp))
    if len(usable) < 2:
        return dict(available=False, reason="有效最优点少于 2 个，无法拟合斜率与截距",
                    points=len(usable), frequencies_hz=[item["frequency_hz"] for item in usable],
                    comparison=comparison)
    frequency_khz = np.asarray([item["frequency_hz"] for item in usable], dtype=float) / 1000.0
    values = np.asarray([item["optimum_vpp"] for item in usable], dtype=float)
    slope, intercept = np.polyfit(frequency_khz, values, 1)
    residuals = values - (slope * frequency_khz + intercept)
    dof = frequency_khz.size - 2
    spread = float(np.sum((frequency_khz - frequency_khz.mean()) ** 2))
    if dof > 0 and spread > 0:
        variance = float(np.sum(residuals ** 2)) / dof
        slope_se = math.sqrt(variance / spread)
        intercept_se = math.sqrt(variance * (1.0 / frequency_khz.size + frequency_khz.mean() ** 2 / spread))
    else:
        # 频点不够估残差（只有 2 点时自由度为 0）：标准误没有定义，写 None 而不是 NaN；
        # summary.json 与工作流状态都要求严格 JSON（allow_nan=False）。
        slope_se = intercept_se = None
    total = float(np.sum((values - values.mean()) ** 2))
    r2 = float(1.0 - np.sum(residuals ** 2) / total) if total > 0 else None
    comparison.update(
        slope_difference_vpp_per_khz=float(slope - params.est_slope_vpp_per_khz),
        intercept_difference_vpp=float(intercept - params.est_intercept_vpp),
        predicted_vpp=[float(params.predicted_vpp(item["frequency_hz"])) for item in usable],
        optimum_minus_predicted_vpp=[float(item["optimum_vpp"] - params.predicted_vpp(item["frequency_hz"]))
                                     for item in usable],
    )
    return dict(available=True, reason="", points=int(frequency_khz.size),
                k_vpp_per_khz=float(slope), b_vpp=float(intercept),
                k_std_error_vpp_per_khz=slope_se, b_std_error_vpp=intercept_se,
                r2=r2, residual_rms_vpp=float(np.sqrt(np.mean(residuals ** 2))),
                frequencies_hz=[item["frequency_hz"] for item in usable],
                optimum_vpp=[float(item["optimum_vpp"]) for item in usable],
                fitted_vpp=[float(value) for value in slope * frequency_khz + intercept],
                comparison=comparison)


def detail_center(grid, samples) -> float:
    """周期中心差分的分母相同，取复数差的模最大处。"""
    z = np.asarray(samples, dtype=complex)
    if z.shape != (len(grid),) or not np.isfinite(z).all():
        raise ValueError("细扫选点需要完整有限的整周相量")
    return float(grid[np.argmax(np.abs(np.roll(z, -1) - np.roll(z, 1)))])


def phase_decomposition(commands_deg, samples) -> dict:
    """整周相量的等权复傅里叶三分量、相图几何量与周期中心差分最大斜率。

    ``samples`` 是 0° 起、等步长、不含 360° 的逐帧直流相量 Z = X + iY。分解
    Z(φ) = c₀ + c₊₁e^{iφ} + c₋₁e^{−iφ} + …，系数取 fft(Z)/N 的 0、+1、−1 阶，不对 X、Y 单独缩放；
    ``kmax`` 是周期中心差分 |Z_{i+1} − Z_{i−1}|/(2Δφ) 的最大值，所在指令相位与采集侧细扫中心
    （detail_center）同一选点。整周网格只用于定位，kmax 不等同于工作点局部斜率。
    口径与探索档 scripts/mx_sine_control_field_optimization/20261214_phase_rectification/analyze.py
    的 decompose 一致；退化量（圆、零响应等）写 None。
    """
    z = np.asarray(samples, dtype=complex)
    grid = np.asarray(commands_deg, dtype=float)
    if z.ndim != 1 or z.size < 6 or grid.shape != z.shape or not np.isfinite(z).all():
        raise ValueError("整周分解需要与相位网格等长、至少六点的有限相量")
    n = z.size
    coeff = np.fft.fft(z) / n
    centered = z - z.mean()
    _, singular, axes = np.linalg.svd(np.column_stack((centered.real, centered.imag)), full_matrices=False)
    slope = np.abs(np.roll(z, -1) - np.roll(z, 1)) / (4 * np.pi / n)
    plus, minus = float(abs(coeff[1])), float(abs(coeff[-1]))
    high, low = max(plus, minus), min(plus, minus)
    eps = 32 * np.finfo(float).eps * float(np.max(np.abs(z)))
    return dict(
        kmax_v_per_rad=float(slope.max()),
        kmax_command_deg=float(grid[int(slope.argmax())]) if np.ptp(slope) > eps else None,
        c0_v=float(abs(coeff[0])), c_plus1_v=plus, c_minus1_v=minus,
        balanced_v=2 * low, eta=low / high if high > eps else None,
        axis_ratio=float(singular[1] / singular[0]) if singular[0] > eps else None,
        major_axis_deg=(float(np.degrees(np.arctan2(axes[0, 1], axes[0, 0])) % 180)
                        if singular[0] - singular[1] > eps else None),
        relative_phase_deg=float(np.angle(coeff[1] * np.conj(coeff[-1]), deg=True)) if low > eps else None,
        higher_rms_v=float(np.linalg.norm(coeff[2:-1])),
        signed_area_v2=float(np.imag(np.vdot(centered, np.roll(centered, -1))) / 2),
    )


def closure_pct(samples, repeat) -> float | None:
    """回采首点与整周首点之差占整周直径（相量两两最大距离）的百分比；无可辨响应时为 None。"""
    z = np.asarray(samples, dtype=complex)
    diameter = float(np.max(np.abs(z[:, None] - z[None, :])))
    return 100.0 * float(abs(complex(repeat) - z[0])) / diameter if diameter > 0 else None


def local_slope(center_deg, offsets_deg, samples, half_deg=LOCAL_FIT_HALF_DEG) -> dict:
    """连续细扫上逐点做 ±half_deg 复线性拟合 dZ/dφ，取模最大的完整窗口。

    只在两侧都能取满 ±half_deg 的细扫点上选峰，峰落在可选范围首末点时 local_at_edge=True，
    提示真峰可能在细扫区间外。口径与探索档 fine_grid.local_peak（拟合见 fine_compare.fit）一致，
    把其固定的 61 点 ±15° 推广到 DETAIL_SPAN_DEG 指定的任意半宽。
    """
    offsets = np.asarray(offsets_deg, dtype=float)
    z = np.asarray(samples, dtype=complex)
    if offsets.ndim != 1 or z.shape != offsets.shape or not np.isfinite(z).all():
        raise ValueError("细扫局部拟合需要与偏移等长的有限相量")
    candidates = np.flatnonzero((offsets - offsets[0] >= half_deg - _PHASE_EPS_DEG)
                                & (offsets[-1] - offsets >= half_deg - _PHASE_EPS_DEG))
    if not candidates.size:
        raise ValueError(f"细扫区间不足以取 ±{half_deg:g}° 局部窗口")
    fits = []
    for index in candidates:
        keep = np.abs(offsets - offsets[index]) <= half_deg + _PHASE_EPS_DEG
        x = np.deg2rad(offsets[keep] - offsets[index])
        slope, intercept = np.polyfit(x, z[keep], 1)
        residual = z[keep] - intercept - slope * x
        fits.append((float(abs(slope)), float(np.sqrt(np.mean(np.abs(residual) ** 2)))))
    best = int(np.argmax([item[0] for item in fits]))
    offset = float(offsets[candidates[best]])
    return dict(local_slope_v_per_rad=fits[best][0], local_command_deg=float((center_deg + offset) % 360),
                local_offset_deg=offset, local_fit_rms_v=fits[best][1],
                local_at_edge=best in (0, candidates.size - 1))


_NO_LOCAL_FIT = dict(local_slope_v_per_rad=None, local_command_deg=None, local_offset_deg=None,
                     local_fit_rms_v=None, local_at_edge=None)
_AMPLITUDE_NOTES = [
    "amplitudes 每行一个 (频率, 控制幅度)：c0_v、c_plus1_v、c_minus1_v 为整周逐帧直流相量 fft/N 的 0、+1、−1 阶模；"
    "balanced_v = 2·min(|c₊₁|,|c₋₁|)，eta 为两者小大之比，axis_ratio 为去中心相图短长轴奇异值比。",
    "kmax_v_per_rad 为整周网格周期中心差分模的最大值，kmax_command_deg 为其指令相位（即细扫中心），只用于定位；"
    "相图近线段时相隔 180° 的两处差分几乎相等，所在相位会在两者间跳。"
    "local_slope_v_per_rad 为连续细扫上 ±2° 复线性拟合 |dZ/dφ| 的最大值，仅启用细扫的运行有值。",
    "表中各量是实测扫描点上的数值，不做幅度插值或拟合，不推断最优幅度；closure_pct 为回采首点相对整周直径的闭合差。",
]


def _verify_full_scan(run_dir, params, config, results):
    """逐幅度验证独立的完整相位网格，并给出逐幅度表；不将研究性指标用作正式判据。"""
    commands = params.phase_grid_deg
    rows, table = [], []
    for fi, frequency in enumerate(params.frequencies_hz):
        for ai, vpp in enumerate(params.amplitude_grid(frequency)):
            check_cancelled()
            labels = [f"mx_sine_full_{fi:02d}_{ai:02d}_{pi:02d}" for pi in range(len(commands))]
            repeat = f"mx_sine_scan_repeat_{fi:02d}_{ai:02d}"
            frames = load_frames(run_dir, [*labels, repeat])
            for phase, frame in zip((*commands, commands[0]), frames, strict=True):
                meta = frame["metadata"]
                if not all(math.isclose(float(meta[k]), value, abs_tol=1e-8) for k, value in (
                        ("frequency_hz", frequency), ("vpp", vpp), ("command_deg", phase))):
                    raise ValueError(f"{frame['label']} 频率、幅度或相位与整周网格不匹配")
            points = frame_phasors(frames)
            drift = float(abs(points[-1] - points[0]))
            rows.append(dict(frequency_hz=frequency, vpp=vpp, labels=labels, repeat_label=repeat,
                             first_point_drift_v=drift))
            entry = dict(frequency_hz=frequency, vpp=vpp, **phase_decomposition(commands, points[:-1]),
                         first_point_drift_v=drift, closure_pct=closure_pct(points[:-1], points[-1]),
                         **_NO_LOCAL_FIT)
            if params.fine_phase_scan:
                center = detail_center(commands, points[:-1])
                offsets = params.detail_offsets_deg
                detail = [f"mx_sine_detail_{fi:02d}_{ai:02d}_{pi:02d}" for pi in range(len(offsets))]
                detail_frames = load_frames(run_dir, detail)
                for delta, frame in zip(offsets, detail_frames, strict=True):
                    meta = frame["metadata"]
                    if not all(math.isclose(float(meta[k]), value, abs_tol=1e-8) for k, value in (
                            ("frequency_hz", frequency), ("vpp", vpp), ("offset_deg", delta),
                            ("command_deg", (center + delta) % 360))):
                        raise ValueError(f"{frame['label']} 与连续细扫网格不匹配")
                rows[-1].update(detail_center_deg=center, detail_labels=detail)
                entry.update(local_slope(center, offsets, frame_phasors(detail_frames)))
            table.append({key: entry[key] for key, _ in AMPLITUDE_COLUMNS})
    complete = config.get("completion_status") == "completed"
    report = dict(experiment_id=config["experiment_id"], analysis_version=ANALYSIS_VERSION,
                  fine_phase_scan=params.fine_phase_scan,
                  full_phase_scan=True, result_status="complete" if complete else "partial",
                  quality_passed=complete, diagram_count=len(rows),
                  conclusion="逐幅度整周帧核验通过，不推断最优幅度。")
    report[AMPLITUDE_TABLE] = table
    (results / SUMMARY).write_text(json.dumps(dict(report, diagrams=rows, grid_deg=commands,
                                                   method_notes=_AMPLITUDE_NOTES),
                                              ensure_ascii=False, indent=2, allow_nan=False), encoding="utf-8")
    return report


def analyze_data(run_dir: Path, config: dict) -> dict:
    """读原始帧，重算每点斜率、挑最优点并拟合最优幅度-频率线；输出 summary.json 与两张图。"""
    params = parameters(config)
    results = output_path(run_dir, "results")
    results.mkdir(parents=True, exist_ok=True)
    if params.full_phase_scan:
        return _verify_full_scan(run_dir, params, config, results)
    records = _frequency_records(config)
    if not records:
        raise ValueError("运行目录缺少逐频率相图记录，无法分析")
    rows = [_mapping(item) for item in config.get("amplitude_scan") or ()]

    frequencies = []
    optima = []
    warnings: list[str] = []
    for record in records:
        check_cancelled()
        diagram = recompute_diagram(run_dir, record)
        points = [recompute_point(run_dir, row, diagram) for row in rows
                  if math.isclose(_number(row.get("frequency_hz")) or float("nan"),
                                  record["frequency_hz"], rel_tol=1e-9)]
        optimum = choose_optimum(points, record)
        if not optimum["available"]:
            warnings.append(f"{record['frequency_hz']:g} Hz：{optimum['reason']}")
        elif optimum["at_grid_edge"]:
            warnings.append(f"{record['frequency_hz']:g} Hz 的最优点落在幅度网格边界"
                            f"（{optimum['optimum_vpp']:g} Vpp），建议扩大 AMP_STEPS_EACH_SIDE")
        for point in points:
            if point.get("runtime_consistent") is False:
                warnings.append(f"{record['frequency_hz']:g} Hz、{point['vpp']:g} Vpp：重算斜率与运行时记录"
                                f"相差 {point['slope_delta_v_per_rad']:+.5g} V/rad")
        angle_spread = _working_point_angle_spread(points)
        if angle_spread is not None and angle_spread > WORKING_POINT_ANGLE_SPREAD_DEG:
            warnings.append(
                f"{record['frequency_hz']:g} Hz 的工作点实测相位在幅度扫描中漂移 "
                f"{angle_spread:.2f}°；斜率判据已改用指令相位差，但仍需检查圆心/相位随幅度的变化")
        frequencies.append(dict(
            frequency_hz=record["frequency_hz"], position=record["position"],
            working_point_angle_spread_deg=angle_spread,
            main_field_current_ma=_number(record.get("main_field_current_ma")),
            sine_vpp_target=_number(record.get("sine_vpp_target")),
            predicted_vpp=float(params.predicted_vpp(record["frequency_hz"])),
            circle_fit=diagram["fit"], working_point=dict(
                command_deg=diagram["working_command_deg"],
                phasor_angle_deg=diagram["chosen"]["phasor_angle_deg"],
                cos_phi=diagram["chosen"]["cos_phi"],
                local_slope_v_per_rad=diagram["metrics"]["abs_dy_median_v_per_rad"],
                runtime=diagram["runtime_working_point"]),
            diagram_summary=dict(tangent_median_v_per_rad=diagram["metrics"]["tangent_median_v_per_rad"],
                                 tangent_relative_spread=diagram["metrics"]["tangent_relative_spread"],
                                 accepted_count=diagram["metrics"]["accepted_count"],
                                 accepted_total=diagram["metrics"]["accepted_total"],
                                 step_deg_median=diagram["metrics"]["step_deg_median"]),
            points=points, optimum=optimum))
        optima.append(optimum)

    fit = fit_optimum_line(optima, params)
    if not fit["available"]:
        warnings.append(fit["reason"])
    status = _text(config.get("completion_status"))
    # complete 判据与标准 Mx 同一风格：本轮已明确结束、每个配置频点都采到可重算斜率的幅度扫描
    # 且全局拟合可用才记 complete；缺频点或拟合退化都只算 partial。
    covered = {round(float(item["frequency_hz"]), 6) for item in optima if item.get("available")}
    configured = {round(float(value), 6) for value in params.frequencies_hz}
    complete = bool(status == "completed" and fit["available"] and covered == configured
                    and all(item.get("available") for item in optima))
    summary = {
        "run_dir": str(Path(run_dir).resolve()),
        "experiment_id": config.get("experiment_id"),
        "analysis_version": ANALYSIS_VERSION,
        "result_status": "complete" if complete else ("partial" if frequencies else "no_usable_data"),
        "quality_passed": complete and not warnings,
        "advisory_warnings": list(dict.fromkeys(warnings)),
        "calibration_formula": config.get("calibration_formula"),
        "configured_frequencies_hz": list(params.frequencies_hz),
        "amplitude_grid": dict(values_vpp=params.amplitudes_vpp or None,
                               step_vpp=None if params.amplitudes_vpp else float(params.amp_step_vpp),
                               steps_each_side=None if params.amplitudes_vpp else int(params.amp_steps_each_side),
                               point_count=int(params.amplitude_point_count)),
        "fine_scan": dict(span_deg=float(FINE_SPAN_DEG), step_deg=float(FINE_STEP_DEG),
                          point_count=int(fine_offsets().size)),
        "frequencies": frequencies,
        "optimum_vs_frequency": [dict(item) for item in optima],
        "optimum_fit": fit,
        "method_notes": [
            "每个频率先用整周相图定工作点相位，之后该频率所有幅度点固定用该相位，"
            "每个幅度点仍在工作点附近 ±5°（步长 1°）细扫回归 |dY/dφ|。",
            "分析阶段从原始细扫帧重算 |dY/dφ|：回归自变量取细扫指令相位差（对圆心漂移不敏感），"
            "实测相位角用于选切向点并给出局部切线幅值；运行时记录值只作交叉核对。",
            "最优点取该频率 |K| 最大的幅度点；落在这个频率幅度网格首末点时标记 at_grid_edge=True。",
            "全局拟合 V_opt = k·f[kHz] + b 用最小二乘，标准误按残差自由度 n−2 计；只有 2 个频点时"
            "自由度为 0，标准误无定义，写 null（summary.json 与工作流状态都是严格 JSON）。"
            "估计值 EST_SLOPE_VPP_PER_KHZ / EST_INTERCEPT_VPP 只作对照，不参与拟合。",
        ],
    }
    summary["conclusion"] = _conclusion(fit, optima)
    (results / SUMMARY).write_text(
        json.dumps(summary, ensure_ascii=False, indent=2, allow_nan=False), encoding="utf-8")
    _plots(results, summary)
    return compact(summary)


def _plots(directory: Path, summary: dict) -> None:
    """按固定顺序写两张图：每频率斜率曲线族与最优幅度-频率标定线。

    静态图写成同名 PNG/PDF 与 ``.chart.json`` 交互数据，文件名由 run_format 常量给出。
    """
    from ...plotting import save_figure_chart

    check_cancelled()
    save_figure_chart(plot_slope_curves(summary), directory / SLOPE_PLOT,
                      title="|dY/dphi| versus sine control amplitude")
    check_cancelled()
    save_figure_chart(plot_optimum(summary), directory / OPTIMUM_PLOT,
                      title="Optimum sine control amplitude versus RF frequency")


def _pin_aggregate_backend() -> None:
    """图只写文件：统一用 Agg，避免无显示环境退回 Tk 后端时报 TclError。"""
    import os

    import matplotlib

    matplotlib.use(os.environ.get("MPLBACKEND", "Agg"))


def plot_slope_curves(summary: dict):
    """每频率 |K| vs Vpp 曲线族，用星号标出该频率的最优点。"""
    from ...plotting import COLOR_OPTIMAL, format_axis, new_figure, plot_style_context

    _pin_aggregate_backend()
    with plot_style_context("paper"):
        figure, axes = new_figure(kind="standard", nrows=1, ncols=1)
        axis = axes if not isinstance(axes, np.ndarray) else np.ravel(axes)[0]
        for entry in summary["frequencies"]:
            points = [point for point in entry["points"] if point.get("available")]
            if not points:
                continue
            vpp = np.asarray([point["vpp"] for point in points], dtype=float)
            slope = np.asarray([point["abs_slope_v_per_rad"] for point in points], dtype=float) * 1e3
            order = np.argsort(vpp)
            axis.plot(vpp[order], slope[order], "o-", ms=3, lw=1.0,
                      label=f"{entry['frequency_hz'] / 1000:g} kHz")
            optimum = entry["optimum"]
            if optimum.get("available"):
                axis.plot([optimum["optimum_vpp"]], [optimum["abs_slope_v_per_rad"] * 1e3], "*", ms=12,
                          color=COLOR_OPTIMAL, zorder=5)
        format_axis(axis, xlabel="sine control amplitude (Vpp)", ylabel="|dY/dphi| (mV/rad)")
        axis.set_title("working-point slope versus sine control amplitude")
        axis.legend(loc="best", fontsize=6)
        return figure


def plot_optimum(summary: dict):
    """V_opt vs f：实测最优点、最小二乘拟合线与估计线。"""
    from ...plotting import COLOR_GRAY, COLOR_OPTIMAL, COLOR_TRAD, format_axis, new_figure, plot_style_context

    _pin_aggregate_backend()
    with plot_style_context("paper"):
        figure, axes = new_figure(kind="standard", nrows=1, ncols=1)
        axis = axes if not isinstance(axes, np.ndarray) else np.ravel(axes)[0]
        measured = [item for item in summary["optimum_vs_frequency"] if item.get("available")]
        frequency_khz = np.asarray([item["frequency_hz"] for item in measured], dtype=float) / 1000.0
        values = np.asarray([item["optimum_vpp"] for item in measured], dtype=float)
        edges = np.asarray([bool(item.get("at_grid_edge")) for item in measured], dtype=bool)
        axis.plot(frequency_khz, values, "o", ms=5, color=COLOR_OPTIMAL, label="measured optimum")
        if np.any(edges):
            axis.plot(frequency_khz[edges], values[edges], "x", ms=9, color=COLOR_TRAD,
                      label="grid edge hit")
        fit = summary["optimum_fit"]
        # r2 在标准误不可估（只有 2 个频点）时写 None：这里要能安全地出图。
        r2 = fit.get("r2")
        r2_text = "R2 = n/a" if r2 is None else f"R2 = {r2:.4f}"
        if fit.get("available"):
            span = np.asarray([float(frequency_khz.min()), float(frequency_khz.max())], dtype=float)
            axis.plot(span, fit["k_vpp_per_khz"] * span + fit["b_vpp"], "-", lw=1.2, color=COLOR_OPTIMAL,
                      label=f"fit: k = {fit['k_vpp_per_khz']:.4g} Vpp/kHz, b = {fit['b_vpp']:.4g} Vpp, "
                            f"{r2_text}")
        comparison = (summary.get("optimum_fit") or {}).get("comparison") or {}
        if comparison:
            est_slope = comparison.get("est_slope_vpp_per_khz")
            est_intercept = comparison.get("est_intercept_vpp")
            if est_slope is not None and est_intercept is not None:
                span = np.asarray([float(frequency_khz.min()), float(frequency_khz.max())], dtype=float) \
                    if frequency_khz.size else np.asarray([1.0, 20.0])
                axis.plot(span, est_slope * span + est_intercept, "--", lw=1.0, color=COLOR_GRAY,
                          label=f"estimate: k = {est_slope:.4g} Vpp/kHz, b = {est_intercept:.4g} Vpp")
        format_axis(axis, xlabel="RF frequency (kHz)", ylabel="optimum sine control amplitude (Vpp)")
        axis.set_title("optimum amplitude versus frequency")
        axis.legend(loc="best", fontsize=6)
        return figure


def compact(summary: dict) -> dict:
    """会话状态只保存结论与关键标量，逐点数组留在 results/summary.json。"""
    fit = summary.get("optimum_fit") or {}
    return {
        "result_status": summary["result_status"],
        "quality_passed": summary["quality_passed"],
        "advisory_warnings": summary["advisory_warnings"],
        "frequencies": [
            dict(frequency_hz=entry["frequency_hz"],
                 optimum_vpp=(entry["optimum"] or {}).get("optimum_vpp"),
                 optimum_slope_v_per_rad=(entry["optimum"] or {}).get("abs_slope_v_per_rad"),
                 at_grid_edge=(entry["optimum"] or {}).get("at_grid_edge"),
                 working_point_deg=(entry["working_point"] or {}).get("command_deg"),
                 working_point_angle_spread_deg=entry.get("working_point_angle_spread_deg"))
            for entry in summary["frequencies"]],
        "optimum_fit": {key: fit.get(key) for key in
                        ("available", "points", "k_vpp_per_khz", "b_vpp", "k_std_error_vpp_per_khz",
                         "b_std_error_vpp", "r2", "residual_rms_vpp", "comparison")},
    }
