"""线圈驱动链路（信号源 → 阻尼电阻 → 线圈 → 采样电阻；1200B 时代中间经功放）的科学算法与绘图，不连接仪器。"""

from __future__ import annotations

import math
import os
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Sequence

import numpy as np


def _use_file_backend() -> None:
    """图形只写文件：绘图前统一用 Agg，避免无显示环境退回 Tk 后端时报 TclError。"""
    import matplotlib

    matplotlib.use(os.environ.get("MPLBACKEND", "Agg"))


@dataclass(frozen=True, slots=True)
class SineFit:
    """v(t) = amplitude·cos(2πft + phase) + offset 的最小二乘拟合。"""

    amplitude: float
    phase_rad: float
    offset: float
    residual_rms: float

    @property
    def quality(self) -> float:
        """1 − 残差 RMS / 正弦 RMS；纯正弦为 1。"""
        return 1.0 - self.residual_rms / (self.amplitude / math.sqrt(2.0))


def fit_sine(time_s: np.ndarray, values: np.ndarray, frequency_hz: float) -> SineFit:
    omega = 2.0 * math.pi * frequency_hz
    design = np.column_stack([np.cos(omega * time_s), np.sin(omega * time_s), np.ones_like(time_s)])
    (a, b, c), *_ = np.linalg.lstsq(design, values, rcond=None)
    residual = values - design @ np.array([a, b, c])
    return SineFit(float(math.hypot(a, b)), float(math.atan2(-b, a)), float(c),
                   float(np.sqrt(np.mean(residual ** 2))))


@dataclass(frozen=True, slots=True)
class TransferPoint:
    frequency_hz: float
    drive_peak_v: float
    current_peak_a: float
    admittance_a_per_v: float
    phase_deg: float
    fit_quality: float


@dataclass(frozen=True, slots=True)
class SineTrace:
    """一帧扫频记录的时域电流与拟合结果，仅供诊断图使用。"""

    frequency_hz: float
    drive_peak_v: float
    time_s: np.ndarray
    current_a: np.ndarray
    fit: SineFit


def point_from_fit(fit: SineFit, frequency_hz: float, drive_peak_v: float) -> TransferPoint:
    """把电流拟合结果折算成传递点。

    相位以同步沿（示波器 t=0）为参考，包含信号源同步（历史运行还含功放）的固定延迟。
    """
    current = fit.amplitude
    return TransferPoint(frequency_hz, drive_peak_v, current, current / drive_peak_v,
                         math.degrees(fit.phase_rad), fit.quality)


def transfer_point(frequency_hz: float, drive_peak_v: float, time_s: np.ndarray,
                   sense_v: np.ndarray, sense_resistor_ohm: float) -> TransferPoint:
    """对电流 I = V_sense / R_sense 做正弦拟合并折算传递点。"""
    return point_from_fit(fit_sine(time_s, sense_v / sense_resistor_ohm, frequency_hz),
                          frequency_hz, drive_peak_v)


def bandwidth_3db(points: Sequence[TransferPoint]) -> float | None:
    """以最低频点为直流参考，返回幅度首次降到 1/√2 的频率（对数插值）；扫频内未降到则为 None。"""
    ordered = sorted(points, key=lambda point: point.frequency_hz)
    reference = ordered[0].admittance_a_per_v
    threshold = reference / math.sqrt(2.0)
    for previous, current in zip(ordered, ordered[1:]):
        if current.admittance_a_per_v < threshold <= previous.admittance_a_per_v:
            fraction = (previous.admittance_a_per_v - threshold) / (
                previous.admittance_a_per_v - current.admittance_a_per_v)
            log_f = math.log10(previous.frequency_hz) + fraction * (
                math.log10(current.frequency_hz) - math.log10(previous.frequency_hz))
            return 10.0 ** log_f
    return None


def _crossing(time_s: np.ndarray, values: np.ndarray, level: float, start: float, rising: bool) -> float:
    """start 之后首次穿越 level 的时刻（线性插值）；找不到抛 ValueError。"""
    index = int(np.searchsorted(time_s, start))
    above = values[index:] >= level if rising else values[index:] <= level
    hits = np.flatnonzero(above)
    if not len(hits):
        raise ValueError(f"t>{start:g} s 内未找到 {level:g} 的穿越")
    k = index + int(hits[0])
    if k == 0:
        return float(time_s[0])
    t0, t1, v0, v1 = time_s[k - 1], time_s[k], values[k - 1], values[k]
    return float(t0 if v1 == v0 else t0 + (level - v0) * (t1 - t0) / (v1 - v0))


@dataclass(frozen=True, slots=True)
class StepMetrics:
    width_s: float
    baseline_a: float
    plateau_a: float
    rise_10_90_s: float
    fall_90_10_s: float
    delay_50_s: float
    overshoot_fraction: float
    peak_a: float
    area_a_s: float


class TruncatedPulse(ValueError):
    """记录窗未包含脉冲的衰减尾部：下降沿指标与含拖尾面积都不可用，该帧应整帧跳过。"""


@dataclass(frozen=True, slots=True)
class StepFit:
    """I(t) = baseline + plateau·(1 − exp(−(t − delay)/τ)) 的阶跃拟合。

    固定延迟（同步与触发点）表现为整段平移，电感表现为一阶曲率，二者在阶跃响应里可分。
    """

    delay_s: float
    tau_s: float
    plateau_a: float
    baseline_a: float
    residual_rms_a: float


def fit_step_edge(time_s: np.ndarray, current_a: np.ndarray, width_s: float) -> StepFit | None:
    """在上升沿窗口内拟合阶跃响应，返回固定延迟 δ 与电感时间常数 τ；样本不足返回 None。"""
    from scipy.optimize import least_squares

    inside = (time_s > -1e-6) & (time_s < width_s)
    if int(inside.sum()) < 20:
        return None
    t, values = time_s[inside], current_a[inside]
    before = t < -0.05e-6
    if int(before.sum()) < 5:
        return None
    baseline = float(np.median(values[before]))
    late = (t >= 0.8 * width_s) & (t <= 0.97 * width_s)
    if int(late.sum()) < 5:
        return None
    plateau = float(np.mean(values[late]))
    if plateau <= baseline:
        return None

    def model(params):
        base, amplitude, delay, tau = params
        ratio = np.clip((t - delay) / tau, -700.0, 700.0)
        return base + amplitude * np.where(t >= delay, 1.0 - np.exp(-ratio), 0.0)

    best = None
    for delay0 in (0.0, -0.2e-6, 0.2e-6):
        for tau0 in (0.3e-6, 0.6e-6, 1.0e-6):
            try:
                candidate = least_squares(lambda params: model(params) - values,
                                          [baseline, plateau - baseline, delay0, tau0],
                                          bounds=([-1.0, 0.0, -1e-6, 1e-9], [1.0, 1.0, 5e-6, 1e-5]),
                                          x_scale="jac")
            except (ValueError, FloatingPointError):
                continue
            if best is None or candidate.cost < best.cost:
                best = candidate
    if best is None:
        return None
    base, amplitude, delay, tau = (float(value) for value in best.x)
    residual = float(np.sqrt(np.mean((model(best.x) - values) ** 2)))
    return StepFit(delay_s=delay, tau_s=tau, plateau_a=base + amplitude, baseline_a=base,
                   residual_rms_a=residual)


def step_metrics(time_s: np.ndarray, current_a: np.ndarray, width_s: float) -> StepMetrics:
    """单个矩形脉冲（同步沿 t=0 开始、宽 width_s）的电流响应指标。"""
    before = time_s < -0.02 * width_s
    if before.sum() < 10:
        raise ValueError("触发前样本不足，无法确定基线")
    baseline = float(np.median(current_a[before]))
    late = (time_s >= 0.8 * width_s) & (time_s <= 0.97 * width_s)
    if late.sum() < 5:
        raise ValueError("脉冲平台样本不足，请加大采样率")
    plateau = float(np.mean(current_a[late]))
    step = plateau - baseline
    if step == 0.0:
        raise ValueError("脉冲平台与基线相同，未测到电流")
    normalized = (current_a - baseline) / step
    t10 = _crossing(time_s, normalized, 0.1, 0.0, True)
    t50 = _crossing(time_s, normalized, 0.5, 0.0, True)
    t90 = _crossing(time_s, normalized, 0.9, 0.0, True)
    try:
        f90 = _crossing(time_s, normalized, 0.9, width_s, False)
        f10 = _crossing(time_s, normalized, 0.1, width_s, False)
    except ValueError as exc:
        raise TruncatedPulse(f"记录窗在 {time_s[-1] * 1e6:g} µs 结束，未包含脉宽 {width_s * 1e6:g} µs "
                             f"之后的衰减尾部（{exc}）；加大 PULSE_WINDOW_MULTIPLE 或 PULSE_MIN_WINDOW_US 重采") from exc
    inside = (time_s >= 0.0) & (time_s <= width_s)
    peak = float(np.max(normalized[inside]))
    window = time_s >= -0.02 * width_s
    area = float(np.trapezoid(current_a[window] - baseline, time_s[window]))
    return StepMetrics(width_s, baseline, plateau, t90 - t10, f10 - f90, t50, peak - 1.0,
                       baseline + peak * step, area)


def pulse_area_table(metrics: Sequence[StepMetrics]) -> list[dict[str, float]]:
    """以最宽脉冲的平台电流为名义电流，比较 ∫I dt（含拖尾）与 I_plateau·width。

    线性 RL 回路里含拖尾的面积守恒，面积偏差反映驱动源压摆/非线性与截断；脉冲是否到达平台另看 peak_fraction。
    短脉冲未到平台时，rise/fall 以本脉冲自身末段为参照，只作诊断；上升时间以最宽脉冲为准。
    """
    reference = max(metrics, key=lambda item: item.width_s)
    rows = []
    for item in sorted(metrics, key=lambda m: m.width_s):
        step = reference.plateau_a - reference.baseline_a
        nominal = step * item.width_s
        rows.append({
            "width_s": item.width_s,
            "area_a_s": item.area_a_s,
            "nominal_area_a_s": nominal,
            "area_deviation_fraction": item.area_a_s / nominal - 1.0,
            "effective_width_s": item.area_a_s / step,
            "rise_10_90_s": item.rise_10_90_s,
            "fall_90_10_s": item.fall_90_10_s,
            "delay_50_s": item.delay_50_s,
            "overshoot_fraction": item.overshoot_fraction,
            "peak_fraction": (item.peak_a - item.baseline_a) / step,
        })
    return rows


def shortest_usable_width(rows: Sequence[dict[str, float]], tolerance: float = 0.02) -> float | None:
    """面积偏差 ≤ tolerance 且峰值达到平台 1−tolerance 的最短实测脉宽；不外推到未测脉宽。"""
    usable = [row["width_s"] for row in rows
              if abs(row["area_deviation_fraction"]) <= tolerance and row["peak_fraction"] >= 1.0 - tolerance]
    return min(usable) if usable else None


def summarize(zero: dict[str, Any], points: Sequence[TransferPoint], steps: Sequence[StepMetrics],
              area_tolerance: float = 0.02) -> dict[str, Any]:
    rows = pulse_area_table(steps) if steps else []
    return {
        "zero_offset": zero,
        "transfer": [asdict(point) for point in points],
        "bandwidth_3db_hz": bandwidth_3db(points) if len(points) > 1 else None,
        "pulse": rows,
        "area_tolerance_fraction": area_tolerance,
        "shortest_usable_pulse_width_s": shortest_usable_width(rows, area_tolerance) if rows else None,
    }


def _thin(time_s: np.ndarray, values: np.ndarray, max_points: int = 2000) -> tuple[np.ndarray, np.ndarray]:
    """等间隔抽点，只用于显示；不参与拟合、指标或结果文件。"""
    step = max(1, int(math.ceil(len(time_s) / max_points)))
    return time_s[::step], values[::step]


def _width_ticks(widths_us: Sequence[float]) -> list[float]:
    """色条刻度取实测脉宽里的 1-2-5 序列值；不足两个时退回最小与最大。"""
    ordered = sorted(set(widths_us))
    ticks = [value for value in ordered
             if any(math.isclose(value, mantissa * 10.0 ** exponent)
                    for mantissa in (1.0, 2.0, 5.0) for exponent in range(-6, 7))]
    return ticks if len(ticks) >= 2 else [ordered[0], ordered[-1]]


def plot_magnitude(summary: dict[str, Any], path: Path) -> Path:
    """传递系数 |I_pk/V_drive,pk| 随频率的单张图，含 −3 dB 参考线与交点。"""
    from lab_workflows.plotting import (COLOR_GRAY, COLOR_OPTIMAL, COLOR_TRAD, format_axis, new_figure,
                                        plot_style_context, save_figure_chart, style_legend)

    _use_file_backend()
    transfer = list(summary.get("transfer") or [])
    if not transfer:
        raise ValueError("没有传递函数数据，无法绘制幅频图")
    frequency = np.array([row["frequency_hz"] for row in transfer])
    admittance = np.array([row["admittance_a_per_v"] for row in transfer]) * 1e3
    with plot_style_context("paper"):
        figure, axis = new_figure()
        axis.semilogx(frequency, admittance, "o-", color=COLOR_OPTIMAL, label="Measured")
        reference = admittance[0] / math.sqrt(2.0)
        axis.axhline(reference, color=COLOR_GRAY, lw=0.8, ls="--", label=r"Reference ($-3$ dB)")
        bandwidth = summary.get("bandwidth_3db_hz")
        if bandwidth:
            axis.plot([bandwidth], [reference], "D", color=COLOR_TRAD, ms=4, ls="none",
                      label=f"$f_{{-3\\,\\mathrm{{dB}}}}$ = {bandwidth * 1e-3:.4g} kHz")
        format_axis(axis, xlabel="Frequency (Hz)", ylabel=r"$|I_\mathrm{pk}/V_\mathrm{drive,pk}|$ (mA/V)")
        style_legend(axis, loc="lower left", fontsize=7)
        return save_figure_chart(figure, path, title="Coil drive transfer function: current per drive voltage")


def plot_phase(summary: dict[str, Any], path: Path) -> Path:
    """电流相对同步沿的相位单张图；相位跨频点展开，避免 −180° 跳变。"""
    from lab_workflows.plotting import COLOR_OPTIMAL, format_axis, new_figure, plot_style_context, save_figure_chart

    _use_file_backend()
    transfer = list(summary.get("transfer") or [])
    if not transfer:
        raise ValueError("没有传递函数数据，无法绘制相位图")
    frequency = np.array([row["frequency_hz"] for row in transfer])
    phase = np.unwrap(np.radians([row["phase_deg"] for row in transfer])) * 180 / math.pi
    with plot_style_context("paper"):
        figure, axis = new_figure()
        axis.semilogx(frequency, phase, "o-", color=COLOR_OPTIMAL)
        format_axis(axis, xlabel="Frequency (Hz)", ylabel="Phase vs sync edge (deg)")
        return save_figure_chart(figure, path, title="Coil drive current phase vs frequency")


def plot_pulse(traces: Sequence[tuple[float, np.ndarray, np.ndarray]],
               fits: dict[float, "StepFit"], path: Path) -> Path:
    """矩形脉冲电流响应单张图；脉宽是连续量，用 viridis 顺序色标 + 色条，不堆叠图例。

    每帧叠画阶跃拟合（同色虚线），并在图上标注拟合得到的固定延迟与时间常数。
    """
    import matplotlib as mpl
    from matplotlib import cm, colors, ticker

    from lab_workflows.plotting import COLOR_OPTIMAL, format_axis, new_figure, plot_style_context, save_figure_chart

    _use_file_backend()
    ordered = sorted(traces, key=lambda item: item[0])
    if not ordered:
        raise ValueError("没有脉冲帧，无法绘制阶跃响应图")
    widths = [width * 1e6 for width, _, _ in ordered]
    with plot_style_context("paper"):
        figure, axis = new_figure(kind="wide")
        cmap = mpl.colormaps["viridis"]
        norm = (colors.LogNorm(vmin=min(widths), vmax=max(widths))
                if len(set(widths)) > 1 else None)
        for width, time_s, current in ordered:
            color = cmap(norm(width * 1e6)) if norm else COLOR_OPTIMAL
            axis.plot(time_s * 1e6, current * 1e3, lw=0.9, color=color)
            fit = fits.get(width)
            if fit is not None:
                ratio = np.clip((time_s - fit.delay_s) / fit.tau_s, -700.0, 700.0)
                model = fit.baseline_a + (fit.plateau_a - fit.baseline_a) * np.where(
                    time_s >= fit.delay_s, 1.0 - np.exp(-ratio), 0.0)
                axis.plot(time_s * 1e6, model * 1e3, lw=0.9, ls="--", color=color)
        if norm is not None:
            bar = figure.colorbar(cm.ScalarMappable(norm=norm, cmap=cmap), ax=axis, pad=0.015)
            bar.set_label("Pulse width (µs)")
            bar.set_ticks(_width_ticks(widths))
            bar.ax.yaxis.set_major_formatter(ticker.FuncFormatter(lambda value, _: f"{value:g}"))
            bar.ax.yaxis.set_minor_formatter(ticker.NullFormatter())
        delays = [fit.delay_s for fit in fits.values() if fit is not None]
        taus = [fit.tau_s for fit in fits.values() if fit is not None]
        if delays and taus:
            axis.text(0.02, 0.97,
                      f"step fit: $\\delta$ = {np.median(delays) * 1e6:+.3f} µs, "
                      f"$\\tau$ = {np.median(taus) * 1e6:.3f} µs",
                      transform=axis.transAxes, va="top", ha="left", fontsize=7,
                      bbox=dict(boxstyle="round,pad=0.2", facecolor="white", edgecolor="none", alpha=0.75))
        format_axis(axis, xlabel="Time from sync edge (µs)", ylabel="Coil current (mA)")
        # 交互模板不采集色标与色条，脉宽这一维信息会丢失；保留 PNG/PDF 作为唯一权威展示。
        return save_figure_chart(figure, path, title="Rectangular pulse current response and step fits",
                                 interactive=False)


def plot_summary(summary: dict[str, Any], step_traces: Sequence[tuple[float, np.ndarray, np.ndarray]],
                 results_dir: Path) -> dict[str, Path]:
    """把汇总拆成单张图写进 results 目录，返回 {名称: 路径}。

    每次只画一个物理量：幅频、相频、脉冲响应各一张，缺对应数据时跳过该张；
    样式按 docs/plotting_style.md 的 paper 配置（无网格、面板无标题、成对导出 PNG/PDF）。
    """
    fits = {row["width_s"]: StepFit(row["delay_s"], row["tau_s"], row["plateau_a"], row["baseline_a"],
                                    row["residual_rms_a"]) for row in summary.get("step_fit") or []}
    written: dict[str, Path] = {}
    if summary.get("transfer"):
        written["coil_drive_transfer"] = plot_magnitude(summary, Path(results_dir) / "coil_drive_transfer.png")
        written["coil_drive_phase"] = plot_phase(summary, Path(results_dir) / "coil_drive_phase.png")
    if step_traces:
        written["coil_drive_pulse"] = plot_pulse(step_traces, fits, Path(results_dir) / "coil_drive_pulse.png")
    return written


def plot_sine_frames(traces: Sequence[SineTrace], path: Path) -> Path:
    """正弦扫频各帧的时域诊断图：实测电流与拟合正弦，横轴为相对同步沿的周期数。

    横轴取 t·f，各频点都以同步沿为零点，相位差直接表现为过零点相对 0 的平移；
    记录窗长度与偏移取自各帧自身的时间轴，不假设触发居中。
    """
    from lab_workflows.plotting import (COLOR_OPTIMAL, COLOR_TRAD, format_axis, new_figure,
                                        plot_style_context, save_figure_chart)

    _use_file_backend()
    traces = list(traces)
    if not traces:
        raise ValueError("没有正弦扫频帧")
    ncols = min(4, len(traces))
    nrows = math.ceil(len(traces) / ncols)
    with plot_style_context("paper"):
        figure, axes = new_figure(nrows=nrows, ncols=ncols, width_mm=190, height_mm=14 + 30 * nrows)
        panels = np.atleast_1d(axes).ravel()
        # 各频点共用纵轴范围：幅值差别（如谐振附近电流下降）才看得见，不被逐面板自动缩放抹平。
        peak_ma = max(float(np.max(np.abs(trace.current_a))) for trace in traces) * 1e3
        amplitude_limit = 1.1 * peak_ma
        for index, axis in enumerate(panels):
            if index >= len(traces):
                axis.set_visible(False)
                continue
            trace = traces[index]
            time_s, current_a = _thin(trace.time_s, trace.current_a)
            fitted = (trace.fit.amplitude * np.cos(2.0 * math.pi * trace.frequency_hz * time_s + trace.fit.phase_rad)
                      + trace.fit.offset)
            cycles = time_s * trace.frequency_hz
            axis.plot(cycles, current_a * 1e3, color=COLOR_OPTIMAL, lw=0.9, label="Measured")
            axis.plot(cycles, fitted * 1e3, color=COLOR_TRAD, lw=0.9, ls="--", label="Fit")
            axis.set_ylim(-amplitude_limit, amplitude_limit)
            frequency_label = (f"{trace.frequency_hz * 1e-3:.4g} kHz" if trace.frequency_hz >= 1e3
                               else f"{trace.frequency_hz:.4g} Hz")
            axis.text(0.03, 0.97,
                      f"f = {frequency_label}\n"
                      f"$|I/V|$ = {trace.fit.amplitude / trace.drive_peak_v * 1e3:.4g} mA/V\n"
                      f"$\\varphi$ = {math.degrees(trace.fit.phase_rad):.4g} deg, $q$ = {trace.fit.quality:.3f}",
                      transform=axis.transAxes, va="top", ha="left", fontsize=5.5,
                      bbox=dict(boxstyle="round,pad=0.15", facecolor="white", edgecolor="none", alpha=0.75))
            axis.tick_params(labelleft=index % ncols == 0, labelbottom=index // ncols == nrows - 1)
            format_axis(axis,
                        xlabel="Cycles from sync edge" if index // ncols == nrows - 1 else "",
                        ylabel="Coil current (mA)" if index % ncols == 0 else "")
        if panels.size:
            handles, labels = panels[0].get_legend_handles_labels()
            figure.legend(handles, labels, loc="outside upper center", ncol=2, fontsize=7)
        # 逐频点网格按行堆叠，超过两个面板时交互模板无法忠实表达，只保存静态图。
        return save_figure_chart(figure, path, title="Sine sweep time-domain diagnostics",
                                 interactive=len(traces) <= 2)
