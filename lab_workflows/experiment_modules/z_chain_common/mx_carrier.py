"""Y 的 MFLI MF-MOD 相干载波（解调索引 3）：写入、全量节点回读、PM 边带控制与安全收尾的唯一实现。

标准 Mx、两类正弦控制 Mx 与 RF 相位族（``rf_phase.Carrier`` 是本类的旧接口外壳）共用同一条链路：
MF-MOD 载波由 ``Y_magnetic_field`` 当前映射的 MFLI 信号输出给出（``drive.require("mfmod")`` 取设备、
节点前缀与限值键），原子读出用独立的读出振荡器。各实验只在以下方面不同，由构造参数给定：

- carrier_osc_idx / sideband_osc_idxs / readout_osc_idx：载波、上下边带与读出振荡器索引；
- pm_supported / pm_depth_rad：是否支持 MF-MOD 相干边带 PM 与 2° 峰值调相深度；
- frequency_hz：载波初始频率，set_rf_frequency 逐频点改写载波与读出振荡器；
- verify_error：回读不符时的错误信息前缀，保留各实验原错误信息；
- output_range_v：输出量程，缺省按参数包络选最小档；
- range_scaled_offset_tol：偏置回读容差随量程放宽（RF 相位族；10 V 档实测量化偏差 0.125 mV）；
- session_in_ctx / record_state：会话放 ``ctx.carrier``（Mx 工作流每次新建本类）还是实例上，
  以及是否把配置快照写进 ``ctx.state["carrier"]``。

电平写入前按驱动的全部限值键（``Y_magnetic_field`` 与 ``<设备库ID>_signal_output_<n>``）校验。
本模块不决定采集时序，也不导入任何具体实验包。
"""
from __future__ import annotations

import math
from typing import Any

from ...common import load_safety_limits, validate_safety_limit
from ...experiment_runtime import check_cancelled
from ...steps.coil_drive_chain import SafetyAbort
from . import prep
from .drives import y_drive, y_safety_key, y_shutdown

# 载波指令相位回读判据（度）：设备按 1e-6 分辨率写，超过该差别即视为设定未生效。
CARRIER_PHASE_TOLERANCE_DEG = 0.02
MFLI_MAX_SIGOUT_V = 10.0
_MFLI_OUTPUT_RANGES_V = (0.01, 0.1, 1.0, 10.0)


def mfli_output_levels(params) -> tuple[float, ...]:
    """返回 MFLI Signal Output 1 需经限值校验的全部电压点（包含 2° PM 边带包络）。"""
    y_min, y_max = params.y_output_envelope(pm_enabled=True)
    return (0.0, float(params.y_bias_v), y_min, y_max)


def select_mfli_output_range(params) -> float:
    """选择能完整容纳直流偏置与调相边带包络的最小 MFLI Signal Output 1 量程。"""
    peak = max(abs(value) for value in mfli_output_levels(params))
    for option in _MFLI_OUTPUT_RANGES_V:
        if peak <= option + 1e-12:
            return float(option)
    raise ValueError(f"Y 射频与偏置总包络峰值 {peak:g} V 超出 MFLI Signal Output 1 最大 {MFLI_MAX_SIGOUT_V:g} V 量程")


class MfModCarrier:
    """控制 Y 的 MFLI 信号输出与 MF-MOD 调制器，并作全量节点回读验证。"""

    def __init__(self, ctx, *, carrier_osc_idx: int, sideband_osc_idxs: tuple[int, ...],
                 readout_osc_idx: int, pm_supported: bool, pm_depth_rad: float,
                 frequency_hz: float, verify_error: str, output_range_v: float | None = None,
                 range_scaled_offset_tol: bool = False, session_in_ctx: bool = True, record_state: bool = True):
        self.ctx = ctx
        self.drive = y_drive(ctx)
        self.handle = self.drive.require("mfmod")
        if self.handle.device is not ctx.devices["hf2"]:
            raise SafetyAbort("MF-MOD 载波要求 Y 接在读出所用的同一台 MFLI 上")
        self.device = self.handle.device
        self.device_id = self.handle.device_id
        self.carrier_osc_idx = int(carrier_osc_idx)
        self.sideband_osc_idxs = tuple(int(index) for index in sideband_osc_idxs)
        if self.sideband_osc_idxs and len(self.sideband_osc_idxs) != 2:
            raise ValueError("边带振荡器必须恰好两个")
        self.readout_osc_idx = int(readout_osc_idx)
        self.pm_supported = bool(pm_supported)
        self.pm_depth_rad = float(pm_depth_rad)
        self.frequency_hz = float(frequency_hz)
        self.verify_error = str(verify_error)
        self.output_range_v = (select_mfli_output_range(ctx.params) if output_range_v is None
                               else float(output_range_v))
        self.range_scaled_offset_tol = bool(range_scaled_offset_tol)
        self.session_in_ctx = bool(session_in_ctx)
        self.record_state = bool(record_state)
        self._own: dict[str, Any] = {}
        self.last_readback: dict[str, Any] = {}

    # ---- 节点路径、会话与安全 ----------

    def _sigout_path(self, node: str) -> str:
        return f"{self.handle.sigout_path}/{node}"

    def _mod_path(self, node: str) -> str:
        return f"{self.handle.mod_path}/{node}"

    def _osc_path(self, index: int) -> str:
        return f"{self.device.osc_path(index)}/freq"

    def _session(self) -> dict:
        carrier = self.ctx.carrier
        return carrier if isinstance(carrier, dict) else self._own

    def _require_session(self) -> dict:
        session = self._session()
        if not session:
            raise SafetyAbort("缺少本轮已准备的载波会话；请从 A02 开始整链执行")
        return session

    def _safety(self, *, pm_enabled: bool | None = None) -> str:
        """按全部限值键校验零、偏置与当前包络（含边带开启时的峰值），返回端口限值键名。"""
        check_cancelled()
        p = self.ctx.params
        limits = load_safety_limits(self.ctx.root)
        if pm_enabled is None:
            pm_enabled = bool(self._session().get("pm_enabled"))
        for key in self.handle.limit_keys:
            for value in (0.0, float(p.y_bias_v), *p.y_output_envelope(pm_enabled=pm_enabled)):
                validate_safety_limit(key, value, limits)
        return y_safety_key(self.drive)

    def _sync_state(self) -> None:
        """把 PM 边带开关与当前调相频率同步进运行配置快照。"""
        if not self.record_state:
            return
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
            got["fm_hz"] = got["sideband0_hz"]
        got["readout_osc_hz"] = float(device.get_double(self._osc_path(self.readout_osc_idx)))
        session = self._session()
        pm_enabled = bool(session.get("pm_enabled"))
        expected_hz = float(session.get("frequency_hz", self.frequency_hz))
        expected_deg = float(session.get("command_deg", 0.0))
        # MFLI 偏置回读按输出量程量化；10 V 挡位实测偏差可达 0.125 mV（RF 相位族按量程放宽，Mx 保持 0.1 mV）。
        offset_tol = max(1e-4, got["range_v"] * 2e-5) if self.range_scaled_offset_tol else 1e-4
        valid = (
            got["extclk"]
            and got["output"] is output
            and not got["add_enabled"]
            and got["range_v"] >= max(abs(value) for value in p.y_output_envelope(pm_enabled=pm_enabled)) - 1e-9
            and math.isclose(got["offset_v"], p.y_bias_v, abs_tol=offset_tol)
            and got["mod_enable"]
            and got["mode"] == 1
            and got["freqdevenable"] == 0
            and got["mod_output"] == 1
            and got["carrier_enable"]
            and got["carrier_osc"] == self.carrier_osc_idx
            and math.isclose(got["carrier_hz"], expected_hz, rel_tol=1e-6)
            and math.isclose(got["readout_osc_hz"], expected_hz, rel_tol=1e-6)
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
        self.last_readback = got
        return got

    def begin(self, *, frequency_hz: float | None = None,
              initial_pm_frequency_hz: float | None = None) -> dict:
        """写 Out1 与 MF-MOD 载波节点（不启用 PM 边带），回读确认后返回载波会话状态。"""
        p = self.ctx.params
        device = self.device
        frequency = float(self.frequency_hz if frequency_hz is None else frequency_hz)
        safety_key = self._safety(pm_enabled=False)
        if int(device.get_int(self._sigout_path("add"))) != 0:
            raise SafetyAbort("MFLI Signal Output 1 开启了外部 Add 叠加，无法确保总电压安全")
        device.set_int(self._sigout_path("on"), 0)
        device.set_int(self._mod_path("enable"), 0)
        device.set_double(self._sigout_path("range"), self.output_range_v)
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
        self._own = session
        if self.session_in_ctx:
            self.ctx.carrier = session
        readback = self.verify(output=True)
        self.ctx.state.setdefault("drives", {})[self.drive.mapping_key] = self.drive.snapshot()
        if self.record_state:
            state = dict(self.ctx.state.get("carrier") or {})
            state.update(session)
            state.update(frequency_hz=frequency, vpp=p.y_rf_vpp, vpk=p.y_carrier_vpk,
                         bias_v=p.y_bias_v, pm_sidebands_enabled=False, readback=readback)
            self.ctx.state["carrier"] = state
        return session

    def set_phase(self, phase_deg: float) -> float:
        """输出开启状态下连续改写 MF-MOD 载波相移并回读确认（回读存 ``last_readback``）。"""
        session = self._require_session()
        self._safety()
        command = float(phase_deg) % 360.0
        self.device.set_double(self._mod_path("carrier/phaseshift"), command)
        session["command_deg"] = command
        self.verify(output=True)
        return command

    def begin_pm(self, *, pm_frequency_hz: float) -> dict:
        """保持载波与相移不变，使能 2° 峰值相干边带 PM 并回读；先按含边带包络校验限值。"""
        session = self._require_session()
        if not self.pm_supported:
            raise ValueError("本实验的载波不支持 PM 边带")
        session.update(pm_enabled=True, fm_hz=float(pm_frequency_hz))
        self._safety()
        for index in self.sideband_osc_idxs:
            self.device.set_double(self._osc_path(index), session["fm_hz"])
        self.device.set_double(self._mod_path("index"), self.pm_depth_rad)
        self.device.set_int(self._mod_path("sidebands/0/enable"), 1)
        self.device.set_int(self._mod_path("sidebands/1/enable"), 1)
        got = self.verify(output=True)
        self._sync_state()
        return got

    def set_pm_frequency(self, frequency_hz: float) -> dict:
        """切换上下边带振荡器频率并回读，载波频率与相移保持不变。"""
        session = self._session()
        if not session.get("pm_enabled"):
            raise SafetyAbort("缺少本轮已开启的 PM 边带会话；请从 A05 开始整链执行")
        value = float(frequency_hz)
        if not math.isfinite(value) or value <= 0:
            raise SafetyAbort(f"调相频率无效：{frequency_hz!r}")
        if not self.pm_supported:
            raise ValueError("本实验的载波不支持 PM 边带")
        self._safety()
        session["fm_hz"] = value
        for index in self.sideband_osc_idxs:
            self.device.set_double(self._osc_path(index), value)
        got = self.verify(output=True)
        self._sync_state()
        return got

    def stop_pm(self) -> dict:
        """关闭上下边带回到无调制连续载波，载波幅值与相移保持不变。"""
        session = self._require_session()
        if not self.pm_supported:
            raise ValueError("本实验的载波不支持 PM 边带")
        session["pm_enabled"] = False
        self._safety()
        self.device.set_int(self._mod_path("sidebands/0/enable"), 0)
        self.device.set_int(self._mod_path("sidebands/1/enable"), 0)
        got = self.verify(output=True)
        self._sync_state()
        return got

    def set_rf_frequency(self, frequency_hz: float) -> dict:
        """逐频点切换：载波振荡器与读出振荡器一起改到该频率，相移与幅度保持不变。"""
        session = self._require_session()
        value = float(frequency_hz)
        if not math.isfinite(value) or value <= 0:
            raise SafetyAbort(f"载波频率无效：{frequency_hz!r}")
        self._safety()
        for index in (self.carrier_osc_idx, self.readout_osc_idx):
            self.device.set_double(self._osc_path(index), value)
        session["frequency_hz"] = value
        got = self.verify(output=True)
        if self.record_state:
            self.ctx.state["carrier"] = dict(self.ctx.state.get("carrier") or {}, frequency_hz=value, readback=got)
        return got

    def shutdown(self) -> None:
        """安全关闭并清零 Y 的 MFLI 信号输出与 MF-MOD，全部节点逐项回读验证。"""
        shutdown(self.ctx)


def shutdown(ctx) -> None:
    """安全关闭并清零 Y 的 MFLI 信号输出与 MF-MOD（经驱动 ``safe_off``），全部节点逐项回读验证。"""
    y_shutdown(ctx, mfmod=True)
