"""Y 方向射频源：按 Y_magnetic_field 映射解析的线圈驱动（DG 通道或 MFLI 信号输出）。

RF_SOURCE=auto 按映射决定后端，显式 DG4000/MFLI 必须与映射一致（预检拒绝不一致）。两种后端都输出
普通正弦：DG 通道直接写 Vpp；MFLI 信号输出按峰值 Vpk = Vpp / 2 写输出混频幅度，由 Osc 1 经
Demod 2（索引 0/1）产生。原子读出振荡器逐频点同步；Y 在 MFLI 上时读出用 Demod 1 / Osc 1（索引 0，基础版，
与输出共用 Osc 1）或 Demod 4 / Osc 4（索引 3，需 MF-MD），都与输出混频 Demod 2 不冲突。写入、限值交集校验、
回读与安全收尾都由驱动完成。
"""

from __future__ import annotations

import math
from typing import Any

from lockin_amplifier import OscillatorConfig, demod

from ...experiments.mx_preparation import field_drive
from ...steps.field_drive import BACKEND_DG, BACKEND_MFLI, endpoint_backend, installed_lockin_options, mapping_entry
from .models import (
    MFLI_CARRIER_OSC_IDX,
    MFLI_OUTPUT_MIXER_IDX,
    RF_SOURCE_AUTO,
    RF_SOURCE_DG4000,
    RF_SOURCE_MFLI,
)

Y_FIELD_KEY = "Y_magnetic_field"
_KIND_BY_BACKEND = {BACKEND_DG: RF_SOURCE_DG4000, BACKEND_MFLI: RF_SOURCE_MFLI}
_REL_TOL_HZ = 1e-6


class RfSourceError(RuntimeError):
    """射频源配置、写入或回读不符合预期。"""


def resolve_rf_kind(rf_source: str, mapping: dict[str, dict[str, Any]]) -> str:
    """按 Y_magnetic_field 映射端点得到实际射频源（DG4000/MFLI）；显式选择与映射不一致即拒绝。"""
    backend = endpoint_backend(mapping_entry(mapping, Y_FIELD_KEY))
    kind = _KIND_BY_BACKEND.get(backend) if backend else None
    if kind is None:
        raise ValueError(f"{Y_FIELD_KEY} 映射端点不是 DG 通道或 MFLI 信号输出，无法作为 Y 射频源")
    if rf_source not in (RF_SOURCE_AUTO, kind):
        raise ValueError(f"RF_SOURCE={rf_source} 与当前映射不符：{Y_FIELD_KEY} 映射到 {kind}；"
                         "改用 auto 或修改物理量映射")
    return kind


def require_mfli_declared_capabilities(capabilities: dict | None) -> None:
    """离线预检：读出用 Demod 4 / Osc 4 时需要 MF-MD（基础版只有 Demod 1 读出与 Demod 2 输出混频）。"""
    if "MD" not in installed_lockin_options(capabilities):
        raise ValueError("MFLI 射频源需要 MF-MD 选件（原子读出用 Demod 4 / Osc 4）")


def require_mfli_connected_capabilities(capabilities: dict | None) -> None:
    """连接后核对实机选件：Demod 4 / Osc 4 读出需要 MF-MD；普通正弦输出不需要 MF-MOD。"""
    if "MD" not in installed_lockin_options(capabilities):
        raise ValueError("MFLI 缺少 MF-MD 选件，无法分配 Demod 4 / Osc 4 原子读出")


class DriveRfSource:
    """Y 线圈驱动的射频源包装：保持 ``state["rf_source"]`` 字段与逐频点读出同步。"""

    def __init__(self, params, kind: str, drive: Any, lockin: Any):
        # drive 为 DgChannelDrive 或 MfliOutputDrive（按后端读 channel / output_index）。
        self.params = params
        self.kind = kind
        self.drive = drive
        self.lockin = lockin

    @property
    def _on_mfli(self) -> bool:
        return self.kind == RF_SOURCE_MFLI

    def describe(self) -> dict[str, Any]:
        drive = self.drive
        info = dict(kind=self.kind, mapping_key=Y_FIELD_KEY, backend=drive.backend,
                    safety_key=drive.mapping_key, safety_keys=list(drive.limit_keys),
                    readout_demod_idx=self.params.demod_idx, readout_osc_idx=self.params.demod_osc_idx,
                    carrier_osc_idx=MFLI_CARRIER_OSC_IDX if self._on_mfli else None)
        if self._on_mfli:
            info.update(output_index=drive.output_index, output_mixer_idx=MFLI_OUTPUT_MIXER_IDX,
                        carrier_vpk=self.params.y_rf_amplitude_vpk)
        else:
            info["channel"] = drive.channel
        return info

    def initialize_safe_state(self) -> dict[str, Any]:
        """A04：把可能残留的 Y 输出关闭并归零（驱动逐项执行，MFLI 回读），不改变锁相读出配置。"""
        return dict(kind=self.kind, **self.drive.safe_off())

    def prepare(self) -> dict[str, Any]:
        """在参考频率起 Y 正弦，输出保持关闭；返回指令与回读。"""
        frequency = float(self.params.main_field_reference_frequency_hz)
        oscillator, mixer = (MFLI_CARRIER_OSC_IDX, MFLI_OUTPUT_MIXER_IDX) if self._on_mfli else (None, None)
        commanded = self.drive.start_sine(frequency, self.params.y_rf_amplitude_vpp, output=False,
                                          oscillator=oscillator, mixer=mixer)
        return dict(kind=self.kind, frequency_hz=frequency, amplitude_vpp=self.params.y_rf_amplitude_vpp,
                    output=False, commanded=commanded, readback=dict(self.drive.last_readback))

    def verify_readout(self) -> dict[str, Any]:
        """锁相输入/解调配置完成后核对读出振荡器与解调器（Y 在 MFLI 上时，读出与输出同机）。"""
        record = dict(kind=self.kind, commanded=self.drive.commanded(), readback=dict(self.drive.last_readback))
        if not self._on_mfli:
            return record
        lockin, params, drive = self.lockin, self.params, self.drive.snapshot()
        lockin.sync()
        got = dict(
            carrier_osc=drive["oscillator"], output_mixer=drive["output_mixer_idx"],
            readout_osc_hz=float(lockin.get_double(f"{lockin.osc_path(params.demod_osc_idx)}/freq")),
            readout_demod_oscselect=int(lockin.get_int(f"{lockin.demod_path(params.demod_idx)}/oscselect")),
        )
        frequency = float(self.drive.commanded()["frequency_hz"])
        if (got["readout_demod_oscselect"] != params.demod_osc_idx
                or not math.isclose(got["readout_osc_hz"], frequency, rel_tol=_REL_TOL_HZ, abs_tol=1e-3)):
            raise RfSourceError(f"MFLI 原子读出配置回读不符，拒绝继续采集：{got}")
        return record | got

    def set_frequency(self, frequency_hz: float) -> None:
        """改 Y 频率并重写幅度（驱动校验限值），再把读出振荡器同步到同一频率。"""
        self.drive.set_frequency(float(frequency_hz))
        self.drive.set_amplitude(self.params.y_rf_amplitude_vpp)
        demod.configure_oscillator(
            self.lockin,
            OscillatorConfig(osc_index=self.params.demod_osc_idx, frequency=float(frequency_hz)),
        )

    def set_output(self, enabled: bool) -> None:
        self.drive.set_output(bool(enabled))

    def shutdown(self) -> dict[str, Any]:
        return self.drive.safe_off()

    def snapshot(self) -> dict[str, Any]:
        return dict(self.describe(), drive=self.drive.snapshot())


def create_rf_source(params, mapping, devices, channels):
    """按映射解析的 Y 驱动构造射频源；RF_SOURCE 与映射不一致直接拒绝。"""
    kind = resolve_rf_kind(params.rf_source, mapping)
    return DriveRfSource(params, kind, field_drive(devices, Y_FIELD_KEY), devices["hf2"])
