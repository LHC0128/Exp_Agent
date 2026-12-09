"""交互图导出回归：同一 Figure 的数据与坐标轴直接进入 ECharts 配置。"""
import json

import numpy as np
import pytest
from matplotlib.figure import Figure

from .chart_exports import figure_option, write_figure_chart


def test_figure_chart_preserves_axes_series_and_finite_json(tmp_path):
    figure = Figure()
    left, right = figure.subplots(1, 2)
    x = np.array([1.0, 10.0, 100.0])
    left.plot(x, x * 2, label="gain", color="0.35", marker="x")
    left.set_xscale("log")
    left.set_xlabel("Frequency (Hz)")
    left.set_ylabel("Gain")
    left.axhline(4.0, label="reference")
    left.axvline(5.0, label="working point")
    right.scatter([1.0, 2.0], [3.0, np.nan], label="measured")

    path = tmp_path / "gain.chart.json"
    payload = write_figure_chart(figure, path, title="Gain", static_name="gain.png")

    assert payload["schema_version"] == 1
    assert json.loads(path.read_text(encoding="utf-8")) == payload
    assert len(payload["option"]["grid"]) == 2
    assert payload["option"]["xAxis"][0]["type"] == "log"
    assert payload["option"]["xAxis"][0]["name"] == "Frequency (Hz)"
    assert [item["type"] for item in payload["option"]["series"]] == ["line", "line", "line", "scatter"]
    horizontal = payload["option"]["series"][1]["data"]
    vertical = payload["option"]["series"][2]["data"]
    assert horizontal[0][1] == horizontal[1][1] == 4.0 and horizontal[0][0] < 1 < horizontal[1][0]
    assert vertical[0][0] == vertical[1][0] == 5.0 and vertical[0][1] < 2 < vertical[1][1]
    assert payload["option"]["series"][0]["data"] == [[1.0, 2.0], [10.0, 20.0], [100.0, 200.0]]
    assert payload["option"]["series"][3]["data"][1] == [2.0, None]
    assert payload["option"]["series"][0]["itemStyle"]["color"].startswith("#")
    assert payload["option"]["series"][0]["symbol"] == "diamond"


def test_figure_chart_keeps_twin_axis_and_skips_colorbar():
    figure = Figure()
    left, right = figure.subplots(1, 2)
    left.plot([1, 2], [1, 2], label="left")
    left.set_xlabel("Frequency (Hz)")
    left.set_ylabel("Phase")
    twin = left.twinx()
    twin.plot([1, 2], [2, 1], label="right")
    twin.set_ylabel("Gain")
    scatter = right.scatter([1, 2], [2, 3], c=[0.0, 1.0])
    right.set_xlabel("X")
    right.set_ylabel("Y")
    figure.colorbar(scatter, ax=right)

    option = figure_option(figure, "Twin")
    assert len(option["grid"]) == 2
    assert option["yAxis"][1]["name"] == "Gain"
    assert option["yAxis"][1]["position"] == "right"
    assert {item["name"] for item in option["series"]} == {"left", "right", "axis 2 points"}
    assert option["series"][2]["data"] == [[1.0, 2.0, 0.0], [2.0, 3.0, 1.0]]
    assert option["visualMap"][0]["dimension"] == 2



def test_figure_chart_preserves_discrete_points_error_bars_and_bands():
    figure = Figure()
    ax = figure.subplots()
    ax.plot([1.0, 2.0], [3.0, 4.0], linestyle="none", marker="o", label="measurement")
    ax.errorbar([1.0, 2.0], [3.0, 4.0], yerr=[0.2, 0.3], fmt="none")
    ax.axvspan(0.8, 1.2, label="analysis band")
    ax.set_xlim(0.5, 2.5)
    ax.set_xlabel("Frequency (Hz)")
    ax.set_ylabel("Gain")

    option = figure_option(figure, "Discrete")
    measurement, errors = option["series"]
    assert measurement["data"] == [[1.0, 3.0], [2.0, 4.0]]
    assert measurement["lineStyle"]["opacity"] == 0
    assert errors["type"] == "lines" and errors["name"] == "uncertainty"
    assert errors["data"][0]["coords"] == [[1.0, 2.8], [1.0, 3.2]]
    assert not any(item["type"] == "scatter" for item in option["series"])
    assert measurement["markArea"]["data"][0][0]["xAxis"] == pytest.approx(0.8)
    assert option["xAxis"][0]["min"] == 0.5 and option["xAxis"][0]["max"] == 2.5


def test_figure_chart_rejects_empty_axes():
    figure = Figure()
    figure.subplots()
    with pytest.raises(ValueError, match="没有可导出的数据轴"):
        figure_option(figure, "Empty")
