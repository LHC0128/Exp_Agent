"""交互图导出回归：同一 Figure 的数据与坐标轴直接进入 ECharts 配置。"""
import json

import numpy as np
import pytest
from matplotlib.figure import Figure

from .echarts import figure_option, write_figure_chart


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
    assert [axis["gridIndex"] for axis in option["xAxis"]] == [0, 1]
    # 左面板有 twinx，两个纵轴都绑在 grid 0；右面板的纵轴绑 grid 1。
    assert [axis["gridIndex"] for axis in option["yAxis"]] == [0, 0, 1]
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
    # 线性轴交给 ECharts 自适应，不写死范围；对数轴才固定范围。
    assert "min" not in option["xAxis"][0] and "max" not in option["xAxis"][0]


def test_long_log_spectrum_is_binned_with_peak_preserved():
    figure = Figure()
    ax = figure.subplots()
    frequency = np.logspace(0.0, 4.0, 107139)
    amplitude = np.full_like(frequency, 1e-6)
    amplitude[50000] = 3e-2
    ax.loglog(frequency, amplitude, label="asd")
    ax.set_xlabel("Frequency (Hz)")
    ax.set_ylabel("ASD (urad/sqrt(Hz))")

    option = figure_option(figure, "Spectrum")
    data = np.asarray(option["series"][0]["data"], dtype=float)
    assert data.shape[0] < 5000
    assert data[:, 1].max() == pytest.approx(3e-2)
    assert option["title"]["subtext"] == "曲线抽稀并保留峰值；完整曲线见 PNG/PDF"


def test_spectrum_with_invalid_points_is_decimated_without_error():
    figure = Figure()
    ax = figure.subplots()
    frequency = np.logspace(0.0, 4.0, 107139)
    amplitude = np.full_like(frequency, 1e-6)
    amplitude[:1000] = np.nan
    amplitude[50000] = 3e-2
    ax.loglog(frequency, amplitude, label="asd")
    ax.set_xlabel("Frequency (Hz)")
    ax.set_ylabel("ASD")

    option = figure_option(figure, "Spectrum")
    data = option["series"][0]["data"]
    assert 0 < len(data) < 5000
    assert max(point[1] for point in data if point[1] is not None) == pytest.approx(3e-2)
    assert all(point[1] is not None for point in data)


def test_mostly_invalid_spectrum_keeps_only_finite_points():
    figure = Figure()
    ax = figure.subplots()
    frequency = np.logspace(0.0, 4.0, 107139)
    amplitude = np.full_like(frequency, np.nan)
    amplitude[500:3500] = 1e-5
    ax.loglog(frequency, amplitude, label="asd")
    ax.set_xlabel("Frequency (Hz)")
    ax.set_ylabel("ASD")

    option = figure_option(figure, "Sparse")
    data = option["series"][0]["data"]
    assert len(data) == 3000
    assert all(point[1] is not None for point in data)


def test_non_numeric_line_is_skipped():
    figure = Figure()
    ax = figure.subplots()
    ax.plot(["a", "b", "c"], [1.0, 2.0, 3.0], label="category")
    ax.plot([1.0, 2.0], [3.0, 4.0], label="numeric")
    ax.set_xlabel("X")
    ax.set_ylabel("Y")

    option = figure_option(figure, "Mixed")
    assert {item["name"] for item in option["series"]} == {"numeric"}


def test_short_line_is_not_decimated():
    figure = Figure()
    ax = figure.subplots()
    ax.plot([1.0, 2.0, 3.0], [4.0, 5.0, 6.0], label="short")
    ax.set_xlabel("X")
    ax.set_ylabel("Y")

    option = figure_option(figure, "Short")
    assert option["series"][0]["data"] == [[1.0, 4.0], [2.0, 5.0], [3.0, 6.0]]
    assert "subtext" not in option["title"]


def test_save_figure_chart_writes_pair_and_named_chart(tmp_path):
    from .echarts import save_figure_chart

    figure = Figure()
    ax = figure.subplots()
    ax.plot([1.0, 2.0], [3.0, 4.0], label="line")
    ax.set_xlabel("X")
    ax.set_ylabel("Y")

    path = save_figure_chart(figure, tmp_path / "result.png", title="Result")

    assert path == tmp_path / "result.png"
    assert (tmp_path / "result.png").read_bytes()[:4] == b"\x89PNG"
    assert (tmp_path / "result.pdf").read_bytes()[:4] == b"%PDF"
    chart = json.loads((tmp_path / "result.chart.json").read_text(encoding="utf-8"))
    assert chart["static_name"] == "result.png" and chart["chart_id"] == "result"


def test_save_figure_chart_can_skip_interactive_payload(tmp_path):
    from .echarts import save_figure_chart

    figure = Figure()
    ax = figure.subplots()
    ax.plot([1.0, 2.0], [3.0, 4.0], label="line")
    ax.set_xlabel("X")
    ax.set_ylabel("Y")

    save_figure_chart(figure, tmp_path / "panel.png", title="Panel", interactive=False)

    assert (tmp_path / "panel.png").is_file() and (tmp_path / "panel.pdf").is_file()
    assert not (tmp_path / "panel.chart.json").exists()


def test_save_figure_chart_keeps_static_only_for_diagnostic_figure(tmp_path):
    from .echarts import save_figure_chart

    figure = Figure()
    ax = figure.subplots()
    ax.text(0.5, 0.5, "No usable data", transform=ax.transAxes, ha="center")

    save_figure_chart(figure, tmp_path / "diagnostic.png", title="Diagnostic")

    assert (tmp_path / "diagnostic.png").is_file() and (tmp_path / "diagnostic.pdf").is_file()
    assert not (tmp_path / "diagnostic.chart.json").exists()


def test_figure_chart_rejects_empty_axes():
    figure = Figure()
    figure.subplots()
    with pytest.raises(ValueError, match="没有可导出的数据轴"):
        figure_option(figure, "Empty")
