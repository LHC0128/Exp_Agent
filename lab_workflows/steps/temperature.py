"""温控开关和温度稳定公共步骤。"""

from __future__ import annotations

import math
import time
from collections.abc import Callable
from dataclasses import asdict, dataclass
from typing import Any

from pyvisa.errors import InvalidSession, VisaIOError

from ..common import CancellationToken, ProgressCallback, emit, validate_safety_limit
from .coil_drive_chain import SafetyAbort


@dataclass(frozen=True, slots=True)
class TemperatureControlStatus:
    """一次实验的 TEC 控制状态。"""

    target_temperature_c: float
    actual_temperature_c: float | None
    controlled_by_experiment: bool
    control_source: str

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _report_temperature_warning(
    progress: ProgressCallback | None,
    message: str,
) -> None:
    if progress is None:
        print(f"[警告] {message}")
        return
    emit(progress, "temperature", message, level="warning")


def set_temperature_switch(
    device: Any,
    enabled: bool,
    *,
    channel: int = 2,
    on_voltage: float = 5.0,
    off_voltage: float = 0.0,
    settle_time: float = 0.0,
    cancellation: CancellationToken | None = None,
) -> float:
    """用 DC 5/0 V 表示温控开关开/关，始终保持物理输出 ON。"""
    voltage = on_voltage if enabled else off_voltage
    validate_safety_limit("Temp_Switch", float(voltage))
    device.setup_dc(float(voltage), channel=channel)
    device.set_output(True, channel=channel)
    deadline = time.monotonic() + max(0.0, settle_time)
    while time.monotonic() < deadline:
        if cancellation:
            cancellation.raise_if_cancelled()
        time.sleep(min(0.1, max(0.0, deadline - time.monotonic())))
    return float(voltage)


TEMP_SWITCH_RECONNECT_ATTEMPTS = 2
TEMP_SWITCH_RECONNECT_DELAY_S = 0.3
TEMP_SWITCH_READBACK_TOL_V = 1e-4


def _write_temperature_switch_once(device: Any, enabled: bool, channel: int, volts: float) -> dict[str, Any]:
    set_temperature_switch(device, enabled, channel=channel, on_voltage=volts)
    if callable(getattr(device, "wait_for_operation_complete", None)):
        device.wait_for_operation_complete()
    readback = device.get_dc_voltage(channel=channel)
    if (not device.get_output(channel=channel) or device.get_shape(channel=channel).upper() != "DC"
            or not math.isclose(readback, volts, abs_tol=TEMP_SWITCH_READBACK_TOL_V)):
        raise SafetyAbort(f"温控开关未回读为 DC {volts:g} V + 输出 ON")
    return {"output": True, "dc_setting_v": readback}


def write_temperature_switch_verified(
    device: Any,
    enabled: bool,
    *,
    channel: int,
    on_voltage: float = 5.0,
    limits: dict[str, dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """写温控开关（开 = on_voltage DC，关 = 0 V DC，输出始终 ON）并严格回读。

    写入前按安全限值校验；回读须为 DC 波形、输出 ON、电平与写入值一致，否则抛 SafetyAbort。
    VISA 通信异常时断开重连，最多重试 TEMP_SWITCH_RECONNECT_ATTEMPTS 次；设备不支持重连或重试用尽时
    抛 SafetyAbort（原异常为 __cause__），此时温控开关状态未确认。
    """
    volts = float(on_voltage) if enabled else 0.0
    validate_safety_limit("Temp_Switch", volts, limits)
    can_reconnect = callable(getattr(device, "disconnect", None)) and callable(getattr(device, "connect", None))
    for attempt in range(TEMP_SWITCH_RECONNECT_ATTEMPTS + 1):
        try:
            if attempt > 0:
                device.connect()
            return _write_temperature_switch_once(device, enabled, channel, volts)
        except VisaIOError as exc:
            if not can_reconnect or attempt == TEMP_SWITCH_RECONNECT_ATTEMPTS:
                raise SafetyAbort(f"Temp_Switch CH{channel} 通信重试失败，温控开关状态未确认：{exc}") from exc
            print(f"[警告] Temp_Switch CH{channel} VISA 通信超时/异常，断开重连后重试"
                  f"（{attempt + 1}/{TEMP_SWITCH_RECONNECT_ATTEMPTS}）：{exc}", flush=True)
            try:
                device.disconnect()
            except (VisaIOError, InvalidSession, OSError) as close_error:
                # 连接已断时关闭会失败；继续重连，connect() 再失败会如实上抛。
                print(f"[警告] Temp_Switch CH{channel} 断开旧连接失败：{close_error}", flush=True)
            time.sleep(TEMP_SWITCH_RECONNECT_DELAY_S)
    raise AssertionError("unreachable")


def wait_for_temperature_stable(
    tec: Any,
    target_c: float,
    *,
    channel: int = 1,
    tolerance_c: float = 1.0,
    stable_reads: int = 3,
    poll_interval_s: float = 5.0,
    timeout_s: float = 1200.0,
    cancellation: CancellationToken | None = None,
    progress: ProgressCallback | None = None,
) -> float:
    validate_safety_limit("temperature", float(target_c))
    stable_reads = max(1, int(stable_reads))
    stable_count = 0
    started = time.monotonic()
    while True:
        if cancellation:
            cancellation.raise_if_cancelled()
        value = float(tec.get_temperature(channel=channel))
        if not math.isfinite(value):
            raise RuntimeError("TEC 返回的温度读数无效")
        delta = abs(value - target_c)
        stable_count = stable_count + 1 if delta <= tolerance_c else 0
        emit(
            progress,
            "temperature",
            f"温度 {value:.2f} °C，目标 {target_c:.2f} °C，稳定 {stable_count}/{stable_reads}",
        )
        if stable_count >= stable_reads:
            return value
        if time.monotonic() - started >= timeout_s:
            raise TimeoutError(
                f"温度在 {timeout_s:.0f}s 内未稳定至 {target_c:.2f}±{tolerance_c:.2f} °C"
            )
        deadline = time.monotonic() + poll_interval_s
        while time.monotonic() < deadline:
            if cancellation:
                cancellation.raise_if_cancelled()
            time.sleep(min(0.1, deadline - time.monotonic()))


def configure_temperature_control(
    tec: Any | None,
    target_c: float,
    *,
    channel: int = 1,
    tolerance_c: float = 1.0,
    stable_reads: int = 3,
    poll_interval_s: float = 5.0,
    timeout_s: float = 1200.0,
    cancellation: CancellationToken | None = None,
    progress: ProgressCallback | None = None,
    stability_waiter: Callable[..., float] | None = None,
) -> TemperatureControlStatus:
    """只下发目标温度；旧判稳关键字保留兼容，不启停 TEC 或等待温稳。"""
    validate_safety_limit("temperature", float(target_c))
    if tec is None:
        _report_temperature_warning(
            progress,
            (
                "TEC 未连接，已跳过目标温度设置；"
                f"请确认外部温控软件维持 {target_c:.2f} °C。"
            ),
        )
        return TemperatureControlStatus(
            target_temperature_c=float(target_c),
            actual_temperature_c=None,
            controlled_by_experiment=False,
            control_source="external_software",
        )

    tec.set_target_temperature(float(target_c), channel=channel)
    return TemperatureControlStatus(
        target_temperature_c=float(target_c),
        actual_temperature_c=None,
        controlled_by_experiment=True,
        control_source="tec103",
    )
