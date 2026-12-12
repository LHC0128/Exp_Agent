"""把已绘制的 Matplotlib 图导出为历史页 ECharts 配置（Schema v1）。

交互图直接读取同一 Figure 的坐标轴、线段、散点、误差线与分析频段，不重新计算实验量，
也不引入 Plotly 或浏览器运行时依赖。JSON 只包含数据与 ECharts 选项，不作为 HTML 执行。

频谱类曲线上万点时按对数频段分箱并保留每箱峰值，普通曲线用 LTTB 抽稀；
两种抽稀都不改变 PNG/PDF，完整数据以静态图为准，抽稀信息写进图面副标题。
"""
from __future__ import annotations

import json
import math
from pathlib import Path

import numpy as np
from matplotlib.axes import Axes
from matplotlib.collections import LineCollection, PathCollection
from matplotlib.colors import to_hex
from matplotlib.figure import Figure
from matplotlib.patches import Polygon, Rectangle

CHART_SCHEMA_VERSION = 1
# 单条曲线进入交互图的上限；超出时抽稀并保留峰值，避免 JSON 超过历史接口的 2 MiB 上限。
MAX_POINTS_PER_SERIES = 4000
SPECTRUM_BINS_PER_DECADE = 200
_DOWNSAMPLE_NOTE = "曲线抽稀并保留峰值；完整曲线见 PNG/PDF"


def _finite(value):
    number = float(value)
    return number if math.isfinite(number) else None


def _points(x_values, y_values):
    return [[_finite(x), _finite(y)] for x, y in zip(x_values, y_values)]


def _color(value):
    return to_hex(value, keep_alpha=False)


def _symbol(marker):
    return {"o": "circle", ".": "circle", "x": "diamond", "^": "triangle", "d": "diamond", "s": "rect"}.get(marker, "circle")


def _label(artist, fallback):
    label = artist.get_label()
    return fallback if not label or label.startswith("_") else label


def _line_style(line):
    linestyle = line.get_linestyle()
    dash = {"-": "solid", "--": "dashed", "-.": "dashdot", ":": "dotted"}.get(linestyle, "solid")
    style = {"color": _color(line.get_color()), "width": float(line.get_linewidth() or 1.0), "type": dash}
    if linestyle in (None, "None", "none", ""):
        style["opacity"] = 0
    return style


def _decimate(x_values, y_values, *, log_x: bool):
    """超过上限时抽稀；对数频谱按频段保留峰值，其它曲线用 LTTB。

    真实频谱常含无效频点（NaN/Inf）：点数不多时原样保留，由 ``_points`` 转成 null 形成断点；
    需要抽稀时只在有效点上分箱，避免把无效值带进分箱边界。
    """
    from .interactive import downsample_log_spectrum, downsample_lttb

    valid = np.isfinite(x_values) & np.isfinite(y_values)
    if x_values.size <= MAX_POINTS_PER_SERIES:
        return x_values, y_values
    if not np.any(valid):
        return x_values[:MAX_POINTS_PER_SERIES], y_values[:MAX_POINTS_PER_SERIES]
    x_valid, y_valid = x_values[valid], y_values[valid]
    if x_valid.size <= MAX_POINTS_PER_SERIES:
        # 大部分频点无效时只保留有效点：NaN 占位会把 JSON 撑到数 MB。
        return x_valid, y_valid
    if log_x and np.all(x_valid > 0):
        return downsample_log_spectrum(x_valid, y_valid, bins_per_decade=SPECTRUM_BINS_PER_DECADE,
                                       keep_peaks=True)
    return downsample_lttb(x_valid, y_valid, MAX_POINTS_PER_SERIES)


def _axis(ax: Axes, *, y: bool, grid_index: int):
    """按 Matplotlib 实际范围建轴，并把轴绑到对应面板。"""
    axis = ax.yaxis if y else ax.xaxis
    logarithmic = axis.get_scale() == "log"
    result = {"type": "log" if logarithmic else "value", "name": axis.get_label_text(),
              "gridIndex": grid_index, "nameLocation": "middle", "nameGap": 40 if y else 30,
              "axisLabel": {"hideOverlap": True}}
    limits = ax.get_ylim() if y else ax.get_xlim()
    low, high = (float(value) for value in limits)
    if logarithmic and np.isfinite(low) and np.isfinite(high) and high > low:
        # 对数轴必须给范围：自动推断会被极小的有效频点撑到 1e-16 量级。
        if low <= 0:
            ydata = [np.asarray(line.get_ydata()) for line in ax.lines]
            positive = [float(values.min()) for values in ydata
                        if values.size and np.isfinite(values.min()) and float(values.min()) > 0]
            if not positive:
                return result
            low = min(positive)
        # 极小的有效值会把范围撑到十几decade，曲线被压成一条线：限制最多显示六个decade。
        low = max(low, high * 1e-6)
        result["min"], result["max"] = low, high
    elif y:
        # 线性轴交给 ECharts 自适应，避免把长小数刻度写进图面。
        result["scale"] = True
    if y and ax.yaxis.get_ticks_position() == "right":
        result["position"] = "right"
    return result


def _grid_groups(axes):
    """同一面板的 twinx 轴共享位置，归入一个 ECharts grid。"""
    groups = []
    for ax in axes:
        bounds = tuple(round(value, 6) for value in ax.get_position().bounds)
        for group in groups:
            if group[0] == bounds:
                group[1].append(ax)
                break
        else:
            groups.append((bounds, [ax]))
    return [group for _, group in groups]


def _numeric_values(line):
    """取数值型横纵坐标；分类轴或文本标注曲线不进入交互数据。"""
    try:
        return (np.asarray(line.get_xdata(), dtype=float),
                np.asarray(line.get_ydata(), dtype=float))
    except (TypeError, ValueError):
        return None


def _reference_values(line, ax, x_values, y_values):
    """仅展开 axhline/axvline 的归一化坐标，普通两点测量线保持原值。"""
    if line.get_transform() == ax.transData or x_values.size != 2 or y_values.size != 2:
        return x_values, y_values
    if np.array_equal(x_values, [0.0, 1.0]) and y_values[0] == y_values[1]:
        x_values = np.asarray(ax.get_xlim())
    elif x_values[0] == x_values[1] and np.array_equal(y_values, [0.0, 1.0]):
        y_values = np.asarray(ax.get_ylim())
    return x_values, y_values


def _band_areas(ax):
    areas = []
    for patch in ax.patches:
        if isinstance(patch, Rectangle):
            low, high = float(patch.get_x()), float(patch.get_x() + patch.get_width())
        elif isinstance(patch, Polygon):
            points = np.asarray(patch.get_xy(), dtype=float)
            if points.ndim != 2 or points.shape[0] < 4 or points.shape[1] != 2 or not np.isfinite(points).all():
                continue
            low, high = float(points[:, 0].min()), float(points[:, 0].max())
        else:
            continue
        areas.append([{"name": patch.get_label() or "analysis band", "xAxis": low}, {"xAxis": high}])
    return areas


def figure_option(figure: Figure, title: str):
    """提取图中的数据轴、曲线、散点、误差线和分析频段。"""
    axes = [ax for ax in figure.axes if ax.get_visible() and ax.has_data()
            and getattr(ax, "_colorbar", None) is None]
    if not axes:
        raise ValueError("交互图没有可导出的数据轴")
    groups = _grid_groups(axes)
    if len(groups) > 2:
        raise ValueError(f"当前交互图模板最多支持两个面板：{len(groups)}")
    # 单面板占满宽度；双面板并排，各自留出纵轴标签位。
    if len(groups) == 1:
        grids = [{"left": "9%", "width": "84%", "top": 112, "bottom": 64}]
    else:
        grids = [{"left": "7%", "width": "40%", "top": 116, "bottom": 70},
                 {"left": "55%", "width": "40%", "top": 116, "bottom": 70}]
    series = []
    visual_maps = []
    decimated = False
    y_index = 0
    for index, group in enumerate(groups):
        for ax in group:
            axis_series_start = len(series)
            log_x = ax.xaxis.get_scale() == "log"
            for line in ax.lines:
                values = _numeric_values(line)
                if values is None:
                    continue
                x_values, y_values = _reference_values(line, ax, *values)
                if x_values.ndim != 1 or y_values.ndim != 1 or not x_values.size:
                    continue
                original = x_values.size
                x_values, y_values = _decimate(x_values, y_values, log_x=log_x)
                decimated = decimated or x_values.size != original
                marker = line.get_marker()
                series.append({"id": f"ax{index}-line{len(series)}", "name": _label(line, f"axis {index + 1}"),
                               "type": "line", "xAxisIndex": index, "yAxisIndex": y_index,
                               "data": _points(x_values, y_values), "showSymbol": marker not in (None, "None", "", " "),
                               "symbol": _symbol(marker), "symbolSize": 5, "lineStyle": _line_style(line),
                               "itemStyle": {"color": _color(line.get_color())}})
            for collection in ax.collections:
                color = collection.get_edgecolor()
                color = _color(color[0]) if len(color) else "#4c78a8"
                if isinstance(collection, LineCollection):
                    segments = [np.asarray(segment, dtype=float) for segment in collection.get_segments()]
                    segments = [segment for segment in segments if segment.shape == (2, 2) and np.isfinite(segment).all()]
                    if segments:
                        series.append({"id": f"ax{index}-error{len(series)}",
                                       "name": _label(collection, "uncertainty"), "type": "lines",
                                       "coordinateSystem": "cartesian2d", "xAxisIndex": index, "yAxisIndex": y_index,
                                       "data": [{"coords": segment.tolist()} for segment in segments],
                                       "silent": True, "lineStyle": {"color": color, "width": 1, "opacity": 0.7}})
                    continue
                if not isinstance(collection, PathCollection):
                    continue
                offsets = collection.get_offsets()
                if offsets is None:
                    continue
                values = np.asarray(offsets, dtype=float)
                if not len(values) or values.ndim != 2 or values.shape[1] < 2:
                    continue
                facecolors = collection.get_facecolor()
                color = _color(facecolors[0]) if len(facecolors) else color
                color_values = collection.get_array()
                data = _points(values[:, 0], values[:, 1])
                if color_values is not None and len(color_values) == len(data):
                    numeric = np.asarray(color_values, dtype=float)
                    data = [[*point, _finite(value)] for point, value in zip(data, numeric)]
                    finite = numeric[np.isfinite(numeric)]
                    if finite.size:
                        visual_maps.append({"seriesIndex": len(series), "dimension": 2,
                                            "min": float(finite.min()), "max": float(finite.max()),
                                            "text": ["phase", ""], "calculable": True, "right": 8, "top": 70,
                                            "inRange": {"color": ["#3b4cc0", "#7a5195", "#bb4444", "#dd9327", "#f2c84b"]}})
                series.append({"id": f"ax{index}-scatter{len(series)}",
                               "name": _label(collection, f"axis {index + 1} points"),
                               "type": "scatter", "xAxisIndex": index, "yAxisIndex": y_index,
                               "data": data, "symbolSize": 6,
                               "itemStyle": {"color": color, "opacity": 0.9}})
            areas = _band_areas(ax)
            if areas:
                target = next((item for item in series[axis_series_start:] if item["type"] in {"line", "scatter"}), None)
                if target is not None:
                    target["markArea"] = {"silent": True, "itemStyle": {"color": "#999999", "opacity": 0.12}, "data": areas}
            y_index += 1
    title_option = {"text": title, "left": "center", "top": 6, "textStyle": {"fontSize": 14}}
    legend_top = 34
    if decimated:
        title_option["subtext"] = _DOWNSAMPLE_NOTE
        title_option["subtextStyle"] = {"fontSize": 11, "color": "#777777"}
        legend_top = 58
    return {
        "animation": False,
        "color": ["#1f77b4", "#d55e00", "#009e73", "#cc3311", "#9467bd"],
        "title": title_option,
        "legend": {"type": "scroll", "top": legend_top, "left": 12, "right": 12,
                   "itemGap": 10, "textStyle": {"fontSize": 11}},
        "tooltip": {"trigger": "item", "confine": True},
        "grid": grids,
        "xAxis": [_axis(group[0], y=False, grid_index=index) for index, group in enumerate(groups)],
        "yAxis": [_axis(ax, y=True, grid_index=index) for index, group in enumerate(groups) for ax in group],
        "dataZoom": [{"type": "inside", "xAxisIndex": list(range(len(groups))), "filterMode": "none"},
                     {"type": "slider", "xAxisIndex": list(range(len(groups))), "bottom": 14, "height": 18}],
        "series": series,
        **({"visualMap": visual_maps} if visual_maps else {}),
    }


def save_figure_chart(figure: Figure, path: Path, *, title: str, interactive: bool = True) -> Path:
    """先写同名交互数据，再按成对 PNG/PDF 保存静态图并关闭 Figure。

    ``path`` 的扩展名决定静态图格式，交互数据写成 ``<文件名>.chart.json``；
    因此先落交互数据再关闭图像，避免取不到曲线。``interactive=False`` 只保存静态图，
    用于多面板（超过两个）或二维色图等当前交互模板无法忠实表达的结果。
    """
    from .poster_style import save_figure

    target = Path(path)
    if interactive:
        # 契约：结果是 <stem>.chart.json，chart_id=<stem>，static_name=<stem>.png。
        # 历史运行可能生成空图（例如缺少频响数据时的相位谱），没有数据轴时只落静态图。
        try:
            write_figure_chart(figure, target.with_suffix(".chart.json"), title=title,
                               static_name=target.name)
        except ValueError as error:
            if "没有可导出的数据轴" not in str(error):
                raise
    return save_figure(figure, target)


def write_figure_chart(figure: Figure, path: Path, *, title: str, static_name: str) -> dict:
    """写一份 Schema v1 交互图；调用方负责关闭 Figure。"""
    payload = {"schema_version": CHART_SCHEMA_VERSION, "chart_id": path.name.removesuffix(".chart.json"),
               "title": title, "static_name": static_name, "option": figure_option(figure, title)}
    path.write_text(json.dumps(payload, ensure_ascii=False, allow_nan=False, separators=(",", ":")), encoding="utf-8")
    return json.loads(path.read_text(encoding="utf-8"))
