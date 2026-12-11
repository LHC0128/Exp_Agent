"""Plotly 交互图助手的无硬件单元测试。"""

from __future__ import annotations

import builtins
import hashlib
import importlib
import json
from pathlib import Path

import numpy as np
import pytest

from lab_workflows.plotting import interactive
from lab_workflows.plotting.poster_style import COLOR_OPTIMAL, COLOR_TRAD


def _go():
    return interactive._require_plotly()


def test_lttb_limits_points_and_keeps_endpoints():
    x = np.linspace(0.0, 10.0, 5001)
    y = np.sin(x) + 0.02 * x
    sampled_x, sampled_y = interactive.downsample_lttb(x, y, max_points=300)
    assert sampled_x.shape == sampled_y.shape == (300,)
    assert sampled_x[0] == x[0]
    assert sampled_x[-1] == x[-1]
    assert sampled_y[0] == y[0]
    assert sampled_y[-1] == y[-1]
    assert np.all(np.diff(sampled_x) > 0)


def test_lttb_keeps_spike_and_sorts_input():
    x = np.arange(1000, dtype=float)
    y = np.zeros(1000)
    y[501] = 25.0
    sampled_x, sampled_y = interactive.downsample_lttb(x[::-1], y[::-1], max_points=20)
    assert 25.0 in sampled_y
    assert sampled_x[0] == 0
    assert sampled_x[-1] == 999


def test_lttb_small_input_returns_sorted_copy_and_two_point_limit():
    x = np.array([2.0, 0.0, 1.0])
    y = np.array([20.0, 0.0, 10.0])
    sampled_x, sampled_y = interactive.downsample_lttb(x, y)
    np.testing.assert_array_equal(sampled_x, [0.0, 1.0, 2.0])
    np.testing.assert_array_equal(sampled_y, [0.0, 10.0, 20.0])
    sampled_x, sampled_y = interactive.downsample_lttb(x, y, max_points=2)
    np.testing.assert_array_equal(sampled_x, [0.0, 2.0])
    np.testing.assert_array_equal(sampled_y, [0.0, 20.0])


@pytest.mark.parametrize("max_points", [0, 1, 2.5, True])
def test_lttb_rejects_invalid_limit(max_points):
    with pytest.raises(ValueError, match="max_points"):
        interactive.downsample_lttb([0, 1], [0, 1], max_points=max_points)


def test_lttb_rejects_invalid_samples():
    with pytest.raises(ValueError, match="长度相同"):
        interactive.downsample_lttb([0, 1], [1])
    with pytest.raises(ValueError, match="有限数值"):
        interactive.downsample_lttb([0, 1], [1, np.nan])
    with pytest.raises(ValueError, match="不能为空"):
        interactive.downsample_lttb([], [])


def test_log_spectrum_keeps_every_bin_peak_and_endpoints():
    freq = np.geomspace(1.0, 1e5, 50001)
    psd = 10.0 * np.sin(np.arange(freq.size) / 37.0)
    peaks = {
        freq[1001]: psd[1001],
        freq[25001]: psd[25001],
        freq[45001]: psd[45001],
    }
    for frequency, value in peaks.items():
        psd[np.argmin(np.abs(freq - frequency))] = 500.0
        peaks[frequency] = 500.0
    sampled_freq, sampled_psd = interactive.downsample_log_spectrum(freq, psd, bins_per_decade=200)
    assert sampled_freq.size < 2000
    assert sampled_freq[0] == freq[0]
    assert sampled_freq[-1] == freq[-1]
    assert np.all(np.diff(sampled_freq) > 0)
    for frequency, value in peaks.items():
        index = np.argmin(np.abs(sampled_freq - frequency))
        assert sampled_freq[index] == frequency
        assert sampled_psd[index] == value


def test_log_spectrum_median_mode_and_duplicate_frequencies():
    freq = np.repeat(np.geomspace(1.0, 100.0, 101), 3)
    psd = np.arange(freq.size, dtype=float)
    peak_freq, peak_psd = interactive.downsample_log_spectrum(freq, psd, bins_per_decade=5)
    median_freq, median_psd = interactive.downsample_log_spectrum(
        freq, psd, bins_per_decade=5, keep_peaks=False
    )
    assert peak_freq.size <= 14
    assert median_freq.size <= 14
    assert peak_freq[0] == median_freq[0] == freq[0]
    assert peak_freq[-1] == median_freq[-1] == freq[-1]
    assert np.all(np.diff(peak_freq) > 0)
    assert np.all(np.diff(median_freq) > 0)
    assert np.any(peak_psd != median_psd)


@pytest.mark.parametrize("bins", [0, -1, 1.5])
def test_log_spectrum_rejects_invalid_bins(bins):
    with pytest.raises(ValueError, match="bins_per_decade"):
        interactive.downsample_log_spectrum([1.0, 10.0], [1.0, 2.0], bins_per_decade=bins)


def test_log_spectrum_rejects_nonpositive_frequency():
    with pytest.raises(ValueError, match="正数"):
        interactive.downsample_log_spectrum([0.0, 1.0], [1.0, 2.0])


def test_module_import_is_lazy_and_missing_plotly_message_is_clear(monkeypatch):
    original_import = builtins.__import__

    def without_plotly(name, *args, **kwargs):
        if name == "plotly" or name.startswith("plotly."):
            raise ModuleNotFoundError("模拟未安装 Plotly")
        return original_import(name, *args, **kwargs)

    try:
        with monkeypatch.context() as patch:
            patch.setattr(builtins, "__import__", without_plotly)
            importlib.reload(interactive)
            assert len(interactive.downsample_lttb([0, 1], [0, 1])) == 2
            with pytest.raises(ImportError, match=r"exp-agent\[report\]"):
                interactive._require_plotly()
            with pytest.raises(ImportError, match="交互绘图需要 Plotly"):
                interactive.build_psd_figure([])
            with pytest.raises(ImportError, match="交互绘图需要 Plotly"):
                interactive.save_interactive_plotly(None, "unused.png")
    finally:
        importlib.reload(interactive)


@pytest.mark.parametrize("suffix", [".png", ".jpg", ".jpeg", ".svg", ".pdf", ".plotly.json"])
def test_save_interactive_plotly_schema_and_sidecar_mapping(tmp_path, suffix):
    fig = _go().Figure(data=[_go().Scatter(x=[0, 1], y=[2, 3])])
    target = tmp_path / "nested" / f"figure{suffix}"
    result = interactive.save_interactive_plotly(
        fig,
        target,
        title="Test title",
        subtitle="Test subtitle",
        source_script="scripts/example.py",
        data_sources=("data/input.csv",),
    )
    expected = target if suffix == ".plotly.json" else target.with_suffix(".plotly.json")
    assert result == expected
    payload = json.loads(result.read_text(encoding="utf-8"))
    assert payload["schema_version"] == 1
    assert payload["engine"] == "plotly"
    assert payload["title"] == "Test title"
    assert payload["subtitle"] == "Test subtitle"
    assert payload["source_script"] == "scripts/example.py"
    assert payload["data_sources"] == ["data/input.csv"]
    assert isinstance(payload["plotly"]["data"], list)
    assert isinstance(payload["plotly"]["layout"], dict)
    assert isinstance(payload["plotly"]["config"], dict)
    assert "\n" not in result.read_text(encoding="utf-8")


def test_save_interactive_plotly_records_existing_source_hashes(tmp_path):
    source = tmp_path / "source.py"
    source.write_text("# source\n", encoding="utf-8")
    data = tmp_path / "data.csv"
    data.write_text("x,y\n1,2\n", encoding="utf-8")
    fig = _go().Figure(data=[_go().Scatter(x=[0, 1], y=[2, 3])])
    path = interactive.save_interactive_plotly(
        fig, tmp_path / "fig.png", source_script=str(source), data_sources=(str(data),)
    )
    payload = json.loads(path.read_text(encoding="utf-8"))
    assert payload["source_sha256"] == {
        str(source): hashlib.sha256(source.read_bytes()).hexdigest(),
        str(data): hashlib.sha256(data.read_bytes()).hexdigest(),
    }


def test_save_interactive_plotly_warns_above_threshold(tmp_path):
    fig = _go().Figure(data=[_go().Scatter(x=np.arange(100), y=np.arange(100))])
    with pytest.warns(UserWarning, match="超过建议上限"):
        path = interactive.save_interactive_plotly(fig, tmp_path / "fig.png", max_bytes_warn=10)
    assert path.stat().st_size > 10


def test_save_interactive_plotly_serializes_numpy_in_payload(tmp_path):
    class FakeFigure:
        def to_plotly_json(self):
            return {"data": [{"x": np.array([1, 2]), "v": np.int64(3)}], "layout": {}, "config": {}}

    path = interactive.save_interactive_plotly(FakeFigure(), tmp_path / "fake.png")
    payload = json.loads(path.read_text(encoding="utf-8"))
    assert payload["plotly"]["data"][0] == {"x": [1, 2], "v": 3}


def test_write_chart_outputs_static_and_sidecar_from_one_spec(tmp_path):
    source = tmp_path / "source.py"
    source.write_text("# source\n", encoding="utf-8")
    data = tmp_path / "data.csv"
    data.write_text("x,y\n1,2\n2,3\n", encoding="utf-8")
    output = tmp_path / "chart.png"
    spec = interactive.ChartSpec(
        output=output,
        rows=1,
        cols=2,
        title="Two panel chart",
        height=420,
        source_script=str(source),
        data_sources=(str(data),),
        panels=(
            interactive.PanelSpec(
                title="Curve",
                xaxis_title="X",
                yaxis_title="Y",
                series=(interactive.ChartSeries(
                    name="measurement",
                    x=[1, 2, 3],
                    y=[2, 3, 5],
                    error_y={"type": "data", "array": [0.1, 0.2, 0.3]},
                    hovertemplate="X=%{x}<br>Y=%{y}<extra></extra>",
                ),),
                markers=(interactive.MarkerSpec("vline", 2.0, label="reference"),),
            ),
            interactive.PanelSpec(
                title="Log curve",
                xaxis_title="Frequency (Hz)",
                yaxis_title="PSD",
                x_log=True,
                y_log=True,
                series=(interactive.ChartSeries("psd", [1, 10, 100], [1, 0.1, 0.01]),),
                markers=(interactive.MarkerSpec("vspan", 5.0, 20.0, label="band"),),
            ),
        ),
    )
    artifacts = interactive.write_chart(spec)
    assert artifacts.static_path == output
    assert artifacts.sidecar_path == output.with_suffix(".plotly.json")
    assert artifacts.points == 6
    assert output.stat().st_size > 1000
    payload = json.loads(artifacts.sidecar_path.read_text(encoding="utf-8"))
    assert len(payload["plotly"]["data"]) == 2
    assert payload["source_sha256"][str(source)] == hashlib.sha256(source.read_bytes()).hexdigest()
    assert payload["source_sha256"][str(data)] == hashlib.sha256(data.read_bytes()).hexdigest()
    assert payload["plotly"]["data"][0]["error_y"]["array"] == [0.1, 0.2, 0.3]


def test_write_chart_rejects_invalid_log_data_without_output(tmp_path):
    output = tmp_path / "invalid.png"
    spec = interactive.ChartSpec(
        output=output,
        panels=(interactive.PanelSpec(
            title="Invalid",
            xaxis_title="X",
            yaxis_title="Y",
            x_log=True,
            series=(interactive.ChartSeries("bad", [-1, 1], [1, 2]),),
        ),),
    )
    with pytest.raises(ValueError, match="对数 X 轴"):
        interactive.write_chart(spec)
    assert not output.exists()
    assert not output.with_suffix(".plotly.json").exists()


def test_compact_plotly_layout_reduces_annotation_and_axis_fonts():
    panels = tuple(
        interactive.PanelSpec(
            title=f"panel {index}",
            xaxis_title="X",
            yaxis_title="Y",
            series=(interactive.ChartSeries("series", [0, 1], [1, 2]),),
        )
        for index in range(20)
    )
    fig = interactive._build_plotly(interactive.ChartSpec(
        output=Path("unused.png"), rows=5, cols=4, panels=panels, height=1400
    ))
    xaxes = list(fig.select_xaxes())
    yaxes = list(fig.select_yaxes())
    assert xaxes[1].domain[0] - xaxes[0].domain[1] >= 0.05
    assert abs(yaxes[0].domain[0] - yaxes[4].domain[1]) >= 0.03
    assert all(annotation.font.size == 10 for annotation in fig.layout.annotations)
    assert all(axis.title.font.size == 9 for axis in xaxes)
    assert all(axis.tickfont.size == 8 for axis in yaxes)


def test_scientific_layout_applies_requested_styles():
    fig = _go().Figure()
    returned = interactive.apply_scientific_layout(
        fig, title="Title", xaxis_title="X", yaxis_title="Y", height=500
    )
    assert returned is fig
    assert fig.layout.paper_bgcolor == "#FFFFFF"
    assert fig.layout.plot_bgcolor == "#FFFFFF"
    assert fig.layout.hovermode == "closest"
    assert fig.layout.height == 500
    assert fig.layout.title.text == "Title"
    assert fig.layout.xaxis.title.text == "X"
    assert fig.layout.yaxis.title.text == "Y"
    assert fig.layout.xaxis.showgrid is False
    assert fig.layout.yaxis.showgrid is True
    assert fig.layout.yaxis.gridcolor == "#EDF2F7"
    assert fig.layout.xaxis.ticks == "outside"
    assert fig.layout.yaxis.showline is False
    assert "255,255,255" in fig.layout.hoverlabel.bgcolor


def test_add_shaded_band_and_view_buttons():
    fig = _go().Figure(data=[_go().Scatter(x=[1, 2, 3], y=[2, 4, 6], name="Main")])
    interactive.add_shaded_band(
        fig, [1, 2, 3], [1.5, 3.5, 5.5], [2.5, 4.5, 6.5], name="Corridor", color="#0072B2"
    )
    assert len(fig.data) == 2
    assert fig.data[1].fill == "toself"
    assert len(fig.data[1].x) == 6
    assert "rgba(0,114,178," in fig.data[1].fillcolor

    interactive.add_view_buttons(
        fig,
        [
            {"label": "Linear X", "method": "relayout", "args": [{"xaxis.type": "linear"}]},
            {"label": "Log X", "method": "relayout", "args": [{"xaxis.type": "log"}]},
        ],
    )
    assert len(fig.layout.updatemenus) == 1
    assert fig.layout.updatemenus[0].type == "buttons"
    assert [b.label for b in fig.layout.updatemenus[0].buttons] == ["Linear X", "Log X"]


def test_xy_errorbar_supports_symmetric_and_asymmetric_errors_and_log_axes():
    symmetric = {"x": [1, 2, 4], "y": [2, 4, 8], "name": "Symmetric", "error_y": {"type": "data", "array": [0.2, 0.3, 0.4]}}
    asymmetric = {
        "x": [1, 2, 4],
        "y": [3, 6, 12],
        "name": "Asymmetric",
        "color": COLOR_TRAD,
        "error_y": {"type": "data", "array": [0.5, 0.6, 0.7], "symmetric": False, "arrayminus": [0.1, 0.2, 0.3]},
    }
    fig = interactive.build_xy_errorbar_figure(
        [symmetric, asymmetric], x_log=True, y_log=True, title="Response"
    )
    assert len(fig.data) == 2
    np.testing.assert_array_equal(fig.data[0].error_y.array, symmetric["error_y"]["array"])
    np.testing.assert_array_equal(fig.data[1].error_y.array, asymmetric["error_y"]["array"])
    np.testing.assert_array_equal(fig.data[1].error_y.arrayminus, asymmetric["error_y"]["arrayminus"])
    assert fig.data[1].error_y.symmetric is False
    assert fig.data[0].line.color == COLOR_OPTIMAL
    assert fig.data[1].line.color == COLOR_TRAD
    assert fig.layout.xaxis.type == "log"
    assert fig.layout.yaxis.type == "log"


def test_psd_figure_downsamples_each_trace():
    freq = np.geomspace(1.0, 1e4, 10001)
    psd = 1.0 / freq + 0.01 * np.sin(np.arange(freq.size))
    psd[777] = 100.0
    fig = interactive.build_psd_figure(
        [{"freq": freq, "psd": psd, "name": "PSD A"}, {"freq": freq, "psd": psd, "name": "PSD B"}],
        bins_per_decade=30,
    )
    assert len(fig.data) == 2
    assert len(fig.data[0].x) < 150
    assert len(fig.data[1].x) < 150
    assert 100.0 in fig.data[0].y
    assert fig.layout.xaxis.type == fig.layout.yaxis.type == "log"
    assert fig.layout.xaxis.title.text == "Frequency (Hz)"


def test_phasor_figure_has_unit_circle_and_equal_aspect():
    fig = interactive.build_phasor_figure([{"x": [0.2, 0.8], "y": [0.4, 0.9], "name": "Run"}])
    assert len(fig.data) == 2
    assert fig.data[0].name == "Unit circle"
    assert len(fig.data[0].x) == len(fig.data[0].y) == 361
    np.testing.assert_allclose(fig.data[0].x**2 + fig.data[0].y**2, 1.0, atol=1e-12)
    assert fig.layout.xaxis.scaleanchor == "y"
    assert fig.layout.yaxis.scaleanchor == "x"
    assert fig.layout.xaxis.scaleratio == fig.layout.yaxis.scaleratio == 1
    assert fig.layout.xaxis.title.text == "Real"
    assert fig.layout.yaxis.title.text == "Imaginary"


def test_phasor_figure_can_disable_equal_aspect():
    fig = interactive.build_phasor_figure([{"x": [0, 1], "y": [0, 2]}], equal_aspect=False)
    assert fig.layout.xaxis.scaleanchor is None
    assert fig.layout.yaxis.scaleanchor is None
