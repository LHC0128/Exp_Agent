"""直接频率扫描的离线产物断言：PNG/PDF 成对、交互数据命名与静态图例外。"""
import json

import numpy as np
import yaml

from . import analysis, run_format


def synthetic_run(directory):
    raw = directory / "raw"
    raw.mkdir(parents=True)
    config = dict(experiment_id=run_format.EXPERIMENT_ID, schema_version=1,
                  completion_status="completed", parameters={"RUN_TAG": "historical"})
    (directory / "experiment_config.yaml").write_text(yaml.safe_dump(config), encoding="utf-8")
    frequencies = np.arange(1, 6, dtype=float) * 500
    phases = np.linspace(0, 360, 5)
    response = np.array([.1, .3, .5, .3, .1])
    r = response[:, None] * np.ones((1, 5))
    np.savez(raw / "freq_phase_scan.npz", freq_Hz=frequencies, phase_deg=phases,
             r_matrix_V=r, x_matrix_V=r * np.cos(np.deg2rad(phases))[None, :],
             y_matrix_V=r * np.sin(np.deg2rad(phases))[None, :],
             theta_matrix_deg=np.zeros_like(r))
    return directory


def test_plot_products_publish_png_pdf_and_chart_sidecars(tmp_path):
    """单面板结果图成对写 PNG/PDF 与 <stem>.chart.json；二维色图只写静态图。"""
    run = synthetic_run(tmp_path / "run")
    analysis.analyze(run)
    results = run / "results"
    for name in ("freq_response_amplitude.png", "freq_response_amplitude_robust.png",
                 "freq_response_phase.png", "freq_phase_heatmap.png", "phase_scan_cv.png"):
        assert (results / name).stat().st_size > 0, name
        assert (results / name.replace(".png", ".pdf")).stat().st_size > 0, name
    # 二维色图（QuadMesh）与重复输出的 robust 版本只保留 PNG/PDF。
    assert not (results / ("freq_phase_heatmap" + run_format.CHART_SUFFIX)).exists()
    assert not (results / ("freq_response_amplitude_robust" + run_format.CHART_SUFFIX)).exists()
    for stem, static_name in (("freq_response_amplitude", "freq_response_amplitude.png"),
                              ("freq_response_phase", "freq_response_phase.png"),
                              ("phase_scan_cv", "phase_scan_cv.png")):
        chart_path = results / (stem + run_format.CHART_SUFFIX)
        assert chart_path.stat().st_size <= 2 * 1024 * 1024, stem
        chart = json.loads(chart_path.read_text(encoding="utf-8"))
        assert chart["schema_version"] == 1 and chart["chart_id"] == stem
        assert chart["static_name"] == static_name and chart["title"] and chart["option"]["series"]
    recorded = analysis.AnalysisWorkflow(run).states["B02"]["artifacts"]
    assert {"freq_response_amplitude.chart.json", "freq_phase_heatmap.pdf"} <= set(recorded)
