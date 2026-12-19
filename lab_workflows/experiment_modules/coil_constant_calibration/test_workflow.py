"""真实编排、真实文件与假仪器：一阶线圈链 + 假 Mx 共振，不连接硬件。"""
from __future__ import annotations

import json
import shutil
from dataclasses import replace
from pathlib import Path

import numpy as np
import pytest
import yaml

from oscilloscope import AcquisitionResult
from lockin_amplifier import HF2Instrument, MFLIInstrument

from ...common import WorkflowCancelled, find_project_root, load_mapping
from ...experiment_params import ExperimentParams
from ...steps import routed_signal_generator
from ..mx_y_rf_sensitivity import acquisition as r_acquisition
from ..z_chain_common.drive_fixtures import y_on_dg
from ..test_mapping_fixtures import set_existing_lockin_demod_device_id
from . import acquisition, analysis, preparation, stages, workflow
from .models import CoilConstantCalibrationParams
from .preparation import SafetyAbort

ACQUISITION_CASES = {
    "coil-constant-calibration": {"mode": "single", "cases": {
        "order": ["test_full_run_then_analysis_recovers_constant"],
        "cancel": ["test_cancel_mid_scan_shuts_down_and_keeps_points"],
        "acquire_failure": ["test_gain_mismatch_is_recorded_without_abort"],
        "partial_save": ["test_cancel_mid_scan_shuts_down_and_keeps_points"],
        "entrypoints": ["test_stepwise_rerun_inherits_dc_check"],
    }, "sources": [
        "lab_workflows/experiment_modules/coil_constant_calibration/preparation.py",
        "lab_workflows/experiment_modules/coil_constant_calibration/acquisition.py",
        "lab_workflows/experiment_modules/coil_constant_calibration/workflow.py",
        "lab_workflows/experiment_modules/coil_constant_calibration/session.py",
    ]},
}
REGRESSION_CASES = {
    "coil-constant-calibration": {"parameters": {
        "sources": ["lab_workflows/experiment_modules/coil_constant_calibration/models.py",
                    "params/experiments/coil-constant-calibration.yaml"],
        "tests": ["test_default_yaml_round_trip", "test_every_visible_parameter_has_an_edit_entry"],
    }},
}
ROOT = Path(__file__).resolve().parents[3]
ZERO_FIELD_HZ = 30000.0
TRUE_K_HZ_PER_MA = 600.0
GAMMA_HZ = 800.0
# 默认回路：采样 10 + 阻尼 10 + 线圈 0 + DG 源阻抗 50 = 70 Ω，直驱预测 I/V = 1/70 A/V。
PREDICTED_K_A_PER_V = 1.0 / 70.0


def copy_config(root):
    (root / "params").mkdir(parents=True, exist_ok=True)
    for name in ("devices.yaml", "mapping.yaml", "safety_limits.yaml", "clock_sources.yaml"):
        source = ROOT / "params" / name
        if source.exists():
            shutil.copyfile(source, root / "params" / name)
    path = root / "params/mapping.yaml"
    config = yaml.safe_load(path.read_text(encoding="utf-8"))
    set_existing_lockin_demod_device_id(config, "hf2_dev18246")
    y_on_dg(config)
    path.write_text(yaml.safe_dump(config, allow_unicode=True), encoding="utf-8")


def small_params(**changes):
    base = replace(
        CoilConstantCalibrationParams(),
        main_field_enabled=True, main_field_ma=15.555, main_field_center_hz=ZERO_FIELD_HZ,
        initial_hz_per_ma=TRUE_K_HZ_PER_MA, prediction_polarity="positive_increases_frequency",
        current_start_ma=-100.0, current_stop_ma=100.0, current_step_ma=25.0,
        frequency_half_width_hz=1200.0, frequency_step_hz=100.0,
        near_zero_scan_floor_hz=4000.0, near_zero_fit_floor_hz=2000.0,
        frequency_duration_s=0.005, system_settle_s=0.001, temp_switch_on_lag_s=0.0,
        zero_frames=2, settle_s=0.0, dc_check_currents_ma=[-20.0, 0.0, 20.0])
    return replace(base, **changes)


class FakeSignal:
    def __init__(self, resource, rig):
        self.resource, self.rig = resource, rig
        self.resource_string = resource  # 与 DG 驱动同名属性：驱动解析层按它认出已连接的 DG
        self.output, self.amplitude, self.phase, self.frequency, self.dc = {}, {}, {}, {}, {}
        self.clock = "INT"

    def connect(self):
        self.rig.events.append("connect")

    def disconnect(self):
        self.rig.events.append("disconnect")

    def set_ref_clock_source(self, value):
        self.clock = value

    def get_ref_clock_source(self):
        return self.clock

    def __getattr__(self, name):
        if name.startswith("iter_"):
            raise AttributeError(name)

        def command(*args, channel=1, **kwargs):
            value = args[0] if args else None
            if name == "get_output":
                return self.output.get(channel, False)
            if name == "get_shape":
                return "DC" if channel in self.dc else "SIN"
            if name in ("set_output", "set_amplitude", "set_phase_adjust", "set_frequency"):
                attribute = {"set_output": "output", "set_amplitude": "amplitude",
                             "set_phase_adjust": "phase", "set_frequency": "frequency"}[name]
                getattr(self, attribute)[channel] = value
                temp = self.rig.mapping["Temp_Switch"]
                if self.resource != temp["resource"] or channel != temp["channel"]:
                    self.rig.events.append("configure")
                if name == "set_frequency" and channel == self.rig.rf_channel:
                    self.rig.last_rf_hz = float(value)
                if name == "set_output" and self.resource == self.rig.z_resource and channel == self.rig.z_channel:
                    self.rig.events.append(("sg_output", bool(value)))
            if name == "setup_dc":
                self.dc[channel] = float(value)
                if self.resource == self.rig.z_resource and channel == self.rig.z_channel:
                    self.output[channel] = True  # 与 DG4000 驱动一致：setup_dc 会打开输出
                temp = self.rig.mapping["Temp_Switch"]
                if self.resource == temp["resource"] and channel == temp["channel"]:
                    self.rig.temp_events.append("on" if float(value) else "off")
                if self.resource == self.rig.z_resource and channel == self.rig.z_channel:
                    self.rig.events.append(("sg_dc", float(value)))
            if name == "setup_sine":
                self.frequency[channel], self.amplitude[channel] = float(args[0]), float(args[1])
                self.rig.events.append("prepare_sine")
            if name == "set_output_load":
                self.rig.events.append(("set_output_load", args[0] if args else None))
        return command



class FakeScope:
    def connect(self):
        pass

    def disconnect(self):
        pass

    def trigger_stop(self):
        pass


class FakeAcquirer:
    def __init__(self, rig):
        self.rig = rig
        self.depth_cap = None
        rig.acquirer = self

    def use_auto_depth(self, max_points):
        self.depth_cap = max_points

    def acquire_all(self, config):
        self.rig.reads += 1
        if self.rig.cancel_at is not None and self.rig.reads >= self.rig.cancel_at:
            raise WorkflowCancelled("模拟取消")
        assert self.depth_cap == self.rig.expected_depth_cap
        n = 5000
        rate = n / config.sampling_time
        time = (np.arange(n) - n / 2) / rate
        voltage = self.rig.current_a() * self.rig.sense_resistor_ohm + self.rig.rng.normal(0, 1e-4, n)
        return [AcquisitionResult(2, np.array([], np.int16), voltage, time, {},
                                  {"requested": config.to_dict()})]


class FakeGS200:
    def __init__(self):
        self.source, self.current, self.output, self.range, self.limit = "CURRent", 0.009333, True, 0.01, 0.01
        self.calls = []

    def connect(self):
        pass

    def disconnect(self):
        pass

    def get_source_function(self):
        return self.source

    def get_current(self):
        return self.current

    def get_output(self):
        return self.output

    def get_current_range(self):
        return self.range

    def get_current_limit(self):
        return self.limit

    def set_source_function(self, value):
        self.source = value
        self.calls.append(("source", value))

    def set_current(self, value):
        self.current = value
        self.calls.append(("current", value))

    def set_output(self, value):
        self.output = value
        self.calls.append(("output", value))

    def set_current_range(self, value):
        self.range = value

    def set_current_limit(self, value):
        self.limit = value
        self.calls.append(("limit", value))


class FakeTEC:
    def __init__(self):
        self.targets = []

    def connect(self):
        pass

    def disconnect(self):
        pass

    def set_target_temperature(self, value, **kwargs):
        self.targets.append(value)


class FakeLockinNodes:
    """只需模拟锁相配置与 R 采集所需的节点读写。"""

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self.nodes = {}

    def connect(self):
        pass

    def disconnect(self):
        pass

    def sync(self):
        pass

    def set_int(self, path, value):
        self.nodes[path] = value

    def set_double(self, path, value):
        self.nodes[path] = value

    def get_int(self, path):
        return 210000000 if path.endswith("/clockbase") else int(self.nodes.get(path, 0))

    def get_double(self, path):
        return float(self.nodes.get(path, 0.0))

    def get_ref_clock_source(self):
        return "INT"

    def set_ref_clock_source(self, value):
        pass


class FakeHF2(FakeLockinNodes, HF2Instrument):
    pass


class FakeMFLI(FakeLockinNodes, MFLIInstrument):
    """Y 接在 MFLI Signal Output 1 时，载波与读出共用 Osc 0，假共振按该振荡器频率响应。"""

    def __init__(self, rig, **kwargs):
        super().__init__(**kwargs)
        self.rig = rig
        self.writes = []

    def set_int(self, path, value):
        super().set_int(path, value)
        self.writes.append((path, value))

    def set_double(self, path, value):
        super().set_double(path, value)
        self.writes.append((path, value))
        if path == f"/{self.device_id}/oscs/0/freq":
            self.rig.last_rf_hz = float(value)

    def get_extclk(self):
        return True

    def set_extclk(self, enabled):
        pass


def use_y_on_mfli(root):
    """把临时映射改成 Y 由 MFLI Signal Output 1 驱动：删 rf_coil 条目与其共享组，Y 移出 XY 同机组。"""
    path = root / "params/mapping.yaml"
    config = yaml.safe_load(path.read_text(encoding="utf-8"))
    set_existing_lockin_demod_device_id(config, "mfli_dev30661")
    mapping, constraints = config["mapping"], config["constraints"]
    mapping.pop("rf_coil", None)
    y = mapping["Y_magnetic_field"]
    y.update(instrument="lockin_amplifier", device_id="mfli_dev30661", endpoint={"kind": "signal_output", "index": 0})
    y.pop("loop", None)
    constraints.get("shared_channel_groups", {}).pop("y_field_rf", None)
    members = [key for key in constraints["colocation_groups"].pop("xy_field", ()) if key not in ("Y_magnetic_field", "rf_coil")]
    if len(members) >= 2:
        constraints["colocation_groups"]["xy_field"] = members
    path.write_text(yaml.safe_dump(config, allow_unicode=True), encoding="utf-8")


class Rig:
    def __init__(self, root, *, true_k_a_per_v=PREDICTED_K_A_PER_V, offset_a=0.0, r_std=1e-4, polarity=1.0):
        """``root`` 是 ``copy_config`` 写好的临时根：假仪器按其中 Y 在 DG 的基准映射建立。"""
        self.events, self.temp_events = [], []
        self.true_k_a_per_v, self.offset_a, self.r_std, self.polarity = true_k_a_per_v, offset_a, r_std, polarity
        self.reads, self.cancel_at, self.last_rf_hz = 0, None, ZERO_FIELD_HZ
        self.rng = np.random.default_rng(20261116)
        self.acquirer = None
        self.expected_depth_cap = CoilConstantCalibrationParams().max_memory_depth
        self.generators, self.gs200, self.tec, self.hf2 = {}, FakeGS200(), FakeTEC(), FakeHF2(device_id="dev18246")
        self.mapping = load_mapping(root)
        self.sense_resistor_ohm = 10.0
        self.z_resource = str(self.mapping["Z_magnetic_field"]["resource"])
        self.z_channel = int(self.mapping["Z_magnetic_field"]["channel"])
        self.rf_channel = int(self.mapping["rf_coil"]["channel"])
        for config in self.mapping.values():
            if config.get("instrument") == "signal_generator":
                self.generators.setdefault(str(config["resource"]), FakeSignal(str(config["resource"]), self))

    def current_a(self):
        """DG 直驱：输出 OFF 时回路断开、电流为 0；ON 时 I = k·V + 零偏。"""
        z = self.generators[self.z_resource]
        if not z.output.get(self.z_channel, False):
            return 0.0
        return self.true_k_a_per_v * float(z.dc.get(self.z_channel, 0.0)) + self.offset_a

    def center_hz(self):
        current_ma = self.current_a() * 1e3
        return abs(ZERO_FIELD_HZ + self.polarity * TRUE_K_HZ_PER_MA * current_ma)


def install(monkeypatch, rig):
    monkeypatch.setattr(routed_signal_generator, "create_signal_generator",
                        lambda config: rig.generators[str(config["resource"])])
    monkeypatch.setattr(preparation, "create_signal_generator",
                        lambda config: rig.generators[str(config["resource"])])
    monkeypatch.setattr(preparation, "GS200Instrument", lambda resource: rig.gs200)
    monkeypatch.setattr(preparation, "TECInstrument", lambda **kwargs: rig.tec)
    monkeypatch.setattr(preparation, "create_lockin", lambda config: rig.hf2)

    monkeypatch.setattr(preparation, "create_oscilloscope", lambda config: FakeScope())
    monkeypatch.setattr(preparation, "create_scope_acquisition", lambda scope, **kwargs: FakeAcquirer(rig))
    monkeypatch.setattr(preparation, "sleep", lambda *args, **kwargs: None)
    monkeypatch.setattr(acquisition, "sleep", lambda *args, **kwargs: None)
    monkeypatch.setattr(acquisition, "acquire_r", lambda hf2, **kwargs: _fake_r(rig, **kwargs))

    def check_cancelled():
        if rig.cancel_at is not None and rig.reads >= rig.cancel_at:
            raise WorkflowCancelled("模拟取消")

    monkeypatch.setattr(acquisition, "check_cancelled", check_cancelled)



def _fake_r(rig, *, device_id, demod_idx, actual_rate_sa_s, duration_s, requested_rate_sa_s=None):
    rig.reads += 1
    if rig.cancel_at is not None and rig.reads >= rig.cancel_at:
        raise WorkflowCancelled("模拟取消")
    count = max(8, int(round(actual_rate_sa_s * duration_s)))
    frequency = rig.last_rf_hz
    center = rig.center_hz()
    noise = rig.rng.normal(0, rig.r_std, count)
    response = 1.0 + 2.0 * GAMMA_HZ / np.hypot(frequency - center, GAMMA_HZ) + noise
    return {"time_s": np.arange(count) / actual_rate_sa_s, "r": response,
            "actual_rate_Sa_s": float(actual_rate_sa_s)}


@pytest.fixture
def rig(tmp_path, monkeypatch):
    copy_config(tmp_path)
    value = Rig(tmp_path)
    install(monkeypatch, value)
    return value


def read_config(directory):
    return yaml.safe_load((directory / "experiment_config.yaml").read_text(encoding="utf-8"))


def assert_shutdown_order(events):
    """收尾：Z 通道最后一次关输出前已归零，之后不再写非零电平；全程没有功放事件。"""
    z_off = max(index for index, event in enumerate(events) if event == ("sg_output", False))
    last_level = max(index for index, event in enumerate(events) if isinstance(event, tuple) and event[0] == "sg_dc")
    assert events[last_level] == ("sg_dc", 0.0) and last_level < z_off
    assert not any(isinstance(event, tuple) and str(event[0]).startswith("amp") for event in events)


def z_levels(events):
    return [event[1] for event in events if isinstance(event, tuple) and event[0] == "sg_dc"]


def run(tmp_path, params):
    return workflow.run(params, project_root=tmp_path)


def test_full_run_then_analysis_recovers_constant(tmp_path, rig):
    directory = run(tmp_path, small_params())
    config = read_config(directory)
    assert config["completion_status"] == "completed" and config["safety_shutdown"]["completed"]
    drive = config["drives"]["Y_magnetic_field"]
    assert drive["backend"] == "dg_channel" and drive["endpoint"] == {"kind": "channel", "index": rig.rf_channel}
    assert drive["commanded"]["mode"] == "off"
    assert config["main_field"] == {"enabled": True, "current_ma": 15.555, "center_hz": ZERO_FIELD_HZ}
    assert config["dc_check"]["ratio"] == pytest.approx(1.0, rel=0.02)
    assert config["current_scan"]["anchor_center_hz"] == pytest.approx(ZERO_FIELD_HZ)
    assert config["current_scan"]["scan_failed"] == 0
    assert config["current_scan"]["near_zero_skipped"] >= 1
    assert (directory / "raw" / "current_scan_index.npz").is_file()
    assert any((directory / "raw" / "current_000").glob("frequency_*_attempt_00.npz"))

    summary = analysis.analyze(directory)
    assert summary["status"] == "completed"
    payload = json.loads((directory / "results" / "calibration_evaluation.json").read_text(encoding="utf-8"))
    assert payload["success"], payload["rejection_reasons"]
    assert payload["K_Hz_per_mA"] == pytest.approx(TRUE_K_HZ_PER_MA, rel=0.02)
    assert payload["K_B_nT_per_mA"] == pytest.approx(TRUE_K_HZ_PER_MA / 7.0, rel=0.02)
    assert payload["K_signed_Hz_per_mA"] == pytest.approx(TRUE_K_HZ_PER_MA, rel=0.02)
    assert payload["I0_ma"] == pytest.approx(-ZERO_FIELD_HZ / TRUE_K_HZ_PER_MA, abs=2.0)
    assert payload["anchor_center_hz"] == pytest.approx(ZERO_FIELD_HZ)
    assert payload["geometry"]["crossing_inside"] is True
    assert (directory / "results" / "coil_constant_calibration.png").is_file()
    assert (directory / "results" / "frequency_response_fits.png").is_file()
    assert_shutdown_order(rig.events)


def test_y_rf_on_mfli_signal_output_runs_and_shuts_down(tmp_path, monkeypatch):
    """Y 改由 MFLI Signal Output 1 驱动：同一份实验代码跑完全程，复用读出锁相连接，DG 原 Y 通道不再被写。"""
    copy_config(tmp_path)
    value = Rig(tmp_path)  # 假 DG 按切换前的基准映射建立，用来核对原 Y 通道不再被写
    use_y_on_mfli(tmp_path)
    value.hf2 = FakeMFLI(value, device_id="dev32501")
    install(monkeypatch, value)
    params = small_params()
    directory = run(tmp_path, params)
    config = read_config(directory)
    assert config["completion_status"] == "completed" and config["safety_shutdown"]["completed"]
    drive = config["drives"]["Y_magnetic_field"]
    assert drive["backend"] == "mfli_signal_output" and drive["endpoint"] == {"kind": "signal_output", "index": 0}
    assert drive["safety_keys"] == ["Y_magnetic_field", "mfli_dev30661_signal_output_0"]
    assert drive["commanded"]["mode"] == "off" and drive["last_readback"]["output"] is False
    out = "/dev32501/sigouts/0/"
    writes = value.hf2.writes
    assert (out + "amplitudes/1", pytest.approx(params.y_rf_amplitude_vpp / 2)) in writes
    assert (out + "on", 1) in writes
    assert value.hf2.nodes[out + "on"] == 0 and value.hf2.nodes[out + "amplitudes/1"] == 0
    assert value.hf2.nodes[out + "offset"] == 0
    xy = value.generators[str(value.mapping["rf_coil"]["resource"])]
    assert value.rf_channel not in xy.frequency and value.rf_channel not in xy.amplitude
    assert value.rf_channel not in xy.output
    summary = analysis.analyze(directory)
    assert summary["status"] == "completed"
    payload = json.loads((directory / "results" / "calibration_evaluation.json").read_text(encoding="utf-8"))
    assert payload["K_Hz_per_mA"] == pytest.approx(TRUE_K_HZ_PER_MA, rel=0.02)
    assert_shutdown_order(value.events)


def test_preflight_rejects_y_on_mfli_without_port_limit(tmp_path):
    copy_config(tmp_path)
    use_y_on_mfli(tmp_path)
    path = tmp_path / "params/safety_limits.yaml"
    limits = yaml.safe_load(path.read_text(encoding="utf-8"))
    limits["safety_limits"].pop("mfli_dev30661_signal_output_0")
    path.write_text(yaml.safe_dump(limits, allow_unicode=True), encoding="utf-8")
    with pytest.raises(ValueError, match="mfli_dev30661_signal_output_0 未在"):
        preparation.preflight(small_params(), tmp_path)


def test_preflight_rejects_readout_demod_shared_with_y_output_mixer(tmp_path):
    copy_config(tmp_path)
    use_y_on_mfli(tmp_path)
    with pytest.raises(ValueError, match="DEMOD_IDX 不能为 1"):
        preparation.preflight(small_params(demod_idx=1), tmp_path)


def test_main_field_disabled_only_turns_output_off(tmp_path, rig):
    directory = run(tmp_path, small_params(main_field_enabled=False))
    assert not [value for name, value in rig.gs200.calls if name == "current"]
    assert ("output", False) in rig.gs200.calls
    assert read_config(directory)["main_field"]["enabled"] is False


def test_main_field_enabled_sets_current(tmp_path, rig):
    directory = run(tmp_path, small_params())
    currents = [value for name, value in rig.gs200.calls if name == "current"]
    assert currents and currents[-1] == pytest.approx(0.015555)
    assert ("output", True) in rig.gs200.calls
    assert read_config(directory)["main_field"] == {
        "enabled": True, "current_ma": 15.555, "center_hz": ZERO_FIELD_HZ}


def test_scope_depth_cap_defaults_low_and_follows_parameter(tmp_path, rig):
    """直流帧深度按 MAX_MEMORY_DEPTH 下发；默认降到 1 000 点，避免单帧 10 MB 的传输。"""
    assert CoilConstantCalibrationParams().max_memory_depth == 1_000
    rig.expected_depth_cap = 1_000
    ctx = workflow.Workflow(small_params(max_memory_depth=1_000), project_root=tmp_path)
    ctx.execute(["A01", "A02"])
    assert rig.acquirer.depth_cap == 1_000


def test_current_frame_does_not_gate_temperature(tmp_path, rig):
    """读电流是纯电学量：只有 R 频点关温控，每个电流点不再额外断一次 TEC。"""
    directory = run(tmp_path, small_params())
    points = sum(int(np.load(scan)["frequency_hz"].size)
                 for scan in sorted((directory / "raw").glob("current_*/frequency_scan.npz")))
    assert points > 0
    assert rig.temp_events.count("off") == points


def test_zero_baseline_uses_dg_output_off_then_on(tmp_path, rig):
    """A04 零偏：DC 0 V 下先关 DG 输出（回路断开）取基线，再开输出取零偏，不依赖功放。"""
    ctx = workflow.Workflow(small_params(), project_root=tmp_path)
    ctx.execute(["A01", "A02", "A03"])
    start = len(rig.events)
    ctx.execute(["A04"])
    toggles = [event for event in rig.events[start:] if isinstance(event, tuple) and event[0] == "sg_output"]
    assert toggles[:2] == [("sg_output", False), ("sg_output", True)]
    assert ctx.state["amplifier"]["enabled"] is False
    assert ctx.state["dc_check"]["predicted_amps_per_volt"] == pytest.approx(PREDICTED_K_A_PER_V)
    ctx.finish()
    assert_shutdown_order(rig.events)


def test_gain_mismatch_is_recorded_without_abort(tmp_path, monkeypatch):
    copy_config(tmp_path)
    value = Rig(tmp_path, true_k_a_per_v=0.8 * PREDICTED_K_A_PER_V)  # 实测 I/V 只有预测的 80%
    install(monkeypatch, value)
    directory = run(tmp_path, small_params())
    config = read_config(directory)
    assert config["completion_status"] == "completed"
    assert config["dc_check"]["ratio"] == pytest.approx(0.8, rel=0.02)
    assert config["dc_check"]["r_squared"] > 0.999
    assert (directory / "raw" / "dc_check_00.npz").is_file()
    assert config["current_scan"]["scan_failed"] == 0


def test_measured_offset_is_recorded_without_abort(tmp_path, monkeypatch):
    copy_config(tmp_path)
    value = Rig(tmp_path, offset_a=0.03)  # 0 V 下实测 30 mA 零偏：只记录，A08 按实测 k 与偏置换算电平
    install(monkeypatch, value)
    directory = run(tmp_path, small_params())
    config = read_config(directory)
    assert config["completion_status"] == "completed"
    assert config["dc_check"]["offset_a"] == pytest.approx(0.03, rel=0.05)


def test_measured_k_beyond_dg_high_z_stops_before_write(tmp_path, monkeypatch):
    """实测 I/V 只有预测的一半时 100 mA 需 14 V：A08 写入前按高阻档 ±10 V 拒绝，收尾照常。"""
    copy_config(tmp_path)
    value = Rig(tmp_path, true_k_a_per_v=0.5 * PREDICTED_K_A_PER_V)
    install(monkeypatch, value)
    ctx = workflow.Workflow(small_params(), project_root=tmp_path)
    with pytest.raises(ValueError, match="高阻档") as failure:
        ctx.execute([stage.id for stage in stages.ACQUISITION if stage.id != stages.FINISH_ID])
    ctx.finish(failure.value)
    assert ctx.states[stages.RUN_ID]["status"] == "failed"
    assert max(abs(level) for level in z_levels(value.events)) <= 10.0
    assert_shutdown_order(value.events)


def test_wrong_polarity_leaves_points_unaccepted_without_abort(tmp_path, monkeypatch):
    copy_config(tmp_path)
    value = Rig(tmp_path, polarity=-1.0)  # 实际正电流降频，但参数仍是 positive_increases
    install(monkeypatch, value)
    directory = run(tmp_path, small_params())
    config = read_config(directory)
    assert config["completion_status"] == "completed"  # 采集不中止，只把失配点留给分析剔除
    with pytest.raises(ValueError, match="少于 MIN_ACCEPTED_POINTS"):
        analysis.analyze(directory)


def test_cancel_mid_scan_shuts_down_and_keeps_points(tmp_path, rig):
    rig.cancel_at = 20  # 第一个主扫描点的粗扫内取消
    ctx = workflow.Workflow(small_params(), project_root=tmp_path)
    with pytest.raises(WorkflowCancelled):
        ctx.execute([stage.id for stage in stages.ACQUISITION if stage.id != stages.FINISH_ID])
    ctx.finish(WorkflowCancelled("模拟取消"))
    assert ctx.states[stages.RUN_ID]["status"] == "cancelled"
    assert read_config(ctx.directory.root)["completion_status"] == "cancelled"
    assert list((ctx.directory.root / "raw" / "current_000").glob("*.npz"))
    assert_shutdown_order(rig.events)


def test_stepwise_rerun_inherits_dc_check(tmp_path, rig):
    ctx = workflow.Workflow(small_params(), project_root=tmp_path)
    ctx.execute(["A01", "A02", "A03", "A04", "A05", "A06", "A07"])
    first = ctx.directory.root
    assert ctx.states["A04"]["status"] == "completed"
    ctx.update_parameters({"CURRENT_STEP_MA": 50.0})
    assert ctx.states["A08"]["status"] in ("pending", "stale") and ctx.states["A07"]["status"] == "completed"
    ctx.execute(["A08"])
    second = ctx.directory.root
    assert second != first
    config = read_config(second)
    assert config["inherited_from"] == first.name
    assert config["dc_check"]["k_a_per_v"] == pytest.approx(PREDICTED_K_A_PER_V, rel=0.02)
    assert (second / "raw" / "dc_check_00.npz").is_file()
    assert (second / "raw" / "current_scan_index.npz").is_file()
    ctx.finish()


def test_connect_failure_after_xy_still_zeroes_x_and_y(tmp_path, rig, monkeypatch):
    """读出锁相连接失败（XY 信号源已连上、Y 驱动尚未解析）：收尾仍把 X 与 Y 通道归零关输出。"""
    def broken_lockin(config):
        raise RuntimeError("模拟锁相连接失败")

    monkeypatch.setattr(preparation, "create_lockin", broken_lockin)
    with pytest.raises(Exception, match="模拟锁相连接失败"):
        run(tmp_path, small_params())
    xy = rig.generators[str(rig.mapping["X_magnetic_field"]["resource"])]
    x_channel = int(rig.mapping["X_magnetic_field"]["channel"])
    for channel in (x_channel, rig.rf_channel):
        assert xy.dc.get(channel) == 0.0 and xy.output.get(channel) is False


def test_rerun_scan_after_round_shutdown_restarts_y_sine(tmp_path, rig):
    """A09 收尾把 Y 驱动置为 off；之后重跑 A08 先重新起正弦，再逐点换频。"""
    ctx = workflow.Workflow(small_params(), project_root=tmp_path)
    ctx.execute([stage.id for stage in stages.ACQUISITION if stage.id != stages.FINISH_ID])
    assert ctx.drives["Y_magnetic_field"].commanded()["mode"] == "off"
    ctx.update_parameters({"CURRENT_STEP_MA": 50.0})
    ctx.execute(["A08"])
    assert ctx.states["A08"]["status"] == "completed"
    assert (ctx.directory.root / "raw" / "current_scan_index.npz").is_file()
    ctx.finish()


@pytest.mark.parametrize("changes, message", [
    ({"current_start_ma": 200.0, "current_stop_ma": 100.0}, "必须小于"),
    ({"current_step_ma": 30.0}, "整数个步进"),
    ({"frequency_step_hz": 70.0, "frequency_half_width_hz": 2000.0}, "整数个 FREQUENCY_STEP_HZ"),
    ({"current_start_ma": -400.0, "current_stop_ma": 400.0}, "z_pulse_coil_current"),
    ({"current_start_ma": -150.0, "current_stop_ma": 150.0}, "高阻档"),  # 150 mA × 70 Ω = 10.5 V
    ({"near_zero_scan_floor_hz": 1000.0, "frequency_half_width_hz": 2000.0}, "NEAR_ZERO_SCAN_FLOOR_HZ"),
    ({"main_field_center_hz": 1000.0}, "MAIN_FIELD_CENTER_HZ"),
])
def test_preflight_rejects_inconsistent_plans(tmp_path, changes, message):
    copy_config(tmp_path)
    with pytest.raises(ValueError, match=message):
        preparation.preflight(small_params(**changes), tmp_path)


def test_every_visible_parameter_has_an_edit_entry():
    visible = set(CoilConstantCalibrationParams().to_external())
    flow = stages.definition()
    shown = {key for stage in flow["acquisition"] + flow["analysis"] for key in stage["display_parameters"]}
    assert visible == shown
    assert flow["parameter_impacts"]["acquisition"]["Z_DRIVE_SOURCE_IMPEDANCE_OHM"][0] == "A02"
    assert flow["parameter_impacts"]["acquisition"]["CURRENT_STEP_MA"] == ["A08", "A09"]
    assert flow["parameter_impacts"]["analysis"]["LINEAR_R_SQUARED_MIN"] == ["B03", "B04"]


def test_default_yaml_round_trip():
    path = ROOT / "params" / "experiments" / "coil-constant-calibration.yaml"
    params = CoilConstantCalibrationParams.from_yaml(path)
    assert isinstance(params, ExperimentParams)
    assert params.to_external()["PREDICTION_POLARITY"] in {
        "positive_increases_frequency", "positive_decreases_frequency"}
    assert CoilConstantCalibrationParams.from_external(params.to_external()) == params


def test_fingerprint_covers_nested_raw(tmp_path, rig):
    directory = run(tmp_path, small_params())
    fingerprint = analysis.steps.fingerprint(directory)
    assert any(name.startswith("raw/current_000/") for name in fingerprint)


def fake_main():
    """GUI 后端测试的子进程入口：真实会话协议 + 假仪器。"""
    import os
    import sys

    root = Path(os.environ["COIL_CONSTANT_TEST_ROOT"])
    payload = json.loads(os.environ["LAB_TYPED_PARAMETERS"])
    session_id = payload.pop("session_id", None)
    params = CoilConstantCalibrationParams.from_external(payload)
    with pytest.MonkeyPatch.context() as mp:
        copy_config(root)
        rig = Rig(root)
        install(mp, rig)
        if os.environ.get("COIL_CONSTANT_TEST_FULL") == "1":
            workflow.run(params, project_root=root)
        else:
            from lab_workflows.staged_workflow import serve_workflow
            serve_workflow(workflow.Workflow(params, project_root=root, session_id=session_id), sys.stdin)


if __name__ == "__main__":
    fake_main()
