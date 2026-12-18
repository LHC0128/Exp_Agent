"""Y 普通正弦载波（解调索引 0、固定带宽）：经线圈驱动层输出，DG 通道与 MFLI 信号输出都可。

读出固定用 MFLI Demod 1 / Osc 0（``demods/0``），载波由 ``Y_magnetic_field`` 当前映射的驱动输出：

- MFLI 信号输出：``drive.start_sine(oscillator=0, mixer=1)``，载波与读出共用 Osc 0。无 MF-MD 时
  ``zhinst.utils.default_output_mixer_channel`` 返回 1，即输出混频参考是 ``demods/1``，采集仍只用
  ``demods/0``；节点见 https://docs.zhinst.com/mfli_user_manual/nodedoc.html 。输出相位写 ``demods/1``
  的 phaseshift，读出参考相位不动。
- DG 通道：DG 与 MFLI 共用 10 MHz 参考，读出 Osc 0 写成与载波同频；输出相位用 DG 相位命令。
  频率差只来自两台 DDS 的频率分辨率（远小于 1 µHz 量级），相位关系在一轮测量内保持不变，
  其常数偏移由实验的校相步骤吸收。

写入与关断都经驱动；本模块另做驱动层不覆盖的核对：外参考时钟、读出参考相位不变、读出振荡器
与载波同频，以及按旧键名的全量回读。
"""
from __future__ import annotations

import logging
import math
from contextlib import contextmanager

from ...common import load_safety_limits, validate_safety_limit
from ...experiment_runtime import check_cancelled
from ...steps.coil_drive_chain import SafetyAbort
from ...steps.field_drive import MfliOutputDrive
from .drives import y_drive, y_safety_key, y_shutdown
from .mx_carrier import CARRIER_PHASE_TOLERANCE_DEG
from .prep import phase_drift_deg
from .rf_phase_prep import installed_lockin_options, require_finite_limit_bounds

logger = logging.getLogger(__name__)

# MFLI 输出混频解调器：无 MF-MD 时只能是 Demod 2（索引 1），与读出 Demod 1（索引 0）分开。
OUTPUT_MIXER_IDX = 1
READOUT_OSC_IDX = 0


def _check_levels(ctx, drive, offset, peak):
    """按驱动的全部限值键（映射键，MFLI 另加端口键）校验 0、偏置与峰值；返回端口/映射键。"""
    limits = load_safety_limits(ctx.root)
    for key in drive.limit_keys:
        require_finite_limit_bounds(limits, key)
        for value in (0.0, offset, offset - peak, offset + peak):
            validate_safety_limit(key, value, limits)
    return y_safety_key(drive)


def _angle(value):
    if not math.isfinite(value):
        raise SafetyAbort("载波相位必须有限")
    return float(value) % 360.0


class BasicCarrier:
    """以独立输出相移扫描普通正弦，解调相位由实验校相步骤管理。"""

    def __init__(self, ctx):
        self.ctx = ctx
        self.lockin = self.device = ctx.devices["hf2"]
        self.drive = y_drive(ctx)
        self.mfli = isinstance(self.drive, MfliOutputDrive)
        if self.mfli and self.drive.device is not self.lockin:
            raise SafetyAbort("Y 接在另一台 MFLI 上，无法与读出共用 Osc 0；基础正弦要求 Y 与读出同一台 MFLI")
        root = f"/{self.lockin.device_id}"
        if self.mfli:
            self.out = f"{root}/sigouts/{self.drive.output_index}/"
            self.mixer = f"{root}/demods/{OUTPUT_MIXER_IDX}/"
        self.reference = root + "/demods/0/phaseshift"
        self.osc = f"{root}/oscs/{READOUT_OSC_IDX}/freq"

    @contextmanager
    def _guard(self):
        """写入与回读出错先整链关断再上抛；驱动层的回读/限值错误统一转成 SafetyAbort。"""
        try:
            check_cancelled()
            yield
        except BaseException as exc:
            self.shutdown()
            if isinstance(exc, (ValueError, RuntimeError)) and not isinstance(exc, SafetyAbort):
                raise SafetyAbort(f"Y 基础载波回读不符或写入失败：{exc}") from exc
            raise

    def _session(self):
        # 脉冲工作流将控制器本身存在 ctx.carrier；两种 Mx 工作流存会话字典。
        carrier = self.ctx.carrier
        session = self.ctx.state.get("carrier") if carrier is self else carrier
        if not isinstance(session, dict) or session.get("output_mixer_idx") != OUTPUT_MIXER_IDX:
            raise SafetyAbort("缺少本轮基础正弦载波会话；请从 A02 开始整链执行")
        return session

    def _check_frequency(self, frequency):
        if not math.isfinite(frequency) or not 0 < frequency <= self.lockin.capabilities["max_frequency_hz"]:
            raise SafetyAbort(f"载波频率无效：{frequency}")

    def begin(self, *, frequency_hz=None, phase_deg=None) -> dict:
        p, d = self.ctx.params, self.lockin
        caps = d.capabilities
        idx = getattr(p, "demod_idx", getattr(p, "demod0_idx", None))
        if idx != 0 or not p.skip_frequency_response:
            raise SafetyAbort("基础正弦仅允许固定带宽和解调索引 0")
        if (d.model != "MFLI" or caps.get("demodulators") != 1 or caps.get("oscillators") != 1
                or installed_lockin_options(caps) & {"MD", "MOD"}):
            raise SafetyAbort("基础正弦要求无 MF-MD/MF-MOD 的单通道 MFLI")
        frequency = float(p.y_rf_freq_hz if frequency_hz is None else frequency_hz)
        self._check_frequency(frequency)
        command = _angle(0.0 if phase_deg is None else phase_deg)
        key = _check_levels(self.ctx, self.drive, p.y_bias_v, p.y_carrier_vpk)
        with self._guard():
            reference = d.get_double(self.reference)
            if self.mfli:
                self.drive.start_sine(frequency, 2.0 * p.y_carrier_vpk, offset_v=p.y_bias_v, phase_deg=command,
                                      output=False, oscillator=READOUT_OSC_IDX, mixer=OUTPUT_MIXER_IDX)
            else:
                d.set_double(self.osc, frequency)
                self.drive.start_sine(frequency, 2.0 * p.y_carrier_vpk, offset_v=p.y_bias_v, phase_deg=command,
                                      output=False)
            session = dict(command_deg=command, safety_key=key, frequency_hz=frequency,
                           carrier_osc_idx=READOUT_OSC_IDX, readout_osc_idx=READOUT_OSC_IDX,
                           output_mixer_idx=OUTPUT_MIXER_IDX, pm_enabled=False)
            self.ctx.carrier = session
            self._verify(False, command, reference)
            check_cancelled()
            self.drive.set_output(True)
            got = self._verify(True, command, reference)
            self.ctx.state["carrier"] = dict(session, vpp=p.y_rf_vpp, vpk=p.y_carrier_vpk,
                                             bias_v=p.y_bias_v, pm_sidebands_enabled=False,
                                             backend=self.drive.backend, readback=got)
            self.ctx.state.setdefault("drives", {})[self.drive.mapping_key] = self.drive.snapshot()
            where = "MFLI Out1" if self.mfli else f"DG CH{self.drive.channel}"
            self.ctx.outputs["Y 射频"] = f"ON，{where} 基础正弦 {p.y_carrier_vpk:g} Vpk"
            return session

    def _readback(self):
        d = self.lockin
        d.sync()
        if self.mfli:
            out = self.out
            got = dict(
                extclk=d.get_extclk(), output=bool(d.get_int(out + "on")),
                add_enabled=d.get_int(out + "add"), diff=d.get_int(out + "diff"),
                imp50=d.get_int(out + "imp50"), autorange=d.get_int(out + "autorange"),
                range_v=d.get_double(out + "range"), offset_v=d.get_double(out + "offset"),
                carrier_enable=d.get_int(out + f"enables/{OUTPUT_MIXER_IDX}"),
                carrier_vpk=d.get_double(out + f"amplitudes/{OUTPUT_MIXER_IDX}"),
                carrier_osc=d.get_int(self.mixer + "oscselect"), harmonic=d.get_int(self.mixer + "harmonic"),
                carrier_hz=d.get_double(self.osc), command_deg=d.get_double(self.mixer + "phaseshift"),
                demod_phase_deg=d.get_double(self.reference),
            )
            got["readout_osc_hz"] = got["carrier_hz"]
            return got
        source, channel = self.drive.device, self.drive.channel
        return dict(
            extclk=d.get_extclk(), output=bool(source.get_output(channel=channel)),
            shape=str(source.get_shape(channel=channel)),
            burst=bool(source.get_burst_state(channel=channel)),
            modulation=bool(source.get_mod_state(channel=channel)),
            offset_v=float(source.get_offset(channel=channel)),
            carrier_vpk=float(source.get_amplitude(channel=channel)) / 2.0,
            carrier_hz=float(source.get_frequency(channel=channel)),
            command_deg=float(source.get_phase_adjust(channel=channel)),
            readout_osc_hz=d.get_double(self.osc), demod_phase_deg=d.get_double(self.reference),
        )

    def _verify(self, output, command, reference):
        p = self.ctx.params
        session = self._session()
        got = self._readback()
        _check_levels(self.ctx, self.drive, got["offset_v"], got["carrier_vpk"])
        common = (got["extclk"] and got["output"] is output
                  and math.isclose(got["offset_v"], p.y_bias_v, abs_tol=1e-4)
                  and math.isclose(got["carrier_hz"], session["frequency_hz"], rel_tol=1e-6)
                  and math.isclose(got["readout_osc_hz"], session["frequency_hz"], rel_tol=1e-6)
                  and phase_drift_deg(got["command_deg"], command) <= CARRIER_PHASE_TOLERANCE_DEG
                  and phase_drift_deg(got["demod_phase_deg"], reference) <= CARRIER_PHASE_TOLERANCE_DEG)
        if self.mfli:
            expected_range = float(self.drive.snapshot()["range_v"])
            # 10 V 档曾实测 61 µV 峰值偏差；只放宽该档的载波一致性检查。
            amplitude_tol_v = 1e-4 if expected_range >= 10.0 else 1e-5
            valid = (common and not any(got[k] for k in ("add_enabled", "diff", "imp50", "autorange"))
                     and got["carrier_enable"] == 1 and got["carrier_osc"] == READOUT_OSC_IDX
                     and got["harmonic"] == 1
                     # 量程是离散档位；允许仪器以单精度表示同一档位，不放宽输出电压限值。
                     and math.isclose(got["range_v"], expected_range, rel_tol=1e-6)
                     and math.isclose(got["carrier_vpk"], p.y_carrier_vpk, rel_tol=0, abs_tol=amplitude_tol_v))
        else:
            valid = (common and got["shape"].upper().startswith("SIN") and not got["burst"]
                     and not got["modulation"]
                     and math.isclose(got["carrier_vpk"], p.y_carrier_vpk, rel_tol=1e-6, abs_tol=1e-6))
        if not valid:
            raise SafetyAbort(f"Y 基础载波回读不符：{got}")
        return got

    def verify(self, *, output: bool) -> dict:
        with self._guard():
            return self._verify(output, self._session()["command_deg"], self.lockin.get_double(self.reference))

    def set_rf_frequency(self, frequency_hz: float) -> dict:
        """幅扫时切换载波频率（MFLI 共用振荡器，DG 另把读出振荡器改到同频）；核对输出幅度、相位及解调参考。"""
        with self._guard():
            session = self._session()
            freq = float(frequency_hz)
            self._check_frequency(freq)
            p = self.ctx.params
            _check_levels(self.ctx, self.drive, p.y_bias_v, p.y_carrier_vpk)
            reference = self.lockin.get_double(self.reference)
            self.drive.set_frequency(freq)
            if not self.mfli:
                self.lockin.set_double(self.osc, freq)
            session["frequency_hz"] = freq
            got = self._verify(True, session["command_deg"], reference)
            self.ctx.state["carrier"].update(frequency_hz=freq, readback=got)
            return got

    def set_phase(self, phase_deg: float) -> float:
        with self._guard():
            session = self._session()
            p = self.ctx.params
            _check_levels(self.ctx, self.drive, p.y_bias_v, p.y_carrier_vpk)
            command = _angle(phase_deg)
            # 校相步骤可合法改变解调参考，故逐指令比较写入前后而非锁死初始值。
            reference = self.lockin.get_double(self.reference)
            self.drive.set_phase(command)
            got = self._verify(True, command, reference)
            session["command_deg"] = command
            self.ctx.state["carrier"].update(command_deg=command, readback=got)
            return command

    def shutdown(self) -> None:
        shutdown(self.ctx)


def shutdown(ctx) -> None:
    """Y 载波收尾：经驱动关输出、混频幅度与偏置归零并逐项回读；无需载波会话。"""
    y_shutdown(ctx, mfmod=False)
