"""主场扫描的微型真实编排、当前格式和安全路径；不连接仪器。"""
from __future__ import annotations

from dataclasses import replace
import json
import math
import os
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace
from unittest.mock import Mock

import numpy as np
import pytest

from ...common import WorkflowCancelled, load_mapping
from ...experiment_runtime import PROGRESS_PREFIX, PROGRESS_PROTOCOL_ENV
from ...steps import RoutedSignalGenerator, SignalGeneratorRoute
from ...steps.coil_drive_chain import SafetyAbort
from ..rf_phase_sensitivity import acquisition as point_acquisition
from ..rf_phase_sensitivity import preparation as point_preparation
from ..rf_phase_sensitivity import run_format as point_run_format
from ..rf_phase_sensitivity.models import (MOD_CARRIER_OSC_IDX, MOD_SIDEBAND_OSC_IDXS, READOUT_DEMOD_IDX,
                                           READOUT_OSC_IDX)
from ..z_chain_common.drive_fixtures import tag_resources, y_on_lockin
from ..z_chain_common.drives import bind_route_drives, resolve_y_drive, y_needs
from ..z_chain_common.keys import SOURCE_KEY, TEMP_SWITCH_KEY, X_KEY
from . import acquisition, analysis, preparation, run_format
from .definition import ADAPTER, DEFINITION
from .models import RfPhaseSensitivityMainFieldScanParams
from .workflow import Workflow

ROOT = Path(__file__).resolve().parents[3]
ACQUISITION_CASES = {"rf-phase-sensitivity-main-field-scan": {"mode": "single", "cases": {
    "order": ["test_full_scan_holds_optimum_and_publishes_results"],
    "slow_disk": ["test_full_scan_holds_optimum_and_publishes_results"],
    "cancel": ["test_cancel_between_points_keeps_completed_points_and_holds_optimum",
               "test_cancel_inside_first_point_restores_pre_run_field"],
    "acquire_failure": ["test_rejects_synthetic_daq_timestamp"],
    "restore_failure": ["test_restore_failure_saves_frames_then_aborts"],
    "save_failure": ["test_save_failure_keeps_previous_frames"],
    "partial_save": ["test_cancel_between_points_keeps_completed_points_and_holds_optimum",
                     "test_save_failure_keeps_previous_frames"],
    "entrypoints": ["test_full_scan_holds_optimum_and_publishes_results",
                    "test_stepwise_scan_reruns_into_new_directory"]},
    "sources": ["lab_workflows/experiment_modules/rf_phase_sensitivity_main_field_scan/preparation.py",
                "lab_workflows/experiment_modules/rf_phase_sensitivity_main_field_scan/acquisition.py",
                "lab_workflows/experiment_modules/rf_phase_sensitivity_main_field_scan/workflow.py",
                "lab_workflows/experiment_modules/rf_phase_sensitivity_main_field_scan/session.py",
                "experiments/RfPhaseSensitivityMainFieldScan.py"]}}
SCAN_CURRENTS = [-0.068, -0.058]


class FakeGenerator:
    """保留真实协议的读写分离；setup_dc 和 setup_square 会隐式开启输出。"""

    def __init__(self, events, name):
        self.events, self.name = events, name
        self.channels = {i: dict(output=False, shape="DC", frequency=5000., amplitude=.05, offset=0.,
                                 dc_level=0., output_load="INF", voltage_unit="VPP", burst_state=False,
                                 mod_state=False, burst_delay=0., phase_adjust=0., sync_state=False) for i in (1, 2)}
        self.restore_failures = 0

    def __getattr__(self, name):
        def getter(*, channel):
            return self.channels[channel][name[4:]]

        def setter(value, *, channel):
            self.events.append((self.name, channel, name, value))
            self.channels[channel][name[4:]] = value

        if name.startswith("get_"):
            return getter
        if name.startswith("set_"):
            return setter
        raise AttributeError(name)

    def get_dc_voltage(self, *, channel):
        return self.get_offset(channel=channel)

    def set_offset(self, value, *, channel):
        self.events.append((self.name, channel, "set_offset", value))
        # 复现 DG4162 固件 00.01.14：DC 波形下 OFFSET 写入被忽略，必须先离开 DC。
        if self.name in {"xy", "z"} and self.channels[channel]["shape"].upper() == "DC":
            return
        self.channels[channel]["offset"] = value

    def set_dc_voltage(self, value, *, channel):
        ch = self.channels[channel]
        assert ch["shape"] == "DC", "必须先选择 DC 波形"
        if self.name == "temp" and value == 5. and ch["offset"] == 0. and self.restore_failures:
            self.restore_failures -= 1
            raise IOError("注入温控恢复错误")
        ch["dc_level"] = value
        if self.name == "xy" and channel == 1:
            self.events.append((self.name, channel, "set_dc_voltage", value))
        else:
            self.set_offset(value, channel=channel)

    def setup_dc(self, value, *, channel):
        self.set_shape("DC", channel=channel)
        self.set_dc_voltage(value, channel=channel)
        self.set_output(True, channel=channel)

    def setup_square(self, *, freq, amplitude, offset, dcycle, phase, channel):
        self.channels[channel].update(shape="SQUare", frequency=freq, amplitude=amplitude, offset=offset,
                                      square_dcycle=dcycle, output=True)

    def setup_arbitrary(self, wave, freq, amplitude, offset, *, output, channel):
        assert wave.size > 1000 and np.max(abs(wave)) <= 1.0
        self.channels[channel].update(shape="USER", frequency=freq, amplitude=amplitude, offset=offset,
                                      arb_points=wave.size, output=output)

    def phase_init(self, *, channel):
        self.set_phase_adjust(0., channel=channel)

    def idn(self):
        return "RIGOL,DG4162,DG4E261300664,FAKE"

    def query(self, command):
        if "COUPling" in command:
            return "OFF,OFF,OFF"
        if command.endswith(":STATe?"):
            field = {":STATe?": "output", ":BURSt:STATe?": "burst_state",
                     ":MOD:STATe?": "mod_state", ":SYNC:STATe?": "sync_state"}
            _, route, suffix = command.split(":", 2)
            return "1" if self.channels[int(route[-1])][field[":" + suffix]] else "0"
        assert command.endswith(":POLarity?")
        return "NORM"

    def get_ref_clock_source(self):
        return "EXTernal"

    def raise_for_errors(self):
        pass

    def wait_for_operation_complete(self):
        pass

    def connect(self):
        self.events.append((self.name, "connect"))

    def disconnect(self):
        self.events.append((self.name, "disconnect"))


class FakeLockin:
    model = "MFLI"
    device_id = "dev30661"
    acquisition_mode = "daq"

    def __init__(self, events):
        self.events = events
        self.capabilities = {
            "model": "MFLI",
            "options": ["MF-F5M", "MF-MD", "MF-MOD", "MF-DIG"],
            "demodulators": 4,
            "oscillators": 4,
            "voltage_inputs": 1,
            "signal_outputs": 1,
            "aux_outputs": 4,
            "max_frequency_hz": 5e6,
        }
        dev = self.device_id
        self.values = {
            f"/{dev}/sigouts/0/on": 0,
            f"/{dev}/sigouts/0/add": 0,
            f"/{dev}/sigouts/0/range": 1.0,
            f"/{dev}/sigouts/0/offset": 0.0,
            f"/{dev}/mods/0/enable": 0,
            f"/{dev}/mods/0/mode": 1,
            f"/{dev}/mods/0/freqdevenable": 0,
            f"/{dev}/mods/0/output": 0,
            f"/{dev}/mods/0/carrier/enable": 0,
            f"/{dev}/mods/0/carrier/oscselect": 0,
            f"/{dev}/mods/0/carrier/amplitude": 0.0,
            f"/{dev}/mods/0/carrier/phaseshift": 0.0,
            f"/{dev}/mods/0/sidebands/0/enable": 0,
            f"/{dev}/mods/0/sidebands/1/enable": 0,
            f"/{dev}/mods/0/sidebands/0/oscselect": 0,
            f"/{dev}/mods/0/sidebands/1/oscselect": 0,
            f"/{dev}/mods/0/index": 0.0,
        }

    def demod_path(self, i):
        return f"/{self.device_id}/demods/{i}"

    def osc_path(self, i):
        return f"/{self.device_id}/oscs/{i}"

    def sig_in_path(self, i):
        return f"/{self.device_id}/sigins/{i}"

    def set_double(self, path, value):
        self.events.append(("mfli", path, float(value)))
        self.values[path] = float(value)

    def get_double(self, path):
        return self.values[path]

    def set_int(self, path, value):
        self.events.append(("mfli", path, int(value)))
        self.values[path] = int(value)

    def get_int(self, path):
        return self.values[path]

    def sync(self):
        pass

    def get_extclk(self):
        return True

    def connect(self):
        pass


@pytest.fixture
def rig(monkeypatch, tmp_path, mod_mapping):
    monkeypatch.setenv("LAB_DATA_ROOT", str(tmp_path / "data"))
    events = []
    xygen, zgen, temp = (FakeGenerator(events, name) for name in ("xy", "z", "temp"))
    xygen.channels[1]["offset"] = .16
    tec = Mock()
    gs = Mock()
    gs_state = dict(source_function="CURR", current=-0.001, output=True, current_range=0.01, current_limit=0.02)
    for key in gs_state:
        getattr(gs, f"get_{key}").side_effect = lambda key=key: gs_state[key]
        getattr(gs, f"set_{key}").side_effect = lambda value, key=key: gs_state.update({key: value})
    lockin = FakeLockin(events)
    channels = dict(x=1, z=2, trigger=3, temp=4)
    proxy = RoutedSignalGenerator({i: SignalGeneratorRoute(dev, c, name) for i, (name, dev, c) in enumerate(
        (("x", xygen, 1), ("z", zgen, 1), ("trigger", zgen, 2), ("temp", temp, 2)), 1)})
    devices = dict(hf2=lockin, gs200=gs, signals=proxy, channels=channels, tec=tec)
    load = point_preparation.load_mapping

    def mapping_with_y_on_lockin(root):
        # 现场接线：Y 由读出 MFLI 的 Signal Output 1 驱动（MF-MOD 载波只能由它输出）。
        mapping = load(root)
        y_on_lockin(mapping, lockin)
        return mapping

    monkeypatch.setattr(point_preparation, "load_mapping", mapping_with_y_on_lockin)

    def connect(ctx, **kwargs):
        """替换连接编排里的工厂部分；驱动解析（Z/X 路由核对、Y 复用读出锁相）走真实逻辑。"""
        point_preparation._require_mfli_capabilities(lockin.capabilities, require_mod_option=True)
        for name, device in (("xy", xygen), ("z", zgen), ("temp", temp), ("hf2", lockin),
                             ("gs200", gs), ("tec", tec)):
            ctx.device_session.connect(name, name, lambda device=device: device)
        ctx.devices.update(devices)
        tag_resources(ctx.mapping, ((X_KEY, xygen), (SOURCE_KEY, zgen), (TEMP_SWITCH_KEY, temp)))
        ctx.devices["drives"] = bind_route_drives(ctx, proxy, channels, {"x": X_KEY, "z": SOURCE_KEY},
                                                  run_format.DRIVE_REQUIREMENTS)
        resolve_y_drive(ctx, y_needs(ctx.params.demod0_idx))

    monkeypatch.setattr(point_preparation, "_connect_devices", connect)
    monkeypatch.setattr(point_preparation, "clocks", lambda ctx: {"fake": "EXT"})
    monkeypatch.setattr(acquisition, "sleep", lambda s: events.append(("wait", s)))
    # 单点采集步骤（帧前稳定、温控开关延迟）的等待也只记录不真睡；单独标签，不混入换点等待计数。
    monkeypatch.setattr(point_acquisition, "sleep", lambda s: events.append(("point_wait", s)))
    monkeypatch.setattr(point_acquisition, "_STATIC_GRID_DEG", tuple(range(0, 360, 45)))
    monkeypatch.setenv(PROGRESS_PROTOCOL_ENV, "jsonl")
    p = replace(RfPhaseSensitivityMainFieldScanParams(), main_field_currents_ma=SCAN_CURRENTS,
                main_field_settle_s=.5, pm_frequencies_hz=[20., 40.], pm_tone_duration_s=.5,
                noise_duration_s=4., noise_n_avg=2, welch_segment_s=2., static_point_duration_s=.05,
                demod0_rate_sa_s=1000., demod0_dynamic_rate_sa_s=2000., system_settle_s=.1,
                temp_switch_on_lag_s=.1, dynamic_temp_switch_on_lag_s=.2)
    rnd = np.random.default_rng(7429)
    dev = lockin.device_id

    def center():
        return float(lockin.values[f"/{dev}/mods/0/carrier/phaseshift"]) + 37.0

    def collect(instr, config, index, rate, **kwargs):
        assert index == READOUT_DEMOD_IDX
        tc_now = lockin.values[f"/{dev}/demods/{READOUT_DEMOD_IDX}/timeconstant"]
        expected_req = (p.demod0_dynamic_rate_sa_s
                        if math.isclose(tc_now, p.demod0_dynamic_tc_s, rel_tol=1e-6) else p.demod0_rate_sa_s)
        assert kwargs["strict_cleanup"] and config.grid_mode == 4 and kwargs["requested_rate"] == expected_req
        assert temp.channels[2]["offset"] == 0.
        events.append(("daq", config.duration, center()))
        t = np.arange(config.grid_cols) / rate
        theta = np.deg2rad(center() + 1.)
        sb_on = lockin.values[f"/{dev}/mods/0/sidebands/0/enable"] and lockin.values[f"/{dev}/mods/0/sidebands/1/enable"]
        if lockin.values[f"/{dev}/mods/0/enable"] and sb_on:
            f = lockin.values[f"/{dev}/oscs/{MOD_SIDEBAND_OSC_IDXS[0]}/freq"]
            theta += lockin.values[f"/{dev}/mods/0/index"] * np.sin(2 * np.pi * f * t) / np.sqrt(1 + (f / 85.)**2)
        phase_shift = np.deg2rad(lockin.get_double(lockin.demod_path(READOUT_DEMOD_IDX) + "/phaseshift"))
        z = (.1j * np.sin(theta) + .02 * np.cos(theta)) * np.exp(-1j * phase_shift)
        snaps = dict(actual_rate=rate, time_source="module_timestamp", acquisition_module="daq", unit="V")
        return [SimpleNamespace(signal_name=f"sample.{key}", values=signal + rnd.normal(0, 6e-6, t.size),
            time=t, record_slices=[(0, t.size)], config_snapshot=snaps.copy()) for key, signal in (("x", z.real), ("y", z.imag))]

    monkeypatch.setattr(point_acquisition.daq, "acquire_data", collect)
    original_write = point_run_format.write_frame

    def checked_write(path, label, kind, metadata, **arrays):
        assert temp.channels[2]["offset"] == 5., "写帧前温控必须恢复"
        events.append(("disk", label))
        return original_write(path, label, kind, metadata, **arrays)

    monkeypatch.setattr(point_run_format, "write_frame", checked_write)
    return SimpleNamespace(events=events, p=p, xy=xygen, z=zgen, temp=temp, gs=gs_state, gs_mock=gs,
                           lockin=lockin)


def _ctx(rig):
    return Workflow(rig.p, project_root=ROOT)


def _point_dirs(run_dir):
    return sorted((Path(run_dir) / "raw").glob("p*"))


def _assert_parked(rig, *, main_field_a: float):
    """收尾后 Z/X/MFLI 全部归零关闭、温控 5 V ON，主场停在给定电流。"""
    dev = rig.lockin.device_id
    vals = rig.lockin.values
    assert vals[f"/{dev}/sigouts/0/on"] == 0
    assert vals[f"/{dev}/sigouts/0/offset"] == 0.0
    assert vals[f"/{dev}/mods/0/enable"] == 0
    assert vals[f"/{dev}/mods/0/output"] == 0
    assert vals[f"/{dev}/mods/0/sidebands/0/enable"] == 0 and vals[f"/{dev}/mods/0/sidebands/1/enable"] == 0
    assert vals[f"/{dev}/mods/0/carrier/amplitude"] == 0.0
    assert vals[f"/{dev}/demods/{READOUT_DEMOD_IDX}/enable"] == 0
    for ch in (rig.xy.channels[1], rig.z.channels[1]):
        assert ch["shape"] == "DC" and ch["output"] is False and ch["offset"] == ch["dc_level"] == 0.
    assert rig.z.channels[2]["output"] is True
    assert rig.temp.channels[2]["offset"] == 5. and rig.temp.channels[2]["output"] is True
    assert rig.gs["output"] is True and rig.gs["current"] == pytest.approx(main_field_a)
    assert not any(event[0] == "amp" for event in rig.events)


def test_full_scan_holds_optimum_and_publishes_results(rig, capsys):
    run_dir = Workflow.run(rig.p, project_root=ROOT)
    progress = [json.loads(line.removeprefix(PROGRESS_PREFIX)) for line in capsys.readouterr().out.splitlines()
                if line.startswith(PROGRESS_PREFIX)]
    point_updates = [event for event in progress if event["data"].get("eta_scope") == "当前主场点"]
    assert len(point_updates) == len(SCAN_CURRENTS) and all(event["stage"] == "A04" for event in point_updates)
    assert [event["percent"] for event in point_updates] == sorted({event["percent"] for event in point_updates})
    assert point_updates[-1]["data"]["estimated_remaining_seconds"] == 0

    config = run_format.read_config(run_dir / "experiment_config.yaml")
    assert config["completion_status"] == "completed" and len(config["points"]) == len(SCAN_CURRENTS)
    assert [item["current_ma"] for item in config["points"]] == SCAN_CURRENTS
    assert all(item["accepted"] for item in config["points"]), config["points"]
    optimum = config["optimum"]
    assert optimum["current_ma"] in SCAN_CURRENTS
    floors = {item["current_ma"]: item["floor_urad_per_sqrt_hz"] for item in config["points"]}
    assert optimum["floor_urad_per_sqrt_hz"] == min(floors.values())
    assert config["main_field"]["held"] is True and config["main_field"]["target_ma"] == optimum["current_ma"]
    # 主场停到最优点，其它输出照常收尾。
    _assert_parked(rig, main_field_a=optimum["current_ma"] / 1000.0)
    assert config["main_field"]["before"]["current_a"] == pytest.approx(-0.001)
    # 每点各自是一份单点实验形状的运行目录，含点级原始帧与分析产物。
    points = _point_dirs(run_dir)
    assert len(points) == len(SCAN_CURRENTS)
    for index, point in enumerate(points):
        point_config = point_run_format.read_config(point / "experiment_config.yaml")
        assert point_config["experiment_id"] == point_run_format.EXPERIMENT_ID
        assert point_config["data_type"] == point_run_format.DATA_TYPE
        assert point_config["completion_status"] == "completed"
        assert point_run_format.parameters(point_config).main_field_current_ma == SCAN_CURRENTS[index]
        assert point_config["noise"]["xy_labels"] and point_config["calibration"]["accepted"]
        assert sorted(path.name for path in (point / "raw").glob("*.npz"))[:1] == ["coarse_00.npz"]
        assert (point / "results" / point_run_format.NOISE_TABLE).is_file()
        assert (point / "results" / point_run_format.NOISE_PLOT).is_file()
    # 每点先写主场再等稳定：首点由 A03 准备时写，之后每点写一次。
    written = [call.args[0] for call in rig.gs_mock.set_current.call_args_list]
    assert written[0] == pytest.approx(SCAN_CURRENTS[0] / 1000.0)
    for current in SCAN_CURRENTS:
        assert current / 1000.0 in written
    assert rig.events.count(("wait", .5)) == len(SCAN_CURRENTS)
    assert rig.gs["source_function"] == "CURR"

    result = analysis.analyze(run_dir)
    assert result["result_status"] == "complete" and result["quality_passed"] is True
    assert result["optimum"]["current_ma"] == optimum["current_ma"]
    for artifact in run_format.ARTIFACTS:
        assert (run_dir / "results" / artifact).is_file()
    assert ADAPTER.preflight({}) == []
    assert DEFINITION.id == run_format.EXPERIMENT_ID and DEFINITION.category == "optimization"


def test_no_accepted_point_restores_pre_run_field(rig, monkeypatch):
    monkeypatch.setattr(point_acquisition, "noise_measurement", lambda ctx: None)
    run_dir = Workflow.run(rig.p, project_root=ROOT)
    config = run_format.read_config(run_dir / "experiment_config.yaml")
    assert config["completion_status"] == "completed" and config["optimum"] is None
    assert not any(item["accepted"] for item in config["points"])
    assert all("相位灵敏度折算不可用" in item["reasons"] for item in config["points"])
    assert config["main_field"]["held"] is False and config["main_field"]["target_ma"] is None
    _assert_parked(rig, main_field_a=-0.001)
    result = analysis.analyze(run_dir)
    assert result["result_status"] in {"partial", "no_usable_data"} and result["optimum"] is None


def test_stepwise_scan_reruns_into_new_directory(rig):
    ctx = _ctx(rig)
    try:
        with pytest.raises(ValueError, match="缺少前置"):
            ctx.execute(["A03"])
        ctx.execute(["A01", "A02", "A03"])
        ctx.execute(["A04"])
        original = ctx.directory.root
        assert ctx.states["A04"]["status"] == "completed"
        ctx.execute(["A05"])
        assert ctx.state["optimum"]["current_ma"] in SCAN_CURRENTS
        baseline = (original / "experiment_config.yaml").read_bytes()
        ctx.execute(["A04"])
        assert ctx.directory.root != original and (original / "experiment_config.yaml").read_bytes() == baseline
        assert len(_point_dirs(ctx.directory.root)) == len(SCAN_CURRENTS)
    finally:
        ctx.finish()
    _assert_parked(rig, main_field_a=ctx.state["optimum"]["current_ma"] / 1000.0)


def test_cancel_between_points_keeps_completed_points_and_holds_optimum(rig, monkeypatch):
    original = point_acquisition.local_calibration
    calls = []

    def local(ctx, carrier):
        calls.append(ctx.params.main_field_current_ma)
        if len(calls) > 1:
            raise WorkflowCancelled("注入取消")
        return original(ctx, carrier)

    monkeypatch.setattr(point_acquisition, "local_calibration", local)
    ctx = _ctx(rig)
    with pytest.raises(WorkflowCancelled, match="注入取消") as caught:
        ctx.execute(["A01", "A02", "A03", "A04"])
    ctx.finish(caught.value)
    config = run_format.read_config(ctx.directory.config_path)
    assert config["completion_status"] == "cancelled"
    assert [item["current_ma"] for item in config["points"]] == SCAN_CURRENTS
    assert config["points"][0]["accepted"] and config["optimum"]["current_ma"] == SCAN_CURRENTS[0]
    assert not config["points"][1]["accepted"] and "注入取消" in config["points"][1]["reasons"]
    # 已完成的点保留，第二点标记失败并保留现场。
    points = _point_dirs(ctx.directory.root)
    assert len(points) == len(SCAN_CURRENTS)
    second = point_run_format.read_config(points[1] / "experiment_config.yaml")
    assert second["completion_status"] == "cancelled" and second["failure_reason"] == "注入取消"
    assert points[0].joinpath("results", point_run_format.NOISE_TABLE).is_file()
    _assert_parked(rig, main_field_a=SCAN_CURRENTS[0] / 1000.0)


def test_zero_current_point_measures_with_output_on_and_keeps_pre_run_snapshot(rig, monkeypatch):
    """0 mA 是扫描点而非「关输出」：点内测量时 GS200 输出 ON、0 A；运行前快照不被逐点写入覆盖。"""
    seen = []
    original = point_acquisition.phase_response

    def phase(ctx, carrier):
        seen.append((rig.gs["output"], rig.gs["current"]))
        return original(ctx, carrier)

    monkeypatch.setattr(point_acquisition, "phase_response", phase)
    ctx = Workflow(replace(rig.p, main_field_currents_ma=[0.0, -0.058]), project_root=ROOT)
    try:
        ctx.execute(["A01", "A02", "A03", "A04"])
        before = ctx.main_field_state
    finally:
        ctx.finish()
    assert seen == [(True, 0.0), (True, pytest.approx(-5.8e-5))]
    assert before.current_a == pytest.approx(-0.001) and before.output_on is True


def test_hold_main_field_at_zero_keeps_output_on(rig):
    ctx = SimpleNamespace(root=ROOT, devices={"gs200": rig.gs_mock}, state={}, outputs={},
                          mapping={"main_magnetic_field": {"resource": "GPIB0::1::INSTR"}})
    point_preparation.hold_main_field(ctx, 0.0)
    assert rig.gs["output"] is True and rig.gs["current"] == 0.0
    assert ctx.state["shutdown_readbacks"]["main_magnetic_field"]["output_on"] is True


def test_cancel_inside_first_point_restores_pre_run_field(rig, monkeypatch):
    monkeypatch.setattr(point_acquisition, "frequency_response",
                        lambda ctx: (_ for _ in ()).throw(WorkflowCancelled("首点取消")))
    ctx = _ctx(rig)
    with pytest.raises(WorkflowCancelled, match="首点取消") as caught:
        ctx.execute(["A01", "A02", "A03", "A04"])
    ctx.finish(caught.value)
    config = run_format.read_config(ctx.directory.config_path)
    assert config["completion_status"] == "cancelled" and config["points"][0]["result_status"] == "failed"
    assert config["optimum"] is None and config["main_field"]["held"] is False
    _assert_parked(rig, main_field_a=-0.001)


def test_rejects_synthetic_daq_timestamp(rig, monkeypatch):
    original = point_acquisition.daq.acquire_data

    def read(*args, **kwargs):
        out = original(*args, **kwargs)
        for frame in out:
            frame.config_snapshot["time_source"] = "synthetic_grid"
        return out

    monkeypatch.setattr(point_acquisition.daq, "acquire_data", read)
    with pytest.raises(SafetyAbort, match="真实同步时间戳"):
        Workflow.run(rig.p, project_root=ROOT)
    assert not any(event[0] == "disk" for event in rig.events)
    _assert_parked(rig, main_field_a=-0.001)


def test_restore_failure_saves_frames_then_aborts(rig, monkeypatch):
    original = point_acquisition.daq.acquire_data

    def read(*args, **kwargs):
        rig.temp.restore_failures = 1
        return original(*args, **kwargs)

    monkeypatch.setattr(point_acquisition.daq, "acquire_data", read)
    with pytest.raises(IOError, match="注入温控恢复错误"):
        Workflow.run(rig.p, project_root=ROOT)
    assert ("disk", "coarse_00") in rig.events
    _assert_parked(rig, main_field_a=-0.001)


def test_save_failure_keeps_previous_frames(rig, monkeypatch):
    original = point_run_format.write_frame

    def save(path, label, *args, **kwargs):
        if label == "coarse_01":
            raise OSError("模拟磁盘写入失败")
        return original(path, label, *args, **kwargs)

    monkeypatch.setattr(point_run_format, "write_frame", save)
    with pytest.raises(OSError, match="模拟磁盘写入失败"):
        Workflow.run(rig.p, project_root=ROOT)
    assert ("disk", "coarse_00") in rig.events and ("disk", "coarse_01") not in rig.events
    _assert_parked(rig, main_field_a=-0.001)


def test_analysis_entrypoint_subprocess_publishes_artifacts(rig):
    run_dir = Path(Workflow.run(rig.p, project_root=ROOT))
    inputs = {path: path.read_bytes()
              for path in (run_dir / "experiment_config.yaml", *run_dir.glob("raw/p*/raw/*.npz"))}
    env = os.environ | {"LAB_RUN_DIR": str(run_dir), "LAB_TYPED_PARAMETERS": '{"step_ids":["B01"],"revision":0}',
                        "LAB_PROGRESS_PROTOCOL": "jsonl", "PYTHONIOENCODING": "utf-8"}
    env.pop("LAB_CANCEL_FILE", None)
    child = subprocess.run([sys.executable, "-B", "-m", analysis.__name__], cwd=ROOT, env=env,
                           capture_output=True, text=True, encoding="utf-8", timeout=900)
    assert child.returncode == 0, child.stderr + child.stdout
    assert PROGRESS_PREFIX in child.stdout
    assert {path.name for path in (run_dir / "results").iterdir()} == set(run_format.ARTIFACTS) | {run_format.FLOOR_CHART}
    png_header = bytes.fromhex("89504e470d0a1a0a")
    assert (run_dir / "results" / run_format.FLOOR_PLOT).read_bytes().startswith(png_header)
    chart = json.loads((run_dir / "results" / ("main_field_noise_floor" + run_format.CHART_SUFFIX))
                       .read_text(encoding="utf-8"))
    assert chart["schema_version"] == 1 and chart["chart_id"] == "main_field_noise_floor"
    assert chart["static_name"] == run_format.FLOOR_PLOT and chart["option"]["series"]

    summary = json.loads((run_dir / "results" / run_format.SUMMARY).read_text(encoding="utf-8"))
    assert summary["result_status"] == "complete" and summary["optimum"]["current_ma"] in SCAN_CURRENTS
    assert summary["floor_definition"]["lowest_bins"] == 100
    assert all(path.read_bytes() == value for path, value in inputs.items())
    assert analysis.AnalysisWorkflow(run_dir).snapshot()["steps"]["B01"]["status"] == "completed"


def test_main_field_safety_limit_rejects_current(rig):
    with pytest.raises(ValueError, match="main_magnetic_field|限值|上限"):
        preparation.preflight(replace(rig.p, main_field_currents_ma=[25.0]), ROOT)
    assert load_mapping(ROOT)["main_magnetic_field"]["instrument"] == "gs200"
