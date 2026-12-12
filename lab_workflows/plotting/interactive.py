"""科研交互图的 Plotly 构建、降采样与 Sidecar 导出。

模块导入不依赖 Plotly；仅创建图对象或序列化时按需导入。导出的 JSON 遵循
``tools/report_builder/CONTRACTS.md`` 的 Schema v1，可被 HTML 构建器直接内联。
"""

from __future__ import annotations

import hashlib
import json
import os
import tempfile
import warnings
from dataclasses import dataclass
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import numpy as np

from .poster_style import (
    COLOR_BROWN,
    COLOR_CYAN,
    COLOR_GRAY,
    COLOR_GREEN,
    COLOR_OPTIMAL,
    COLOR_ORANGE,
    COLOR_PURPLE,
    COLOR_TRAD,
)

SCHEMA_VERSION: int = 1
WONG_PALETTE: tuple[str, ...] = (
    COLOR_OPTIMAL,
    COLOR_TRAD,
    COLOR_GREEN,
    COLOR_ORANGE,
    COLOR_PURPLE,
    COLOR_CYAN,
    COLOR_GRAY,
    COLOR_BROWN,
)


@dataclass(frozen=True)
class ChartSeries:
    """一条曲线；误差棒沿用 Plotly 的 data 字典协议。"""

    name: str
    x: Any
    y: Any
    color: str | None = None
    mode: str = "lines+markers"
    line_dash: str = "solid"
    error_x: dict[str, Any] | None = None
    error_y: dict[str, Any] | None = None
    customdata: Any = None
    hovertemplate: str | None = None


@dataclass(frozen=True)
class MarkerSpec:
    """面板中的垂直参考线或近最优区间。"""

    kind: str
    value: float
    high: float | None = None
    color: str = "#777777"
    dash: str = "dash"
    label: str = ""


@dataclass(frozen=True)
class PanelSpec:
    """一个绘图面板；静态图与交互图共享同一份数据与轴定义。"""

    title: str
    xaxis_title: str
    yaxis_title: str
    series: tuple[ChartSeries, ...]
    x_log: bool = False
    y_log: bool = False
    markers: tuple[MarkerSpec, ...] = ()
    showlegend: bool = True


@dataclass(frozen=True)
class ChartSpec:
    """静态图与 Plotly Sidecar 的单一构建描述。"""

    output: Path
    panels: tuple[PanelSpec, ...]
    rows: int = 1
    cols: int = 1
    title: str = ""
    height: int = 520
    source_script: str = ""
    data_sources: tuple[str, ...] = ()


@dataclass(frozen=True)
class ChartArtifacts:
    static_path: Path
    sidecar_path: Path
    points: int


def _validate_chart_spec(spec: ChartSpec) -> None:
    if spec.rows < 1 or spec.cols < 1 or len(spec.panels) != spec.rows * spec.cols:
        raise ValueError("panels 数量必须等于 rows × cols")
    if spec.output.suffix.lower() not in {".png", ".pdf", ".svg"}:
        raise ValueError("静态图输出必须是 .png、.pdf 或 .svg")
    if spec.height < 200:
        raise ValueError("height 不能小于 200")
    for panel in spec.panels:
        if not panel.series:
            raise ValueError(f"面板缺少曲线：{panel.title}")
        for series in panel.series:
            x_array, y_array = _paired_arrays(series.x, series.y, series.name)
            if not np.all(np.isfinite(x_array)) or not np.all(np.isfinite(y_array)):
                raise ValueError(f"曲线包含非有限值：{series.name}")
            if panel.x_log and np.any(x_array <= 0):
                raise ValueError(f"对数 X 轴要求正数：{series.name}")
            if panel.y_log and np.any(y_array <= 0):
                raise ValueError(f"对数 Y 轴要求正数：{series.name}")
            for error_key, values in (("error_x", x_array), ("error_y", y_array)):
                error = getattr(series, error_key)
                if not error:
                    continue
                if error.get("type", "data") != "data":
                    raise ValueError(f"{error_key} 只支持 type=data")
                for key in ("array", "arrayminus"):
                    if key in error:
                        error_array = np.asarray(error[key], dtype=float)
                        if error_array.shape != values.shape or not np.all(np.isfinite(error_array)):
                            raise ValueError(f"{series.name} 的 {error_key}.{key} 必须与数据等长且有限")
        for marker in panel.markers:
            if marker.kind not in {"vline", "vspan"}:
                raise ValueError(f"不支持的标记类型：{marker.kind}")
            if marker.kind == "vspan" and (marker.high is None or marker.high < marker.value):
                raise ValueError("vspan 的 high 必须不小于 value")


def _plotly_trace(series: ChartSeries, index: int) -> Any:
    go = _require_plotly()
    options: dict[str, Any] = {
        "name": series.name,
        "mode": series.mode,
        "marker": {"color": series.color or WONG_PALETTE[index % len(WONG_PALETTE)], "size": 6},
        "line": {
            "color": series.color or WONG_PALETTE[index % len(WONG_PALETTE)],
            "width": 2,
            "dash": series.line_dash,
        },
    }
    if series.error_x:
        options["error_x"] = dict(series.error_x)
    if series.error_y:
        options["error_y"] = dict(series.error_y)
    if series.customdata is not None:
        options["customdata"] = series.customdata
    if series.hovertemplate:
        options["hovertemplate"] = series.hovertemplate
    return go.Scatter(x=series.x, y=series.y, **options)


def _build_plotly(spec: ChartSpec) -> Any:
    from plotly.subplots import make_subplots

    compact = spec.rows * spec.cols > 6
    fig = make_subplots(
        rows=spec.rows,
        cols=spec.cols,
        subplot_titles=[panel.title for panel in spec.panels],
        horizontal_spacing=0.08 if compact else 0.08,
        vertical_spacing=0.06 if compact else 0.18 / max(1, spec.rows),
    )
    for index, panel in enumerate(spec.panels):
        row, col = divmod(index, spec.cols)
        # Plotly 的 add_vline/add_vrect 存根把 row/col 标成 str，运行时接受整数子图序号。
        cell: dict[str, Any] = {"row": row + 1, "col": col + 1}
        for series_index, series in enumerate(panel.series):
            fig.add_trace(_plotly_trace(series, series_index), **cell)
        for marker in panel.markers:
            if marker.kind == "vline":
                fig.add_vline(x=marker.value, line_dash=marker.dash, line_color=marker.color, **cell)
            else:
                fig.add_vrect(
                    x0=marker.value, x1=marker.high, fillcolor=marker.color, opacity=0.12,
                    line_width=0, **cell,
                )
        axis_title_size = 9 if compact else 12
        tick_size = 8 if compact else 10
        fig.update_xaxes(
            title_text=panel.xaxis_title, type="log" if panel.x_log else "linear",
            showgrid=panel.x_log, row=row + 1, col=col + 1,
            title_font={"size": axis_title_size}, tickfont={"size": tick_size},
        )
        fig.update_yaxes(
            title_text=panel.yaxis_title, type="log" if panel.y_log else "linear",
            row=row + 1, col=col + 1,
            title_font={"size": axis_title_size}, tickfont={"size": tick_size},
        )
    fig.for_each_annotation(lambda annotation: annotation.update(font={"size": 10 if compact else 14}))
    fig.update_layout(
        height=spec.height,
        template="plotly_white",
        hovermode="closest",
        showlegend=False,
        title_text=spec.title or None,
        title_font={"size": 14 if compact else 17},
        margin={"l": 52 if compact else 64, "r": 20, "t": 30 if not spec.title else 56, "b": 52},
    )
    return fig


def _matplotlib_error(error: dict[str, Any] | None) -> Any:
    if not error:
        return None
    upper = error.get("array")
    lower = error.get("arrayminus")
    if upper is not None and lower is not None:
        return np.vstack((lower, upper))
    return upper if upper is not None else lower


def _matplotlib_dash(dash: str) -> str:
    return {"dash": "dashed", "dot": ":", "dashdot": "-.", "solid": "-"}.get(dash, dash)


def _build_matplotlib(spec: ChartSpec) -> Any:
    import matplotlib.pyplot as plt

    compact = spec.rows * spec.cols > 6
    fig, axes = plt.subplots(
        spec.rows, spec.cols,
        figsize=(5.6 * spec.cols, (3.2 if compact else 3.8) * spec.rows),
        constrained_layout=True, squeeze=False,
    )
    for index, panel in enumerate(spec.panels):
        row, col = divmod(index, spec.cols)
        ax = axes[row][col]
        for series_index, series in enumerate(panel.series):
            color = series.color or WONG_PALETTE[series_index % len(WONG_PALETTE)]
            marker = "o" if "markers" in series.mode else None
            linestyle = _matplotlib_dash(series.line_dash) if "lines" in series.mode else "None"
            ax.errorbar(
                series.x, series.y,
                xerr=_matplotlib_error(series.error_x),
                yerr=_matplotlib_error(series.error_y),
                fmt=marker if marker else "none",
                linestyle=linestyle,
                color=color,
                capsize=4,
                label=series.name or None,
            )
        for marker_spec in panel.markers:
            if marker_spec.kind == "vline":
                ax.axvline(
                    marker_spec.value, color=marker_spec.color,
                    ls=_matplotlib_dash(marker_spec.dash), label=marker_spec.label or None,
                )
            else:
                ax.axvspan(
                    marker_spec.value, marker_spec.high,
                    color=marker_spec.color, alpha=0.12,
                    label=marker_spec.label or None,
                )
        if panel.x_log:
            ax.set_xscale("log")
        if panel.y_log:
            ax.set_yscale("log")
        ax.set(title=panel.title, xlabel=panel.xaxis_title, ylabel=panel.yaxis_title)
        ax.title.set_fontsize(10 if compact else 12)
        ax.xaxis.label.set_fontsize(9 if compact else 11)
        ax.yaxis.label.set_fontsize(9 if compact else 11)
        ax.tick_params(labelsize=8 if compact else 10)
        ax.grid(alpha=0.25, which="both" if panel.x_log or panel.y_log else "major")
        if panel.showlegend and ax.get_legend_handles_labels()[0]:
            ax.legend(fontsize=8)
    return fig


def write_chart(spec: ChartSpec) -> ChartArtifacts:
    """按 ChartSpec 原子输出静态图与同源 Plotly Sidecar。"""
    _validate_chart_spec(spec)
    output = Path(spec.output)
    output.parent.mkdir(parents=True, exist_ok=True)
    sidecar = output.with_suffix(".plotly.json")
    static_handle, static_name = tempfile.mkstemp(
        prefix=f".{output.stem}-", suffix=output.suffix, dir=output.parent
    )
    os.close(static_handle)
    sidecar_handle, sidecar_name = tempfile.mkstemp(
        prefix=f".{output.stem}-", suffix=".plotly.json", dir=output.parent
    )
    os.close(sidecar_handle)
    static_temp = Path(static_name)
    sidecar_temp = Path(sidecar_name)
    fig = None
    try:
        plotly_fig = _build_plotly(spec)
        fig = _build_matplotlib(spec)
        fig.savefig(static_temp, dpi=180)
        save_interactive_plotly(
            plotly_fig,
            sidecar_temp,
            title=spec.title,
            source_script=spec.source_script,
            data_sources=spec.data_sources,
        )
        os.replace(static_temp, output)
        os.replace(sidecar_temp, sidecar)
    finally:
        if fig is not None:
            import matplotlib.pyplot as plt

            plt.close(fig)
        for path in (static_temp, sidecar_temp):
            if path.exists():
                path.unlink()
    return ChartArtifacts(
        static_path=output,
        sidecar_path=sidecar,
        points=sum(len(series.x) for panel in spec.panels for series in panel.series),
    )


def _require_plotly() -> Any:
    """按需导入 Plotly，并在缺失时给出可直接执行的安装提示。"""
    try:
        import plotly.graph_objects as go
    except ImportError as exc:
        raise ImportError(
            "交互绘图需要 Plotly；请安装报告依赖：pip install 'exp-agent[report]'"
        ) from exc
    return go


def _positive_integer(value: int, name: str, *, minimum: int = 1) -> int:
    if isinstance(value, bool) or not isinstance(value, (int, np.integer)):
        raise ValueError(f"{name} 必须是整数")
    if value < minimum:
        raise ValueError(f"{name} 必须不小于 {minimum}")
    return int(value)


def _paired_arrays(x: Any, y: Any, name: str) -> tuple[np.ndarray, np.ndarray]:
    x_array = np.asarray(x, dtype=float)
    y_array = np.asarray(y, dtype=float)
    if x_array.ndim != 1 or y_array.ndim != 1 or x_array.size != y_array.size:
        raise ValueError(f"{name} 必须是一维且长度相同的数组")
    if x_array.size == 0:
        raise ValueError(f"{name} 不能为空")
    return x_array, y_array


def _sorted_arrays(x: Any, y: Any) -> tuple[np.ndarray, np.ndarray]:
    x_array, y_array = _paired_arrays(x, y, "采样点")
    if not np.all(np.isfinite(x_array)) or not np.all(np.isfinite(y_array)):
        raise ValueError("采样点必须全部为有限数值")
    order = np.argsort(x_array, kind="stable")
    return x_array[order], y_array[order]


def downsample_lttb(x: Any, y: Any, max_points: int = 2000) -> tuple[np.ndarray, np.ndarray]:
    """用 LTTB 保留曲线形状；输入按 x 稳定排序，首末点始终保留。

    ``max_points`` 是包含首末点的总点数上限。点数不超过上限时返回排序后的副本。
    """
    limit = _positive_integer(max_points, "max_points", minimum=2)
    x_array, y_array = _sorted_arrays(x, y)
    if x_array.size <= limit:
        return x_array, y_array
    if limit == 2:
        return x_array[[0, -1]], y_array[[0, -1]]

    selected = np.empty(limit, dtype=np.intp)
    selected[0], selected[-1] = 0, x_array.size - 1
    every = (x_array.size - 2) / (limit - 2)
    anchor = 0
    for output_index in range(1, limit - 1):
        bucket_start = int((output_index - 1) * every) + 1
        bucket_end = int(output_index * every) + 1
        next_start = int(output_index * every) + 1
        next_end = int((output_index + 1) * every) + 1
        next_end = min(next_end, x_array.size)

        candidates = x_array[bucket_start:bucket_end]
        if candidates.size == 0:
            selected[output_index] = anchor + 1
            anchor = selected[output_index]
            continue
        anchor_x, anchor_y = x_array[anchor], y_array[anchor]
        next_x, next_y = x_array[next_start], y_array[min(next_end - 1, x_array.size - 1)]
        # 三角形面积只差一个与 bucket 内各点无关的常数，可直接比较叉积。
        numerator = np.abs(
            (anchor_x - next_x) * (y_array[bucket_start:bucket_end] - anchor_y)
            - (anchor_x - candidates) * (next_y - anchor_y)
        )
        offset = int(np.argmax(numerator))
        selected[output_index] = bucket_start + offset
        anchor = selected[output_index]
    return x_array[selected], y_array[selected]


def downsample_log_spectrum(
    freq: Any,
    psd: Any,
    *,
    bins_per_decade: int = 200,
    keep_peaks: bool = True,
) -> tuple[np.ndarray, np.ndarray]:
    """按对数频率分箱压缩频谱，正频率输入按稳定顺序返回。

    每十倍频程最多 ``bins_per_decade`` 个箱。``keep_peaks=True`` 保留每箱最大峰及
    首末点；否则取每箱中位数点，适合关注包络而非孤立峰值的频谱。同一频率
    只保留一个代表点，避免在对数轴上退化。
    """
    bins = _positive_integer(bins_per_decade, "bins_per_decade")
    freq_array, psd_array = _sorted_arrays(freq, psd)
    if np.any(freq_array <= 0):
        raise ValueError("对数频率分箱要求 freq 全部为正数")
    # 同一频率先保留首个样本，再分箱；端点也不会重复。
    _, unique_indices = np.unique(freq_array, return_index=True)
    freq_array, psd_array = freq_array[unique_indices], psd_array[unique_indices]
    decade_size = np.log(10.0)
    bin_ids = np.floor(np.log(freq_array) / decade_size * bins).astype(np.int64)
    _, group_starts = np.unique(bin_ids, return_index=True)
    boundaries = np.r_[group_starts, freq_array.size]

    indices: list[int] = []
    for start, end in zip(boundaries[:-1], boundaries[1:]):
        local_offset = (
            int(np.argmax(psd_array[start:end]))
            if keep_peaks
            else int(np.median(np.arange(end - start)))
        )
        indices.append(int(start) + local_offset)
    # 独立于分箱保留频谱两端的频率与幅值。
    for endpoint in (0, freq_array.size - 1):
        if endpoint not in indices:
            indices.append(endpoint)
    indices.sort()

    chosen = np.asarray(indices, dtype=np.intp)
    return freq_array[chosen], psd_array[chosen]


def _hex_to_rgba(color: str, opacity: float) -> str:
    """将十六进制颜色转换为 rgba(...)，其它颜色字符串保持原样。"""
    cleaned = color.strip()
    if cleaned.startswith("#") and len(cleaned) == 7:
        r = int(cleaned[1:3], 16)
        g = int(cleaned[3:5], 16)
        b = int(cleaned[5:7], 16)
        return f"rgba({r},{g},{b},{opacity:.3f})"
    return cleaned


def apply_scientific_layout(
    fig: Any,
    *,
    title: str = "",
    subtitle: str = "",
    xaxis_title: str = "",
    yaxis_title: str = "",
    height: int = 440,
    show_xgrid: bool = False,
    show_ygrid: bool = True,
) -> Any:
    """应用现代科研数据视觉版式（无顶/右框线、极淡水平网格与白底悬浮卡片）。"""
    plot_height = _positive_integer(height, "height")
    font_family = "Inter, 'Segoe UI', 'Helvetica Neue', Arial, sans-serif"
    title_text = (
        f"{title}<br><sup style='color:#64748B;font-size:12px'>{subtitle}</sup>"
        if (title and subtitle)
        else title
    )
    common_tick_font = {"family": font_family, "size": 12, "color": "#64748B"}
    common_title_font = {"family": font_family, "size": 13.5, "color": "#0F172A"}

    fig.update_layout(
        template=None,
        paper_bgcolor="#FFFFFF",
        plot_bgcolor="#FFFFFF",
        font={"family": font_family, "size": 12.5, "color": "#1E242B"},
        height=plot_height,
        margin={"l": 64, "r": 28, "t": 72 if title else 48, "b": 56},
        hovermode="closest",
        hoverlabel={
            "bgcolor": "rgba(255,255,255,0.96)",
            "bordercolor": "#CBD5E1",
            "font": {"family": font_family, "size": 12, "color": "#0F172A"},
        },
        showlegend=True,
        legend={
            "orientation": "h",
            "yanchor": "bottom",
            "y": 1.02,
            "xanchor": "left",
            "x": 0.0,
            "bgcolor": "rgba(255,255,255,0)",
            "borderwidth": 0,
            "font": {"size": 12, "color": "#334155"},
        },
        title={
            "text": title_text,
            "x": 0.01,
            "xanchor": "left",
            "font": {"size": 17, "color": "#0F172A"},
        },
    )
    fig.update_xaxes(
        title_text=xaxis_title,
        showline=True,
        linecolor="#CBD5E1",
        linewidth=1,
        mirror=False,
        showgrid=show_xgrid,
        gridcolor="#F1F5F9",
        gridwidth=1,
        ticks="outside",
        ticklen=4,
        tickwidth=1,
        tickcolor="#CBD5E1",
        zeroline=False,
        tickfont=common_tick_font,
        title_font=common_title_font,
    )
    fig.update_yaxes(
        title_text=yaxis_title,
        showline=False,
        mirror=False,
        showgrid=show_ygrid,
        gridcolor="#EDF2F7",
        gridwidth=1,
        ticks="",
        zeroline=False,
        tickfont=common_tick_font,
        title_font=common_title_font,
    )
    return fig


def add_shaded_band(
    fig: Any,
    x: Any,
    y_low: Any,
    y_high: Any,
    *,
    name: str = "",
    color: str = COLOR_OPTIMAL,
    opacity: float = 0.14,
    row: int | None = None,
    col: int | None = None,
    showlegend: bool = False,
) -> Any:
    """在曲线外围叠加半透明置信带或近最优走廊，支持子图定位。"""
    go = _require_plotly()
    x_arr, y_lo = _paired_arrays(x, y_low, "置信带下界")
    _, y_hi = _paired_arrays(x, y_high, "置信带上界")
    x_poly = np.concatenate([x_arr, x_arr[::-1]])
    y_poly = np.concatenate([y_hi, y_lo[::-1]])
    trace = go.Scatter(
        x=x_poly,
        y=y_poly,
        fill="toself",
        fillcolor=_hex_to_rgba(color, opacity),
        line={"width": 0},
        mode="lines",
        name=name,
        hoverinfo="skip",
        showlegend=showlegend,
    )
    if row is not None and col is not None:
        fig.add_trace(trace, row=row, col=col)
    else:
        fig.add_trace(trace)
    return fig


def add_view_buttons(
    fig: Any,
    buttons: Sequence[dict[str, Any]],
    *,
    x: float = 1.0,
    y: float = 1.14,
    xanchor: str = "right",
    yanchor: str = "top",
) -> Any:
    """为交互图添加顶部右侧轻量分段切换按钮栏。"""
    _require_plotly()
    if not buttons:
        raise ValueError("buttons 不能为空")
    normalized: list[dict[str, Any]] = []
    for index, btn in enumerate(buttons):
        if "label" not in btn or "args" not in btn:
            raise ValueError(f"第 {index + 1} 个视角按钮缺少 label 或 args")
        entry = {
            "label": str(btn["label"]),
            "method": str(btn.get("method") or "update"),
            "args": list(btn["args"]),
        }
        normalized.append(entry)

    existing = list(fig.layout.updatemenus) if getattr(fig.layout, "updatemenus", None) else []
    existing.append(
        {
            "type": "buttons",
            "direction": "right",
            "active": 0,
            "showactive": True,
            "x": x,
            "y": y,
            "xanchor": xanchor,
            "yanchor": yanchor,
            "bgcolor": "#F8FAFC",
            "bordercolor": "#CBD5E1",
            "borderwidth": 1,
            "pad": {"r": 6, "t": 2, "b": 2},
            "font": {"family": "Inter, 'Segoe UI', Arial, sans-serif", "size": 11.5, "color": "#1E293B"},
            "buttons": normalized,
        }
    )
    fig.update_layout(updatemenus=existing)
    return fig


def _trace_color(series: dict[str, Any], index: int) -> str:
    return str(series.get("color") or WONG_PALETTE[index % len(WONG_PALETTE)])


def _trace_name(series: dict[str, Any], index: int) -> str:
    return str(series.get("name") or f"Trace {index + 1}")


def build_xy_errorbar_figure(
    series: Sequence[dict[str, Any]],
    *,
    title: str = "",
    xaxis_title: str = "",
    yaxis_title: str = "",
    x_log: bool = False,
    y_log: bool = False,
) -> Any:
    """构建折线散点图；``error_y``/``error_x`` 原样传给 Plotly。

    每个系列至少含 ``x``、``y``，可含 ``name``、``color``、``mode``。误差棒使用
    Plotly 字典，例如 ``{"type": "data", "array": err, "symmetric": False,
    "arrayminus": err_lower}``；也支持 ``{"type": "data", "value": err}``。
    """
    go = _require_plotly()
    traces = []
    for index, item in enumerate(series):
        x_values, y_values = _paired_arrays(item["x"], item["y"], f"系列 {index + 1}")
        options = {
            key: value
            for key, value in item.items()
            if key not in {"x", "y", "name", "color", "error_x", "error_y"}
        }
        options.setdefault("mode", "lines+markers")
        for error_key in ("error_x", "error_y"):
            if error_key in item:
                options[error_key] = dict(item[error_key])
        traces.append(
            go.Scatter(
                x=x_values,
                y=y_values,
                name=_trace_name(item, index),
                marker={"color": _trace_color(item, index), "size": 6},
                line={"color": _trace_color(item, index), "width": 2},
                **options,
            )
        )
    fig = go.Figure(data=traces)
    apply_scientific_layout(fig, title=title, xaxis_title=xaxis_title, yaxis_title=yaxis_title)
    fig.update_xaxes(type="log" if x_log else "linear")
    fig.update_yaxes(type="log" if y_log else "linear")
    return fig


def build_psd_figure(
    spectra: Sequence[dict[str, Any]],
    *,
    title: str = "",
    xaxis_title: str = "Frequency (Hz)",
    yaxis_title: str = "Phase noise (µrad/√Hz)",
    bins_per_decade: int = 200,
) -> Any:
    """构建双对数 PSD 图，每条频谱先按对数频率分箱保留峰值。"""
    go = _require_plotly()
    traces = []
    for index, spectrum in enumerate(spectra):
        freq, psd = downsample_log_spectrum(
            spectrum["freq"], spectrum["psd"], bins_per_decade=bins_per_decade
        )
        traces.append(
            go.Scatter(
                x=freq,
                y=psd,
                name=_trace_name(spectrum, index),
                mode="lines",
                line={"color": _trace_color(spectrum, index), "width": 2},
            )
        )
    fig = go.Figure(data=traces)
    apply_scientific_layout(
        fig, title=title, xaxis_title=xaxis_title, yaxis_title=yaxis_title, show_xgrid=True
    )
    fig.update_xaxes(type="log")
    fig.update_yaxes(type="log")
    return fig


def build_phasor_figure(
    traces: Sequence[dict[str, Any]],
    *,
    title: str = "",
    equal_aspect: bool = True,
) -> Any:
    """构建复平面相图；``equal_aspect=True`` 时实轴与虚轴等比例并居中。

    每条轨迹至少含 ``x``、``y``，可含 ``name``、``color``。图中始终包含单位圆参考线。
    """
    go = _require_plotly()
    data = [
        go.Scatter(
            x=np.cos(np.linspace(0, 2 * np.pi, 361)),
            y=np.sin(np.linspace(0, 2 * np.pi, 361)),
            name="Unit circle",
            mode="lines",
            line={"color": COLOR_GRAY, "width": 1, "dash": "dash"},
            hoverinfo="skip",
            showlegend=False,
        )
    ]
    for index, trace in enumerate(traces):
        x_values, y_values = _paired_arrays(trace["x"], trace["y"], f"相图轨迹 {index + 1}")
        data.append(
            go.Scatter(
                x=x_values,
                y=y_values,
                name=_trace_name(trace, index),
                mode="lines+markers",
                marker={"color": _trace_color(trace, index), "size": 6},
                line={"color": _trace_color(trace, index), "width": 2},
            )
        )
    fig = go.Figure(data=data)
    apply_scientific_layout(fig, title=title, xaxis_title="Real", yaxis_title="Imaginary", height=520)
    if equal_aspect:
        fig.update_xaxes(scaleanchor="y", scaleratio=1, constrain="domain")
        fig.update_yaxes(scaleanchor="x", scaleratio=1, constrain="domain")
        fig.update_layout(width=520, height=520, margin={"l": 72, "r": 24, "t": 64, "b": 64})
    return fig


def _json_default(value: Any) -> Any:
    if isinstance(value, np.ndarray):
        return value.tolist()
    if isinstance(value, np.generic):
        return value.item()
    raise TypeError(f"无法将 {type(value).__name__} 序列化为 JSON")


def _source_sha256_map(references: Sequence[str]) -> dict[str, str]:
    """为存在的来源文件记录 SHA-256；相对路径按仓库根或当前目录解析。"""
    repo_root = Path(__file__).resolve().parents[2]
    result: dict[str, str] = {}
    for reference in references:
        path = Path(reference)
        candidates = [path] if path.is_absolute() else [repo_root / path, Path.cwd() / path]
        resolved = next((candidate for candidate in candidates if candidate.is_file()), None)
        if resolved is not None:
            result[reference] = hashlib.sha256(resolved.read_bytes()).hexdigest()
    return result


def save_interactive_plotly(
    fig: Any,
    target_path: str | Path,
    *,
    title: str = "",
    subtitle: str = "",
    source_script: str = "",
    data_sources: Sequence[str] = (),
    max_bytes_warn: int = 1_000_000,
) -> Path:
    """按契约一 Schema v1 写出紧凑 Sidecar JSON，返回实际写入路径。

    图片扩展名自动映射为同目录 ``<stem>.plotly.json``；其他扩展名保持不变。
    文件超过 ``max_bytes_warn`` 字节时发出 ``UserWarning``，不截断数据。
    """
    _require_plotly()
    threshold = _positive_integer(max_bytes_warn, "max_bytes_warn")
    output_path = Path(target_path)
    if output_path.suffix.lower() in {".png", ".jpg", ".jpeg", ".svg", ".pdf"}:
        output_path = output_path.with_suffix(".plotly.json")
    plotly_payload = fig.to_plotly_json()
    # Plotly Figure 的 config 不参与 to_plotly_json；在 Schema 包装层补齐轻量交互配置。
    plotly_payload["config"] = {
        "responsive": True,
        "displaylogo": False,
        "displayModeBar": "hover",
        "modeBarButtonsToRemove": ["select2d", "lasso2d", "autoScale2d", "toggleSpikelines"],
    }
    references = ([source_script] if source_script else []) + list(data_sources)
    payload = {
        "schema_version": SCHEMA_VERSION,
        "engine": "plotly",
        "title": title,
        "subtitle": subtitle,
        "source_script": source_script,
        "data_sources": list(data_sources),
        "plotly": plotly_payload,
    }
    source_hashes = _source_sha256_map(references)
    if source_hashes:
        payload["source_sha256"] = source_hashes
    text = json.dumps(payload, ensure_ascii=False, separators=(",", ":"), default=_json_default)
    encoded = text.encode("utf-8")
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_bytes(encoded)
    if len(encoded) > threshold:
        warnings.warn(
            f"交互图 {output_path} 为 {len(encoded)} 字节，超过建议上限 {threshold} 字节；"
            "请先降采样再发布",
            UserWarning,
            stacklevel=2,
        )
    return output_path


__all__ = [
    "SCHEMA_VERSION",
    "WONG_PALETTE",
    "ChartArtifacts",
    "ChartSeries",
    "ChartSpec",
    "MarkerSpec",
    "PanelSpec",
    "add_shaded_band",
    "add_view_buttons",
    "apply_scientific_layout",
    "build_phasor_figure",
    "build_psd_figure",
    "build_xy_errorbar_figure",
    "downsample_lttb",
    "downsample_log_spectrum",
    "save_interactive_plotly",
    "write_chart",
]
