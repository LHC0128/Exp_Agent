"""Mx 实验共用的 MFLI MF-MOD 载波会话：写入、全量节点回读、PM 边带控制与安全收尾。

标准 Mx 与正弦控制场寻优共用同一条载波链路：MF-MOD 的载波由 Signal Output 1 输出，
原子读出用 Demod 4 / Osc 4。两个实验只在振荡器索引、是否启用相干边带 PM、PM 深度与
载波频率的设置方式上不同，因此由构造参数给定：

- carrier_osc_idx / sideband_osc_idxs / readout_osc_idx：载波、上下边带与读出振荡器索引；
- pm_supported / pm_depth_rad：是否支持 MF-MOD 相干边带 PM 与 2° 峰值调相深度；
- frequency_hz：载波初始频率，set_rf_frequency 逐频点改写载波与读出振荡器；
- verify_error：回读不符时的错误信息前缀，保留两个实验各自的原错误信息。

会话状态保存在 ctx.carrier，配置快照写到 ctx.state["carrier"]；本模块不决定采集时序，
也不导入任何具体实验包。
"""
from __future__ import annotations

import math
from typing import Any

from ...common import load_safety_limits, validate_safety_limit
from ...experiment_runtime import check_cancelled
from ...steps.coil_drive_chain import SafetyAbort
from . import prep
from .rf_phase import mfli_sigout_safety_key, select_mfli_output_range

# 载波指令相位回读判据（度）：设备按 1e-6 分辨率写，超过该差别即视为设定未生效。
CARRIER_PHASE_TOLERANCE_DEG = 0.02


def _sigout(device_id: str, node: str) -> str:
    return f"/{device_id}/sigouts/0/{node}"


def _mod(device_id: str, node: str) -> str:
    return f"/{device_id}/mods/0/{node}"


class MfModCarrier:
    """控制 MFLI Signal Output 1 与 MF-MOD 调制器，并作全量节点回读验证。"""

    def __init__(self, ctx, *, carrier_osc_idx: int, sideband_osc_idxs: tuple[int, ...],
                 readout_osc_idx: int, pm_supported: bool, pm_depth_rad: float,
                 frequency_hz: float, verify_error: str):
        self.ctx = ctx
        self.device = ctx.devices["hf2"]
        self.device_id = self.device.device_id
        self.carrier_osc_idx = int(carrier_osc_idx)
        self.sideband_osc_idxs = tuple(int(index) for index in sideband_osc_idxs)
        if self.sideband_osc_idxs and len(self.sideband_osc_idxs) != 2:
            raise ValueError("边带振荡器必须恰好两个")
        self.readout_osc_idx = int(readout_osc_idx)
        self.pm_supported = bool(pm_supported)
        self.pm_depth_rad = float(pm_depth_rad)
        self.frequency_hz = float(frequency_hz)
        self.verify_error = str(verify_error)

    # ---- 节点路径、会话与安全 ----------

    def _sigout_path(self, node: str) -> str:
        return _sigout(self.device_id, node)

    def _mod_path(self, node: str) -> str:
        return _mod(self.device_id, node)

    def _osc_path(self, index: int) -> str:
        return f"{self.device.osc_path(index)}/freq"

    def _session(self) -> dict:
        return self.ctx.carrier or {}

    def _safety(self) -> str:
        """按 Signal Output 1 安全限值校验零、偏置与当前包络（含边带开启时的峰值），返回限值键名。"""
        check_cancelled()
        p = self.ctx.params
        limits = load_safety_limits(self.ctx.root)
        key = mfli_sigout_safety_key(self.ctx.mapping)
        pm_enabled = bool(self._session().get("pm_enabled"))
        for value in (0.0, float(p.y_bias_v), *p.y_output_envelope(pm_enabled=pm_enabled)):
            validate_safety_limit(key, value, limits)
        return key

    def _sync_state(self) -> None:
        """把 PM 边带开关与当前调相频率同步进运行配置快照。"""
        session = self._session()
        state = self.ctx.state.setdefault("carrier", {})
        state.update(pm_sidebands_enabled=bool(session.get("pm_enabled")),
                     pm_frequency_hz=float(session.get("fm_hz", 0.0)) if session.get("pm_enabled") else None)

    # ---- 回读与写入 ----------

    def verify(self, *, output: bool) -> dict:
        """回读载波、外时钟、量程、偏置与读出参考，并与当前载波/PM 状态逐项比对。"""
        p = self.ctx.params
        device = self.device
        device.sync()
        got = dict(
            extclk=bool(device.get_extclk()),
            output=bool(device.get_int(self._sigout_path("on"))),
            range_v=float(device.get_double(self._sigout_path("range"))),
            offset_v=float(device.get_double(self._sigout_path("offset"))),
            add_enabled=bool(device.get_int(self._sigout_path("add"))),
            mod_enable=bool(device.get_int(self._mod_path("enable"))),
            mode=int(device.get_int(self._mod_path("mode"))),
            freqdevenable=int(device.get_int(self._mod_path("freqdevenable"))),
            mod_output=int(device.get_int(self._mod_path("output"))),
            carrier_enable=bool(device.get_int(self._mod_path("carrier/enable"))),
            carrier_osc=int(device.get_int(self._mod_path("carrier/oscselect"))),
            carrier_hz=float(device.get_double(self._osc_path(self.carrier_osc_idx))),
            carrier_vpk=float(device.get_double(self._mod_path("carrier/amplitude"))),
            command_deg=float(device.get_double(self._mod_path("carrier/phaseshift"))),
            mod_index_rad=float(device.get_double(self._mod_path("index"))),
            sideband0_enable=bool(device.get_int(self._mod_path("sidebands/0/enable"))),
            sideband1_enable=bool(device.get_int(self._mod_path("sidebands/1/enable"))),
        )
        if self.pm_supported:
            got["sideband0_osc"] = int(device.get_int(self._mod_path("sidebands/0/oscselect")))
            got["sideband1_osc"] = int(device.get_int(self._mod_path("sidebands/1/oscselect")))
            got["sideband0_hz"] = float(device.get_double(self._osc_path(self.sideband_osc_idxs[0])))
            got["sideband1_hz"] = float(device.get_double(self._osc_path(self.sideband_osc_idxs[1])))
        got["readout_osc_hz"] = float(device.get_double(self._osc_path(self.readout_osc_idx)))
        session = self._session()
        pm_enabled = bool(session.get("pm_enabled"))
        expected_hz = float(session.get("frequency_hz", self.frequency_hz))
        expected_deg = 0.0 if self.ctx.carrier is None else float(session.get("command_deg", 0.0))
        valid = (
            got["extclk"]
            and got["output"] is output
            and not got["add_enabled"]
            and got["range_v"] >= max(abs(value) for value in p.y_output_envelope(pm_enabled=pm_enabled)) - 1e-9
            and math.isclose(got["offset_v"], p.y_bias_v, abs_tol=1e-4)
            and got["mod_enable"]
            and got["mode"] == 1
            and got["freqdevenable"] == 0
            and got["mod_output"] == 1
            and got["carrier_enable"]
            and got["carrier_osc"] == self.carrier_osc_idx
            and math.isclose(got["carrier_hz"], expected_hz, rel_tol=1e-6)
            and math.isclose(got["carrier_vpk"], p.y_carrier_vpk, abs_tol=1e-5)
            and prep.phase_drift_deg(got["command_deg"], expected_deg) <= CARRIER_PHASE_TOLERANCE_DEG
            and got["sideband0_enable"] is pm_enabled
            and got["sideband1_enable"] is pm_enabled
        )
        if self.pm_supported:
            valid = (valid
                     and got["sideband0_osc"] == self.sideband_osc_idxs[0]
                     and got["sideband1_osc"] == self.sideband_osc_idxs[1]
                     and math.isclose(got["mod_index_rad"], self.pm_depth_rad, abs_tol=1e-4))
        else:
            valid = valid and math.isclose(got["mod_index_rad"], 0.0, abs_tol=1e-6)
        if pm_enabled:
            fm_hz = float(session.get("fm_hz", 0.0))
            valid = (valid and math.isclose(got["sideband0_hz"], fm_hz, abs_tol=1e-3)
                     and math.isclose(got["sideband1_hz"], fm_hz, abs_tol=1e-3))
        if not valid:
            raise SafetyAbort(f"{self.verify_error}：{got}")
        return got

    def begin(self, *, frequency_hz: float | None = None,
              initial_pm_frequency_hz: float | None = None) -> dict:
        """写 Out1 与 MF-MOD 载波节点（不启用 PM 边带），回读确认后返回载波会话状态。"""
        p = self.ctx.params
        device = self.device
        frequency = float(self.frequency_hz if frequency_hz is None else frequency_hz)
        safety_key = self._safety()
        if int(device.get_int(self._sigout_path("add"))) != 0:
            raise SafetyAbort("MFLI Signal Output 1 开启了外部 Add 叠加，无法确保总电压安全")
        device.set_int(self._sigout_path("on"), 0)
        device.set_int(self._mod_path("enable"), 0)
        device.set_double(self._sigout_path("range"), select_mfli_output_range(p))
        device.set_double(self._sigout_path("offset"), float(p.y_bias_v))
        device.set_int(self._mod_path("mode"), 1)
        device.set_int(self._mod_path("freqdevenable"), 0)
        device.set_int(self._mod_path("carrier/oscselect"), self.carrier_osc_idx)
        if self.pm_supported:
            device.set_int(self._mod_path("sidebands/0/oscselect"), self.sideband_osc_idxs[0])
            device.set_int(self._mod_path("sidebands/1/oscselect"), self.sideband_osc_idxs[1])
        device.set_double(self._osc_path(self.carrier_osc_idx), frequency)
        initial_fm = float(self.frequency_hz if initial_pm_frequency_hz is None else initial_pm_frequency_hz)
        if self.pm_supported:
            for index in self.sideband_osc_idxs:
                device.set_double(self._osc_path(index), initial_fm)
        device.set_double(self._osc_path(self.readout_osc_idx), frequency)
        device.set_double(self._mod_path("index"), self.pm_depth_rad if self.pm_supported else 0.0)
        device.set_double(self._mod_path("carrier/amplitude"), float(p.y_carrier_vpk))
        device.set_double(self._mod_path("carrier/phaseshift"), 0.0)
        device.set_int(self._mod_path("carrier/enable"), 1)
        device.set_int(self._mod_path("sidebands/0/enable"), 0)
        device.set_int(self._mod_path("sidebands/1/enable"), 0)
        device.set_int(self._mod_path("output"), 1)
        device.set_int(self._mod_path("enable"), 1)
        device.set_int(self._sigout_path("on"), 1)
        session: dict[str, Any] = dict(command_deg=0.0, safety_key=safety_key, frequency_hz=frequency,
                       carrier_osc_idx=self.carrier_osc_idx, readout_osc_idx=self.readout_osc_idx,
                       pm_enabled=False)
        if self.pm_supported:
            session.update(sideband_osc_idxs=self.sideband_osc_idxs, fm_hz=initial_fm)
        self.ctx.carrier = session
        state = dict(self.ctx.state.get("carrier") or {})
        state.update(session)
        state.update(frequency_hz=frequency, vpp=p.y_rf_vpp, vpk=p.y_carrier_vpk,
                     bias_v=p.y_bias_v, pm_sidebands_enabled=False, readback=self.verify(output=True))
        self.ctx.state["carrier"] = state
        return self.ctx.carrier

    def set_phase(self, phase_deg: float) -> float:
        """输出开启状态下连续改写 MF-MOD 载波相移并回读确认。"""
        if self.ctx.carrier is None:
            raise SafetyAbort("缺少本轮已准备的载波会话；请从 A02 开始整链执行")
        self._safety()
        command = float(phase_deg) % 360.0
        self.device.set_double(self._mod_path("carrier/phaseshift"), command)
        self.ctx.carrier["command_deg"] = command
        self.verify(output=True)
        return command

    def begin_pm(self, *, pm_frequency_hz: float) -> dict:
        """保持载波与相移不变，使能 2° 峰值相干边带 PM 并回读；先按含边带包络校验限值。"""
        if self.ctx.carrier is None:
            raise SafetyAbort("缺少本轮已准备的载波会话；请从 A02 开始整链执行")
        if not self.pm_supported:
            raise ValueError("本实验的载波不支持 PM 边带")
        self.ctx.carrier.update(pm_enabled=True, fm_hz=float(pm_frequency_hz))
        self._safety()
        for index in self.sideband_osc_idxs:
            self.device.set_double(self._osc_path(index), self.ctx.carrier["fm_hz"])
        self.device.set_double(self._mod_path("index"), self.pm_depth_rad)
        self.device.set_int(self._mod_path("sidebands/0/enable"), 1)
        self.device.set_int(self._mod_path("sidebands/1/enable"), 1)
        got = self.verify(output=True)
        self._sync_state()
        return got

    def set_pm_frequency(self, frequency_hz: float) -> dict:
        """切换上下边带振荡器频率并回读，载波频率与相移保持不变。"""
        if self.ctx.carrier is None or not self.ctx.carrier.get("pm_enabled"):
            raise SafetyAbort("缺少本轮已开启的 PM 边带会话；请从 A05 开始整链执行")
        value = float(frequency_hz)
        if not math.isfinite(value) or value <= 0:
            raise SafetyAbort(f"调相频率无效：{frequency_hz!r}")
        if not self.pm_supported:
            raise ValueError("本实验的载波不支持 PM 边带")
        self._safety()
        self.ctx.carrier["fm_hz"] = value
        for index in self.sideband_osc_idxs:
            self.device.set_double(self._osc_path(index), value)
        got = self.verify(output=True)
        self._sync_state()
        return got

    def stop_pm(self) -> dict:
        """关闭上下边带回到无调制连续载波，载波幅值与相移保持不变。"""
        if self.ctx.carrier is None:
            raise SafetyAbort("缺少本轮已准备的载波会话；请从 A02 开始整链执行")
        if not self.pm_supported:
            raise ValueError("本实验的载波不支持 PM 边带")
        self.ctx.carrier["pm_enabled"] = False
        self._safety()
        self.device.set_int(self._mod_path("sidebands/0/enable"), 0)
        self.device.set_int(self._mod_path("sidebands/1/enable"), 0)
        got = self.verify(output=True)
        self._sync_state()
        return got

    def set_rf_frequency(self, frequency_hz: float) -> dict:
        """逐频点切换：载波振荡器与读出振荡器一起改到该频率，相移与幅度保持不变。"""
        if self.ctx.carrier is None:
            raise SafetyAbort("缺少本轮已准备的载波会话；请从 A02 开始整链执行")
        value = float(frequency_hz)
        if not math.isfinite(value) or value <= 0:
            raise SafetyAbort(f"载波频率无效：{frequency_hz!r}")
        self._safety()
        for index in (self.carrier_osc_idx, self.readout_osc_idx):
            self.device.set_double(self._osc_path(index), value)
        self.ctx.carrier["frequency_hz"] = value
        got = self.verify(output=True)
        self.ctx.state["carrier"] = dict(self.ctx.state.get("carrier") or {}, frequency_hz=value, readback=got)
        return got

    def shutdown(self) -> None:
        """安全关闭并清零 MFLI Signal Output 1 与 MF-MOD，全部节点逐项回读验证。"""
        shutdown(self.ctx)


def shutdown(ctx) -> None:
    """安全关闭并清零 MFLI Signal Output 1 与 MF-MOD，全部节点逐项回读验证。"""
    lockin = ctx.devices["hf2"]
    dev = lockin.device_id
    safety_key = mfli_sigout_safety_key(ctx.mapping)
    record: dict[str, Any] = {"channel": 0}
    ctx.state.setdefault("shutdown_readbacks", {})[safety_key] = record
    errors = []
    try:
        lockin.set_int(_sigout(dev, "on"), 0)
        lockin.sync()
        if int(lockin.get_int(_sigout(dev, "on"))) != 0:
            raise SafetyAbort("MFLI Out1 未回读为 OFF，禁止归零")
        lockin.set_int(_mod(dev, "sidebands/0/enable"), 0)
        lockin.set_int(_mod(dev, "sidebands/1/enable"), 0)
        lockin.set_double(_mod(dev, "carrier/amplitude"), 0.0)
        lockin.set_int(_mod(dev, "output"), 0)
        lockin.set_int(_mod(dev, "enable"), 0)
        validate_safety_limit(safety_key, 0.0, load_safety_limits(ctx.root))
        lockin.set_double(_sigout(dev, "offset"), 0.0)
        record["offset_commanded_v"] = 0.0
    except Exception as exc:
        errors.append(f"Y 射频收尾命令: {exc}")
    finally:
        for path, value in ((_sigout(dev, "on"), 0), (_mod(dev, "enable"), 0)):
            try:
                lockin.set_int(path, value)
            except Exception as exc:
                errors.append(f"最终关闭 {path}: {exc}")
        try:
            lockin.sync()
        except Exception as exc:
            errors.append(f"MFLI sync 异常: {exc}")
    checks = {
        "output": (lambda: int(lockin.get_int(_sigout(dev, "on"))) == 1, lambda value: value is False),
        "mod_enable": (lambda: int(lockin.get_int(_mod(dev, "enable"))), lambda value: value == 0),
        "mod_output": (lambda: int(lockin.get_int(_mod(dev, "output"))), lambda value: value == 0),
        "sideband0_enable": (lambda: int(lockin.get_int(_mod(dev, "sidebands/0/enable"))), lambda value: value == 0),
        "sideband1_enable": (lambda: int(lockin.get_int(_mod(dev, "sidebands/1/enable"))), lambda value: value == 0),
        "offset_v": (lambda: float(lockin.get_double(_sigout(dev, "offset"))),
                     lambda value: math.isclose(value, 0.0, abs_tol=1e-4)),
        "carrier_amplitude_vpk": (lambda: float(lockin.get_double(_mod(dev, "carrier/amplitude"))),
                                  lambda value: math.isclose(value, 0.0, abs_tol=1e-5)),
    }
    for field, (query, expected) in checks.items():
        try:
            value = record[field] = query()
            if not expected(value):
                errors.append(f"{field} 回读不符: {value!r}")
        except Exception as exc:
            errors.append(f"{field} 回读异常: {exc}")
    if errors:
        record["errors"] = errors
        ctx.outputs["Y 射频"] = "回读为 ON，需现场检查" if record.get("output") is True else "收尾未确认，需现场检查"
        raise SafetyAbort(f"{safety_key} 收尾未通过: {'；'.join(errors)}")
    ctx.outputs["Y 射频"] = "OFF，MFLI Out1 偏置与载波幅值已归零"
