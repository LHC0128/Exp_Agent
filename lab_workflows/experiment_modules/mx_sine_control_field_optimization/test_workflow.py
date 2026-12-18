"""Mx 正弦控制场最优幅度扫描的假仪器回归：真实编排、当前格式与安全路径；不连接仪器。

假仪器只替换硬件边界（连接、时钟、DAQ 取样、正弦控制场回读与温度开关电平），业务编排、
帧体检、圆拟合、斜率回归、最优点选择、安全收尾与离线分析都跑真实实现。
合成响应模型：相量半径随正弦控制场幅度呈高斯峰，峰值在「预测幅度 + 一个幅度步长」，

    R(Vpp) = PEAK_RADIUS_V · exp(-((Vpp - V_true) / WIDTH_VPP)²)
    V_true = EST_SLOPE_VPP_PER_KHZ · f[kHz] + EST_INTERCEPT_VPP + OPTIMUM_SHIFT_VPP

因此每个频点的真实最优点都在幅度网格内部的同一个相对位置，分析拟合应恢复出
k = EST_SLOPE_VPP_PER_KHZ、b = EST_INTERCEPT_VPP + OPTIMUM_SHIFT_VPP。
"""
from __future__ import annotations

import json
import math
import os
import shutil
import subprocess
import sys
import time
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest
import yaml

from ...common import WorkflowCancelled, load_mapping
from ...experiment_runtime import PROGRESS_PREFIX, PROGRESS_PROTOCOL_ENV
from ...steps import RoutedSignalGenerator, SignalGeneratorRoute
from ...steps.coil_drive_chain import SafetyAbort
from ..z_chain_common.drive_fixtures import tag_resources, y_on_lockin_file
from ..z_chain_common.keys import LOCKIN_KEY, RF_KEY, SOURCE_KEY, TEMP_SWITCH_KEY, X_KEY
from . import acquisition, analysis, analysis_steps, models, preparation, run_format, workflow
from .definition import ADAPTER
from .models import (MOD_CARRIER_OSC_IDX, READOUT_DEMOD_IDX, READOUT_OSC_IDX,
                     MxSineControlFieldOptimizationParams)
from .workflow import Workflow

ACQUISITION_CASES = {"mx-sine-control-field-optimization": {
    "mode": "single", "cases": {
        "order": ["test_full_round_switches_frequency_and_optimises"],
        "slow_disk": ["test_slow_disk_writes_after_temperature_restore"],
        "cancel": ["test_cancel_keeps_completed_frames_and_restores_outputs"],
        "acquire_failure": ["test_failure_keeps_outputs_safe"],
        "restore_failure": ["test_restore_failure_keeps_original_error"],
        "save_failure": ["test_save_failure_keeps_previous_frames"],
        "partial_save": ["test_partial_save_keeps_written_frames_when_later_acquisition_fails"],
        "entrypoints": ["test_entrypoint_constants", "test_entrypoint_subprocess_full_round"]},
    "sources": ["lab_workflows/experiment_modules/mx_sine_control_field_optimization/preparation.py",
                "lab_workflows/experiment_modules/mx_sine_control_field_optimization/acquisition.py",
                "lab_workflows/experiment_modules/mx_sine_control_field_optimization/workflow.py",
                "lab_workflows/experiment_modules/mx_sine_control_field_optimization/session.py",
                "experiments/MxSineControlFieldOptimization.py"]}}
REGRESSION_CASES = {"mx-sine-control-field-optimization": {
    "parameters": {
        "sources": ["lab_workflows/experiment_modules/mx_sine_control_field_optimization/models.py",
                    "params/experiments/mx-sine-control-field-optimization.yaml"],
        "tests": ["test_defaults_and_preflight", "test_validate_model_rejects_out_of_range_amplitude_grid"]},
    "analysis": {
        "sources": ["lab_workflows/experiment_modules/mx_sine_control_field_optimization/analysis_steps.py",
                    "lab_workflows/experiment_modules/mx_sine_control_field_optimization/analysis.py",
                    "experiments/MxSineControlFieldOptimization_plot.py"],
        "tests": ["test_analysis_recomputes_slopes_and_fits_optimum",
                  "test_full_scan_amplitude_table_and_readout"]}}}

ROOT = Path(__file__).resolve().parents[3]
PACKAGE = "lab_workflows.experiment_modules.mx_sine_control_field_optimization"
# 合成响应：峰值半径、峰宽与噪声；峰位比预测幅度高一个幅度步长。
PEAK_RADIUS_V = 12.0e-3
WIDTH_VPP = 0.03
NOISE_V = 1.0e-5
PHASE_OFFSET_DEG = 2.5
OPTIMUM_SHIFT_VPP = 0.01
TEST_FREQUENCIES_HZ = [3000.0, 9000.0]
# 假 GS200 的运行前电流（A）：安全收尾要按快照恢复成该值，因此它也会出现在写入记录里。
PRE_RUN_CURRENT_A = -0.001


def true_optimum_vpp(params, frequency_hz: float) -> float:
    """合成模型里该频点的真实最优幅度：预测值加一个幅度步长。"""
    return params.predicted_vpp(frequency_hz) + OPTIMUM_SHIFT_VPP


def radius_for(params, frequency_hz: float, vpp: float) -> float:
    """合成相量半径：以真实最优幅度为中心的高斯峰。"""
    peak = true_optimum_vpp(params, frequency_hz)
    return PEAK_RADIUS_V * math.exp(-((vpp - peak) / WIDTH_VPP) ** 2)


class FakeGenerator:
    """DG4000/DG900 替身：读写分离，覆盖 DC 电平、方波与连续正弦三类波形。"""

    def __init__(self, events, name):
        self.events, self.name = events, name
        self.channels = {channel: dict(output=False, shape="DC", frequency=5000.0, amplitude=0.05,
                                       offset=0.0, dc_level=0.0, output_load="INF", voltage_unit="VPP",
                                       burst_state=False, mod_state=False, sync_state=False,
                                       square_dcycle=50.0, burst_phase=0.0)
                         for channel in (1, 2)}
        self.sine_writes = []
        # 温控恢复失败注入：正整数表示后续注入次数，None 表示不注入。
        self.restore_failures: int | None = None

    def set_output(self, value, *, channel):
        self.channels[channel]["output"] = bool(value)

    def get_output(self, *, channel):
        return self.channels[channel]["output"]

    def set_shape(self, value, *, channel):
        self.channels[channel]["shape"] = str(value)

    def get_shape(self, *, channel):
        return self.channels[channel]["shape"]

    def set_offset(self, value, *, channel):
        self.channels[channel]["offset"] = float(value)

    def get_offset(self, *, channel):
        return self.channels[channel]["offset"]

    def get_dc_voltage(self, *, channel):
        return self.channels[channel]["dc_level"]

    def setup_dc(self, value, *, channel):
        if self.name == "temp" and float(value) == 5.0 and self.restore_failures:
            self.restore_failures -= 1
            raise IOError("注入温控恢复失败")
        self.channels[channel].update(shape="DC", dc_level=float(value), offset=float(value))

    def setup_sine(self, freq, amplitude, *, offset, phase, channel):
        """正弦写入：真机 setup_sine 一键配波形并打开输出，这里按同一约定回读。"""
        self.channels[channel].update(shape="SINE", frequency=float(freq), amplitude=float(amplitude),
                                      offset=float(offset), burst_phase=float(phase), phase_adjust=float(phase),
                                      output=True)
        self.sine_writes.append(("configure", channel, float(freq), float(amplitude)))

    def set_phase_adjust(self, value, *, channel):
        self.channels[channel]["phase_adjust"] = float(value)

    def get_phase_adjust(self, *, channel):
        return self.channels[channel].get("phase_adjust", 0.0)

    def setup_square(self, *, freq, amplitude, offset, dcycle, phase, channel):
        self.channels[channel].update(shape="SQUare", frequency=float(freq), amplitude=float(amplitude),
                                      offset=float(offset), square_dcycle=float(dcycle))

    def get_frequency(self, *, channel):
        return self.channels[channel]["frequency"]

    def get_amplitude(self, *, channel):
        return self.channels[channel]["amplitude"]

    def get_square_dcycle(self, *, channel):
        return self.channels[channel]["square_dcycle"]

    def set_frequency(self, value, *, channel):
        self.channels[channel]["frequency"] = float(value)

    def set_amplitude(self, value, *, channel):
        self.channels[channel]["amplitude"] = float(value)
        self.sine_writes.append(("amplitude", channel, None, float(value)))

    def set_burst_state(self, value, *, channel):
        self.channels[channel]["burst_state"] = bool(value)

    def get_burst_state(self, *, channel):
        return self.channels[channel]["burst_state"]

    def set_mod_state(self, value, *, channel):
        self.channels[channel]["mod_state"] = bool(value)

    def get_mod_state(self, *, channel):
        return self.channels[channel]["mod_state"]

    def set_sync_state(self, value, *, channel):
        self.channels[channel]["sync_state"] = bool(value)

    def get_sync_state(self, *, channel):
        return self.channels[channel]["sync_state"]

    def set_burst_phase(self, value, *, channel):
        self.channels[channel]["burst_phase"] = float(value)

    def get_burst_phase(self, *, channel):
        return self.channels[channel]["burst_phase"]

    def set_burst_mode(self, value, *, channel):
        self.channels[channel]["burst_mode"] = str(value)

    def set_burst_ncycles(self, value, *, channel):
        self.channels[channel]["burst_ncycles"] = value

    def set_burst_trigger_source(self, value, *, channel):
        self.channels[channel]["burst_trigger_source"] = str(value)

    def set_burst_trigger_slope(self, value, *, channel):
        self.channels[channel]["burst_trigger_slope"] = str(value)

    def set_output_load(self, value, *, channel):
        self.channels[channel]["output_load"] = value

    def get_output_load(self, *, channel):
        return self.channels[channel]["output_load"]

    def phase_init(self, *, channel):
        pass

    def wait_for_operation_complete(self):
        pass

    def raise_for_errors(self):
        pass

    def get_ref_clock_source(self):
        return "EXTernal"

    def idn(self):
        return f"RIGOL,DG4162,{self.name},FAKE"

    def query(self, command):
        if "COUPling" in command:
            return "OFF,OFF,OFF"
        if command.endswith(":STATe?") and ":OUTPut" in command:
            channel = int(command.split(":OUTPut", 1)[1].split(":", 1)[0])
            return "1" if self.channels[channel]["output"] else "0"
        if command.endswith(":POLarity?"):
            return "NORM"
        raise AssertionError(f"未预期的查询：{command}")

    def connect(self):
        pass

    def disconnect(self):
        pass


class FakeGS200:
    """GS200 电流源：记录运行前状态与实际写入电流，供收尾恢复核对。"""

    def __init__(self):
        self.state = dict(source_function="CURR", current=PRE_RUN_CURRENT_A, output=True,
                          current_range=0.01, current_limit=0.02)
        self.writes = []
        self.connected = True

    def connect(self):
        self.connected = True

    def disconnect(self):
        self.connected = False

    def _live(self):
        if not self.connected:
            raise IOError("未连接到 GS200，请先调用 connect()")

    def get_source_function(self):
        self._live()
        return self.state["source_function"]

    def set_source_function(self, value):
        self._live()
        self.state["source_function"] = str(value)

    def get_current(self):
        self._live()
        return self.state["current"]

    def set_current(self, value):
        self._live()
        self.writes.append(float(value))
        self.state["current"] = float(value)

    def get_output(self):
        self._live()
        return self.state["output"]

    def set_output(self, value):
        self._live()
        self.state["output"] = bool(value)

    def get_current_range(self):
        self._live()
        return self.state["current_range"]

    def set_current_range(self, value):
        self._live()
        self.state["current_range"] = float(value)

    def get_current_limit(self):
        self._live()
        return self.state["current_limit"]

    def set_current_limit(self, value):
        self._live()
        self.state["current_limit"] = float(value)


class FakeTEC:
    """TEC 只接收目标温度；不启停、不判稳。"""

    def __init__(self):
        self.target_c = None

    def connect(self):
        pass

    def disconnect(self):
        pass

    def set_target_temperature(self, value, channel=1):
        self.target_c = float(value)

    def get_temperature(self, channel=1):
        return 90.0


class FakeLockin:
    """按节点路径读写，复现 MF-MOD 载波（无 PM 边带）与 Demod 4 静态读出。"""

    model = "MFLI"
    device_id = "dev30661"
    acquisition_mode = "daq"

    def __init__(self, device_id=None):
        if device_id is not None:  # 与映射里读出锁相的 LabOne ID 一致，驱动层按型号 + ID 复用
            self.device_id = device_id
        self.connected = True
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
        self.values = {}
        for index in range(4):
            self.values.update({
                f"/{dev}/oscs/{index}/freq": 0.0,
                f"/{dev}/demods/{index}/phaseshift": 0.0,
                f"/{dev}/demods/{index}/timeconstant": 0.0,
                f"/{dev}/demods/{index}/rate": 0.0,
                f"/{dev}/demods/{index}/order": 0,
                f"/{dev}/demods/{index}/adcselect": 0,
                f"/{dev}/demods/{index}/oscselect": 0,
                f"/{dev}/demods/{index}/harmonic": 0,
                f"/{dev}/demods/{index}/enable": 0,
            })
        self.values.update({
            f"/{dev}/sigins/0/range": 1.0,
            f"/{dev}/sigins/0/ac": 0,
            f"/{dev}/sigins/0/diff": 0,
            f"/{dev}/sigins/0/imp50": 0,
            f"/{dev}/sigouts/0/on": 0,
            f"/{dev}/sigouts/0/add": 0,
            f"/{dev}/sigouts/0/range": 1.0,
            f"/{dev}/sigouts/0/offset": 0.0,
            f"/{dev}/mods/0/enable": 0,
            f"/{dev}/mods/0/mode": 1,
            f"/{dev}/mods/0/freqdevenable": 0,
            f"/{dev}/mods/0/output": 0,
            f"/{dev}/mods/0/index": 0.0,
            f"/{dev}/mods/0/carrier/enable": 0,
            f"/{dev}/mods/0/carrier/oscselect": 0,
            f"/{dev}/mods/0/carrier/amplitude": 0.0,
            f"/{dev}/mods/0/carrier/phaseshift": 0.0,
            f"/{dev}/mods/0/sidebands/0/enable": 0,
            f"/{dev}/mods/0/sidebands/1/enable": 0,
            f"/{dev}/mods/0/sidebands/0/oscselect": 0,
            f"/{dev}/mods/0/sidebands/1/oscselect": 0,
        })

    def demod_path(self, index):
        return f"/{self.device_id}/demods/{index}"

    def osc_path(self, index):
        return f"/{self.device_id}/oscs/{index}"

    def sig_in_path(self, index):
        return f"/{self.device_id}/sigins/{index}"

    def set_double(self, path, value):
        self._live()
        self.values[path] = float(value)

    def get_double(self, path):
        self._live()
        return self.values[path]

    def set_int(self, path, value):
        self._live()
        self.values[path] = int(value)

    def get_int(self, path):
        self._live()
        return self.values[path]

    def sync(self):
        self._live()

    def get_extclk(self):
        self._live()
        return True

    def connect(self):
        self.connected = True

    def disconnect(self):
        self.connected = False

    def _live(self):
        if not self.connected:
            raise RuntimeError("未连接到数据服务器，请先调用 connect()")

    @property
    def command_deg(self):
        if not self.capabilities["options"]:
            return float(self.values[f"/{self.device_id}/demods/1/phaseshift"])
        return float(self.values[f"/{self.device_id}/mods/0/carrier/phaseshift"])

    @property
    def carrier_hz(self):
        return float(self.values[f"/{self.device_id}/oscs/{MOD_CARRIER_OSC_IDX}/freq"])

    @property
    def readout_hz(self):
        if not self.capabilities["options"]:
            return self.carrier_hz
        return float(self.values[f"/{self.device_id}/oscs/{READOUT_OSC_IDX}/freq"])


def fast_params(**overrides):
    """缩短等待与采样时长：相图 8 点、幅度网格 5 点、细扫 11 点、2 个频点、2 个正弦控制场端点。"""
    base = MxSineControlFieldOptimizationParams(
        main_field_mode="calibrated", demod_idx=READOUT_DEMOD_IDX,
        run_tag="mx_sine_test", frequencies_hz=list(TEST_FREQUENCIES_HZ), phase_grid_step_deg=45.0,
        point_duration_s=0.1, amp_step_vpp=0.01, amp_steps_each_side=2,
        system_settle_s=0.1, temp_switch_on_lag_s=0.1)
    return replace(base, **overrides)


def _prepare_drive_mapping(root: Path, y_on_mfli: bool) -> dict:
    """临时映射：``y_on_mfli`` 为真时 Y 接读出 MFLI 的 Signal Output 1（现场接线），否则沿用 DG 通道。"""
    if y_on_mfli:
        y_on_lockin_file(root / "params")
    return load_mapping(root)


def install_rig(root: Path, monkeypatch, params=None, *, y_on_mfli=True):
    """在无硬件环境下装配假仪器并替换硬件边界；返回可断言的 rig。"""
    params = params or fast_params()
    (root / "params").mkdir(parents=True, exist_ok=True)
    if not (root / "params" / "mapping.yaml").is_file():
        shutil.copytree(ROOT / "params", root / "params", dirs_exist_ok=True)
    monkeypatch.setenv("LAB_DATA_ROOT", str(root / "data"))
    monkeypatch.setenv(PROGRESS_PROTOCOL_ENV, "jsonl")
    events: list[tuple] = []
    zgen, xgen, tempgen = (FakeGenerator(events, name) for name in ("z", "x", "temp"))
    mapping = _prepare_drive_mapping(root, y_on_mfli)
    lockin, gs200, tec = FakeLockin(device_id=mapping[LOCKIN_KEY]["device_id"]), FakeGS200(), FakeTEC()
    tag_resources(mapping, ((SOURCE_KEY, zgen), (X_KEY, xgen), (TEMP_SWITCH_KEY, tempgen)))
    channels = dict(z=1, trigger=2, x=3, temp=4)
    if params.demod_idx == 0:
        lockin.capabilities.update(options=[], demodulators=1, oscillators=1, max_frequency_hz=500000)
        lockin.values = {k: v for k, v in lockin.values.items() if "/mods/" not in k}
        for node in ("diff", "imp50", "autorange", "enables/1", "amplitudes/1"):
            lockin.values[f"/{lockin.device_id}/sigouts/0/{node}"] = 0
    else:
        load = preparation.mx_prep.load_mapping

        def enhanced_mapping(path):
            # 模拟带 MF-MD/MF-MOD 的 MFLI：读出锁相与接在其信号输出上的 Y 都按假锁相的选件登记。
            mapping = load(path)
            cfg = mapping["lockin_demod0"]
            result = mapping | {"lockin_demod0": cfg | {"capabilities": lockin.capabilities}}
            if mapping[RF_KEY].get("instrument") == "lockin_amplifier":
                result[RF_KEY] = mapping[RF_KEY] | {"capabilities": lockin.capabilities}
            return result

        monkeypatch.setattr(preparation.mx_prep, "load_mapping", enhanced_mapping)
    proxy = RoutedSignalGenerator({index: SignalGeneratorRoute(device, channel, name)
                                   for index, (name, device, channel) in enumerate((
                                       ("z", zgen, 1), ("trigger", zgen, 2), ("x", xgen, 1), ("temp", tempgen, 2)),
                                   1)})
    devices = dict(signals=proxy, channels=channels, hf2=lockin, gs200=gs200, tec=tec)
    rnd = np.random.default_rng(20261211)
    dev = lockin.device_id
    rig = SimpleNamespace(root=root, params=params, events=events, z=zgen, x=xgen, temp=tempgen,
                          lockin=lockin, gs=gs200, tec=tec, acquisitions=[], daq_error=None,
                          daq_error_after=None, cancel_after=None, cancel_file=None,
                          arm_restore_failure=False)

    def connect(ctx):
        preparation.require_mfli_capabilities(lockin.capabilities, demod_idx=params.demod_idx)
        for name, device in (("z", zgen), ("x", xgen), ("temp", tempgen), ("hf2", lockin),
                             ("gs200", gs200), ("tec", tec)):
            ctx.device_session.connect(name, name, lambda device=device: device)
        ctx.devices.update(devices)

    def collect(instr, config, index, rate, **kwargs):
        assert index == params.demod_idx
        assert kwargs["strict_cleanup"] and config.grid_mode == 4
        assert kwargs["requested_rate"] == pytest.approx(params.demod_rate_sa_s)
        assert tempgen.channels[2]["dc_level"] == 0.0, "采集窗口内温控必须处于关闭电平"
        current_hz = float(lockin.readout_hz)
        amplitude = float(zgen.channels[1]["amplitude"])
        rig.acquisitions.append(dict(rate_sa_s=float(rate), frequency_hz=current_hz, vpp=amplitude,
                                     carrier_deg=lockin.command_deg, shape=zgen.channels[1]["shape"],
                                     z_output=zgen.channels[1]["output"],
                                     trigger_hz=float(zgen.channels[2]["frequency"])))
        if (rig.cancel_after is not None and rig.cancel_file is not None
                and len(rig.acquisitions) >= rig.cancel_after):
            rig.cancel_file.touch()
        if rig.arm_restore_failure:
            # 采集已开始时才注入温控恢复失败，避免打在 A02 的首次开启温控上。
            tempgen.restore_failures = 99
            rig.arm_restore_failure = False
        if rig.daq_error is not None and (rig.daq_error_after is None
                                          or len(rig.acquisitions) > rig.daq_error_after):
            raise rig.daq_error
        cols = config.grid_cols
        t = np.arange(cols) / rate
        radius = radius_for(params, current_hz, amplitude)
        theta = np.deg2rad(lockin.command_deg + PHASE_OFFSET_DEG)
        z = radius * np.exp(1j * theta)
        x = z.real + rnd.normal(0, NOISE_V, cols)
        y = z.imag + rnd.normal(0, NOISE_V, cols)
        snaps = dict(actual_rate=rate, time_source="module_timestamp", acquisition_module="daq", unit="V")
        return [SimpleNamespace(signal_name=f"sample.{key}", values=signal, time=t,
                                record_slices=[(0, cols)], config_snapshot=snaps.copy())
                for key, signal in (("x", x), ("y", y))]

    monkeypatch.setattr(preparation, "_connect_devices", connect)
    monkeypatch.setattr(preparation, "clocks", lambda ctx: {"fake": "EXT"})
    monkeypatch.setattr(preparation, "wait", lambda seconds: events.append(("wait", float(seconds))))
    monkeypatch.setattr(acquisition.daq, "acquire_data", collect)
    return rig


@pytest.fixture
def rig(tmp_path, monkeypatch):
    return install_rig(tmp_path, monkeypatch)


def run_config(run_dir: Path) -> dict:
    return yaml.safe_load((run_dir / "experiment_config.yaml").read_text(encoding="utf-8"))


def test_defaults_and_preflight():
    path = ROOT / "params/experiments/mx-sine-control-field-optimization.yaml"
    params = MxSineControlFieldOptimizationParams.from_yaml(path)
    assert params == MxSineControlFieldOptimizationParams()
    assert params.schema_version == 2 and params.demod_idx == 0
    assert params.frequencies_hz == [3000.0, 5000.0, 7000.0, 9000.0, 11000.0, 13000.0, 15000.0]
    assert params.est_slope_vpp_per_khz == pytest.approx(0.03) and params.est_intercept_vpp == 0.0
    assert params.amp_step_vpp == pytest.approx(0.01) and params.amp_steps_each_side == 5
    assert params.amplitude_point_count == 11 and params.y_carrier_vpk == pytest.approx(0.25)
    assert params.phase_grid_deg[0] == 0.0 and len(params.phase_grid_deg) == 24
    assert params.phase_grid_deg[-1] == pytest.approx(345.0)
    # 派生量：逐频率反算电流、预测幅度与幅度网格。
    assert params.main_field_mode == "fixed"
    assert params.main_field_currents_ma == [-0.028] * 7
    legacy = params.to_external()
    legacy.pop("MAIN_FIELD_MODE")
    legacy.pop("MAIN_FIELD_CURRENT_MA")
    legacy["DEMOD_IDX"] = 3
    old = run_format.parameters(dict(schema_version=1, parameters=legacy))
    assert old.main_field_mode == "calibrated" and old.demod_idx == 3
    assert old.main_field_current_ma_for(3000.0) == pytest.approx((3000.0 - 279.7) / 11089.0)
    assert params.predicted_vpp(15000.0) == pytest.approx(0.45)
    assert params.amplitude_grid(3000.0) == pytest.approx([0.04, 0.05, 0.06, 0.07, 0.08, 0.09,
                                                          0.10, 0.11, 0.12, 0.13, 0.14])
    assert ADAPTER.preflight({}) == []
    grid = [*range(1, 20, 2), 20]
    wide_params = replace(params, frequencies_hz=[5000.0], amplitudes_vpp=grid)
    assert wide_params.amplitude_grid(5000) == grid and wide_params.amplitude_point_count == 11
    assert wide_params.predicted_vpp(5000) == 1
    assert ADAPTER.preflight({"FREQUENCIES_HZ": [5000.0], "AMPLITUDES_VPP": grid}) == []
    for invalid in ([0, 1], [1, 21], [2, 1], [1, 1], [i / 10 for i in range(1, 43)]):
        assert ADAPTER.preflight({"AMPLITUDES_VPP": invalid})
    # 参数语义与安全边界
    assert ADAPTER.preflight({"DEMOD_IDX": 1})
    assert ADAPTER.preflight({"MAIN_FIELD_CURRENT_MA": 25.0})
    assert ADAPTER.preflight({"MAIN_FIELD_MODE": "calibrated", "CAL_K_HZ_PER_MA": 10.0})
    assert ADAPTER.preflight({"FREQUENCIES_HZ": [3000.0, 3000.0]})
    assert ADAPTER.preflight({"FREQUENCIES_HZ": [500.0, 3000.0]})
    assert ADAPTER.preflight({"FREQUENCIES_HZ": [3000.0] * 21})
    assert ADAPTER.preflight({"EST_SLOPE_VPP_PER_KHZ": 5.0})
    assert ADAPTER.preflight({"AMP_STEP_VPP": 0.001, "AMP_STEPS_EACH_SIDE": 20}) == []
    assert ADAPTER.preflight({"AMP_STEP_VPP": 0.5, "AMP_STEPS_EACH_SIDE": 20})
    assert ADAPTER.preflight({"Y_RF_VPP": 2.0, "Y_BIAS_V": 9.5})
    assert ADAPTER.preflight({"Y_RF_VPP": 2.0, "Y_BIAS_V": 1.0}) == []
    assert ADAPTER.preflight({"CAL_K_HZ_PER_MA": 0.0})
    assert ADAPTER.preflight({"DEMOD_RATE": 1000.0, "POINT_DURATION_S": 0.05})
    assert ADAPTER.preflight({"SYSTEM_SETTLE_S": 0.101, "DEMOD_TC": 0.01})
    assert ADAPTER.preflight({"PHASE_GRID_STEP_DEG": 7.0})
    # 派生预览在参数无错时给出逐频率电流与预测幅度。
    derived = MxSineControlFieldOptimizationParams.derive_external(
        MxSineControlFieldOptimizationParams().to_external())
    assert len(derived["main_field_current_ma"]) == 7
    assert derived["predicted_vpp"][-1] == pytest.approx(0.45)
    fields = MxSineControlFieldOptimizationParams().schema(ROOT)["fields"]
    from . import stages
    owned = {key for stage in (*stages.ACQUISITION, *stages.ANALYSIS)
             for key in (stage.parameters if stage.display_parameters is None else stage.display_parameters)}
    assert owned == {field["name"] for field in fields}


def test_validate_model_rejects_out_of_range_amplitude_grid():
    """预测 Vpp 非正或整条幅度网格越出 0.001–20 Vpp 时 validate_model 必须拒绝。"""
    # 截距把预测幅度压到 0 以下：整条网格都非正。
    negative = fast_params(est_intercept_vpp=-0.2)
    assert negative.predicted_vpp(3000.0) < 0
    errors = "；".join(negative.validate_model())
    assert "超出" in errors and "Vpp" in errors
    # 预检用同一口径：没有第二条判据。
    assert ADAPTER.preflight({"EST_INTERCEPT_VPP": -0.2})
    # 预测幅度本身合法，但步长把整条网格推出 20 Vpp 上限/下限。
    wide = fast_params(frequencies_hz=[15000.0], amp_step_vpp=1.0, amp_steps_each_side=2)
    assert wide.predicted_vpp(15000.0) == pytest.approx(0.45)
    assert min(wide.amplitude_grid(15000.0)) < models.VPP_MIN
    assert any("超出" in text for text in wide.validate_model())
    # 默认参数不报这条错，避免把判据做成恒真。
    assert not any("超出" in text for text in fast_params().validate_model())


@pytest.mark.parametrize("fine,span", [(False, 10), (True, 10), (True, 15)])
def test_full_phase_scan(tmp_path, monkeypatch, fine, span):
    p = fast_params(demod_idx=0, main_field_mode="fixed", full_phase_scan=True, fine_phase_scan=fine,
                    detail_span_deg=span, amplitudes_vpp=[0.1, 0.11])
    legacy = p.to_external()
    legacy.pop("DETAIL_SPAN_DEG")
    assert MxSineControlFieldOptimizationParams.from_external(legacy).detail_span_deg == 10
    assert ADAPTER.preflight(legacy | {"DETAIL_SPAN_DEG": 16})
    assert ADAPTER.preflight(replace(p, full_phase_scan=False, fine_phase_scan=True).to_external())
    assert not MxSineControlFieldOptimizationParams().full_phase_scan
    assert ADAPTER.preflight(p.to_external()) == []
    rig = install_rig(tmp_path, monkeypatch, p)
    monkeypatch.setattr(acquisition, "circle_fit", lambda *a: pytest.fail("完整采集不得拟合圆"))
    run = Path(Workflow.run(p, project_root=rig.root))
    cfg = run_config(run)
    assert cfg["amplitude_grids_vpp"] == [[0.1, 0.11]] * 2
    assert [w[0] for w in rig.z.sine_writes] == [
        "configure", "configure", "amplitude", "amplitude", "configure", "amplitude", "amplitude"]
    assert len(list((run / "raw").glob("mx_sine_scan_repeat_*.npz"))) == 4
    assert cfg["optimum"] == [] and len(cfg["amplitude_scan"]) == 4
    assert len(list((run / "raw").glob("mx_sine_full_*.npz"))) == 32
    assert not list((run / "raw").glob("mx_sine_scan_[0-9]*.npz"))
    assert not list((run / "raw").glob("mx_sine_diagram_*.npz"))
    assert cfg["safety_shutdown"]["completed"] and not rig.z.channels[1]["output"]
    assert rig.gs.state["current"] == pytest.approx(PRE_RUN_CURRENT_A)
    analysis.analyze(run)
    report = json.loads((run / "results" / "summary.json").read_text(encoding="utf-8"))
    assert report["quality_passed"] and report["diagram_count"] == 4
    assert report["fine_phase_scan"] is fine
    # 逐幅度表：假锁相给纯 +1 阶圆，c₋₁ 只剩噪声；网格差分与局部拟合都回到圆半径。
    table = report[run_format.AMPLITUDE_TABLE]
    assert [(row["frequency_hz"], row["vpp"]) for row in table] == [
        (f, v) for f in p.frequencies_hz for v in (0.1, 0.11)]
    step = math.radians(p.phase_grid_step_deg)
    for row, diagram in zip(table, report["diagrams"], strict=True):
        radius = radius_for(p, row["frequency_hz"], row["vpp"])
        assert row["c_plus1_v"] == pytest.approx(radius, rel=1e-2) and row["c_minus1_v"] < 1e-2 * radius
        assert row["kmax_v_per_rad"] == pytest.approx(radius * math.sin(step) / step, rel=1e-2)
        if fine:
            assert row["kmax_command_deg"] == diagram["detail_center_deg"]
            assert row["local_slope_v_per_rad"] == pytest.approx(radius, rel=1e-2)
        else:
            assert row["local_slope_v_per_rad"] is None and row["local_at_edge"] is None
    count = 41 if span == 10 else 61
    assert len(list((run / "raw").glob("mx_sine_detail_*.npz"))) == (4 * count if fine else 0)
    if fine:
        row = report["diagrams"][0]
        assert row["detail_center_deg"] == cfg["amplitude_scan"][0]["detail_center_deg"]
        for j, label in enumerate(row["detail_labels"]):
            meta, _ = run_format.read_frame(run, label, "xy")
            assert meta["offset_deg"] == j / 2 - span
            assert meta["command_deg"] == (row["detail_center_deg"] + j / 2 - span) % 360
    assert "optimum_fit" not in report and not (run / "results" / run_format.OPTIMUM_PLOT).exists()


@pytest.mark.parametrize("value", [-0.028, 0.0])
def test_basic_fixed_field_frequency_sweep(tmp_path, monkeypatch, value):
    params = fast_params(demod_idx=0, main_field_mode="fixed", main_field_current_ma=value)
    rig = install_rig(tmp_path, monkeypatch, params)
    config = run_config(Workflow.run(params, project_root=rig.root))
    assert config["completion_status"] == "completed"
    assert config["main_field_mode"] == "fixed"
    assert config["main_field"]["output_after"] is (value != 0.0)
    assert [item["main_field_current_ma"] for item in config["frequencies"]] == [value] * 2
    assert rig.gs.writes == pytest.approx(([value / 1000] if value else []) + [PRE_RUN_CURRENT_A])
    assert {item["frequency_hz"] for item in rig.acquisitions} == set(params.frequencies_hz)
    assert not any("/mods/" in key for key in rig.lockin.values)
    assert rig.lockin.values[f"/{rig.lockin.device_id}/sigouts/0/on"] == 0
    assert config["safety_shutdown"]["completed"] is True


def test_full_round_switches_frequency_and_optimises(rig, capsys):
    run_dir = Workflow.run(rig.params, project_root=rig.root)
    config = run_config(run_dir)
    params = rig.params
    frequencies = list(params.frequencies_hz)
    assert config["completion_status"] == "completed"
    assert config["experiment_id"] == run_format.EXPERIMENT_ID
    assert config["data_type"] == run_format.DATA_TYPE
    assert config["raw_format_version"] == run_format.RAW_FORMAT_VERSION
    # A02 + 逐频率切换：主场电流按标定式反算，逐频率写入并回读。
    # 收尾会把 GS200 恢复成运行前电流，那一条也在写入记录里，不属于逐频率切换。
    expected_currents = {round(params.main_field_current_ma_for(f) / 1000.0, 9) for f in frequencies}
    written = [round(value, 9) for value in rig.gs.writes]
    assert written[-1] == round(PRE_RUN_CURRENT_A, 9)
    assert sorted({value for value in written if value != round(PRE_RUN_CURRENT_A, 9)}) \
        == pytest.approx(sorted(expected_currents))
    assert config["main_field"]["current_ma"] == pytest.approx(params.main_field_current_ma_for(frequencies[-1]))
    assert config["calibration_formula"]["main_field_currents_ma"] == pytest.approx(
        [params.main_field_current_ma_for(f) for f in frequencies])
    # 载波与读出参考逐频率切换：最后一次切到最后一个频点，且始终相等。
    assert rig.lockin.carrier_hz == pytest.approx(frequencies[-1])
    assert rig.lockin.readout_hz == pytest.approx(frequencies[-1])
    assert rig.z.channels[2]["frequency"] == pytest.approx(frequencies[-1])
    seen = {(round(item["frequency_hz"], 6)) for item in rig.acquisitions}
    assert seen == {round(value, 6) for value in frequencies}
    # 正弦控制场：A02/切频用 configure 写整条波形，幅度扫描只改幅度。
    configure_writes = [item for item in rig.z.sine_writes if item[0] == "configure"]
    amplitude_writes = [item for item in rig.z.sine_writes if item[0] == "amplitude"]
    assert all(item[1] == 1 for item in rig.z.sine_writes)
    assert len(configure_writes) == 1 + 2 * len(frequencies)
    assert [item[3] for item in configure_writes[:3]] == pytest.approx(
        [params.predicted_vpp(frequencies[0]), params.predicted_vpp(frequencies[0]),
         params.predicted_vpp(frequencies[-1])])
    assert len(amplitude_writes) == len(frequencies) * params.amplitude_point_count
    assert all(item[3] > 0 for item in amplitude_writes)
    # A03 逐频率整周相图：8 点、漂移可接受、圆拟合半径等于该频点预测幅度处的合成响应。
    diagrams = config["frequencies"]
    assert [item["frequency_hz"] for item in diagrams] == frequencies
    for entry in diagrams:
        assert len(entry["labels"]) == 8 and entry["labels"][0].startswith("mx_sine_diagram_")
        assert entry["repeat_label"] == f"mx_sine_repeat_{frequencies.index(entry['frequency_hz']):02d}"
        assert entry["settle"]["stable"] is True and entry["settle"]["reads"] >= 2
        assert entry["first_point_drift_v"] < 0.2e-3
        expected_radius = radius_for(params, entry["frequency_hz"], params.predicted_vpp(entry["frequency_hz"]))
        assert entry["circle_fit"]["radius_v"] == pytest.approx(expected_radius, rel=0.05)
        assert entry["coarse_candidate"]["cos_phi"] > 0.99
        assert entry["working_point"]["command_deg"] == pytest.approx(entry["coarse_candidate"]["command_deg"])
    # A04 每频率都扫满幅度网格，并在同一个相对位置选出最优点（网格第 4 点，不在边界）。
    rows = config["amplitude_scan"]
    assert len(rows) == len(frequencies) * params.amplitude_point_count
    for frequency in frequencies:
        grid = params.amplitude_grid(frequency)
        selected = [row for row in rows if math.isclose(row["frequency_hz"], frequency)]
        assert [row["vpp"] for row in selected] == pytest.approx(grid)
        assert all(len(row["labels"]) == 11 for row in selected)
        assert all(row["labels"][0].startswith("mx_sine_scan_") for row in selected)
        slopes = [row["abs_slope_v_per_rad"] for row in selected]
        assert slopes.index(max(slopes)) == 3
    optima = config["optimum"]
    assert len(optima) == len(frequencies)
    for optimum in optima:
        assert optimum["vpp"] == pytest.approx(true_optimum_vpp(params, optimum["frequency_hz"]))
        assert optimum["at_grid_edge"] is False
        assert optimum["vpp_position"] == 3 and optimum["vpp_count"] == params.amplitude_point_count
    # 帧清单：每频率 稳定读数 + 预热 + 整周 + 回采，加每幅度点的细扫。
    labels = sorted(path.name for path in (run_dir / "raw").glob("*.npz"))
    assert all(name.startswith("mx_sine_") for name in labels)
    per_frequency_diagram = [name for name in labels if "_diagram_" in name]
    assert len(per_frequency_diagram) == len(frequencies) * 8
    assert len(config["data_files"]) == len(labels)
    # 进度上报带阶段与当前扫描范围。
    events = [json.loads(line.removeprefix(PROGRESS_PREFIX)) for line in capsys.readouterr().out.splitlines()
              if line.startswith(PROGRESS_PREFIX)]
    for scope, stage_id in (("当前频率相图", "A03"), ("当前幅度扫描", "A04")):
        updates = [event for event in events if event["data"].get("eta_scope") == scope]
        assert updates and updates[-1]["stage"] == stage_id
    # 安全收尾：正弦控制场与载波关闭归零、Z/X 归零、温控恢复、主场恢复、解调停止并断开。
    assert rig.z.channels[1]["output"] is False and rig.z.channels[1]["dc_level"] == 0.0
    assert rig.z.channels[1]["burst_state"] is False and rig.z.channels[1]["mod_state"] is False
    assert rig.x.channels[1]["output"] is False and rig.x.channels[1]["dc_level"] == 0.0
    assert rig.temp.channels[2]["dc_level"] == pytest.approx(5.0)
    assert rig.temp.channels[2]["output"] is True
    assert rig.lockin.values[f"/{rig.lockin.device_id}/sigouts/0/on"] == 0
    assert rig.lockin.values[f"/{rig.lockin.device_id}/mods/0/carrier/amplitude"] == 0.0
    assert rig.lockin.values[f"/{rig.lockin.device_id}/mods/0/enable"] == 0
    assert rig.lockin.values[f"/{rig.lockin.device_id}/demods/{READOUT_DEMOD_IDX}/enable"] == 0
    assert rig.gs.state["output"] is True and rig.gs.state["current"] == pytest.approx(PRE_RUN_CURRENT_A)
    assert config["safety_shutdown"]["completed"] is True
    assert config["safety_shutdown"]["errors"] == []
    # 离线分析：重算斜率、挑最优点并拟合 V_opt = k·f[kHz] + b。
    summary = analysis.analyze(run_dir)
    assert (run_dir / "results" / run_format.SUMMARY).is_file()
    for name in (run_format.SLOPE_PLOT, run_format.OPTIMUM_PLOT):
        assert (run_dir / "results" / name).stat().st_size > 0
        assert (run_dir / "results" / name.replace(".png", ".pdf")).stat().st_size > 0
        chart = json.loads((run_dir / "results" / run_format.chart_name(name)).read_text(encoding="utf-8"))
        assert chart["schema_version"] == 1 and chart["static_name"] == name and chart["option"]["series"]
    # 会话摘要只留结论标量；逐点结构与逐频点最优点在 results/summary.json 里。
    assert summary["result_status"] == "complete" and summary["quality_passed"] is True
    payload = json.loads((run_dir / "results" / run_format.SUMMARY).read_text(encoding="utf-8"))
    fit = payload["optimum_fit"]
    assert fit["available"] is True and fit["points"] == len(frequencies)
    assert fit["k_vpp_per_khz"] == pytest.approx(params.est_slope_vpp_per_khz, rel=1e-6)
    assert fit["b_vpp"] == pytest.approx(params.est_intercept_vpp + OPTIMUM_SHIFT_VPP, abs=1e-9)
    assert fit["r2"] == pytest.approx(1.0, abs=1e-6)
    assert fit["comparison"]["est_slope_vpp_per_khz"] == pytest.approx(params.est_slope_vpp_per_khz)
    assert fit["comparison"]["optimum_minus_predicted_vpp"] == pytest.approx(
        [OPTIMUM_SHIFT_VPP] * len(frequencies), abs=1e-9)
    assert payload["result_status"] == "complete" and payload["quality_passed"] is True
    for entry in payload["frequencies"]:
        optimum = entry["optimum"]
        assert optimum["frequency_hz"] == pytest.approx(entry["frequency_hz"])
        assert optimum["optimum_vpp"] == pytest.approx(true_optimum_vpp(params, entry["frequency_hz"]))
        assert abs(optimum["slope_v_per_rad"]) == pytest.approx(optimum["abs_slope_v_per_rad"], rel=1e-9)
        assert optimum["vpp_count"] == params.amplitude_point_count
        assert optimum["at_grid_edge"] is False
        assert all(point["runtime_consistent"] for point in entry["points"])


def test_failure_keeps_outputs_safe(rig):
    """采集失败不得记为安全完成：Z 正弦控制场、载波与 X 偏置回读关闭，温控与 GS200 恢复运行前状态。"""
    rig.daq_error = RuntimeError("注入采集异常")
    with pytest.raises(RuntimeError, match="注入采集异常"):
        Workflow.run(rig.params, project_root=rig.root)
    runs = sorted((Path(rig.root) / "data" / run_format.DATA_TYPE).glob("*"))
    config = run_config(runs[-1])
    assert config["completion_status"] == "failed"
    # Z 正弦控制场：停 Burst/SYNC/调制、波形归零并关输出（sine_control.disable + DGChannelShutdown）。
    z = rig.z.channels[1]
    assert z["output"] is False and z["dc_level"] == 0.0
    assert z["burst_state"] is False and z["mod_state"] is False and z["sync_state"] is False
    assert z["shape"].upper() == "DC"
    # X 静态偏置归零并关输出。
    assert rig.x.channels[1]["output"] is False and rig.x.channels[1]["dc_level"] == 0.0
    # 载波：Signal Output 1 关闭、MF-MOD 关闭且载波幅值归零。
    device = rig.lockin.device_id
    assert rig.lockin.values[f"/{device}/sigouts/0/on"] == 0
    assert rig.lockin.values[f"/{device}/mods/0/enable"] == 0
    assert rig.lockin.values[f"/{device}/mods/0/carrier/amplitude"] == 0.0
    # 温控恢复 5 V DC + ON；GS200 恢复运行前的电流、输出开关、量程与限流。
    assert rig.temp.channels[2]["dc_level"] == pytest.approx(5.0)
    assert rig.temp.channels[2]["output"] is True
    assert rig.gs.state["current"] == pytest.approx(PRE_RUN_CURRENT_A)
    assert rig.gs.state["output"] is True
    assert rig.gs.state["current_range"] == pytest.approx(0.01)
    assert rig.gs.state["current_limit"] == pytest.approx(0.02)
    # 收尾本身跑完（错误列表为空）；失败只记在 completion_status 上。
    assert config["safety_shutdown"]["completed"] is True
    assert config["safety_shutdown"]["errors"] == []


# 慢写盘注入的每帧固定耗时：真实 sleep 落在 np.savez_compressed，验证写盘只发生在温控恢复之后。
SLOW_DISK_SECONDS = 0.005


def test_slow_disk_writes_after_temperature_restore(rig, monkeypatch):
    """慢写盘真实注入：帧帧变慢仍完整落盘，写盘窗口内温控已恢复，流程照常完成。"""
    original = np.savez_compressed
    observed = []

    def slow_save(*args, **kwargs):
        observed.append((float(rig.temp.channels[2]["dc_level"]), rig.temp.channels[2]["output"]))
        time.sleep(SLOW_DISK_SECONDS)
        return original(*args, **kwargs)

    monkeypatch.setattr(np, "savez_compressed", slow_save)
    started = time.monotonic()
    run_dir = Workflow.run(rig.params, project_root=rig.root)
    elapsed = time.monotonic() - started
    config = run_config(run_dir)
    labels = sorted(path.name for path in (run_dir / "raw").glob("*.npz"))
    assert config["completion_status"] == "completed"
    # 帧数由实采记录推出：A03 稳定读数 + 预热 + 整周相图 + 回采，A04 逐频点稳定读数 + 细扫点。
    settles = config.get("amplitude_scan_settle") or []
    expected_frames = (sum(entry["settle"]["reads"] + len(entry["labels"]) + 2
                           for entry in config["frequencies"])
                       + sum(len(row["labels"]) for row in config["amplitude_scan"])
                       + sum(int(item["reads"]) for item in settles))
    # A04 逐频点切换主场/载波后要先等原子响应稳定：每频点一条记录，其读数帧同样落盘。
    assert len(settles) == len(rig.params.frequencies_hz)
    assert all(item["stable"] is True and int(item["reads"]) >= 2 for item in settles)
    settle_frames = [name for name in labels if name.startswith("mx_sine_scan_settle_")]
    assert len(settle_frames) == sum(int(item["reads"]) for item in settles)
    assert len(labels) == len(observed) == len(config["data_files"]) == expected_frames
    # 慢写盘真实发生：总耗时至少覆盖逐帧 sleep。
    assert elapsed >= SLOW_DISK_SECONDS * len(observed) * 0.8
    # 写盘时温控必须已恢复（5 V DC + ON），慢写盘不能拖进温控关闭窗口。
    assert all(level == pytest.approx(5.0) and output is True for level, output in observed)
    for name in labels:
        metadata, arrays = run_format.read_frame(run_dir, Path(name).stem, "xy")
        assert metadata["kind"] == "xy" and arrays["x_v"].size >= 256
    assert not list((run_dir / "raw").glob(".frame_*"))
    assert config["safety_shutdown"]["completed"] is True
    assert config["safety_shutdown"]["errors"] == []


@pytest.mark.parametrize("full_phase_scan", [False, True])
def test_cancel_keeps_completed_frames_and_restores_outputs(full_phase_scan, tmp_path, monkeypatch):
    """运行中取消：已完成帧留在盘上并登记，温控、主场、Z/X 与载波按安全收尾恢复。"""
    rig = install_rig(tmp_path, monkeypatch, fast_params(full_phase_scan=full_phase_scan))
    rig.cancel_file = tmp_path / "cancel.flag"
    rig.cancel_after = 8
    monkeypatch.setenv("LAB_CANCEL_FILE", str(rig.cancel_file))
    with pytest.raises(WorkflowCancelled, match="安全停止"):
        Workflow.run(rig.params, project_root=rig.root)
    runs = sorted((Path(rig.root) / "data" / run_format.DATA_TYPE).glob("*"))
    run_dir = runs[-1]
    config = run_config(run_dir)
    labels = sorted(path.name for path in (run_dir / "raw").glob("*.npz"))
    assert config["completion_status"] == "cancelled"
    assert "安全停止" in config["failure_reason"]
    # 取消前的完整帧保留并登记；取消中的当前帧不落半帧。
    assert len(labels) == rig.cancel_after
    assert sorted(config["data_files"]) == [f"raw/{name}" for name in labels]
    for name in labels:
        run_format.read_frame(run_dir, Path(name).stem, "xy")
    assert not list((run_dir / "raw").glob(".frame_*"))
    # 温控恢复 5 V DC + ON；Z 正弦控制场、X 偏置、载波与解调关闭；主场恢复运行前状态。
    assert rig.temp.channels[2]["dc_level"] == pytest.approx(5.0)
    assert rig.temp.channels[2]["output"] is True
    assert rig.z.channels[1]["output"] is False and rig.z.channels[1]["dc_level"] == 0.0
    assert rig.x.channels[1]["output"] is False and rig.x.channels[1]["dc_level"] == 0.0
    device = rig.lockin.device_id
    assert rig.lockin.values[f"/{device}/sigouts/0/on"] == 0
    assert rig.lockin.values[f"/{device}/mods/0/carrier/amplitude"] == 0.0
    assert rig.lockin.values[f"/{device}/demods/{READOUT_DEMOD_IDX}/enable"] == 0
    assert rig.gs.state["current"] == pytest.approx(PRE_RUN_CURRENT_A)
    assert rig.gs.state["output"] is True
    shutdown = config["safety_shutdown"]
    assert shutdown["completed"] is True and shutdown["errors"] == []


def test_partial_save_keeps_written_frames_when_later_acquisition_fails(rig):
    """后续采集失败：此前已落盘的帧保留并按 data_files 登记，安全收尾照常完成。"""
    rig.daq_error = RuntimeError("注入后续采集异常")
    rig.daq_error_after = 20
    with pytest.raises(RuntimeError, match="注入后续采集异常"):
        Workflow.run(rig.params, project_root=rig.root)
    runs = sorted((Path(rig.root) / "data" / run_format.DATA_TYPE).glob("*"))
    run_dir = runs[-1]
    config = run_config(run_dir)
    labels = sorted(path.name for path in (run_dir / "raw").glob("*.npz"))
    assert config["completion_status"] == "failed"
    assert "注入后续采集异常" in config["failure_reason"]
    # 已完成的 20 帧全部保留并登记；失败那一帧不落半帧。
    assert len(labels) == rig.daq_error_after
    assert sorted(config["data_files"]) == [f"raw/{name}" for name in labels]
    for name in labels:
        run_format.read_frame(run_dir, Path(name).stem, "xy")
    assert not list((run_dir / "raw").glob(".frame_*"))
    shutdown = config["safety_shutdown"]
    assert shutdown["completed"] is True and shutdown["errors"] == []
    assert rig.temp.channels[2]["dc_level"] == pytest.approx(5.0)
    assert rig.gs.state["current"] == pytest.approx(PRE_RUN_CURRENT_A)


def test_restore_failure_keeps_original_error(rig):
    """温控恢复失败不得记为安全完成，也不能覆盖原始采集错误。"""
    rig.arm_restore_failure = True
    rig.daq_error = RuntimeError("注入采集异常")
    with pytest.raises(RuntimeError, match="注入采集异常"):
        Workflow.run(rig.params, project_root=rig.root)
    runs = sorted((Path(rig.root) / "data" / run_format.DATA_TYPE).glob("*"))
    config = run_config(runs[-1])
    assert config["completion_status"] == "failed"
    assert "注入采集异常" in config["failure_reason"]
    shutdown = config["safety_shutdown"]
    assert shutdown["completed"] is False and shutdown["errors"]
    assert any("温控" in error for error in shutdown["errors"])


def test_save_failure_keeps_previous_frames(rig, monkeypatch):
    """写盘失败：已写帧保留、坏帧不留半成品，安全收尾照常执行。"""
    original = np.savez_compressed
    calls = []

    def broken_save(*args, **kwargs):
        calls.append(1)
        if len(calls) == 4:
            raise OSError("注入磁盘故障")
        return original(*args, **kwargs)

    monkeypatch.setattr(np, "savez_compressed", broken_save)
    with pytest.raises(OSError, match="注入磁盘故障"):
        Workflow.run(rig.params, project_root=rig.root)
    runs = sorted((Path(rig.root) / "data" / run_format.DATA_TYPE).glob("*"))
    run_dir = runs[-1]
    config = run_config(run_dir)
    labels = sorted(path.name for path in (run_dir / "raw").glob("*.npz"))
    assert len(calls) == 4 and len(labels) == 3
    # 前 3 帧是稳定读数与预热帧；故障发生在整周相图写入，失败帧不落盘、临时文件已清理。
    assert not any("diagram" in name or "scan" in name for name in labels)
    assert not list((run_dir / "raw").glob(".frame_*"))
    assert sorted(config["data_files"]) == [f"raw/{name}" for name in labels]
    assert config["completion_status"] == "failed"
    assert "注入磁盘故障" in config["failure_reason"]
    shutdown = config["safety_shutdown"]
    assert shutdown["completed"] is True and shutdown["errors"] == []
    # 安全收尾：温控恢复、载波关闭归零、主场恢复运行前状态。
    assert rig.temp.channels[2]["dc_level"] == pytest.approx(5.0)
    assert rig.temp.channels[2]["output"] is True
    device = rig.lockin.device_id
    assert rig.lockin.values[f"/{device}/sigouts/0/on"] == 0
    assert rig.lockin.values[f"/{device}/mods/0/carrier/amplitude"] == 0.0
    assert rig.z.channels[1]["output"] is False
    assert rig.x.channels[1]["output"] is False
    assert rig.gs.state["current"] == pytest.approx(PRE_RUN_CURRENT_A)
    assert rig.gs.state["output"] is True


def test_entrypoint_constants():
    """入口常量与清单一致：稳定 ID、data_type、阶段编号与产物名以 definition/run_format/stages 为准。"""
    from . import definition, stages
    assert stages.RUN_ID == "A04" and stages.FINISH_ID == "A05"
    assert [stage.id for stage in stages.ACQUISITION] == ["A01", "A02", "A03", "A04", "A05"]
    assert [stage.id for stage in stages.ANALYSIS] == ["B01"]
    # 稳定 ID 与 data_type 只在 run_format 定义一次，注册定义与适配器必须与之一致。
    assert run_format.EXPERIMENT_ID == "mx-sine-control-field-optimization"
    assert run_format.DATA_TYPE == "mx_sine_control_field_optimization"
    assert definition.DEFINITION.id == run_format.EXPERIMENT_ID
    assert definition.DEFINITION.data_type == run_format.DATA_TYPE
    # 适配器公开属性只有 id / data_type / params_type（共享基类没有 experiment_id）。
    assert ADAPTER.id == run_format.EXPERIMENT_ID and ADAPTER.data_type == run_format.DATA_TYPE
    assert ADAPTER.params_type is MxSineControlFieldOptimizationParams
    # 阶段参数清单与模型外部名一一对应（RUN_TAG 只在 A01 展示，不进采集重做键）。
    external_names = set(MxSineControlFieldOptimizationParams.external_names())
    assert set(stages.MEASUREMENT_KEYS) == external_names - {"RUN_TAG"}
    owned = {key for stage in (*stages.ACQUISITION, *stages.ANALYSIS)
             for key in (stage.parameters if stage.display_parameters is None else stage.display_parameters)}
    assert owned == external_names
    # 产物名固定：summary.json + 两张图各 PNG/PDF 与 .chart.json 交互数据。
    assert run_format.SUMMARY == "summary.json"
    assert run_format.chart_name(run_format.SLOPE_PLOT) == "slope_curves.chart.json"
    assert run_format.chart_name(run_format.OPTIMUM_PLOT) == "optimum_vs_frequency.chart.json"
    assert definition.DEFINITION.acquisition_program == "experiments/MxSineControlFieldOptimization.py"
    assert definition.DEFINITION.analysis_program == "experiments/MxSineControlFieldOptimization_plot.py"
    assert models.FINE_SPAN_DEG == 5.0 and models.FINE_STEP_DEG == 1.0
    assert list(analysis_steps.fine_offsets()) == [-5.0, -4.0, -3.0, -2.0, -1.0, 0.0, 1.0, 2.0, 3.0, 4.0, 5.0]


def test_entrypoint_subprocess_full_round(rig):
    """fake_main 子进程入口：采集模块替换为测试模块后仍跑真实编排并写出完整运行目录。"""
    env = os.environ.copy()
    env.update({"LAB_DATA_ROOT": str(Path(rig.root) / "data"), "MX_SINE_TEST_ROOT": str(rig.root),
                "LAB_TYPED_PARAMETERS": json.dumps(rig.params.to_external()),
                "MPLBACKEND": "Agg", "PYTHONIOENCODING": "utf-8", "PYTHONUTF8": "1"})
    env.pop("LAB_CANCEL_FILE", None)
    env.pop("MX_SINE_TEST_SESSION", None)
    process = subprocess.run([sys.executable, "-u", "-m", f"{PACKAGE}.test_workflow"], cwd=ROOT, env=env,
                             capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=600)
    assert process.returncode == 0, process.stdout + process.stderr
    runs = sorted((Path(rig.root) / "data" / run_format.DATA_TYPE).glob("*"))
    assert len(runs) == 1
    config = run_config(runs[0])
    assert config["completion_status"] == "completed"
    assert [entry["frequency_hz"] for entry in config["frequencies"]] == pytest.approx(
        rig.params.frequencies_hz)
    assert config["safety_shutdown"]["completed"] is True
    assert len(list((runs[0] / "raw").glob("mx_sine_*.npz"))) == len(config["data_files"])


def _synthetic_run(tmp_path: Path, params, *, runtime_scale=1.0, true_slope=0.03, true_intercept=0.02,
                   width_vpp=0.04, peak_radius_v=12.0e-3, frequencies=None):
    """手工构造一个可分析的历史目录：原始帧 + experiment_config.yaml。

    每个频率的幅度网格取 ``params.amplitude_grid(f)``（与分析侧同一规则），响应模型给一个已知峰位

        R(Vpp) = peak_radius_v * exp(-((Vpp - V_true) / width_vpp) ** 2)
        V_true = true_slope * f[kHz] + true_intercept

    因此最优点落在网格内部还是首末点由 ``true_intercept`` 决定；运行时记录值按 ``runtime_scale``
    缩放，用来验证分析侧的交叉核对。``frequencies`` 缺省取 ``params.frequencies_hz``。
    """
    run_dir = tmp_path / "synthetic_run"
    (run_dir / "raw").mkdir(parents=True)
    rate = float(params.demod_rate_sa_s)
    rng = np.random.default_rng(20261212)
    phase_grid = [float(index * 45.0) for index in range(8)]

    def write(label, seconds, phasor_deg, radius_v):
        t = np.arange(int(rate * seconds)) / rate
        z = radius_v * np.exp(1j * np.deg2rad(phasor_deg))
        metadata = dict(rate_sa_s=rate, time_source="module_timestamp",
                        source_mode=acquisition.SOURCE_SINE,
                        lockin=dict(phase_deg=0.0, order=params.demod_order,
                                    time_constant_s=params.demod_tc_s,
                                    stream_rate_sa_s=rate, oscillator_hz=5000.0))
        run_format.write_frame(run_dir, label, "xy", metadata, time_s=t,
                               x_v=z.real + rng.normal(0.0, NOISE_V, t.size),
                               y_v=z.imag + rng.normal(0.0, NOISE_V, t.size))

    frequency_records, scan_rows, optimum_rows = [], [], []
    offsets = [float(value) for value in analysis_steps.fine_offsets()]
    for index, frequency in enumerate(frequencies or params.frequencies_hz):
        frequency = float(frequency)
        labels = [f"mx_sine_diagram_{index:02d}_{point:02d}" for point in range(8)]
        for label, degree in zip(labels, phase_grid):
            write(label, 0.06, degree + PHASE_OFFSET_DEG, 10.0e-3)
        # 真实峰位由 true_slope / true_intercept 给出，幅度网格与分析侧同一规则。
        peak = true_slope * frequency / 1000.0 + true_intercept
        amplitude_grid = params.amplitude_grid(frequency)
        best_vpp, best_slope = None, None
        for amplitude_index, vpp in enumerate(amplitude_grid):
            radius = peak_radius_v * math.exp(-((vpp - peak) / width_vpp) ** 2)
            point_labels = [f"mx_sine_scan_{index:02d}_{amplitude_index:02d}_{point:02d}"
                            for point in range(len(offsets))]
            for label, offset in zip(point_labels, offsets):
                write(label, 0.06, offset + PHASE_OFFSET_DEG, radius)
            # 运行时记录值与重算同一算法同号：相位递增时 y 递增，斜率约为半径本身。
            slope_v_per_rad = radius
            scan_rows.append(dict(index=index, frequency_hz=frequency, amplitude_index=amplitude_index,
                                  vpp=vpp, predicted_vpp=params.predicted_vpp(frequency),
                                  labels=point_labels, commands_deg=offsets,
                                  slope_v_per_rad=slope_v_per_rad * runtime_scale,
                                  abs_slope_v_per_rad=abs(slope_v_per_rad) * runtime_scale,
                                  residual_v=0.0))
            if best_slope is None or radius > best_slope:
                best_vpp, best_slope = vpp, radius
        frequency_records.append(dict(index=index, frequency_hz=frequency,
                                      main_field_current_ma=params.main_field_current_ma_for(frequency),
                                      sine_vpp_target=params.predicted_vpp(frequency),
                                      labels=labels, grid_deg=phase_grid,
                                      repeat_label=f"mx_sine_repeat_{index:02d}",
                                      working_point=dict(command_deg=0.0),
                                      circle_fit=analysis_steps.circle_fit(
                                          np.full(8, 10.0e-3) * np.cos(np.deg2rad(np.add(phase_grid, PHASE_OFFSET_DEG))),
                                          np.full(8, 10.0e-3) * np.sin(np.deg2rad(np.add(phase_grid, PHASE_OFFSET_DEG))))))
        optimum_rows.append(dict(index=index, frequency_hz=frequency, vpp=best_vpp,
                                 abs_slope_v_per_rad=best_slope))
    config = run_format.initial_metadata(params) | {
        "completion_status": "completed", "schema_version": params.schema_version,
        "parameters": params.to_external(), "frequencies": frequency_records,
        "amplitude_scan": scan_rows, "optimum": optimum_rows}
    (run_dir / "experiment_config.yaml").write_text(yaml.safe_dump(config, allow_unicode=True), encoding="utf-8")
    return run_dir


def test_analysis_recomputes_slopes_and_fits_optimum(tmp_path):
    """分析侧从原始帧重算 |K|、（在网格内）选最优点并拟合 V_opt = k·f[kHz] + b。"""
    params = replace(fast_params(), amp_steps_each_side=3,
                     frequencies_hz=[3000.0, 7000.0, 15000.0])
    run_dir = _synthetic_run(tmp_path, params)
    compact_summary = analysis_steps.analyze_data(run_dir, run_config(run_dir))
    payload = json.loads((run_dir / "results" / run_format.SUMMARY).read_text(encoding="utf-8"))
    # 会话摘要只留结论标量；逐点结构与逐频点最优点写在 results/summary.json 里。
    assert set(compact_summary) == {"result_status", "quality_passed", "advisory_warnings", "frequencies",
                                    "optimum_fit"}
    assert "optimum" not in compact_summary["frequencies"][0]
    assert compact_summary["result_status"] == "complete"
    assert payload["result_status"] == "complete" and payload["quality_passed"] is True
    # 结论句与幅度漂移诊断进入严格 JSON summary；compact 只保留原有标量键。
    assert "最优幅度随射频频率线性增长" in payload["conclusion"]
    assert all(entry["working_point_angle_spread_deg"] is not None for entry in payload["frequencies"])
    assert payload["configured_frequencies_hz"] == params.frequencies_hz
    fit = payload["optimum_fit"]
    assert fit["available"] is True and fit["points"] == 3
    assert fit["k_vpp_per_khz"] == pytest.approx(0.03, abs=1e-6)
    assert fit["b_vpp"] == pytest.approx(0.02, abs=1e-6)
    assert fit["r2"] == pytest.approx(1.0, abs=1e-6)
    assert fit["k_std_error_vpp_per_khz"] == pytest.approx(0.0, abs=1e-6)
    assert fit["b_std_error_vpp"] == pytest.approx(0.0, abs=1e-6)
    assert fit["comparison"]["est_slope_vpp_per_khz"] == pytest.approx(params.est_slope_vpp_per_khz)
    assert fit["comparison"]["optimum_minus_predicted_vpp"] == pytest.approx([0.02] * 3, abs=1e-6)
    for entry in payload["frequencies"]:
        points = [point for point in entry["points"] if point["available"]]
        assert len(points) == params.amplitude_point_count == 7
        assert all(point["abs_slope_v_per_rad"] > 0 for point in points)
        # 最优点就是重算斜率最大的那个幅度点，且落在网格内部（不是边界）。
        best = max(points, key=lambda point: point["abs_slope_v_per_rad"])
        optimum = entry["optimum"]
        assert optimum["frequency_hz"] == pytest.approx(entry["frequency_hz"])
        assert optimum["optimum_vpp"] == pytest.approx(best["vpp"])
        assert optimum["slope_v_per_rad"] == pytest.approx(best["slope_v_per_rad"])
        assert optimum["at_grid_edge"] is False
        assert optimum["vpp_count"] == params.amplitude_point_count
        # 运行时记录值与重算值一致（本目录的记录值按同一模型给出）。
        assert all(point["runtime_consistent"] for point in points)
    for name in (run_format.SLOPE_PLOT, run_format.OPTIMUM_PLOT):
        assert (run_dir / "results" / name).stat().st_size > 0
        assert (run_dir / "results" / name.replace(".png", ".pdf")).stat().st_size > 0
        chart = json.loads((run_dir / "results" / run_format.chart_name(name)).read_text(encoding="utf-8"))
        assert chart["option"]["series"]


def test_fine_scan_slope_uses_command_phase_not_measured_angle():
    """斜率判据用指令相位差：圆心/实测相位漂移不影响 |K|，避免静默选错最优幅度。

    构造工作点在 |cos φ| 最大的相量位置，并让 A03 圆拟合圆心相对真实圆心偏移 0.4R：
    实测相位角会被偏移到约 22°，按实测角回归会得到 R·cos(22°) 的偏小斜率；指令相位差
    回归应仍给出 R。这正是逐幅度点圆心漂移时两类判据的分歧点。
    """
    radius = 12.0e-3
    center = complex(0.0, 0.0)
    commands = np.arange(-5.0, 5.5, 1.0)
    phasors = center + radius * np.exp(1j * np.radians(commands))
    drifted_fit = dict(center_x_v=0.0, center_y_v=0.4 * radius)
    slope = analysis_steps.fine_scan_slope(commands, phasors, drifted_fit)
    assert slope["abs_slope_v_per_rad"] == pytest.approx(radius, rel=2e-2)
    assert slope["local_tangent_radius_v"] == pytest.approx(radius, rel=2e-2)
    # 同一组相量按实测角回归（旧口径）会被圆心偏移带偏，证明新判据确实不同。
    angles = analysis_steps.phasor_angles_deg(phasors, drifted_fit)
    measured_slope = float(np.polyfit(np.unwrap(np.radians(angles)), phasors.imag, 1)[0])
    assert abs(abs(measured_slope) - radius) > 0.05 * radius


def test_analysis_result_status_is_partial_when_a_configured_frequency_is_missing(tmp_path):
    """§3.3：每个配置频点都采到有效幅度扫描且拟合可用才是 complete，缺频点只能 partial。"""
    params = replace(fast_params(), amp_steps_each_side=3,
                     frequencies_hz=[3000.0, 7000.0, 15000.0])
    # 只采到前两个频点，第三个配置频点缺失。
    run_dir = _synthetic_run(tmp_path, params, frequencies=(3000.0, 7000.0))
    analysis_steps.analyze_data(run_dir, run_config(run_dir))
    payload = json.loads((run_dir / "results" / run_format.SUMMARY).read_text(encoding="utf-8"))
    assert payload["configured_frequencies_hz"] == params.frequencies_hz
    assert [entry["frequency_hz"] for entry in payload["frequencies"]] == [3000.0, 7000.0]
    assert payload["optimum_fit"]["available"] is True and payload["optimum_fit"]["points"] == 2
    assert payload["result_status"] == "partial" and payload["quality_passed"] is False


def test_analysis_flags_runtime_mismatch_and_grid_edge(tmp_path):
    """运行时记录值偏离重算值要给告警；最优点落在网格边界要标记 at_grid_edge。"""
    params = replace(fast_params(), amp_steps_each_side=3,
                     frequencies_hz=[3000.0, 7000.0, 15000.0])
    # 真实峰位比预测低三个步长：正好是该频点幅度网格的首点，用来验证边界标记。
    run_dir = _synthetic_run(tmp_path, params, runtime_scale=1.5, true_intercept=-0.03)
    analysis_steps.analyze_data(run_dir, run_config(run_dir))
    payload = json.loads((run_dir / "results" / run_format.SUMMARY).read_text(encoding="utf-8"))
    assert any("重算斜率与运行时记录" in text for text in payload["advisory_warnings"])
    for entry in payload["frequencies"]:
        optimum = entry["optimum"]
        assert optimum["at_grid_edge"] is True and optimum["vpp_position"] == 0
        assert optimum["optimum_vpp"] == pytest.approx(params.amplitude_grid(entry["frequency_hz"])[0])
    # 数据本身可用（每频点都采到幅度扫描、拟合可用），边界命中与记录值偏差只算告警。
    assert payload["result_status"] == "complete" and payload["quality_passed"] is False


# 完整相图模式的合成相图：Z(φ) = Σ_m c_m e^{imφ}，c₋₁ 随控制幅度在 2.9 Vpp 取峰，另加小的二阶谐波
# 打破 |dZ/dφ| 的 180° 对称；|Z| 处处远大于帧体检的 0.5 mV 直流下限。
FULL_AMPLITUDES_VPP = [2.8, 2.9, 3.0]


def full_scan_components(vpp: float) -> dict[int, complex]:
    """合成相图的复谐波系数 {阶次: c_m}（V）。"""
    minus = 6.0e-3 * math.exp(-((vpp - 2.9) / 0.15) ** 2)
    return {0: 0.02 + 0.01j, 1: 4.0e-3 * np.exp(0.3j), -1: minus * np.exp(-0.8j), 2: 4.0e-4 * np.exp(1.1j)}


def harmonic_phasor(components, phase_deg) -> np.ndarray:
    phi = np.deg2rad(np.asarray(phase_deg, dtype=float))
    return sum(c * np.exp(1j * m * phi) for m, c in components.items())


def full_scan_params(**overrides):
    """完整相图模式、5 kHz 单频、15° 整周网格、±10° 连续细扫的合成参数。"""
    return fast_params(**dict(main_field_mode="fixed", demod_idx=0, frequencies_hz=[5000.0], full_phase_scan=True,
                              fine_phase_scan=True, detail_span_deg=10, phase_grid_step_deg=15.0,
                              amplitudes_vpp=list(FULL_AMPLITUDES_VPP)) | overrides)


def write_full_scan_run(run_dir: Path, params, components=full_scan_components) -> Path:
    """手工构造完整相图模式的已结束运行：整周帧、回采首点与（可选）连续细扫帧都按合成相图无噪声写入。

    细扫中心取整周网格周期中心差分模最大处（与采集侧 detail_center 同一规则）。
    """
    (run_dir / "raw").mkdir(parents=True)
    rate = float(params.demod_rate_sa_s)
    t = np.arange(100) / rate
    grid = list(params.phase_grid_deg)

    def write(label, frequency, vpp, phase, z, **extra):
        metadata = dict(rate_sa_s=rate, time_source="module_timestamp", source_mode=acquisition.SOURCE_SINE,
                        lockin=dict(phase_deg=0.0, order=params.demod_order, time_constant_s=params.demod_tc_s,
                                    stream_rate_sa_s=rate, oscillator_hz=frequency),
                        frequency_hz=frequency, vpp=vpp, command_deg=phase % 360, **extra)
        run_format.write_frame(run_dir, label, "xy", metadata, time_s=t,
                               x_v=np.full(t.size, z.real), y_v=np.full(t.size, z.imag))

    for fi, frequency in enumerate(params.frequencies_hz):
        for ai, vpp in enumerate(params.amplitude_grid(frequency)):
            model = components(vpp)
            samples = harmonic_phasor(model, grid)
            for pi, (phase, z) in enumerate(zip(grid, samples)):
                write(f"mx_sine_full_{fi:02d}_{ai:02d}_{pi:02d}", frequency, vpp, phase, z)
            write(f"mx_sine_scan_repeat_{fi:02d}_{ai:02d}", frequency, vpp, 0.0, samples[0] + 1.0e-4)
            if params.fine_phase_scan:
                center = analysis_steps.detail_center(grid, samples)
                for pi, offset in enumerate(params.detail_offsets_deg):
                    write(f"mx_sine_detail_{fi:02d}_{ai:02d}_{pi:02d}", frequency, vpp, center + offset,
                          harmonic_phasor(model, center + offset), offset_deg=offset)
    config = run_format.initial_metadata(params) | {
        "completion_status": "completed", "schema_version": params.schema_version,
        "parameters": params.to_external()}
    (run_dir / "experiment_config.yaml").write_text(yaml.safe_dump(config, allow_unicode=True), encoding="utf-8")
    return run_dir


def expected_grid_slope(components, grid_deg):
    """周期中心差分的闭式解：(Z(φ+Δ) − Z(φ−Δ))/(2Δ) = Σ_m i·c_m·sin(mΔ)/Δ·e^{imφ}。"""
    step = np.deg2rad(grid_deg[1] - grid_deg[0])
    phi = np.deg2rad(np.asarray(grid_deg, dtype=float))
    slope = np.abs(sum(1j * c * np.sin(m * step) / step * np.exp(1j * m * phi) for m, c in components.items()))
    return float(slope.max()), float(grid_deg[int(slope.argmax())])


def expected_local_slope(components, center_deg, offsets_deg, half_deg=2.0):
    """对称窗口复线性拟合的闭式解：slope = Σ_m i·c_m·e^{imφ}·Σx·sin(mx)/Σx²，取完整窗口上的最大模。"""
    offsets = np.asarray(offsets_deg, dtype=float)
    step = offsets[1] - offsets[0]
    x = np.deg2rad(np.arange(-half_deg, half_deg + step / 2, step))
    candidates = [i for i, value in enumerate(offsets)
                  if value - offsets[0] >= half_deg - 1e-9 and offsets[-1] - value >= half_deg - 1e-9]
    slopes = [abs(sum(1j * c * np.exp(1j * m * np.deg2rad(center_deg + offsets[i]))
                      * np.sum(x * np.sin(m * x)) / np.sum(x * x) for m, c in components.items()))
              for i in candidates]
    best = int(np.argmax(slopes))
    return slopes[best], float(offsets[candidates[best]]), best in (0, len(candidates) - 1)


def test_phase_decomposition_recovers_ellipse_geometry():
    """纯 ±1 阶椭圆：三分量、平衡度、轴比、长轴方向、相对相位与有向面积都有闭式值。"""
    grid = [15.0 * index for index in range(24)]
    plus, minus, offset = 3.0e-3 * np.exp(0.4j), 2.0e-3 * np.exp(-0.9j), 0.02 + 0.005j
    components = {0: offset, 1: plus, -1: minus}
    row = analysis_steps.phase_decomposition(grid, harmonic_phasor(components, grid))
    assert (row["c0_v"], row["c_plus1_v"], row["c_minus1_v"]) == pytest.approx((abs(offset), 3.0e-3, 2.0e-3))
    assert row["balanced_v"] == pytest.approx(4.0e-3) and row["eta"] == pytest.approx(2 / 3)
    assert row["axis_ratio"] == pytest.approx(1 / 5)
    assert row["major_axis_deg"] == pytest.approx(math.degrees((0.4 - 0.9) / 2) % 180)
    assert row["relative_phase_deg"] == pytest.approx(math.degrees(1.3))
    assert row["higher_rms_v"] == pytest.approx(0.0, abs=1e-12)
    assert row["signed_area_v2"] == pytest.approx(12 * math.sin(math.radians(15)) * (9e-6 - 4e-6))
    assert row["kmax_v_per_rad"] == pytest.approx(expected_grid_slope(components, grid)[0])
    # 零响应：比值、方向与峰位都退化，写 None，不给伪值。
    flat = analysis_steps.phase_decomposition(grid, np.full(24, 0.02 + 0.01j))
    assert flat["kmax_v_per_rad"] == 0.0
    assert all(flat[key] is None for key in ("kmax_command_deg", "eta", "axis_ratio", "major_axis_deg",
                                             "relative_phase_deg"))
    with pytest.raises(ValueError):
        analysis_steps.phase_decomposition(grid[:5], np.ones(5))


def test_local_slope_window_fit_and_edge_flag():
    """±2° 复线性拟合取完整窗口上的最大模；峰在可选范围外时停在首末候选并标记边界。"""
    offsets = np.arange(-10.0, 10.25, 0.5)
    for peak, edge in ((3.0, False), (9.5, True), (-9.5, True)):
        z = 0.02 + (1 + 2j) * 1e-3 * np.tanh(np.deg2rad(offsets - peak) * 10)
        row = analysis_steps.local_slope(100.0, offsets, z)
        assert row["local_offset_deg"] == np.clip(peak, -8.0, 8.0)
        assert row["local_at_edge"] is edge
        assert row["local_command_deg"] == pytest.approx((100.0 + row["local_offset_deg"]) % 360)
    # 线性响应：斜率与残差都有精确值。
    linear = 0.02 + (3 - 4j) * 1e-3 * np.deg2rad(offsets)
    row = analysis_steps.local_slope(0.0, offsets, linear)
    assert row["local_slope_v_per_rad"] == pytest.approx(5e-3)
    assert row["local_fit_rms_v"] == pytest.approx(0.0, abs=1e-12)
    with pytest.raises(ValueError):
        analysis_steps.local_slope(0.0, [-1.0, 0.0, 1.0], np.ones(3))


def test_full_scan_amplitude_table_and_readout(tmp_path):
    """完整模式 B01 写逐幅度表：数值与闭式解一致，表进入 summary.json 与分析状态，读回声明全部可用。"""
    from lab_workflows.agent_readout import evaluate_metrics, extract_table

    from .definition import DEFINITION

    params = full_scan_params()
    run = write_full_scan_run(tmp_path / "full_run", params)
    analysis.analyze(run)
    payload = json.loads((run / "results" / run_format.SUMMARY).read_text(encoding="utf-8"))
    state = json.loads((run / "analysis_state.json").read_text(encoding="utf-8"))["summary"]
    # 原有键与结论文案保持不变，只新增表。
    assert payload["analysis_version"] == analysis_steps.ANALYSIS_VERSION
    assert payload["conclusion"] == "逐幅度整周帧核验通过，不推断最优幅度。"
    assert payload["quality_passed"] and payload["diagram_count"] == 3 and "optimum_fit" not in payload
    table = payload[run_format.AMPLITUDE_TABLE]
    assert state[run_format.AMPLITUDE_TABLE] == table
    assert [list(row) for row in table] == [[key for key, _ in run_format.AMPLITUDE_COLUMNS]] * 3
    grid = list(params.phase_grid_deg)
    for row, diagram in zip(table, payload["diagrams"], strict=True):
        model = full_scan_components(row["vpp"])
        assert (row["frequency_hz"], row["vpp"]) == (diagram["frequency_hz"], diagram["vpp"])
        assert (row["c0_v"], row["c_plus1_v"], row["c_minus1_v"], row["higher_rms_v"]) == pytest.approx(
            (abs(model[0]), abs(model[1]), abs(model[-1]), abs(model[2])), rel=1e-9)
        low, high = sorted((abs(model[1]), abs(model[-1])))
        assert (row["balanced_v"], row["eta"]) == pytest.approx((2 * low, low / high), rel=1e-9)
        kmax, kmax_deg = expected_grid_slope(model, grid)
        assert row["kmax_v_per_rad"] == pytest.approx(kmax, rel=1e-9)
        assert row["kmax_command_deg"] == kmax_deg == diagram["detail_center_deg"]
        slope, offset, edge = expected_local_slope(model, kmax_deg, params.detail_offsets_deg)
        assert row["local_slope_v_per_rad"] == pytest.approx(slope, rel=1e-6)
        assert (row["local_offset_deg"], row["local_at_edge"]) == (offset, edge)
        assert row["local_command_deg"] == pytest.approx((kmax_deg + offset) % 360)
        assert row["local_fit_rms_v"] < 1e-5
        assert row["first_point_drift_v"] == pytest.approx(1e-4, rel=1e-6)
        samples = harmonic_phasor(model, grid)
        diameter = np.max(np.abs(samples[:, None] - samples[None, :]))
        assert row["closure_pct"] == pytest.approx(100 * 1e-4 / diameter, rel=1e-6)
    # 读回声明在分析状态与 summary.json 上都全部可用；斜率与平衡分量的峰都在 c₋₁ 峰所在的 2.9 Vpp。
    for summary in (payload, state):
        items = {item["name"]: item for item in evaluate_metrics(DEFINITION.readout, summary)}
        assert {item["status"] for item in items.values()} == {"ok"}
        assert items["max_grid_slope"]["at"]["vpp"] == items["max_balanced"]["at"]["vpp"] == 2.9
        assert items["max_grid_slope"]["value"] == max(row["kmax_v_per_rad"] for row in table)
        assert items["max_local_slope"]["at"]["local_command_deg"] == pytest.approx(
            max(table, key=lambda row: row["local_slope_v_per_rad"])["local_command_deg"])
    extracted = extract_table(state, "amplitudes", readout=DEFINITION.readout)
    assert extracted["total"] == 3 and extracted["units"]["kmax_v_per_rad"] == "V/rad"
    assert extracted["units"]["eta"] == "1" and None not in extracted["rows"][1]


def test_full_scan_table_without_fine_scan_and_legacy_summary(tmp_path):
    """未开细扫时 local_* 列为 null；v1 分析过的旧运行仍按原状态读取，重跑 B01 后才有表。"""
    from lab_workflows.agent_readout import evaluate_metrics

    from .definition import DEFINITION

    run = write_full_scan_run(tmp_path / "coarse_run", full_scan_params(fine_phase_scan=False))
    analysis.analyze(run)
    results = run / "results" / run_format.SUMMARY
    payload = json.loads(results.read_text(encoding="utf-8"))
    table = payload[run_format.AMPLITUDE_TABLE]
    assert all(row[key] is None for row in table for key in
               ("local_slope_v_per_rad", "local_command_deg", "local_offset_deg", "local_fit_rms_v", "local_at_edge"))
    items = {item["name"]: item["status"] for item in evaluate_metrics(DEFINITION.readout, payload)}
    assert items.pop("max_local_slope") == "unavailable" and set(items.values()) == {"ok"}

    # 模拟 v1 分析留下的状态：summary.json 与分析状态都没有逐幅度表，文件签名与状态一致。
    legacy = {key: payload[key] for key in ("experiment_id", "full_phase_scan", "result_status", "quality_passed",
                                            "diagram_count", "conclusion", "fine_phase_scan")}
    legacy["analysis_version"] = "mx-sine-control-field-optimization-v1"
    results.write_text(json.dumps(dict(legacy, diagrams=payload["diagrams"], grid_deg=payload["grid_deg"]),
                                  ensure_ascii=False), encoding="utf-8")
    state_path = run / "analysis_state.json"
    state = json.loads(state_path.read_text(encoding="utf-8"))
    state["steps"]["B01"]["files"][run_format.SUMMARY] = analysis_steps.signature(results)
    state["summary"] = dict(legacy, status="completed")
    state_path.write_text(json.dumps(state, ensure_ascii=False), encoding="utf-8")
    snapshot = analysis.AnalysisWorkflow(run).snapshot()
    assert snapshot["steps"]["B01"]["status"] == "completed"
    assert snapshot["summary"]["analysis_version"].endswith("-v1")
    identity = {"experiment_id": run_format.EXPERIMENT_ID, "run_id": run.name, "revision": snapshot["revision"]}
    legacy_items = evaluate_metrics(DEFINITION.readout, snapshot["summary"], run=identity)
    assert {item["status"] for item in legacy_items} == {"outdated"}
    reason = legacy_items[0]["reason"]
    assert "-v1 与当前 " + analysis_steps.ANALYSIS_VERSION in reason and "amplitudes" in reason
    assert f"analyze {run_format.EXPERIMENT_ID} {run.name} --revision {snapshot['revision']} --steps B01" in reason
    analysis.analyze(run)
    rerun = json.loads(results.read_text(encoding="utf-8"))
    assert rerun["analysis_version"] == analysis_steps.ANALYSIS_VERSION
    assert rerun[run_format.AMPLITUDE_TABLE] == table


def fake_main():
    """子进程入口：按环境变量装配假仪器，再跑完整采集（或分步会话）。"""
    root = Path(os.environ["MX_SINE_TEST_ROOT"])
    payload = json.loads(os.environ["LAB_TYPED_PARAMETERS"])
    session_id = payload.pop("session_id", None)
    params = MxSineControlFieldOptimizationParams.from_external(payload)
    with pytest.MonkeyPatch.context() as mp:
        install_rig(root, mp, params)
        if os.environ.get("MX_SINE_TEST_SESSION") == "1":
            from lab_workflows.staged_workflow import serve_workflow
            serve_workflow(Workflow(params, project_root=root, session_id=session_id), sys.stdin)
        else:
            workflow.run(params, project_root=root)


if __name__ == "__main__":
    fake_main()
