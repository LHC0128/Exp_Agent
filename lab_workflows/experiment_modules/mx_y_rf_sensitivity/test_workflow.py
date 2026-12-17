"""真实准备、DAQ、温控和写文件配假仪器的回归。"""
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock
import json
import os
import time
import numpy as np
import pytest
import yaml
from lockin_amplifier import HF2Instrument, DAQResult
from test_support import scaled_timeout
from ...common import WorkflowCancelled, find_project_root, load_mapping
from ...steps import routed_signal_generator
from . import workflow, preparation, excitation, acquisition_steps, acquisition, _helpers
from .analysis_core import absolute_dispersive_response
from .models import MxYRFParams
from .stages import ACQUISITION, FINISH_ID, definition

ACQUISITION_CASES = {
    "mx-y-rf-sensitivity": {"mode": "grouped", "cases": {
        "order": ["test_real_full_order_and_slow_disk"],
        "slow_disk": ["test_real_full_order_and_slow_disk"],
        "cancel": ["test_failure_keeps_prior_points_and_shutdown"],
        "acquire_failure": ["test_failure_keeps_prior_points_and_shutdown"],
        "restore_failure": ["test_restore_failure_rescues_current_payload"],
        "save_failure": ["test_save_failure_is_reported_after_restore"],
        "partial_save": ["test_failure_keeps_prior_points_and_shutdown", "test_restore_failure_rescues_current_payload"],
        "group_change": ["test_real_full_order_and_slow_disk"],
        "last_group": ["test_real_full_order_and_slow_disk"],
        "entrypoints": ["test_full_and_stepwise_share_outputs_and_rerun_isolates_directory"],
    }, "sources": ["lab_workflows/experiment_modules/mx_y_rf_sensitivity/workflow.py",
        "lab_workflows/experiment_modules/mx_y_rf_sensitivity/acquisition_steps.py",
        "lab_workflows/experiment_modules/mx_y_rf_sensitivity/excitation.py",
        "lab_workflows/experiment_modules/mx_y_rf_sensitivity/preparation.py"]},
}


def copy_config(root):
    source = find_project_root()
    (root / "params").mkdir(exist_ok=True)
    for name in ("mapping.yaml", "devices.yaml", "safety_limits.yaml"):
        (root / "params" / name).write_bytes((source / "params" / name).read_bytes())
    path = root / "params/mapping.yaml"
    config = yaml.safe_load(path.read_text(encoding="utf-8"))
    for key in ("lockin_demod0", "lockin_demod1"):
        if key in config["mapping"]:
            config["mapping"][key]["device_id"] = "hf2_dev18246"
    path.write_text(yaml.safe_dump(config, allow_unicode=True), encoding="utf-8")


class FakeSignal:
    def __init__(self, resource, rig):
        self.resource, self.rig = resource, rig
        self.output, self.amplitude, self.phase, self.frequency, self.dc = {}, {}, {}, {}, {}
        self.clock = "INT"

    def connect(self):
        self.rig.events.append("connect")

    def disconnect(self):
        self.rig.events.append("disconnect")

    def set_ref_clock_source(self, value):
        self.clock = value

    def get_ref_clock_source(self):
        if self.rig.clock_error:
            raise OSError("模拟参考时钟失败")
        return self.clock

    def __getattr__(self, name):
        if name.startswith("iter_"):
            raise AttributeError(name)
        def command(*args, channel=1, **kwargs):
            value = args[0] if args else None
            if name == "get_output":
                return self.output.get(channel, False)
            if name in ("set_output", "set_amplitude", "set_phase_adjust", "set_frequency"):
                attribute = {"set_output": "output", "set_amplitude": "amplitude", "set_phase_adjust": "phase", "set_frequency": "frequency"}[name]
                getattr(self, attribute)[channel] = value
                temp = self.rig.mapping["Temp_Switch"]
                if self.resource != temp["resource"] or channel != temp["channel"]:
                    self.rig.events.append("configure")
            if name == "setup_dc":
                self.dc[channel] = float(value)
                temp = self.rig.mapping["Temp_Switch"]
                if self.resource == temp["resource"] and channel == temp["channel"]:
                    enabled = bool(value)
                    self.rig.events.append("on" if enabled else "off")
                    if enabled and self.rig.restore_error and self.rig.captures:
                        raise OSError("模拟温控恢复失败")
                    self.rig.enabled = enabled
            if name == "setup_sine":
                assert self.rig.enabled, "波形准备必须在温控开启时"
                self.frequency[channel], self.amplitude[channel] = float(args[0]), float(args[1])
                self.rig.events.append("prepare_sine")
        return command


class FakeHF2(HF2Instrument):
    def __init__(self, rig, **kwargs):
        super().__init__(**kwargs)
        self.rig, self.nodes = rig, {}

    def connect(self):
        self.rig.events.append("connect")

    def disconnect(self):
        self.rig.events.append("disconnect")

    def sync(self):
        pass

    def set_int(self, path, value):
        self.nodes[path] = value

    def set_double(self, path, value):
        self.nodes[path] = value

    def get_int(self, path):
        return 210000000 if path.endswith("/clockbase") else int(self.nodes.get(path, 0))

    def get_double(self, path):
        return float(self.nodes.get(path, 0))


def install_rig(root, monkeypatch, params=None):
    mapping = load_mapping(root)
    rig = SimpleNamespace(root=root, mapping=mapping, events=[], generators={}, captures=[], enabled=True,
        cancel=False, fault_index=None, acquire_error=None, restore_error=False, save_error=False, clock_error=False)
    rig.params = params or replace(MxYRFParams(), y_rf_amp_points=21, noise_n_avg=2,
        noise_rate_sa_s=1000, noise_duration_s=0.256, response_duration_s=0.016,
        system_settle_s=0.001, temp_switch_on_lag_s=0, y_rf_nt_per_vpp=10)
    for config in mapping.values():
        if config["instrument"] == "signal_generator":
            rig.generators.setdefault(config["resource"], FakeSignal(config["resource"], rig))
    monkeypatch.setattr(routed_signal_generator, "create_signal_generator", lambda config: rig.generators[config["resource"]])
    monkeypatch.setattr(preparation, "create_signal_generator", lambda config: rig.generators[config["resource"]])
    monkeypatch.setattr(preparation, "GS200Instrument", lambda resource: Mock())
    monkeypatch.setattr(preparation, "TECInstrument", lambda **kwargs: Mock())
    monkeypatch.setattr(preparation, "create_lockin", lambda config: FakeHF2(rig, device_id=config["device_id"]))
    monkeypatch.setattr(workflow, "find_project_root", lambda: root)
    runtime_check = _helpers.check_cancelled

    def check():
        runtime_check()
        if rig.cancel:
            raise WorkflowCancelled("模拟取消")

    def wait(seconds):
        rig.events.append("settle")
        check()

    for module in (workflow, acquisition_steps, acquisition, _helpers):
        monkeypatch.setattr(module, "check_cancelled", check)
    monkeypatch.setattr(acquisition_steps, "_sleep", wait)
    monkeypatch.setattr(preparation, "_sleep", lambda seconds: check())
    monkeypatch.setattr(acquisition_steps, "_uncancellable_sleep", lambda seconds: None)
    monkeypatch.setattr(workflow, "report_runtime_progress", lambda *args, **kwargs: None)

    def acquire(hf2, config, **kwargs):
        assert not rig.enabled
        assert config.signal_paths == ["sample.r"], "本实验只能采集 R"
        rig.events.append("acquire")
        index = len(rig.captures)
        rig.captures.append(config.duration)
        if rig.fault_index == index:
            raise rig.acquire_error or WorkflowCancelled("模拟取消")
        kwargs["cancellation_check"]()
        rf_config = rig.mapping["rf_coil"]
        rf = rig.generators[rf_config["resource"]]
        channel = rf_config["channel"]
        amplitude = float(rf.amplitude.get(channel, 0)) if rf.output.get(channel) else 0.0
        if rf.phase.get(channel) == 180:
            amplitude = -amplitude
        if rig.params.linewidth_mode == "frequency_sweep" and index < rig.params.frequency_points:
            frequency = float(rf.frequency[channel])
            mean = 0.1 + 0.5 / np.sqrt(1 + ((frequency - 10000) / 300)**2)
        else:
            mean = float(absolute_dispersive_response(np.asarray(amplitude), 0.01, 0.05, 0, 0.1))
        values = np.full(max(8, config.grid_cols), mean)
        if not rf.output.get(channel):
            values = values + np.random.default_rng(index).normal(0, 1e-5, values.size)
        return [DAQResult(signal_name="sample.r", demod_index=kwargs["demod_idx"],
            values=values, time=np.arange(values.size) / kwargs["actual_rate"])]

    monkeypatch.setattr(acquisition.daq, "acquire_data", acquire)
    return rig


@pytest.fixture
def rig(tmp_path, monkeypatch):
    copy_config(tmp_path)
    return install_rig(tmp_path, monkeypatch)


def through(last):
    ids = [stage.id for stage in ACQUISITION if stage.id != FINISH_ID]
    return ids[:ids.index(last) + 1]


def assert_safe(rig):
    assert rig.enabled
    for key in ("rf_coil", "X_magnetic_field", "Z_magnetic_field"):
        config = rig.mapping[key]
        assert rig.generators[config["resource"]].output[config["channel"]] is False
    for key in ("Pump_modulation", "Time_sequence"):
        config = rig.mapping[key]
        assert rig.generators[config["resource"]].output[config["channel"]] is True


def test_real_full_order_and_slow_disk(rig, monkeypatch):
    original = np.savez

    def save(path, **data):
        assert rig.enabled, "恢复温控前不能写文件"
        if "attempt" in str(path) or Path(path).name.startswith("noise_"):
            rig.events.append("save")
            time.sleep(0.002)
        original(path, **data)

    monkeypatch.setattr(np, "savez", save)
    directory = workflow.run(rig.params)
    assert_safe(rig)
    for index, event in enumerate(rig.events):
        if event == "acquire":
            assert rig.events[index - 2:index] == ["off", "settle"]
            assert rig.events[index + 1] == "on"
            assert "save" in rig.events[index + 2:index + 5]
    assert len(list((directory / "raw").glob("amplitude_*_attempt_00.npz"))) == rig.params.y_rf_amp_points
    assert len(list((directory / "raw").glob("noise_*.npz"))) == rig.params.noise_n_avg
    with np.load(directory / "raw/amplitude_scan.npz") as data:
        np.testing.assert_array_equal(data["hardware_phase_deg"][:10], 180)
        assert data["signed_amplitude_vpp"][-1] == rig.params.y_rf_amp_stop_vpp
    config = yaml.safe_load((directory / "experiment_config.yaml").read_text(encoding="utf-8"))
    assert config["completion_status"] == "completed"
    assert config["temperature_control"]["actual_temperature_c"] is None
    assert config["phase_calibration_status"] == "not_applicable"


@pytest.mark.parametrize("failure", [WorkflowCancelled("模拟取消"), OSError("模拟采集失败")])
def test_failure_keeps_prior_points_and_shutdown(rig, failure):
    rig.fault_index, rig.acquire_error = 1, failure
    with pytest.raises(type(failure)) as caught:
        workflow.run(rig.params)
    assert caught.value is failure
    assert_safe(rig)
    directory = next((rig.root / "data/Mx_Y_RF_Sensitivity").iterdir())
    assert (directory / "raw/amplitude_0000_attempt_00.npz").is_file()
    assert not (directory / "raw/amplitude_0001_attempt_00.npz").exists()


def test_restore_failure_rescues_current_payload(rig):
    rig.restore_error = True
    with pytest.raises(OSError, match="温控恢复失败"):
        workflow.run(rig.params)
    directory = next((rig.root / "data/Mx_Y_RF_Sensitivity").iterdir())
    with np.load(directory / "raw/amplitude_0000_attempt_00.npz") as data:
        assert len(data["r_v"]) >= 8
    config = yaml.safe_load((directory / "experiment_config.yaml").read_text(encoding="utf-8"))
    assert config["completion_status"] == "failed"
    assert not config["safety_shutdown"]["completed"]
    assert len(rig.captures) == 1


def test_save_failure_is_reported_after_restore(rig, monkeypatch):
    original = np.savez

    def save(path, **data):
        assert rig.enabled
        if "attempt" in str(path):
            raise OSError("模拟磁盘失败")
        original(path, **data)

    monkeypatch.setattr(np, "savez", save)
    with pytest.raises(OSError, match="磁盘失败"):
        workflow.run(rig.params)
    assert_safe(rig)


def test_full_and_stepwise_share_outputs_and_rerun_isolates_directory(rig):
    first = workflow.run(rig.params)
    original = (first / "experiment_config.yaml").read_bytes()
    rig.captures.clear()
    ctx = workflow.Workflow(rig.params)
    ctx.execute(through("A07"))
    ctx.execute(["A08", "A09", "A10", "A11"])
    with np.load(first / "raw/amplitude_scan.npz") as full, np.load(ctx.directory.raw / "amplitude_scan.npz") as split:
        np.testing.assert_allclose(full["r_mean_v"], split["r_mean_v"])
    second = ctx.directory.root
    with pytest.raises(ValueError, match="缺少前置"):
        ctx.execute(["A09"])
    ctx.execute(["A07", "A08", "A09", "A10", "A11"])
    assert ctx.directory.root != second
    assert (first / "experiment_config.yaml").read_bytes() == original
    assert (second / "raw/amplitude_scan.npz").is_file()
    ctx.finish()


def test_missing_dependencies_and_parameter_impacts_match_real_update(rig):
    ctx = workflow.Workflow(rig.params)
    with pytest.raises(ValueError, match="缺少前置"):
        ctx.execute(["A09"])
    assert not rig.events
    ctx.execute(through("A07"))
    before = ctx.snapshot()["steps"]
    ctx.execute(["A01"])
    assert ctx.snapshot()["steps"] == before
    for state in ctx.states.values():
        state["status"] = "completed"
    ctx.update_parameters({"TEMP_SWITCH_ON_LAG_S": 0.5})
    expected = set(definition()["parameter_impacts"]["acquisition"]["TEMP_SWITCH_ON_LAG_S"])
    assert {key for key, state in ctx.states.items() if state["status"] == "stale"} == expected
    ctx.finish()


def test_frequency_gate_quality_failure_blocks_next_stage_and_keeps_diagnostics(rig, monkeypatch):
    rig.params = replace(rig.params, linewidth_mode="frequency_sweep", frequency_points=9)
    ctx = workflow.Workflow(rig.params)
    monkeypatch.setattr(acquisition_steps, "fit_lorentzian_response", lambda *args, **kwargs:
        SimpleNamespace(success=False, rejection_reasons=["模拟拟合失败"], to_dict=lambda: {"success": False}))
    ctx.execute(through("A09"))
    assert ctx.states["A08"]["status"] == "quality_failed"
    assert ctx.states["A09"]["status"] == "pending"
    assert (ctx.directory.results / "frequency_gate.yaml").is_file()
    with pytest.raises(ValueError, match="缺少前置"):
        ctx.execute(["A09"])
    ctx.finish(ctx.quality_error)
    assert_safe(rig)


def test_real_bad_r_points_exhaust_retries_and_block_noise(rig, monkeypatch):
    rig.params = replace(rig.params, r_point_max_attempts=2, r_bad_point_std_threshold_v=0.01)
    reader = acquisition.daq.acquire_data
    def noisy_point(*args, **kwargs):
        result = reader(*args, **kwargs)
        result[0].values[:] += np.arange(result[0].values.size) % 2
        return result
    monkeypatch.setattr(acquisition.daq, "acquire_data", noisy_point)
    ctx = workflow.Workflow(rig.params)
    ctx.execute(through("A10"))
    assert ctx.states["A08"]["status"] == "completed" and ctx.state["frequency_gate_fit"] is None
    assert ctx.states["A09"]["status"] == "quality_failed"
    assert ctx.states["A10"]["status"] == "pending"
    assert len(rig.captures) == 2
    for index in range(2):
        with np.load(ctx.directory.raw / f"amplitude_0000_attempt_{index:02d}.npz") as data:
            assert not data["quality_accepted"] and data["r_std_v"] > 0.01
    with pytest.raises(ValueError, match="缺少前置"):
        ctx.execute(["A10"])
    assert len(rig.captures) == 2
    ctx.finish(ctx.quality_error)
    assert_safe(rig)


def test_all_visible_parameters_have_editors_and_impacts_are_shared(rig):
    flow = definition()
    visible = {field["name"] for field in rig.params.schema(rig.root)["fields"]}
    shown = {key for stage in flow["acquisition"] + flow["analysis"] for key in stage["display_parameters"]}
    assert shown == visible
    assert not any("校相" in stage["title"] for stage in flow["acquisition"])
    ctx = workflow.Workflow(rig.params)
    for state in ctx.states.values():
        state["status"] = "completed"
    ctx.update_parameters({"NOISE_DURATION_S": 0.5, "RESPONSE_DURATION_S": 0.032})
    expected = set(flow["parameter_impacts"]["acquisition"]["NOISE_DURATION_S"]) | set(
        flow["parameter_impacts"]["acquisition"]["RESPONSE_DURATION_S"])
    assert {key for key, state in ctx.states.items() if state["status"] == "stale"} == expected
    ctx.finish()


def test_clock_failure_releases_connections_after_safe_outputs(rig):
    ctx = workflow.Workflow(rig.params)
    ctx.execute(through("A07"))
    rig.clock_error = True
    failure = None
    try:
        ctx.execute(["A03"])
    except Exception as exc:
        failure = exc
    assert failure is not None
    ctx.finish(failure)
    assert_safe(rig)
    assert "disconnect" in rig.events
    assert ctx.states[FINISH_ID]["status"] == "completed"


def test_legacy_workflow_exports_still_run_real_single_point_api(rig):
    from ...steps import DeviceSession
    session = DeviceSession()
    devices, channels = workflow.connect_mx_y_rf_devices(rig.mapping, session)
    snapshot = workflow.snapshot_mx_y_rf_state(devices, channels)
    assert "identity_readback" in snapshot
    rate, clocks = workflow.configure_mx_y_rf_outputs(rig.params, devices, channels, rig.mapping)
    assert clocks
    result = workflow.acquire_mx_y_rf_point(rig.params, rig.root / "legacy/raw", devices,
        channels, rate, rig.mapping["lockin_demod0"]["device_id"], results_dir=rig.root / "legacy/results")
    assert result["actual_noise_rate_sa_s"] == rig.params.noise_rate_sa_s
    assert (rig.root / "legacy/raw/amplitude_scan.npz").is_file()
    assert workflow.safe_shutdown(devices, channels, rig.params).completed
    assert_safe(rig)


def test_failed_pump_reconfiguration_restores_last_success_and_keeps_run_snapshots(rig, monkeypatch):
    ctx = workflow.Workflow(rig.params)
    ctx.execute(through("A07"))
    first, original = ctx.directory.config_path, dict(ctx.run_parameters)
    expected = ctx.pump_parameters
    ctx.update_parameters({"PUMP_CARRIER_FREQUENCY_HZ": 99e6, "PUMP_CARRIER_AMPLITUDE_VPP": 0.15})
    device, channel = ctx.devices["pump_rf"], ctx.channels["pump_carrier"]
    setter = device.set_output
    failure = OSError("模拟新载波写入后开启失败")

    def fail_once(value, *, channel=1):
        if channel == ctx.channels["pump_carrier"] and value and device.frequency[channel] == 99e6:
            raise failure
        return setter(value, channel=channel)

    monkeypatch.setattr(device, "set_output", fail_once)
    with pytest.raises(OSError) as caught:
        ctx.execute(["A06"])
    assert caught.value is failure
    assert device.frequency[channel] == 99e6
    assert ctx.pump_parameters is expected
    attempted = dict(ctx.run_parameters)
    ctx.finish(failure)
    assert (device.frequency[channel], device.amplitude[channel]) == (
        expected.pump_carrier_frequency_hz, expected.pump_carrier_amplitude_vpp)
    assert_safe(rig)
    assert ctx.run_parameters == attempted
    assert yaml.safe_load(first.read_text(encoding="utf-8"))["parameters"] == original
    assert yaml.safe_load(ctx.directory.config_path.read_text(encoding="utf-8"))["parameters"] == attempted


def test_failed_response_reconfiguration_after_noise_restores_previous_success(rig, monkeypatch):
    ctx = workflow.Workflow(rig.params)
    ctx.execute(through("A10"))
    expected = ctx.response_parameters
    first, original = ctx.directory.config_path, dict(ctx.run_parameters)
    ctx.update_parameters({"Y_RF_FREQUENCY_HZ": 11000, "RESPONSE_RATE_SA_S": 2000})
    hf2, setter = ctx.devices["hf2"], ctx.devices["hf2"].set_double
    failure = OSError("模拟新响应配置中途失败")

    def fail_new_rate(path, value):
        if path.endswith("/rate") and value == 2000:
            raise failure
        setter(path, value)

    monkeypatch.setattr(hf2, "set_double", fail_new_rate)
    with pytest.raises(OSError) as caught:
        ctx.execute(["A07"])
    assert caught.value is failure
    assert ctx.response_parameters is expected and ctx.demod_mode == "noise"
    assert hf2.get_double(hf2.osc_path(expected.demod_osc_idx) + "/freq") == 11000
    ctx.finish(failure)
    assert hf2.get_double(hf2.osc_path(expected.demod_osc_idx) + "/freq") == expected.y_rf_frequency_hz
    assert hf2.get_double(hf2.demod_path(expected.demod_idx) + "/rate") == expected.response_rate_sa_s
    assert yaml.safe_load(first.read_text(encoding="utf-8"))["parameters"] == original
    assert_safe(rig)


@pytest.mark.parametrize("fault", ["configure", "cancel", "save", "temperature_restore", "response_restore"])
def test_noise_fault_and_unexecuted_apply_use_successful_restoration_snapshot(rig, monkeypatch, fault):
    ctx = workflow.Workflow(rig.params)
    ctx.execute(through("A09"))
    expected, original = ctx.response_parameters, dict(ctx.run_parameters)
    amplitude = (ctx.directory.raw / "amplitude_scan.npz").read_bytes()
    failure = WorkflowCancelled("模拟噪声取消") if fault == "cancel" else OSError("模拟噪声故障")
    if fault == "configure":
        hf2, setter = ctx.devices["hf2"], ctx.devices["hf2"].set_double
        def fail_noise_rate(path, value):
            if path.endswith("/rate") and value == rig.params.noise_rate_sa_s:
                raise failure
            setter(path, value)
        monkeypatch.setattr(hf2, "set_double", fail_noise_rate)
    elif fault == "save":
        writer = np.savez
        def fail_second_noise(path, **data):
            assert rig.enabled
            if Path(path).name == "noise_001.npz":
                raise failure
            writer(path, **data)
        monkeypatch.setattr(np, "savez", fail_second_noise)
    elif fault == "temperature_restore":
        rig.restore_error = True
    else:
        rig.fault_index, rig.acquire_error = len(rig.captures) + 1, failure
    with pytest.raises((OSError, WorkflowCancelled)) as caught:
        ctx.execute(["A10"])
    failure = caught.value
    assert ctx.demod_mode == "noise"
    if fault in ("cancel", "save", "temperature_restore", "response_restore"):
        with np.load(ctx.directory.raw / "noise_000.npz") as data:
            assert data["r_v"].size >= 8
    events = list(rig.events)
    ctx.update_parameters({"PUMP_CARRIER_FREQUENCY_HZ": 99e6, "PUMP_CARRIER_AMPLITUDE_VPP": 0.15,
        "Y_RF_FREQUENCY_HZ": 11000, "RESPONSE_RATE_SA_S": 2000})
    assert rig.events == events
    restore = Mock(wraps=excitation._restore_response_acquisition_state)
    shutdown = Mock(wraps=preparation.safe_shutdown)
    monkeypatch.setattr(excitation, "_restore_response_acquisition_state", restore)
    monkeypatch.setattr(preparation, "safe_shutdown", shutdown)
    if fault == "response_restore":
        hf2, setter = ctx.devices["hf2"], ctx.devices["hf2"].set_double
        def fail_response_rate(path, value):
            if path.endswith("/rate") and value == expected.response_rate_sa_s:
                raise OSError("模拟响应模式恢复失败")
            setter(path, value)
        monkeypatch.setattr(hf2, "set_double", fail_response_rate)
    ctx.finish(failure)
    assert restore.call_args.args[0] is expected
    assert shutdown.call_args.args[2] is ctx.pump_parameters
    assert ctx.pump_parameters is expected
    assert str(failure) in ctx.state["failure_reason"]
    assert ctx.closed
    assert ctx.run_parameters == original
    assert yaml.safe_load(ctx.directory.config_path.read_text(encoding="utf-8"))["parameters"] == original
    assert (ctx.directory.raw / "amplitude_scan.npz").read_bytes() == amplitude
    if fault in ("temperature_restore", "response_restore"):
        assert not ctx.state["safety_shutdown"]["completed"]
        assert ctx.states[FINISH_ID]["status"] == "failed"
    else:
        hf2 = ctx.devices["hf2"]
        assert hf2.get_double(hf2.demod_path(expected.demod_idx) + "/rate") == expected.response_rate_sa_s
        assert_safe(rig)


if __name__ == "__main__":
    from .session import main
    with pytest.MonkeyPatch.context() as patch:
        root = Path(os.environ["MX_Y_RF_TEST_ROOT"])
        progress = workflow.report_runtime_progress
        install_rig(root, patch)
        patch.setattr(workflow, "report_runtime_progress", progress)
        if gate_name := os.environ.get("MX_Y_RF_TEST_SHUTDOWN_GATE"):
            gate = Path(gate_name)
            shutdown = preparation.safe_shutdown
            def gated_shutdown(devices, channels, params, **kwargs):
                gate.with_suffix(".started").write_text("收尾已开始", encoding="utf-8")
                deadline = time.monotonic() + scaled_timeout(30)
                while not gate.exists():
                    if time.monotonic() > deadline:
                        raise TimeoutError("测试未释放安全收尾")
                    time.sleep(0.01)
                report = shutdown(devices, channels, params, **kwargs)
                gate.with_suffix(".finished").write_text(json.dumps({
                    "pump_frequency_hz": devices["pump_rf"].frequency[channels["pump_carrier"]],
                    "response_rate_sa_s": devices["hf2"].get_double(
                        devices["hf2"].demod_path(params.demod_idx) + "/rate"),
                    "completed": report.completed}), encoding="utf-8")
                return report
            patch.setattr(preparation, "safe_shutdown", gated_shutdown)
        main()
