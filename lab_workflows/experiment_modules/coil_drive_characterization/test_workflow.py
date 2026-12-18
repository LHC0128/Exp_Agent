"""真实编排、真实文件与假仪器：一阶 RL 回路模拟线圈电流，不连接硬件。"""
from __future__ import annotations

import json
import math
import shutil
from dataclasses import replace
from pathlib import Path

import numpy as np
import pytest
import yaml

from oscilloscope import AcquisitionResult

from ...common import WorkflowCancelled
from ...experiment_params import ExperimentParams
from . import acquisition, analysis, preparation, stages, workflow
from .models import CoilDriveCharacterizationParams
from .preparation import SafetyAbort

ACQUISITION_CASES = {
    "coil-drive-characterization": {"mode": "single", "cases": {
        "order": ["test_full_run_then_analysis_recovers_circuit"],
        "cancel": ["test_cancel_mid_sweep_shuts_down_and_keeps_frames"],
        "acquire_failure": ["test_gain_above_declared_aborts_with_shutdown"],
        "partial_save": ["test_cancel_mid_sweep_shuts_down_and_keeps_frames"],
        "entrypoints": ["test_stepwise_rerun_copies_zero_frames_to_new_directory"],
    }, "sources": [
        "lab_workflows/experiment_modules/coil_drive_characterization/preparation.py",
        "lab_workflows/experiment_modules/coil_drive_characterization/acquisition.py",
        "lab_workflows/experiment_modules/coil_drive_characterization/workflow.py",
        "lab_workflows/experiment_modules/coil_drive_characterization/session.py",
    ]},
}
REGRESSION_CASES = {
    "coil-drive-characterization": {"parameters": {
        "sources": ["lab_workflows/experiment_modules/coil_drive_characterization/models.py",
                    "params/experiments/coil-drive-characterization.yaml"],
        "tests": ["test_default_yaml_round_trip", "test_preflight_rejects_unsafe_or_inconsistent_plans"],
    }},
}
ROOT = Path(__file__).resolve().parents[3]
TAU = 2e-6  # L/R：一阶带宽约 80 kHz
LOOP_OHM = 70.0  # small_params 回路：采样 10 Ω + 阻尼 10 Ω + 线圈 0 Ω + DG 源阻抗 50 Ω


def copy_config(root, *, drop_current_limit=False):
    (root / "params").mkdir(parents=True, exist_ok=True)
    for name in ("devices.yaml", "mapping.yaml", "safety_limits.yaml", "clock_sources.yaml"):
        if (ROOT / "params" / name).exists():
            shutil.copyfile(ROOT / "params" / name, root / "params" / name)
    if drop_current_limit:
        path = root / "params" / "safety_limits.yaml"
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
        data["safety_limits"].pop("z_pulse_coil_current")
        path.write_text(yaml.safe_dump(data, allow_unicode=True), encoding="utf-8")


def small_params(**changes):
    base = replace(CoilDriveCharacterizationParams(), frequency_start_hz=1e3, frequency_stop_hz=1e6,
                   points_per_decade=2, pulse_widths_us=[5.0, 20.0, 100.0], zero_frames=2, settle_s=0.0)
    return replace(base, **changes)


class Rig:
    """DG 高阻档直驱：输出开启时 I = 写入电平 × true_conductance + 信号源零偏，输出关闭时回路无电流。"""

    def __init__(self, *, true_conductance=1.0 / LOOP_OHM, offset_a=2e-3, sync_peak_v=3.3):
        self.events, self.true_conductance, self.offset_a = [], true_conductance, offset_a
        self.sync_peak_v = sync_peak_v
        self.sg_on, self.mode, self.reads, self.cancel_at = False, ("dc", 0.0), 0, None
        self.drop_sync_frames = 0
        self.pulse_width_s = 0.0
        self.pulse_leading_s = 100e-9
        self.pulse_width_clamp_s = None
        self.source_load = None
        rig = self

        class Source:
            channel = 1
            clock = "INT"
            def connect(self): rig.events.append(("sg_connect",))
            def disconnect(self): rig.events.append(("sg_disconnect",))
            def get_ref_clock_source(self): return self.clock
            def set_ref_clock_source(self, value): self.clock = value
            def set_burst_state(self, state, channel=None): rig.events.append(("sg_burst", state))
            def set_mod_state(self, state, channel=None): rig.events.append(("sg_mod", state))
            def set_sync_state(self, state, channel=None): rig.events.append(("sg_sync", state))
            def set_output(self, state, channel=None):
                rig.sg_on = state; rig.events.append(("sg_output", state))
            def set_output_load(self, ohms, channel=None):
                rig.source_load = ohms; rig.events.append(("sg_load", ohms))
            # 与 DG4000 驱动一致：setup_* 写完波形后打开输出（不记事件，保持同步锁存序列可辨）。
            def setup_dc(self, volts, channel=None):
                rig.mode, rig.sg_on = ("dc", volts), True; rig.events.append(("sg_dc", volts))
            def setup_sine(self, f, vpp, offset, channel=None):
                rig.mode, rig.sg_on = ("sine", f, vpp), True; rig.events.append(("sg_sine", f))
            def setup_pulse(self, f, amp, offset, width=None, channel=None):
                rig.mode, rig.sg_on = ("pulse", amp, width), True; rig.events.append(("sg_pulse", width))
                # 假信号源默认如实执行；pulse_width_clamp_s 模拟 DG 的最小脉宽钳位。
                rig.pulse_width_s = max(width, rig.pulse_width_clamp_s) if rig.pulse_width_clamp_s else width
            def get_pulse_width(self, channel=None): return rig.pulse_width_s
            def get_pulse_leading(self, channel=None): return rig.pulse_leading_s
            def get_pulse_trailing(self, channel=None): return rig.pulse_leading_s


        class Scope:
            def connect(self): rig.events.append(("scope_connect",))
            def disconnect(self): rig.events.append(("scope_disconnect",))
            def trigger_stop(self): rig.events.append(("scope_stop",))

        class Acquirer:
            depth_cap = None

            def use_auto_depth(self, max_points):
                self.depth_cap = max_points

            def acquire_all(self, config):
                rig.reads += 1
                if rig.cancel_at is not None and rig.reads >= rig.cancel_at:
                    raise WorkflowCancelled("模拟取消")
                assert self.depth_cap == 1_000_000  # 实验把最大存储深度参数交给采集器
                n = 10_000  # 假示波器的 AUTO 点数
                rate = n / config.sampling_time
                t = (np.arange(n) - n / 2) / rate
                channels = {c.number: c for c in config.channels}
                sense = np.clip(rig.current(t) * 10.0 + np.random.default_rng(rig.reads).normal(0, 1e-5, n),
                                -4 * channels[2].scale, 4 * channels[2].scale)
                snap = {"requested": config.to_dict()}
                peak = rig.sync_peak_v
                if config.trigger.mode == "NORMal" and rig.drop_sync_frames:
                    rig.drop_sync_frames -= 1
                    peak = 0.1  # 模拟 DG4000 同步锁存偶发失败：该帧没有同步沿
                frames = {2: AcquisitionResult(2, np.array([], np.int16), sense, t, {}, snap),
                          3: AcquisitionResult(3, np.array([], np.int16), np.where(t >= 0, peak, 0.0), t, {}, snap)}
                # 与真机一致：只返回本帧配置打开的通道（直流帧只开采样电阻通道）。
                return [frames[number] for number in channels]

        self.Source, self.Scope, self.Acquirer = Source, Scope, Acquirer

    def current(self, t):
        if not self.sg_on:
            return np.zeros_like(t)
        k = self.true_conductance
        if self.mode[0] == "dc":
            base = np.full_like(t, k * self.mode[1])
        elif self.mode[0] == "sine":
            _, f, vpp = self.mode
            h = 1.0 / complex(1.0, 2 * math.pi * f * TAU)
            base = k * vpp / 2 * abs(h) * np.cos(2 * math.pi * f * t + np.angle(h))
        else:
            _, amp, width = self.mode
            base = np.zeros_like(t)
            on, after = (t >= 0) & (t < width), t >= width
            base[on] = 1 - np.exp(-t[on] / TAU)
            base[after] = (1 - math.exp(-width / TAU)) * np.exp(-(t[after] - width) / TAU)
            base *= k * amp
        return base + self.offset_a


@pytest.fixture
def rig(tmp_path, monkeypatch):
    copy_config(tmp_path)
    value = Rig()
    install(monkeypatch, value)
    return value


def install(monkeypatch, value):
    monkeypatch.setattr(preparation, "create_signal_generator", lambda cfg: value.Source())
    monkeypatch.setattr(preparation, "create_oscilloscope", lambda cfg: value.Scope())
    monkeypatch.setattr(preparation, "create_scope_acquisition", lambda scope, **kw: value.Acquirer())

    monkeypatch.setattr(preparation, "sleep", lambda *a, **k: None)
    monkeypatch.setattr(acquisition, "sleep", lambda *a, **k: None)


def assert_shutdown_order(events):
    """收尾：Z 通道先关同步、归零并关闭输出（切断线圈电流），再停示波器并断开两台设备。"""
    names = [e[0] if len(e) == 1 else e for e in events]
    dg_off = max(i for i, e in enumerate(names) if e == ("sg_output", False))
    sync_off = max(i for i, e in enumerate(names) if e == ("sg_sync", False))
    assert sync_off < dg_off and ("sg_dc", 0.0) in names[sync_off:dg_off]
    assert dg_off < names.index("scope_stop", sync_off)
    assert {"scope_disconnect", "sg_disconnect"} <= set(names[dg_off:])
    assert not any(str(name).startswith("amp") for name in names)


def read_config(directory):
    return yaml.safe_load((directory / "experiment_config.yaml").read_text(encoding="utf-8"))


def test_full_run_then_analysis_recovers_circuit(tmp_path, rig):
    directory = workflow.run(small_params(), project_root=tmp_path)
    config = read_config(directory)
    assert config["completion_status"] == "completed" and config["safety_shutdown"]["completed"]
    assert config["gain_check"]["ratio"] == pytest.approx(1.0, rel=0.02)
    names = sorted(p.name for p in (directory / "raw").glob("*.npz"))
    assert names[:2] == ["gain_check.npz", "pulse_00.npz"] and len(names) == 1 + 3 + 7 + 4
    # A03 零偏：先 DC 0 V，再关输出测回路断开基线，最后开输出测信号源零偏。
    first_dc = rig.events.index(("sg_dc", 0.0))
    assert rig.events[first_dc:first_dc + 4] == [("sg_dc", 0.0), ("sg_sync", True), ("sg_output", False),
                                                 ("sg_output", True)]
    assert config["predicted"]["z_drive_amplifier_enabled"] is False
    assert config["predicted"]["loop_resistance_ohm"] == pytest.approx(LOOP_OHM)
    drive = config["drives"]["Z_magnetic_field"]
    assert drive["backend"] == "dg_channel" and drive["endpoint"] == {"kind": "channel", "index": 1}
    assert drive["needs"] == ["dc", "sine"]
    assert_shutdown_order(rig.events)

    summary = analysis.analyze(directory)
    assert summary["status"] == "completed"
    assert summary["zero_offset"]["offset_current_a"] == pytest.approx(2e-3, abs=2e-5)
    # 每十倍频 2 点的对数插值误差约 10%，只核对量级与位置。
    assert summary["bandwidth_3db_hz"] == pytest.approx(1 / (2 * math.pi * TAU), rel=0.15)
    # 低频 |I/V| = 1 / (采样 10 Ω + 阻尼 10 Ω + 线圈 0 Ω + DG 源阻抗 50 Ω)。
    assert summary["transfer"][0]["admittance_a_per_v"] == pytest.approx(1.0 / LOOP_OHM, rel=0.01)
    assert summary["rise_10_90_s"] == pytest.approx(TAU * math.log(9), rel=0.05)
    assert summary["shortest_usable_pulse_width_s"] == pytest.approx(20e-6)
    assert (directory / "results" / "coil_drive_pulse.png").is_file()


def test_gain_above_declared_aborts_with_shutdown(tmp_path, monkeypatch):
    copy_config(tmp_path)
    value = Rig(true_conductance=2.0 / LOOP_OHM)  # 例如回路被短接一半，实际 I/V 是预测的 2 倍
    install(monkeypatch, value)
    with pytest.raises(SafetyAbort, match="核对 DG 负载档位"):
        workflow.run(small_params(), project_root=tmp_path)
    directory = next((tmp_path / "data" / "coil_drive_characterization").iterdir())
    config = read_config(directory)
    assert config["completion_status"] == "failed" and "I/V" in config["failure_reason"]
    assert (directory / "raw" / "gain_check.npz").is_file()
    assert not any(e[0] == "sg_sine" for e in value.events)
    assert_shutdown_order(value.events)


def test_gain_below_declared_aborts_with_shutdown(tmp_path, monkeypatch):
    """实测 I/V 远低于 1/R_loop（例如回路断线或电阻错接）时按 GAIN_LOWER_RATIO 中止。"""
    copy_config(tmp_path)
    value = Rig(true_conductance=0.1 / LOOP_OHM)
    install(monkeypatch, value)
    with pytest.raises(SafetyAbort, match="低于同一预测值"):
        workflow.run(small_params(), project_root=tmp_path)
    directory = next((tmp_path / "data" / "coil_drive_characterization").iterdir())
    assert read_config(directory)["completion_status"] == "failed"
    assert not any(e[0] == "sg_sine" for e in value.events)
    assert_shutdown_order(value.events)


def test_direct_drive_sets_high_z_before_any_level(tmp_path, rig):
    """连接后先停 Z 通道输出并配成高阻档，再写任何电平；全程不连接功放。"""
    directory = workflow.run(small_params(), project_root=tmp_path)
    events = rig.events
    first_level = min(index for index, event in enumerate(events) if event[0] in ("sg_dc", "sg_sine", "sg_pulse"))
    load = events.index(("sg_load", "INF"))
    assert load < first_level and ("sg_output", False) in events[:load]
    config = read_config(directory)
    assert config["completion_status"] == "completed"
    assert config["gain_check"]["predicted_amps_per_volt"] == pytest.approx(1.0 / LOOP_OHM)


def test_analysis_uses_recorded_prediction_for_amplifier_era_runs(tmp_path, rig):
    """1200B 时代的运行按当时记录的预测 I/V 判读，不用直驱参数重算。"""
    directory = workflow.run(small_params(), project_root=tmp_path)
    path = directory / "experiment_config.yaml"
    config = read_config(directory)
    config["predicted"] = {"amps_per_drive_volt": 10.0 / LOOP_OHM, "loop_resistance_ohm": LOOP_OHM, "gain": 10.0}
    path.write_text(yaml.safe_dump(config, allow_unicode=True, sort_keys=False), encoding="utf-8")
    result = analysis.analyze(directory, step_ids=["B01"])
    assert result["gain_check"]["predicted_amps_per_volt"] == pytest.approx(10.0 / LOOP_OHM)
    assert result["gain_check"]["ratio"] == pytest.approx(0.1, rel=0.02)


def test_measured_overcurrent_aborts(tmp_path, monkeypatch):
    copy_config(tmp_path)
    value = Rig(offset_a=0.21)  # 越过 z_pulse_coil_current ±0.2 A
    install(monkeypatch, value)
    with pytest.raises(SafetyAbort, match="越过限值"):
        workflow.run(small_params(), project_root=tmp_path)
    assert_shutdown_order(value.events)


def test_missing_sync_aborts_sweep_with_shutdown(tmp_path, monkeypatch):
    """同步缺失（DG4000 处于 DC 波形或同步未输出）时，NORMal 触发的扫频帧即中止并安全收尾。"""
    copy_config(tmp_path)
    value = Rig(sync_peak_v=0.1)  # 同步通道只有噪声幅度，远低于 1.0 V 阈值
    install(monkeypatch, value)
    with pytest.raises(SafetyAbort, match="同步信号缺失"):
        workflow.run(small_params(), project_root=tmp_path)
    # A03 用 AUTO 强制触发不依赖同步，应已完成；扫频首帧即中止。
    assert any(e[0] == "sg_sine" for e in value.events)  # 已进入扫频并设了首个正弦
    assert_shutdown_order(value.events)


def test_clamped_pulse_width_aborts_before_capture(tmp_path, monkeypatch):
    """信号源把脉宽静默钳位时立即中止，不把与设定不符的波形当有效脉冲。"""
    copy_config(tmp_path)
    value = Rig()
    value.pulse_width_clamp_s = 62.5e-6   # 例如 DG 在 50 Hz 下的最小脉宽
    install(monkeypatch, value)
    with pytest.raises(SafetyAbort, match="未生效"):
        workflow.run(small_params(), project_root=tmp_path)
    directory = next((tmp_path / "data" / "coil_drive_characterization").iterdir())
    assert not list((directory / "raw").glob("pulse_*.npz"))
    assert_shutdown_order(value.events)


def test_valid_sync_passes_sweep(tmp_path, rig):
    """正常 3.3 V 同步下扫频不被同步预检拦截（回归对照）。"""
    directory = workflow.run(small_params(), project_root=tmp_path)
    assert read_config(directory)["completion_status"] == "completed"
    assert len(list((directory / "raw").glob("sine_*.npz"))) == 7


def test_sync_armed_once_per_stage_after_first_waveform_setup(tmp_path, rig):
    """每个扫描段只在首帧锁存一次同步（关输出→开同步→开输出）；换频 APPLy 不重新锁存。"""
    workflow.run(small_params(), project_root=tmp_path)
    events = rig.events
    arming = [("sg_output", False), ("sg_sync", True), ("sg_output", True)]
    positions = [index for index in range(len(events)) if events[index:index + 3] == arming]
    assert len(positions) == 2, f"应在 A04/A05 各锁存一次：{positions}"
    for start in positions:
        assert events[start - 1][0] in ("sg_sine", "sg_pulse")


def test_transient_sync_loss_is_rearmed_and_reframed(tmp_path, rig):
    """同步锁存偶发失败（真机约三成）时丢帧重采，不把整段扫频判成失败。"""
    rig.drop_sync_frames = 1
    directory = workflow.run(small_params(), project_root=tmp_path)
    assert read_config(directory)["completion_status"] == "completed"
    assert len(list((directory / "raw").glob("sine_*.npz"))) == 7


def test_cancel_mid_sweep_shuts_down_and_keeps_frames(tmp_path, rig):
    rig.cancel_at = 8  # 5 帧零偏 + 1 帧增益 + 第 2 个扫频点
    ctx = workflow.Workflow(small_params(), project_root=tmp_path)
    with pytest.raises(WorkflowCancelled):
        ctx.execute(["A01", "A02", "A03", "A04"])
    ctx.finish(WorkflowCancelled("模拟取消"))
    assert ctx.states["A04"]["status"] == "cancelled" and ctx.states["A06"]["status"] == "completed"
    assert (ctx.directory.root / "raw" / "sine_00.npz").is_file()
    assert read_config(ctx.directory.root)["completion_status"] == "cancelled"
    assert_shutdown_order(rig.events)


def test_missing_current_limit_refuses_before_connection(tmp_path, monkeypatch):
    copy_config(tmp_path, drop_current_limit=True)
    value = Rig()
    install(monkeypatch, value)
    with pytest.raises(ValueError, match="z_pulse_coil_current"):
        workflow.Workflow(small_params(), project_root=tmp_path)
    assert value.events == []


@pytest.mark.parametrize("changes, message", [
    ({"sine_peak_current_ma": 350.0}, "安全拦截"),
    ({"pulse_repetition_hz": 6000.0}, "占空比"),
    ({"scope_sync_channel": 2}, "不能相同"),
    ({"frequency_start_hz": 2e6}, "低于终止频率"),
    ({"sine_peak_current_ma": 130.0, "resistor_rated_w": 0.1}, "功耗"),
    ({"pulse_current_ma": 150.0}, "高阻档"),  # 150 mA × 70 Ω = 10.5 V，超过 DG 高阻档 ±10 V
])
def test_preflight_rejects_unsafe_or_inconsistent_plans(tmp_path, changes, message):
    copy_config(tmp_path)
    with pytest.raises(ValueError, match=message):
        preparation.preflight(small_params(**changes), tmp_path)


def set_signal_generator_model(root, key, model):
    """把副本中 ``key`` 所在信号源的型号改为 ``model``。"""
    mapping = yaml.safe_load((root / "params" / "mapping.yaml").read_text(encoding="utf-8"))["mapping"]
    path = root / "params" / "devices.yaml"
    library = yaml.safe_load(path.read_text(encoding="utf-8"))
    library["devices"][mapping[key]["device_id"]]["model"] = model
    path.write_text(yaml.safe_dump(library, allow_unicode=True, sort_keys=False), encoding="utf-8")


def test_preflight_rejects_dg900_source_before_connection(tmp_path):
    """脉宽钳位判断依赖 DG4000 专有的脉冲边沿回读，DG900 作 Z 信号源在预检拒绝。"""
    copy_config(tmp_path)
    preparation.preflight(small_params(), tmp_path)
    set_signal_generator_model(tmp_path, "Z_magnetic_field", "DG900")
    with pytest.raises(ValueError, match=r"Z_magnetic_field 映射到 DG900.*get_pulse_leading、get_pulse_trailing"):
        preparation.preflight(small_params(), tmp_path)


def test_stepwise_rerun_copies_zero_frames_to_new_directory(tmp_path, rig):
    ctx = workflow.Workflow(small_params(), project_root=tmp_path)
    ctx.execute(["A01", "A02", "A03", "A04"])
    first = ctx.directory.root
    assert read_config(first)["completion_status"] == "completed"
    ctx.update_parameters({"FREQUENCY_STOP_HZ": 1e5})
    assert ctx.states["A03"]["status"] == "completed" and ctx.states["A04"]["status"] == "stale"
    with pytest.raises(ValueError, match="缺少前置"):
        stages.validate_selection(stages.ACQUISITION, {**ctx.states, "A03": {"status": "pending", "error": ""}}, ["A04"])
    ctx.execute(["A04"])
    second = ctx.directory.root
    assert second != first and read_config(second)["zero_inherited_from"] == first.name
    assert (second / "raw" / "zero_on_00.npz").is_file() and len(list(second.glob("raw/sine_*.npz"))) == 5
    assert len(list(first.glob("raw/sine_*.npz"))) == 7  # 旧轮次原样保留
    ctx.finish()
    result = analysis.analyze(second, step_ids=["B01"])
    assert result["status"] == "partial" and len(result["transfer"]) == 5
    assert_shutdown_order(rig.events)


def test_every_visible_parameter_has_an_edit_entry():
    visible = set(CoilDriveCharacterizationParams().to_external())
    flow = stages.definition()
    shown = {key for stage in flow["acquisition"] + flow["analysis"] for key in stage["display_parameters"]}
    assert visible == shown
    assert flow["parameter_impacts"]["acquisition"]["Z_DRIVE_SOURCE_IMPEDANCE_OHM"] == ["A03", "A04", "A05"]
    assert flow["parameter_impacts"]["acquisition"]["SCOPE_ACQUIRE_DELAY_S"] == ["A03", "A04", "A05"]
    assert flow["parameter_impacts"]["acquisition"]["PULSE_WIDTHS_US"] == ["A05"]
    assert flow["parameter_impacts"]["analysis"]["AREA_TOLERANCE"] == ["B02"]


def test_default_yaml_round_trip():
    path = ROOT / "params" / "experiments" / "coil-drive-characterization.yaml"
    params = CoilDriveCharacterizationParams.from_yaml(path)
    assert isinstance(params, ExperimentParams) and params.to_external()["PULSE_WIDTHS_US"]
    assert CoilDriveCharacterizationParams.from_external(params.to_external()) == params


COIL_TAU_S = 0.7e-6  # 2026-11-14 实测：−3 dB 230 kHz、10–90% 上升 1.43 µs → τ≈0.67–0.69 µs


def test_pulse_window_covers_tail_and_stays_readable():
    """默认参数下每个脉宽的后半窗都装得下「脉宽 + 5τ」，且脉宽不超过窗长的 40%。

    同时核对保存的默认参数文件，避免「模型默认值合规、实际跑的参数不合规」。
    """
    yaml_params = CoilDriveCharacterizationParams.from_yaml(ROOT / "params" / "experiments"
                                                            / "coil-drive-characterization.yaml")
    for params in (CoilDriveCharacterizationParams(), yaml_params):
        for width in params.pulse_widths_s:
            window = preparation.pulse_window_s(params, width)
            assert window / 2 >= width + 5 * COIL_TAU_S, f"{width * 1e6:g} µs 的后半窗装不下拖尾"
            assert window / 2 >= 2.5 * width, f"{width * 1e6:g} µs 触发后可用窗口不足 2.5 倍脉宽"
            assert width / window <= 0.4


def test_sine_window_is_closed_form_timebase_with_bounded_cycles():
    """扫频时基取 1-2-5 序列，一屏周期数落在 [SINE_CYCLES, 2.5×SINE_CYCLES)，无需搜索循环。"""
    params = CoilDriveCharacterizationParams()
    for frequency in params.frequencies():
        duration = preparation.nice_up(params.sine_cycles / frequency / 10) * 10
        cycles = duration * frequency
        assert params.sine_cycles - 1e-9 <= cycles < 2.5 * params.sine_cycles
        scale = duration / 10
        mantissa = scale / 10 ** math.floor(math.log10(scale))
        assert min(abs(mantissa - value) for value in (1.0, 2.0, 5.0)) < 1e-9


def fake_main():
    """GUI 后端测试的子进程入口：真实会话协议 + 假仪器。"""
    import os
    import sys
    root = Path(os.environ["COIL_DRIVE_TEST_ROOT"])
    payload = json.loads(os.environ["LAB_TYPED_PARAMETERS"])
    session_id = payload.pop("session_id", None)
    params = CoilDriveCharacterizationParams.from_external(payload)
    with pytest.MonkeyPatch.context() as mp:
        install(mp, Rig())
        if os.environ.get("COIL_DRIVE_TEST_FULL") == "1":
            workflow.run(params, project_root=root)
        else:
            from lab_workflows.staged_workflow import serve_workflow
            serve_workflow(workflow.Workflow(params, project_root=root, session_id=session_id), sys.stdin)


if __name__ == "__main__":
    fake_main()


def test_contract_preflight_accepts_scope_mapping_without_amplifier(monkeypatch):
    """通用映射预检按示波器类型校验新键，不按信号源要求 channel；直驱不要求功放映射。"""
    from ... import common, instrument_config
    from ...experiments.contracts import ExperimentDefinition
    from .run_format import REQUIRED_MAPPING_KEYS

    assert "coil_drive_amplifier" not in REQUIRED_MAPPING_KEYS
    mapping = {
        "Z_magnetic_field": {"instrument": "signal_generator", "channel": 1},
        "coil_current_scope": {"instrument": "oscilloscope", "device_id": "scope"},
    }
    monkeypatch.setattr(common, "load_mapping", lambda: mapping)
    monkeypatch.setattr(instrument_config, "validate_mapping_usage", lambda keys: None)
    definition = ExperimentDefinition(
        id="coil-drive-characterization", title="", category="", family="",
        variant="", description="", data_type="", required_devices=(),
    )
    assert definition._mapping_errors() == []
