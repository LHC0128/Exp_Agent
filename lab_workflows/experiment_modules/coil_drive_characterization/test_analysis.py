"""离线算法与分阶段分析：小数组与假仪器生成的真实运行目录。"""
from __future__ import annotations

import hashlib
import json
import math
import shutil

import numpy as np
import pytest

from . import analysis, processing, workflow
from .test_workflow import TAU, copy_config, install, Rig, small_params

REGRESSION_CASES = {
    "coil-drive-characterization": {"analysis": {
        "sources": ["lab_workflows/experiment_modules/coil_drive_characterization/processing.py",
                    "lab_workflows/experiment_modules/coil_drive_characterization/analysis_steps.py",
                    "lab_workflows/experiment_modules/coil_drive_characterization/analysis.py",
                    "experiments/Coil_Drive_Characterization_plot.py"],
        "tests": ["test_area_tolerance_override_only_reruns_b02", "test_step_metrics_first_order"],
    }},
}


def _digest_tree(path):
    return {p.relative_to(path).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
        for p in path.rglob("*") if p.is_file()}


@pytest.fixture(scope="module")
def captured_template(tmp_path_factory):
    """本模块只跑一次真实假仪器采集（默认小参数），结果作只读模板。"""
    root = tmp_path_factory.mktemp("coil_drive_characterization_template")
    with pytest.MonkeyPatch.context() as patch:
        copy_config(root)
        install(patch, Rig())
        directory = workflow.run(small_params(), project_root=root)
    return root, directory.relative_to(root), _digest_tree(root)


@pytest.fixture
def run_dir(captured_template, tmp_path, monkeypatch):
    """每例照旧建立自己的假仪器环境，再把整个模板项目根深拷贝到本例 tmp_path，用例间不共享可写文件。"""
    copy_config(tmp_path)
    install(monkeypatch, Rig())
    template, relative, digest = captured_template
    assert _digest_tree(template) == digest, "共享采集模板被改动，用例间可能互相污染"
    shutil.copytree(template, tmp_path, dirs_exist_ok=True)
    return tmp_path / relative


def chart_payload(path):
    """核对最终图交互数据的 v1 契约：同源 PNG 存在、chart_id 与静态图名一致、有曲线。"""
    payload = json.loads(path.read_text(encoding="utf-8"))
    assert payload["schema_version"] == 1
    assert payload["chart_id"] == path.name.removesuffix(".chart.json")
    assert payload["static_name"] == payload["chart_id"] + ".png"
    assert (path.parent / payload["static_name"]).is_file()
    assert payload["option"]["series"]
    return payload


def test_fit_sine_recovers_amplitude_and_phase():
    t = np.linspace(0, 1e-2, 5000)
    fit = processing.fit_sine(t, 0.3 * np.cos(2 * math.pi * 1e3 * t - 0.4) + 0.01, 1e3)
    assert fit.amplitude == pytest.approx(0.3)
    assert fit.phase_rad == pytest.approx(-0.4)
    assert fit.quality == pytest.approx(1.0)


def test_step_fit_separates_delay_and_time_constant():
    """阶跃拟合分离固定延迟与电感时间常数：仿真 0.2 µs 延迟 + 2 µs 时间常数。"""
    t = np.linspace(-2e-6, 20e-6, 20001)
    width, delay, tau = 10e-6, 0.2e-6, 2e-6
    current = np.where(t > delay, 1 - np.exp(-np.clip((t - delay) / tau, -700.0, 700.0)), 0.0) * 0.1
    fit = processing.fit_step_edge(t, current, width)
    assert fit is not None
    assert fit.delay_s == pytest.approx(delay, abs=0.02e-6)
    assert fit.tau_s == pytest.approx(tau, rel=0.02)
    assert fit.plateau_a == pytest.approx(0.1, rel=0.01)


def test_step_metrics_first_order():
    t = np.linspace(-50e-6, 150e-6, 20001)
    width = 50e-6
    current = np.where(t < 0, 0, np.where(t < width, 1 - np.exp(-t / TAU),
                                          (1 - math.exp(-width / TAU)) * np.exp(-(t - width) / TAU)))
    metrics = processing.step_metrics(t, 0.1 * current, width)
    assert metrics.rise_10_90_s == pytest.approx(TAU * math.log(9), rel=0.01)
    assert metrics.fall_90_10_s == pytest.approx(TAU * math.log(9), rel=0.01)
    assert metrics.area_a_s == pytest.approx(0.1 * width, rel=0.005)  # 线性 RL 含拖尾面积守恒


def test_step_metrics_flags_truncated_tail():
    """记录窗在脉冲尾部之前结束：抛 TruncatedPulse，由分析跳过该帧而不是中止整段。"""
    t = np.linspace(-2.5e-6, 2.5e-6, 5001)
    width = 1e-6
    current = np.where(t < 0, 0, np.where(t < width, 1 - np.exp(-t / TAU),
                                          (1 - math.exp(-width / TAU)) * np.exp(-(t - width) / TAU)))
    with pytest.raises(processing.TruncatedPulse, match="衰减尾部"):
        processing.step_metrics(t, 0.1 * current, width)


def test_truncated_pulse_frame_is_skipped_not_fatal(tmp_path, monkeypatch):
    """短脉宽窗口被截断时该帧记入 pulse_skipped，其余帧照常出结果。"""
    copy_config(tmp_path)
    install(monkeypatch, Rig())
    params = small_params(pulse_widths_us=[1.0, 20.0, 100.0], pulse_min_window_us=1.0)
    directory = workflow.run(params, project_root=tmp_path)
    summary = analysis.analyze(directory)
    assert summary["status"] == "completed"
    assert [item["width_s"] for item in summary["pulse_skipped"]] == [1e-6]
    assert summary["shortest_usable_pulse_width_s"] is not None


def test_area_tolerance_override_only_reruns_b02(run_dir):
    directory = run_dir
    first = analysis.analyze(directory)
    assert first["shortest_usable_pulse_width_s"] == pytest.approx(20e-6)
    ctx = analysis.AnalysisWorkflow(directory, {"AREA_TOLERANCE": 0.1})
    assert ctx.states["B01"]["status"] == "completed" and ctx.states["B02"]["status"] == "stale"
    looser = ctx.execute(["B02"])
    # 5 µs = 2.5τ，峰值约 0.918：容差 0.1 时也可用
    assert looser["shortest_usable_pulse_width_s"] == pytest.approx(5e-6)
    assert any(path.name.startswith("before_") for path in (directory / "results").iterdir())
    with pytest.raises(ValueError, match="AREA_TOLERANCE"):
        analysis.AnalysisWorkflow(directory, {"AREA_TOLERANCE": 0.9})


def test_figures_are_exported_as_png_and_pdf(run_dir):
    """幅频、相频、脉冲与正弦时域各出一张单图，均成对导出 PNG/PDF。"""
    directory = run_dir
    analysis.analyze(directory)
    results = directory / "results"
    for name in ("coil_drive_transfer", "coil_drive_phase", "coil_drive_pulse", "coil_drive_sine"):
        for suffix in (".png", ".pdf"):
            assert (results / f"{name}{suffix}").is_file(), f"缺少 {name}{suffix}"
    assert not (results / "coil_drive.png").exists()
    # 单面板幅频、相频图另有同源交互数据。
    for stem in ("coil_drive_transfer", "coil_drive_phase"):
        chart_payload(results / f"{stem}.chart.json")
    # 脉冲图用色标表达脉宽、正弦时域图在本轮为 8 个面板，都超出交互模板表达能力，只保留 PNG/PDF。
    assert not (results / "coil_drive_pulse.chart.json").exists()
    assert not (results / "coil_drive_sine.chart.json").exists()


def test_pulse_only_run_plots_single_panel_without_sine_trace(tmp_path, monkeypatch):
    """未运行 A04 时传递函数为空：只出脉冲单图，不生成幅频/相频/正弦图。"""
    copy_config(tmp_path)
    install(monkeypatch, Rig())
    ctx = workflow.Workflow(small_params(), project_root=tmp_path)
    ctx.execute(["A01", "A02", "A03", "A05"])
    ctx.finish()
    summary = analysis.analyze(ctx.directory.root)
    assert summary["transfer"] == []
    results = ctx.directory.root / "results"
    assert (results / "coil_drive_pulse.png").is_file()
    assert not (results / "coil_drive_pulse.chart.json").exists()
    for name in ("coil_drive_transfer.png", "coil_drive_phase.png", "coil_drive_sine.png"):
        assert not (results / name).exists()


def test_plot_sine_frames_rejects_empty_input(tmp_path):
    with pytest.raises(ValueError, match="正弦扫频帧"):
        processing.plot_sine_frames([], tmp_path / "sine.png")
