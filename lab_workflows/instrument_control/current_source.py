"""GS200 与 Keithley 6221 电流源的回读、校验与写入。"""

from __future__ import annotations

import math
from typing import NoReturn, Any

from ..common import load_safety_limits, validate_safety_limit
from ..devices import DeviceRecord



def _gs200_mapping_key(record: DeviceRecord) -> str:
    mapping_key = str(record.options.get("mapping_key", "")).strip()
    if not mapping_key:
        raise ValueError(f"GS200 设备 {record.id} 缺少 mapping_key")
    return mapping_key


def _6221_mapping_key(record: DeviceRecord) -> str:
    mapping_key = str(record.options.get("mapping_key", "")).strip()
    if not mapping_key:
        raise ValueError(f"Keithley 6221 设备 {record.id} 缺少 mapping_key")
    return mapping_key


def _gs200_safety_rule(mapping_key: str) -> dict[str, Any]:
    rule = load_safety_limits().get(mapping_key)
    if not rule or rule.get("min") is None or rule.get("max") is None:
        raise ValueError(f"{mapping_key} 缺少完整的安全上下限")
    low = float(rule["min"])
    high = float(rule["max"])
    if not math.isfinite(low) or not math.isfinite(high) or low > high:
        raise ValueError(f"{mapping_key} 的安全上下限无效")
    return rule


def _finite_float(field: str, value: Any, *, scale: float = 1.0) -> float:
    converted = float(value) * scale
    if not math.isfinite(converted):
        raise ValueError(f"GS200 {field} 不是有限数值")
    return converted


def _read_gs200_state(record: DeviceRecord, instrument) -> dict[str, Any]:
    """读取 GS200 状态；非电流模式不把源电平误标为电流。"""
    mapping_key = _gs200_mapping_key(record)
    rule = _gs200_safety_rule(mapping_key)
    device = record.to_dict()
    device.pop("channels", None)
    source_function = str(instrument.get_source_function()).strip()
    is_current_mode = source_function.upper().startswith("CURR")
    current_ma = (
        _finite_float("电流设定值", instrument.get_current(), scale=1000.0)
        if is_current_mode
        else None
    )
    current_range_ma = (
        _finite_float("电流量程", instrument.get_current_range(), scale=1000.0)
        if is_current_mode
        else None
    )
    if current_ma is not None:
        validate_safety_limit(mapping_key, current_ma, {mapping_key: rule})
    return {
        **device,
        "idn": instrument.idn(),
        "mapping_key": mapping_key,
        "source_function": source_function,
        "output": bool(instrument.get_output()),
        "current_ma": current_ma,
        "current_range_ma": current_range_ma,
        "voltage_limit_v": _finite_float("限压", instrument.get_voltage_limit()),
        "current_limit_ma": _finite_float(
            "限流",
            instrument.get_current_limit(),
            scale=1000.0,
        ),
        "min_current_ma": float(rule["min"]),
        "max_current_ma": float(rule["max"]),
    }


def _finite_6221(field: str, value: Any, *, scale: float = 1.0) -> float:
    converted = float(value) * scale
    if not math.isfinite(converted):
        raise ValueError(f"Keithley 6221 {field} 不是有限数值")
    return converted


def _6221_duration_state(instrument) -> dict[str, Any]:
    duration_time = instrument.get_waveform_duration_time()
    duration_cycles = instrument.get_waveform_duration_cycles()
    time_infinite = str(duration_time).upper() == "INF"
    cycles_infinite = str(duration_cycles).upper() == "INF"
    if time_infinite and cycles_infinite:
        mode, value = "INFINITE", None
    elif not time_infinite and cycles_infinite:
        mode, value = "TIME", _finite_6221("波形时长", duration_time)
    elif time_infinite and not cycles_infinite:
        mode, value = "CYCLES", _finite_6221("波形周期数", duration_cycles)
    else:
        # D04 固件会同时返回有限时间和按当前频率换算的周期数，无法回读用户原先选择的模式。
        mode, value = "MIXED", _finite_6221("波形时长", duration_time)
    return {
        "duration_mode": mode,
        "duration_value": value,
        "duration_time_s": duration_time,
        "duration_cycles": duration_cycles,
    }


def _read_6221_state(record: DeviceRecord, instrument) -> dict[str, Any]:
    """读取 6221 的直流设置和可可靠查询的波形配置。"""
    mapping_key = _6221_mapping_key(record)
    rule = _gs200_safety_rule(mapping_key)
    current_ma = _finite_6221("电流设定值", instrument.get_current(), scale=1000.0)
    validate_safety_limit(mapping_key, current_ma, {mapping_key: rule})
    shape = str(instrument.get_waveform_function()).strip().upper()
    device = record.to_dict()
    device.pop("channels", None)
    waveform = {
        "shape": shape,
        "frequency_hz": _finite_6221("波形频率", instrument.get_waveform_frequency()),
        "amplitude_peak_ma": _finite_6221(
            "波形峰值幅度", instrument.get_waveform_amplitude(), scale=1000.0
        ),
        "offset_ma": _finite_6221(
            "波形偏置", instrument.get_waveform_offset(), scale=1000.0
        ),
        "duty_cycle_percent": _finite_6221(
            "波形占空比", instrument.get_waveform_duty_cycle()
        ),
        "ranging": str(instrument.get_waveform_ranging()).strip().upper(),
        **_6221_duration_state(instrument),
        "arbitrary_point_count": (
            int(instrument.get_arbitrary_point_count()) if shape == "ARB" else 0
        ),
    }
    return {
        **device,
        "idn": instrument.idn(),
        "mapping_key": mapping_key,
        "output": bool(instrument.get_output()),
        "current_ma": current_ma,
        "current_range_ma": _finite_6221(
            "电流量程", instrument.get_current_range(), scale=1000.0
        ),
        "autorange": bool(instrument.get_autorange()),
        "compliance_v": _finite_6221("Compliance", instrument.get_compliance()),
        "analog_filter": bool(instrument.get_analog_filter()),
        "output_response": str(instrument.get_output_response()).strip().upper(),
        "min_current_ma": float(rule["min"]),
        "max_current_ma": float(rule["max"]),
        "waveform": waveform,
    }


def _raise_after_6221_error(instrument, error: Exception) -> NoReturn:
    """发生读写错误后依次中止波形、关闭输出并归零。"""
    shutdown_errors: list[str] = []
    for label, action in (
        ("中止波形", instrument.abort_waveform),
        ("关闭输出", lambda: instrument.set_output(False)),
        ("电流归零", lambda: instrument.set_current(0.0)),
    ):
        try:
            action()
        except Exception as shutdown_error:
            shutdown_errors.append(f"{label}失败: {shutdown_error}")
    if shutdown_errors:
        raise RuntimeError(
            f"{error}；Keithley 6221 安全关断异常: {'；'.join(shutdown_errors)}"
        ) from error
    raise error


def _raise_after_gs200_error(
    instrument,
    mapping_key: str,
    error: Exception,
) -> NoReturn:
    """按安全配置尽力关闭输出，并保留原始异常上下文。"""
    try:
        rule = load_safety_limits().get(mapping_key, {})
        should_shutdown = bool(rule.get("output_off_on_error", True))
    except Exception:
        should_shutdown = True
    if should_shutdown:
        try:
            instrument.set_output(False)
        except Exception as shutdown_error:
            raise RuntimeError(
                f"{error}；GS200 输出关断失败: {shutdown_error}"
            ) from error
    raise error


def _normalize_6221_waveform(
    mapping_key: str,
    waveform: dict[str, Any],
    rule: dict[str, Any],
) -> dict[str, Any]:
    action = str(waveform.get("action", "")).strip().lower()
    if action not in {"configure", "configure_and_start", "abort"}:
        raise ValueError("waveform.action 无效")
    if action == "abort":
        extra = set(waveform) - {"action", "confirm_start"}
        if extra:
            raise ValueError("中止波形时不能携带波形配置字段")
        return {"action": action}

    required = {
        "shape", "frequency_hz", "amplitude_peak_ma", "offset_ma",
        "ranging", "duration_mode",
    }
    missing = sorted(key for key in required if waveform.get(key) is None)
    if missing:
        raise ValueError("配置波形缺少字段: " + ", ".join(missing))
    if action == "configure_and_start" and waveform.get("confirm_start") is not True:
        raise ValueError("启动 Keithley 6221 波形必须完成二次确认")

    shape = str(waveform["shape"]).strip().upper()
    if shape not in {"SIN", "SQU", "RAMP", "ARB"}:
        raise ValueError("waveform.shape 只能是 SIN、SQU、RAMP 或 ARB")
    frequency_hz = _finite_6221("波形频率", waveform["frequency_hz"])
    amplitude_ma = _finite_6221("波形峰值幅度", waveform["amplitude_peak_ma"])
    offset_ma = _finite_6221("波形偏置", waveform["offset_ma"])
    if not 1e-3 <= frequency_hz <= 1e5:
        raise ValueError("波形频率必须在 0.001 Hz 到 100000 Hz 之间")
    if not 2e-9 <= amplitude_ma <= 105:
        raise ValueError("波形峰值幅度必须在 0.000000002 mA 到 105 mA 之间")
    if not -105 <= offset_ma <= 105:
        raise ValueError("波形偏置必须在 -105 mA 到 105 mA 之间")

    duty = _finite_6221(
        "波形占空比", waveform.get("duty_cycle_percent", 50.0)
    )
    if not 0 <= duty <= 100:
        raise ValueError("波形占空比必须在 0% 到 100% 之间")
    ranging = str(waveform["ranging"]).strip().upper()
    if ranging not in {"BEST", "FIXED"}:
        raise ValueError("波形量程方式只能是 BEST 或 FIXED")
    duration_mode = str(waveform["duration_mode"]).strip().upper()
    if duration_mode not in {"TIME", "CYCLES", "INFINITE"}:
        raise ValueError("波形时长模式只能是 TIME、CYCLES 或 INFINITE")
    duration_value = waveform.get("duration_value")
    if duration_mode == "INFINITE":
        if duration_value is not None:
            raise ValueError("无限时长不能提供 duration_value")
    elif duration_value is None:
        raise ValueError("有限波形时长必须提供 duration_value")
    else:
        duration_value = _finite_6221("波形时长", duration_value)
        if duration_mode == "TIME" and not 100e-9 <= duration_value <= 999999.999:
            raise ValueError("时间时长必须在 100 ns 到 999999.999 s 之间")
        if duration_mode == "CYCLES" and not 0.001 <= duration_value <= 99999999900:
            raise ValueError("周期数必须在 0.001 到 99999999900 之间")

    points = waveform.get("arbitrary_points")
    if shape == "ARB":
        if points is None:
            raise ValueError("任意波必须提供 arbitrary_points")
        points = [_finite_6221("任意波点", value) for value in points]
        if not 2 <= len(points) <= 65535:
            raise ValueError("任意波点数必须在 2 到 65535 之间")
        if any(value < -1 or value > 1 for value in points):
            raise ValueError("任意波点必须在 [-1, 1] 范围内")
        envelope_low = offset_ma + amplitude_ma * min(points)
        envelope_high = offset_ma + amplitude_ma * max(points)
    else:
        if points is not None:
            raise ValueError("只有 ARB 波形可以提供 arbitrary_points")
        envelope_low = offset_ma - amplitude_ma
        envelope_high = offset_ma + amplitude_ma

    if envelope_low < -105 or envelope_high > 105:
        raise ValueError(
            f"Keithley 6221 波形包络 [{envelope_low:g}, {envelope_high:g}] mA "
            "超出设备 ±105 mA 边界"
        )
    validate_safety_limit(mapping_key, envelope_low, {mapping_key: rule})
    validate_safety_limit(mapping_key, envelope_high, {mapping_key: rule})
    return {
        "action": action,
        "shape": shape,
        "frequency_hz": frequency_hz,
        "amplitude_peak_ma": amplitude_ma,
        "offset_ma": offset_ma,
        "duty_cycle_percent": duty,
        "ranging": ranging,
        "duration_mode": duration_mode,
        "duration_value": duration_value,
        "arbitrary_points": points,
        "envelope_low_ma": envelope_low,
        "envelope_high_ma": envelope_high,
    }


def _apply_6221_waveform_connected(instrument, waveform: dict[str, Any]) -> None:
    instrument.abort_waveform()
    instrument.set_output(False)
    if waveform["action"] == "abort":
        instrument.set_current(0.0)
        instrument.wait_for_operation_complete()
        instrument.raise_for_errors()
        return

    instrument.set_waveform_function(waveform["shape"])
    instrument.set_waveform_frequency(waveform["frequency_hz"])
    instrument.set_waveform_amplitude(waveform["amplitude_peak_ma"] / 1000.0)
    instrument.set_waveform_offset(waveform["offset_ma"] / 1000.0)
    if waveform["shape"] == "SQU":
        instrument.set_waveform_duty_cycle(waveform["duty_cycle_percent"])
    instrument.set_waveform_ranging(waveform["ranging"])
    instrument.set_waveform_duration(
        waveform["duration_mode"], waveform["duration_value"]
    )
    if waveform["shape"] == "ARB":
        instrument.upload_arbitrary(waveform["arbitrary_points"])
    instrument.wait_for_operation_complete()
    instrument.raise_for_errors()
    instrument.set_output(False)
    if waveform["action"] == "configure_and_start":
        instrument.arm_waveform()
        instrument.start_waveform()
        instrument.wait_for_operation_complete()
        instrument.raise_for_errors()


def _apply_6221_dc_connected(
    mapping_key: str,
    instrument,
    settings: dict[str, Any],
    rule: dict[str, Any],
) -> None:
    current_ma = settings.get("current_ma")
    if current_ma is not None:
        current_ma = _finite_6221("目标电流", current_ma)
        validate_safety_limit(mapping_key, current_ma, {mapping_key: rule})
    range_ma = settings.get("current_range_ma")
    if range_ma is not None:
        range_ma = _finite_6221("电流量程", range_ma)
        if range_ma <= 0:
            raise ValueError("电流量程必须大于 0")
    if settings.get("autorange") is True and range_ma is not None:
        raise ValueError("启用 autorange 时不能同时设置 current_range_ma")

    instrument.abort_waveform()
    output_before = bool(instrument.get_output())
    requested_output = settings.get("output")
    disruptive = bool(
        {"current_range_ma", "autorange", "output_response"} & set(settings)
    )
    requires_enable_confirmation = requested_output is True and (
        not output_before or disruptive
    )
    if requires_enable_confirmation and (
        current_ma is None or settings.get("confirm_output_enable") is not True
    ):
        raise ValueError("开启 Keithley 6221 直流输出必须提供电流并完成二次确认")
    if disruptive or requested_output is False:
        instrument.set_output(False)

    if current_ma is not None:
        instrument.set_current(current_ma / 1000.0)
    if "autorange" in settings:
        instrument.set_autorange(bool(settings["autorange"]))
    if range_ma is not None:
        if "autorange" not in settings:
            instrument.set_autorange(False)
        instrument.set_current_range(range_ma / 1000.0)
    if "compliance_v" in settings:
        instrument.set_compliance(
            _finite_6221("Compliance", settings["compliance_v"])
        )
    if "analog_filter" in settings:
        instrument.set_analog_filter(bool(settings["analog_filter"]))
    if "output_response" in settings:
        instrument.set_output_response(str(settings["output_response"]))
    if requested_output is True:
        instrument.set_output(True)
    instrument.wait_for_operation_complete()
    instrument.raise_for_errors()
