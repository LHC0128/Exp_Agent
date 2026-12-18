"""双构型回归专用基础版假仪器；只注入硬件接口、等待与采样。"""
from __future__ import annotations

import math
import shutil
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

from ...steps import RoutedSignalGenerator, SignalGeneratorRoute
from ...common import load_mapping
from ..z_chain_common.drive_fixtures import tag_resources, y_on_dg_file, y_on_lockin_file
from ..z_chain_common.keys import LOCKIN_KEY, RF_KEY, SOURCE_KEY, TEMP_SWITCH_KEY, X_KEY
from . import acquisition, preparation

ROOT = Path(__file__).resolve().parents[3]


class FakeGenerator:
    """保留真实驱动的读写分离；setup_dc 只写 DC 电平与波形，不改变输出开关。"""

    def __init__(self, events, name):
        self.events, self.name = events, name
        self.channels = {channel: dict(output=False, shape="DC", frequency=5000.0, amplitude=0.05,
                                       offset=0.0, dc_level=0.0, output_load="INF", voltage_unit="VPP",
                                       burst_state=False, mod_state=False, sync_state=False,
                                       square_dcycle=50.0, burst_phase=0.0, sine_phase=0.0)
                         for channel in (1, 2)}
        # 温控恢复失败注入：正整数表示后续恢复次数，None 表示不注入。
        self.restore_failures: int | None = None

    # ---- 开关与波形 ----
    def set_output(self, value, *, channel):
        self.events.append((self.name, channel, "set_output", bool(value)))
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
        if self.name == "temp" and value == 5.0 and self.restore_failures:
            self.restore_failures -= 1
            raise IOError("注入温控恢复失败")
        self.channels[channel].update(shape="DC", dc_level=float(value), offset=float(value))

    def setup_square(self, *, freq, amplitude, offset, dcycle, phase, channel):
        self.events.append((self.name, channel, "setup_square"))
        self.channels[channel].update(shape="SQUare", frequency=float(freq), amplitude=float(amplitude),
                                      offset=float(offset), square_dcycle=float(dcycle))

    def setup_sine(self, freq, amplitude, *, offset, phase, channel):
        """正弦写入：真机 setup_sine 一键配波形并打开输出，这里按同一约定回读。"""
        self.events.append((self.name, channel, "setup_sine"))
        self.channels[channel].update(shape="SINusoid", frequency=float(freq), amplitude=float(amplitude),
                                      offset=float(offset), sine_phase=float(phase), phase_adjust=float(phase),
                                      output=True)

    def set_phase_adjust(self, value, *, channel):
        self.channels[channel]["phase_adjust"] = float(value)

    def get_phase_adjust(self, *, channel):
        return self.channels[channel].get("phase_adjust", 0.0)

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
        self.events.append((self.name, "connect"))

    def disconnect(self):
        self.events.append((self.name, "disconnect"))


class FakeGS200:
    """GS200 电流源：记录运行前状态，供收尾恢复核对。"""

    def __init__(self):
        self.state = dict(source_function="CURR", current=-0.001, output=True,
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


class FakeLockin:
    """单解调基础版，载波相位通过 demods/1/phaseshift 读写。"""

    model = "MFLI"
    device_id = "dev30661"
    acquisition_mode = "daq"

    def __init__(self, events, device_id=None):
        if device_id is not None:  # 与映射里读出锁相的 LabOne ID 一致，驱动层按型号 + ID 复用
            self.device_id = device_id
        self.events = events
        self.connected = True
        # 写入流水：用于断言哪些节点被写过（例如跳过频响时不得写 mods/0/carrier/*）。
        self.writes = []
        self.capabilities = {
            "model": "MFLI",
            "options": [],
            "demodulators": 1,
            "oscillators": 1,
            "voltage_inputs": 1,
            "signal_outputs": 1,
            "aux_outputs": 1,
            "max_frequency_hz": 5e5,
        }
        dev = self.device_id
        self.values = {}
        for index in range(1):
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
            f"/{dev}/sigouts/0/diff": 0,
            f"/{dev}/sigouts/0/imp50": 0,
            f"/{dev}/sigouts/0/range": 1.0,
            f"/{dev}/sigouts/0/amplitudes/1": 0.0,
            f"/{dev}/sigouts/0/enables/1": 0,
            f"/{dev}/sigouts/0/enables/0": 0,
            f"/{dev}/demods/1/phaseshift": 0.0,
        })

    def demod_path(self, index):
        return f"/{self.device_id}/demods/{index}"

    def osc_path(self, index):
        return f"/{self.device_id}/oscs/{index}"

    def sig_in_path(self, index):
        return f"/{self.device_id}/sigins/{index}"

    def sig_out_path(self, index):
        return f"/{self.device_id}/sigouts/{index}"

    def set_double(self, path, value):
        self._live()
        self.writes.append((path, float(value)))
        self.values[path] = float(value)

    def get_double(self, path):
        self._live()
        return self.values[path]

    def set_int(self, path, value):
        self._live()
        self.writes.append((path, int(value)))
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
        return float(self.values[f"/{self.device_id}/demods/1/phaseshift"])


def _prepare_drive_mapping(root: Path, y_on_mfli: bool) -> dict:
    """临时映射：先把 Y 固定在 X 所在 DG 的 CH2；``y_on_mfli`` 为真时再改接读出 MFLI 的 Signal Output 1（现场接线）。"""
    y_on_dg_file(root / "params")
    if y_on_mfli:
        y_on_lockin_file(root / "params")
    return load_mapping(root)


def install_rig(root: Path, monkeypatch, params, *, y_on_mfli=True):
    (root / "params").mkdir(parents=True, exist_ok=True)
    if not (root / "params" / "mapping.yaml").is_file():
        shutil.copytree(ROOT / "params", root / "params", dirs_exist_ok=True)
    events = []
    zgen, xgen, tempgen = (FakeGenerator(events, name) for name in ("z", "x", "temp"))
    mapping = _prepare_drive_mapping(root, y_on_mfli)
    lockin = FakeLockin(events, device_id=mapping[LOCKIN_KEY]["device_id"])
    tag_resources(mapping, ((SOURCE_KEY, zgen), (X_KEY, xgen), (TEMP_SWITCH_KEY, tempgen)))
    gs200 = FakeGS200()
    channels = dict(z=1, trigger=2, x=3, temp=4)
    proxy = RoutedSignalGenerator({index: SignalGeneratorRoute(device, channel, name)
                                   for index, (name, device, channel) in enumerate((
                                       ("z", zgen, 1), ("trigger", zgen, 2), ("x", xgen, 1), ("temp", tempgen, 2)),
                                   1)})
    devices = dict(signals=proxy, channels=channels, hf2=lockin, gs200=gs200)

    def connect(ctx):
        for name, device in (("z", zgen), ("x", xgen), ("temp", tempgen), ("hf2", lockin),
                             ("gs200", gs200)):
            ctx.device_session.connect(name, name, lambda device=device: device)
        ctx.devices.update(devices)

    rnd = np.random.default_rng(20261127)
    dev = lockin.device_id
    rig = SimpleNamespace(root=root, params=params, events=events, z=zgen, x=xgen, temp=tempgen,
                          lockin=lockin, gs=gs200, acquisitions=[], cancel_at=None, fault=None)

    def collect(instr, config, index, rate, **kwargs):
        assert index == params.demod_idx
        assert config.grid_mode == 4 and kwargs["strict_cleanup"]
        assert tempgen.channels[2]["dc_level"] == 0.0, "采集期间应关闭温控"
        ch = zgen.channels[1]
        assert not any(ch[k] for k in ("burst_state", "mod_state", "sync_state"))
        mode = "sine" if ch["output"] else "standard"
        if mode == "sine":
            assert ch["shape"].upper().startswith("SIN")
            assert ch["amplitude"] == pytest.approx(params.z_ctrl_sine_vpp)
            assert ch["frequency"] == pytest.approx(params.y_rf_freq_hz)
        y_entry = mapping[RF_KEY]
        if y_entry["instrument"] == "signal_generator":  # Y 接 DG：载波即该通道的正弦
            ych = xgen.channels[int(y_entry["channel"])]
            assert ych["output"] and ych["shape"].upper().startswith("SIN")
            vpp, command_deg = ych["amplitude"], ych.get("phase_adjust", 0.0)
        else:
            out = f"/{dev}/sigouts/0"
            assert lockin.values[out + "/on"] and lockin.values[out + "/enables/1"]
            vpp, command_deg = lockin.values[out + "/amplitudes/1"] * 2, lockin.command_deg
        rig.acquisitions.append((mode, vpp, gs200.get_current() * 1000, command_deg))
        if rig.cancel_at == len(rig.acquisitions):
            (root / "cancel.flag").touch()
        if rig.fault == "restore":
            tempgen.restore_failures = 99
        if rig.fault in ("restore", "read"):
            raise RuntimeError("注入采集失败")
        cols = config.grid_cols
        t = np.arange(cols) / rate
        theta = math.radians(command_deg + 2.9)
        z = vpp * (np.exp(1j * theta) if mode == "standard" else (1.6 + 1.2j) * np.sin(theta))
        # 加小的静态偏置，避免正弦过零时直流信号被模拟噪声完全淹没。
        z += 0.004 + 0.0005j
        x = z.real + rnd.normal(0, 3e-6, cols)
        y = z.imag + rnd.normal(0, 3e-6, cols)
        snaps = dict(actual_rate=rate, time_source="module_timestamp", acquisition_module="daq", unit="V")
        return [SimpleNamespace(signal_name=f"sample.{key}", values=signal, time=t,
                                record_slices=[(0, cols)], config_snapshot=snaps.copy())
                for key, signal in (("x", x), ("y", y))]

    monkeypatch.setattr(preparation, "_connect_devices", connect)
    monkeypatch.setattr(preparation, "clocks", lambda ctx: {"fake": "EXT"})
    monkeypatch.setattr(preparation, "wait", lambda seconds: events.append(("wait", float(seconds))))
    monkeypatch.setattr(acquisition.daq, "acquire_data", collect)
    monkeypatch.setenv("LAB_CANCEL_FILE", str(root / "cancel.flag"))
    return rig
