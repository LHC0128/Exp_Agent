"""Z 通道连续正弦控制场的写入、回读与关闭；不连接仪器、不决定运行时序。

标准 Mx 与正弦控制场寻优共用本模块：Z 通道由 DG4000/DG900 直驱（1200B 旁路），
写入连续正弦（关闭 Burst 与外调制），频率等于射频载波频率，幅度以 Vpp 写入。
调用方负责通道解析（``_route``）与安全限值校验来源；本模块只按传入的 Vpp 生成
峰值电平并做写入后的严格回读。
"""
from __future__ import annotations

import math
from typing import Any

from ...steps.coil_drive_chain import SafetyAbort

# 回读判据：型号在 SINE 上的形状写法不完全一致，按集合接受。
SINE_SHAPES = {"SIN", "SINE", "SINUSOID"}
FREQUENCY_REL_TOL = 1e-6
AMPLITUDE_ABS_TOL = 1e-3
OFFSET_ABS_TOL = 1e-4


def sine_levels(vpp: float) -> tuple[float, float]:
    """连续正弦的直流包络 (min_v, max_v)：偏置为 0，正负峰值 ±Vpp/2。"""
    if isinstance(vpp, bool) or not isinstance(vpp, (int, float)):
        raise ValueError(f"正弦控制场幅度必须是数值：{vpp!r}")
    value = float(vpp)
    if not math.isfinite(value) or value <= 0:
        raise ValueError(f"正弦控制场幅度必须是有限正数：{vpp!r}")
    return -value / 2.0, value / 2.0


def _require_frequency(hz: float) -> float:
    if isinstance(hz, bool) or not isinstance(hz, (int, float)):
        raise ValueError(f"正弦控制场频率必须是数值：{hz!r}")
    value = float(hz)
    if not math.isfinite(value) or value <= 0:
        raise ValueError(f"正弦控制场频率必须是有限正数：{hz!r}")
    return value


def _settle(device) -> None:
    """等待仪器完成写入并抛出设备错误；不支持这两步的驱动直接跳过。"""
    if callable(getattr(device, "wait_for_operation_complete", None)):
        device.wait_for_operation_complete()
    if callable(getattr(device, "raise_for_errors", None)):
        device.raise_for_errors()


def configure(device, channel: int, *, frequency_hz: float, vpp: float) -> dict:
    """写入连续正弦控制场（Burst/外调制/SYNC 关闭、偏置 0、相位 0）并回读确认。

    先在输出关闭状态下重绘波形，再由 setup_sine 打开输出，避免带输出改波形时出现
    未定义电平；回读判据要求输出已开启，与真机 setup_sine 的行为一致。
    """
    frequency = _require_frequency(frequency_hz)
    sine_levels(vpp)
    device.set_burst_state(False, channel=channel)
    device.set_mod_state(False, channel=channel)
    device.set_sync_state(False, channel=channel)
    device.set_output(False, channel=channel)
    device.setup_sine(freq=frequency, amplitude=float(vpp), offset=0.0, phase=0.0, channel=channel)
    _settle(device)
    return verify(device, channel, frequency_hz=frequency, vpp=float(vpp), output=True)


def adjust_amplitude(device, channel: int, *, frequency_hz: float, vpp: float) -> dict:
    """幅度扫描用：保持已写入的波形与频率，只改幅度并回读。

    正弦控制场只改幅度，不重绘波形也不经过 Burst，避免相位跳变；
    频率与目标不符时报错，由调用方回到 ``configure`` 重写整条波形。
    """
    frequency = _require_frequency(frequency_hz)
    sine_levels(vpp)
    device.set_amplitude(float(vpp), channel=channel)
    _settle(device)
    return verify(device, channel, frequency_hz=frequency, vpp=float(vpp), output=True)


def verify(device, channel: int, *, frequency_hz: float, vpp: float, output: bool) -> dict:
    """回读形状、频率、幅度、偏置、输出与 Burst/调制，任一项不符就抛出。"""
    frequency = _require_frequency(frequency_hz)
    readings: dict[str, Any] = dict(
        output=bool(device.get_output(channel=channel)),
        shape=str(device.get_shape(channel=channel)).strip().upper(),
        frequency_hz=float(device.get_frequency(channel=channel)),
        vpp=float(device.get_amplitude(channel=channel)),
        offset_v=float(device.get_offset(channel=channel)),
        burst=bool(device.get_burst_state(channel=channel)),
        modulation=bool(device.get_mod_state(channel=channel)),
    )
    shape_ok = readings["shape"] in SINE_SHAPES
    frequency_ok = math.isclose(readings["frequency_hz"], frequency, rel_tol=FREQUENCY_REL_TOL)
    amplitude_ok = math.isclose(readings["vpp"], float(vpp), abs_tol=AMPLITUDE_ABS_TOL)
    offset_ok = math.isclose(readings["offset_v"], 0.0, abs_tol=OFFSET_ABS_TOL)
    if (readings["output"] is not output or not shape_ok or not frequency_ok
            or not amplitude_ok or not offset_ok or readings["burst"] or readings["modulation"]):
        raise SafetyAbort(f"Z 正弦控制场未通过仪器回读：{readings}（设定 {frequency:g} Hz、{vpp:g} Vpp）")
    return readings


def disable(device, channel: int) -> dict:
    """关闭 Z 通道：先停 Burst 与外调制，再关输出并回读。"""
    device.set_burst_state(False, channel=channel)
    device.set_mod_state(False, channel=channel)
    device.set_sync_state(False, channel=channel)
    device.set_output(False, channel=channel)
    _settle(device)
    readings = dict(output=bool(device.get_output(channel=channel)),
                    burst=bool(device.get_burst_state(channel=channel)),
                    modulation=bool(device.get_mod_state(channel=channel)))
    if readings["output"] or readings["burst"] or readings["modulation"]:
        raise SafetyAbort(f"Z 通道未回读为关闭：{readings}")
    return readings
