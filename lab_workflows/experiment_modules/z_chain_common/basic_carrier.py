"""基础 MFLI 固定带宽载波：Out1 混频器 1 与读出 0 共用 Osc 0。

无 MF-MD 时 zhinst.utils.default_output_mixer_channel 返回 1。demods/1 是输出
混频参考，采集仍只用 demods/0。节点见 https://docs.zhinst.com/mfli_user_manual/nodedoc.html 。
"""
from __future__ import annotations

import logging
import math
from ctypes import c_float
from contextlib import contextmanager

from ...common import load_safety_limits, validate_safety_limit
from ...experiment_runtime import check_cancelled
from ...steps.coil_drive_chain import SafetyAbort
from .mx_carrier import CARRIER_PHASE_TOLERANCE_DEG
from .prep import phase_drift_deg
from .rf_phase import mfli_sigout_safety_key, select_mfli_output_range
from .rf_phase_prep import installed_lockin_options, require_finite_limit_bounds

logger = logging.getLogger(__name__)


def _check_levels(ctx, offset, peak):
    key = mfli_sigout_safety_key(ctx.mapping)
    limits = load_safety_limits(ctx.root)
    require_finite_limit_bounds(limits, key)
    for value in (0.0, offset, offset - peak, offset + peak):
        validate_safety_limit(key, value, limits)
    return key


def _off(device, out):
    device.set_int(out + "on", 0)
    device.sync()
    if device.get_int(out + "on") != 0:
        raise SafetyAbort("MFLI Out1 未回读为 OFF，禁止写电平")


def _angle(value):
    if not math.isfinite(value):
        raise SafetyAbort("载波相位必须有限")
    return float(value) % 360.0


class BasicCarrier:
    """以独立输出相移扫描普通正弦，解调相位由实验校相步骤管理。"""

    def __init__(self, ctx):
        self.ctx = ctx
        self.device = ctx.devices["hf2"]
        root = f"/{self.device.device_id}"
        self.out = root + "/sigouts/0/"
        self.mixer = root + "/demods/1/"
        self.reference = root + "/demods/0/phaseshift"
        self.osc = root + "/oscs/0/freq"

    @contextmanager
    def _guard(self):
        try:
            check_cancelled()
            yield
        except BaseException:
            self.shutdown()
            raise

    def _session(self):
        # 脉冲工作流将控制器本身存在 ctx.carrier；两种 Mx 工作流存会话字典。
        carrier = self.ctx.carrier
        session = self.ctx.state.get("carrier") if carrier is self else carrier
        if not isinstance(session, dict) or session.get("output_mixer_idx") != 1:
            raise SafetyAbort("缺少本轮基础正弦载波会话；请从 A02 开始整链执行")
        return session

    def begin(self, *, frequency_hz=None, phase_deg=None) -> dict:
        p, d, out = self.ctx.params, self.device, self.out
        caps = d.capabilities
        idx = getattr(p, "demod_idx", getattr(p, "demod0_idx", None))
        if idx != 0 or not p.skip_frequency_response:
            raise SafetyAbort("基础正弦仅允许固定带宽和解调索引 0")
        if (d.model != "MFLI" or caps.get("demodulators") != 1 or caps.get("oscillators") != 1
                or installed_lockin_options(caps) & {"MD", "MOD"}):
            raise SafetyAbort("基础正弦要求无 MF-MD/MF-MOD 的单通道 MFLI")
        frequency = float(p.y_rf_freq_hz if frequency_hz is None else frequency_hz)
        if not math.isfinite(frequency) or not 0 < frequency <= caps["max_frequency_hz"]:
            raise SafetyAbort(f"载波频率无效：{frequency}")
        command = _angle(0.0 if phase_deg is None else phase_deg)
        key = _check_levels(self.ctx, p.y_bias_v, p.y_carrier_vpk)
        voltage_range = select_mfli_output_range(p)
        with self._guard():
            _off(d, out)
            if any(d.get_int(out + field) for field in ("add", "diff", "imp50")):
                raise SafetyAbort("基础 MFLI Out1 要求关闭 Add、差分及 50 Ω 负载补偿")
            reference = d.get_double(self.reference)
            d.set_int(out + "enables/1", 0)
            d.set_int(out + "autorange", 0)
            d.set_double(out + "range", voltage_range)
            d.set_double(out + "offset", p.y_bias_v)
            d.set_double(self.osc, frequency)
            d.set_int(self.mixer + "oscselect", 0)
            d.set_int(self.mixer + "harmonic", 1)
            d.set_double(self.mixer + "phaseshift", command)
            d.set_double(out + "amplitudes/1", p.y_carrier_vpk)
            d.set_int(out + "enables/1", 1)
            session = dict(command_deg=command, safety_key=key, frequency_hz=frequency,
                           carrier_osc_idx=0, readout_osc_idx=0, output_mixer_idx=1, pm_enabled=False)
            self.ctx.carrier = session
            self._verify(False, command, reference)
            check_cancelled()
            d.set_int(out + "on", 1)
            got = self._verify(True, command, reference)
            self.ctx.state["carrier"] = dict(session, vpp=p.y_rf_vpp, vpk=p.y_carrier_vpk,
                                             bias_v=p.y_bias_v, pm_sidebands_enabled=False, readback=got)
            self.ctx.outputs["Y 射频"] = f"ON，MFLI Out1 基础正弦 {p.y_carrier_vpk:g} Vpk"
            return session

    def _verify(self, output, command, reference):
        p, d, out = self.ctx.params, self.device, self.out
        session = self._session()
        d.sync()
        got = dict(
            extclk=d.get_extclk(), output=bool(d.get_int(out + "on")),
            add_enabled=d.get_int(out + "add"), diff=d.get_int(out + "diff"),
            imp50=d.get_int(out + "imp50"), autorange=d.get_int(out + "autorange"),
            range_v=d.get_double(out + "range"), offset_v=d.get_double(out + "offset"),
            carrier_enable=d.get_int(out + "enables/1"), carrier_vpk=d.get_double(out + "amplitudes/1"),
            carrier_osc=d.get_int(self.mixer + "oscselect"), harmonic=d.get_int(self.mixer + "harmonic"),
            carrier_hz=d.get_double(self.osc), command_deg=d.get_double(self.mixer + "phaseshift"),
            demod_phase_deg=d.get_double(self.reference),
        )
        got["readout_osc_hz"] = got["carrier_hz"]
        # 量程是离散档位；允许仪器以单精度表示同一档位，不放宽输出电压限值。
        expected_range = select_mfli_output_range(p)
        # 10 V 档曾实测 61 µV 峰值偏差；只放宽该档的载波一致性检查。
        amplitude_tol_v = 1e-4 if expected_range == 10.0 else 1e-5
        _check_levels(self.ctx, got["offset_v"], got["carrier_vpk"])
        if not (got["extclk"] and got["output"] is output
                and not any(got[k] for k in ("add_enabled", "diff", "imp50", "autorange"))
                and got["carrier_enable"] == 1 and got["carrier_osc"] == 0 and got["harmonic"] == 1
                and got["range_v"] in (expected_range, c_float(expected_range).value)
                and math.isclose(got["offset_v"], p.y_bias_v, abs_tol=1e-4)
                and math.isclose(got["carrier_vpk"], p.y_carrier_vpk, rel_tol=0, abs_tol=amplitude_tol_v)
                and math.isclose(got["carrier_hz"], session["frequency_hz"], rel_tol=1e-6)
                and phase_drift_deg(got["command_deg"], command) <= CARRIER_PHASE_TOLERANCE_DEG
                and phase_drift_deg(got["demod_phase_deg"], reference) <= CARRIER_PHASE_TOLERANCE_DEG):
            raise SafetyAbort(f"MFLI 基础载波回读不符：{got}")
        return got

    def verify(self, *, output: bool) -> dict:
        with self._guard():
            return self._verify(output, self._session()["command_deg"], self.device.get_double(self.reference))

    def set_rf_frequency(self, frequency_hz: float) -> dict:
        """幅扫时只切换共用振荡器；核对输出幅度、输出相位及解调参考。"""
        with self._guard():
            session = self._session()
            freq = float(frequency_hz)
            if not math.isfinite(freq) or not 0 < freq <= self.device.capabilities["max_frequency_hz"]:
                raise SafetyAbort(f"载波频率无效：{freq}")
            p = self.ctx.params
            _check_levels(self.ctx, p.y_bias_v, p.y_carrier_vpk)
            reference = self.device.get_double(self.reference)
            self.device.set_double(self.osc, freq)
            session["frequency_hz"] = freq
            got = self._verify(True, session["command_deg"], reference)
            self.ctx.state["carrier"].update(frequency_hz=freq, readback=got)
            return got

    def set_phase(self, phase_deg: float) -> float:
        with self._guard():
            session = self._session()
            p = self.ctx.params
            _check_levels(self.ctx, p.y_bias_v, p.y_carrier_vpk)
            command = _angle(phase_deg)
            # 校相步骤可合法改变解调参考，故逐指令比较写入前后而非锁死初始值。
            reference = self.device.get_double(self.reference)
            self.device.set_double(self.mixer + "phaseshift", command)
            got = self._verify(True, command, reference)
            session["command_deg"] = command
            self.ctx.state["carrier"].update(command_deg=command, readback=got)
            return command

    def shutdown(self) -> None:
        shutdown(self.ctx)


def shutdown(ctx) -> None:
    """无需载波会话；即使关断失败也尝试禁用混频器并独立回读。"""
    d = ctx.devices["hf2"]
    out = f"/{d.device_id}/sigouts/0/"
    errors = []
    record = {"channel": 0}
    ctx.carrier = None
    try:
        _off(d, out)
        _check_levels(ctx, 0.0, 0.0)
        d.set_double(out + "amplitudes/1", 0.0)
        d.set_double(out + "offset", 0.0)
        record["offset_commanded_v"] = 0.0
    except Exception as exc:
        logger.exception("MFLI 基础载波收尾失败")
        errors.append(f"基础载波收尾：{exc}")
    finally:
        for node in ("on", "enables/1"):
            try:
                d.set_int(out + node, 0)
            except Exception as exc:
                logger.exception("MFLI 基础载波收尾失败")
                errors.append(f"关闭 {node}：{exc}")
        try:
            d.sync()
        except Exception as exc:
            logger.exception("MFLI 基础载波收尾失败")
            errors.append(f"同步：{exc}")
    for field, node, query, tol in (
        ("output", "on", d.get_int, 0), ("carrier_enable", "enables/1", d.get_int, 0),
        ("offset_v", "offset", d.get_double, 1e-4),
        ("carrier_amplitude_vpk", "amplitudes/1", d.get_double, 1e-5),
    ):
        try:
            value = query(out + node)
            record[field] = bool(value) if field == "output" else value
            if not math.isclose(value, 0.0, abs_tol=tol):
                errors.append(f"{node} 回读不符：{value}")
        except Exception as exc:
            logger.exception("MFLI 基础载波收尾失败")
            errors.append(f"{node} 回读失败：{exc}")
    key = mfli_sigout_safety_key(ctx.mapping)
    ctx.state.setdefault("shutdown_readbacks", {})[key] = record
    if errors:
        record["errors"] = errors
        ctx.outputs["Y 射频"] = "收尾未确认，需现场检查"
        raise SafetyAbort(f"{key} 收尾未通过：{'；'.join(errors)}")
    ctx.outputs["Y 射频"] = "OFF，MFLI Out1 偏置与载波幅值已归零"
