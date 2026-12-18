"""设备页写入：幅度换算、安全校验与写后回读。"""

from __future__ import annotations

import math
from dataclasses import replace
from typing import TYPE_CHECKING, Any, cast

from signal_generator.types import normalize_output_load

from .base import _canonical_shape, _connect, _switch_off_after_failure
from ..common import load_safety_limits, validate_safety_limit
from .current_source import (
    _finite_float,
    _gs200_mapping_key,
    _gs200_safety_rule,
    _raise_after_gs200_error,
    _read_gs200_state,
)
from ..devices import DeviceRecord, find_device
from .generator import (
    _apply_basic_waveform,
    _apply_burst,
    _apply_modulation,
    _read_generator_channel,
)
from .laser import (
    _apply_laser_scan_targets,
    _laser_safety_rules,
    _normalize_laser_settings,
    _raise_laser_state_unknown,
    _read_dlc_pro_state,
    _validate_emission_preconditions,
    _validate_laser_targets,
)
from .read import read_device

if TYPE_CHECKING:
    from gs200 import GS200Instrument
    from sds_acquisition import SDSInstrument
    from toptica_laser import DLCProInstrument



def _generator_amplitude_vpp(settings: dict[str, Any]) -> float:
    """将幅度换算为 Vpp；偏置不参与交流幅度单位换算。"""
    unit = str(settings.get("voltage_unit") or "").strip().upper()
    if unit not in {"VPP", "VRMS", "DBM"}:
        raise ValueError("幅度单位未知，请先切换为 Vpp 并重新读取")
    if settings.get("amplitude") is None:
        raise ValueError("幅度回读不可用，请重新读取")
    value = float(settings["amplitude"])
    if not math.isfinite(value) or (unit != "DBM" and value < 0):
        raise ValueError("幅度必须是有限数值，Vpp/Vrms 不得为负")
    if unit == "VPP":
        return value
    # ponytail: 不估算脉冲边沿或任意波的 RMS；读取实际波形后再开放换算。
    factors = {"SINusoid": math.sqrt(8), "SQUare": 2.0, "RAMP": math.sqrt(12)}
    shape = _canonical_shape(str(settings.get("shape") or ""))
    if shape not in factors:
        raise ValueError("当前波形仅支持 Vpp；Vrms/dBm 支持正弦、方波和斜波")
    if unit == "DBM":
        load = settings.get("load")
        if load is None or normalize_output_load(load) == "INF":
            raise ValueError("dBm 需要明确的数值负载，不能使用高阻或未知负载")
        try:
            value = math.sqrt(float(load) / 1000) * 10 ** (value / 20)
        except OverflowError as exc:
            raise ValueError("dBm 换算后的电压超出范围") from exc
    value *= factors[shape]
    if not math.isfinite(value):
        raise ValueError("换算后的幅度必须是有限数值")
    return value


# 这些键的安全限值按峰峰值幅度（Vpp）定义，与实验代码一致；其余键按瞬时电平包络校验。
_VPP_AMPLITUDE_LIMIT_KEYS = frozenset({"Pump_modulation", "Probe_AOM_Carrier"})


def _validate_generator_output(mapping_key: str, settings: dict[str, Any]) -> None:
    limits = load_safety_limits()
    if "dc_voltage" in settings:
        voltage = float(settings["dc_voltage"])
        if not math.isfinite(voltage):
            raise ValueError("DC 电压必须是有限数值")
        validate_safety_limit(mapping_key, voltage, limits)
        return
    offset = float(settings["offset"])
    amplitude = float(settings["amplitude"])
    if not math.isfinite(offset) or not math.isfinite(amplitude):
        raise ValueError("偏置和幅度必须是有限数值")
    validate_safety_limit(mapping_key, offset, limits)
    if mapping_key in _VPP_AMPLITUDE_LIMIT_KEYS:
        validate_safety_limit(mapping_key, amplitude, limits)
        return
    validate_safety_limit(mapping_key, offset - amplitude / 2, limits)
    validate_safety_limit(mapping_key, offset + amplitude / 2, limits)


def _apply_generator_connected(
    target: dict[str, Any], record: DeviceRecord, instrument, settings: dict[str, Any]
) -> None:
    channel = record.channels[0].number
    current = _read_generator_channel(instrument, record.type, record.channels[0])
    settings = {key: value for key, value in settings.items() if value is not None}
    only_turning_off = settings == {"output": False}
    if not only_turning_off:
        unit = str(settings.get("voltage_unit") or current.get("voltage_unit") or "").strip().upper()
        if unit not in {"VPP", "VRMS", "DBM"}:
            raise ValueError("幅度单位未知，请先切换为 Vpp 并重新读取")
        merged = {**current, **settings, "voltage_unit": unit}
        is_dc = str(merged.get("shape")).upper() == "DC"
        if is_dc:
            unit = "VPP"
        if unit != "VPP":
            _generator_amplitude_vpp({**merged, "amplitude": 0.0})
        if set(settings) - {"voltage_unit"}:
            amplitude = 0.0 if is_dc else _generator_amplitude_vpp(
                merged if "amplitude" in settings else current
            )
            if merged.get("offset") is None:
                raise ValueError("偏置回读不可用，请重新读取")
            _validate_generator_output(
                target["mapping_key"], {"offset": merged["offset"], "amplitude": amplitude}
            )
            if "amplitude" in settings or "load" in settings:
                settings["amplitude"] = amplitude
            if is_dc:
                settings["shape"] = "DC"
        if merged.get("load") is not None:
            normalize_output_load(merged["load"])
        settings["voltage_unit"] = unit

    if record.type == "DG900":
        instrument.clear_status()
    dg4000_dc = (
        record.type == "DG4000"
        and str(settings.get("shape")).upper() == "DC"
    )
    if not dg4000_dc and not only_turning_off:
        _apply_basic_waveform(instrument, record.type, channel, settings)
    mod = dict(settings.get("mod") or {})
    burst = dict(settings.get("burst") or {})
    if mod.get("enabled") and burst.get("enabled"):
        selected = settings.get("target_mode")
        if selected == "mod":
            burst["enabled"] = False
        elif selected == "burst":
            mod["enabled"] = False
        else:
            raise ValueError("Mod 与 Burst 不能同时启用")
    if mod or burst:
        if record.type == "DG900":
            if burst.get("enabled"):
                instrument.disable_all_mod(channel)
                _apply_burst(instrument, channel, burst)
                instrument.set_burst_state(True, channel)
            elif mod.get("enabled"):
                instrument.set_burst_state(False, channel)
                instrument.disable_all_mod(channel)
                if (mod.get("type") or "AM") == "PWM" and not str(
                    settings.get("shape", current.get("shape", ""))
                ).upper().startswith("PULS"):
                    raise ValueError("PWM 调制要求基础波形为 PULSe")
                _apply_modulation(instrument, record.type, channel, mod)
                instrument.set_mod_type_state(mod.get("type") or "AM", True, channel)
            else:
                instrument.set_burst_state(False, channel)
                instrument.disable_all_mod(channel)
        else:
            if burst.get("enabled"):
                instrument.set_mod_state(False, channel)
                _apply_burst(instrument, channel, burst)
                instrument.set_burst_state(True, channel)
            elif mod.get("enabled"):
                instrument.set_burst_state(False, channel)
                if (mod.get("type") or "AM") == "PWM" and not str(
                    settings.get("shape", current.get("shape", ""))
                ).upper().startswith("PULS"):
                    raise ValueError("PWM 调制要求基础波形为 PULSe")
                _apply_modulation(instrument, record.type, channel, mod)
                instrument.set_mod_state(True, channel)
            else:
                instrument.set_burst_state(False, channel)
                instrument.set_mod_state(False, channel)
    if dg4000_dc:
        # 保持最终顺序为 FUNCtion DC、APPLy:USER、输出开关。
        _apply_basic_waveform(instrument, record.type, channel, settings)
    if "output" in settings:
        instrument.set_output(bool(settings["output"]), channel)
    elif current.get("output") is False:
        # 未请求改开关：原本关闭的通道写完后再显式关一次，不依赖 APPLy 类命令是否顺带开输出。
        instrument.set_output(False, channel)
    if record.type == "DG900":
        instrument.wait_for_operation_complete()
        instrument.raise_for_errors()


def apply_generator_channel(
    device_id: str,
    channel_number: int,
    settings: dict[str, Any],
) -> dict[str, Any]:
    record = find_device(device_id)
    channel = next((item for item in record.channels if item.number == channel_number), None)
    if not channel:
        raise KeyError(f"设备 {device_id} 没有 CH{channel_number}")
    if channel.read_only:
        raise PermissionError(f"{channel.label} 在通用设备页只读")
    if record.type not in {"DG4000", "DG900"}:
        raise TypeError("该接口仅用于信号发生器")
    mapping_key = str(settings.pop("mapping_key", "")).strip()
    if not mapping_key:
        if len(channel.mapping_keys) != 1:
            raise ValueError("共享通道写入前必须明确选择物理量语义")
        mapping_key = channel.mapping_keys[0]
    if mapping_key not in channel.mapping_keys:
        raise ValueError(
            f"{mapping_key} 未绑定到设备 {device_id} CH{channel_number}"
        )
    instrument = _connect(record)
    try:
        try:
            _apply_generator_connected(
                {"mapping_key": mapping_key},
                replace(record, channels=[channel]),
                instrument, dict(settings),
            )
        except Exception as exc:
            _switch_off_after_failure(instrument, mapping_key, channel_number, exc)
            raise
    finally:
        instrument.disconnect()
    return read_device(device_id)


def apply_current_source(
    device_id: str,
    settings: dict[str, Any],
) -> dict[str, Any]:
    """安全设置 GS200 主磁场电流和输出状态，并返回实际回读值。"""
    record = find_device(device_id)
    if record.type != "GS200":
        raise TypeError("该接口仅用于 GS200 电流源")
    unsupported = sorted(
        set(settings) - {"current_ma", "output", "confirm_output_enable"}
    )
    if unsupported:
        raise ValueError(
            "GS200 不支持 Keithley 6221 专属字段: " + ", ".join(unsupported)
        )
    if not settings or not ({"current_ma", "output"} & settings.keys()):
        raise ValueError("电流源设置至少需要 current_ma 或 output")
    mapping_key = _gs200_mapping_key(record)
    rule = _gs200_safety_rule(mapping_key)
    current_ma = settings.get("current_ma")
    if current_ma is not None:
        current_ma = _finite_float("目标电流", current_ma)
        validate_safety_limit(mapping_key, current_ma, {mapping_key: rule})

    instrument = cast("GS200Instrument", _connect(record))
    try:
        try:
            output_before = bool(instrument.get_output())
            requested_output = settings.get("output")
            if requested_output is True and not output_before:
                if current_ma is None:
                    raise ValueError("开启 GS200 输出时必须同时提供 current_ma")
                if settings.get("confirm_output_enable") is not True:
                    raise ValueError("开启 GS200 输出需要二次确认")

            if requested_output is False:
                instrument.set_output(False)

            if current_ma is not None:
                instrument.set_current(current_ma / 1000.0)
                source_function = str(instrument.get_source_function()).strip()
                if not source_function.upper().startswith("CURR"):
                    raise RuntimeError(
                        f"GS200 写入后仍处于 {source_function!r} 模式"
                    )
                actual_current_ma = _finite_float(
                    "电流回读值",
                    instrument.get_current(),
                    scale=1000.0,
                )
                validate_safety_limit(
                    mapping_key,
                    actual_current_ma,
                    {mapping_key: rule},
                )

            if requested_output is True:
                instrument.set_output(True)

            return _read_gs200_state(record, instrument)
        except Exception as exc:
            _raise_after_gs200_error(instrument, mapping_key, exc)
    finally:
        instrument.disconnect()


def apply_laser_settings(
    device_id: str,
    settings: dict[str, Any],
) -> dict[str, Any]:
    """安全设置 DLC pro 电流、温度、PZT 和扫描状态。"""
    record = find_device(device_id)
    if record.type != "DLC_PRO":
        raise TypeError("该接口仅用于 TOPTICA DLC pro 激光器")
    rules = _laser_safety_rules(record)
    normalized = _normalize_laser_settings(record, settings, rules)

    instrument = cast("DLCProInstrument", _connect(record))
    try:
        try:
            before = _read_dlc_pro_state(record, instrument)
        except Exception as exc:
            _raise_laser_state_unknown(exc)
        _validate_laser_targets(normalized, before, rules)

        try:
            if "current_set_ma" in normalized:
                instrument.set_laser_current_ma(
                    normalized["current_set_ma"]
                )
            if "temperature_set_c" in normalized:
                instrument.set_laser_temperature_c(
                    normalized["temperature_set_c"]
                )
            _apply_laser_scan_targets(
                instrument,
                normalized,
                before,
                rules,
            )
            if "scan_enabled" in normalized:
                instrument.set_scan_enabled(normalized["scan_enabled"])
            return _read_dlc_pro_state(record, instrument)
        except Exception as exc:
            _raise_laser_state_unknown(exc)
    finally:
        instrument.disconnect()


def apply_laser_emission(
    device_id: str,
    settings: dict[str, Any],
) -> dict[str, Any]:
    """通过独立高风险接口控制 Emission，并强制回读。"""
    allowed = {
        "enabled",
        "safety_acknowledged",
        "confirm_emission_enable",
        "confirmation_text",
    }
    unknown = set(settings) - allowed
    if unknown:
        raise ValueError(
            "Emission 设置包含未知字段: " + ", ".join(sorted(unknown))
        )
    if not isinstance(settings.get("enabled"), bool):
        raise TypeError("Emission 设置必须包含布尔值 enabled")

    record = find_device(device_id)
    if record.type != "DLC_PRO":
        raise TypeError("该接口仅用于 TOPTICA DLC pro 激光器")
    enabled = settings["enabled"]
    remote_allowed = bool(
        record.options.get("remote_emission_control_enabled", False)
    )
    if enabled:
        if not remote_allowed:
            raise PermissionError(
                "远程 Emission ON 默认禁用；确认 SI 模块、激光等级、"
                "联锁和警示回路后方可修改 mapping.yaml 开放"
            )
        if settings.get("safety_acknowledged") is not True:
            raise ValueError("开启 Emission 前必须勾选安全确认")
        if settings.get("confirm_emission_enable") is not True:
            raise ValueError("开启 Emission 需要再次确认")
        expected_text = str(
            record.options.get("controller_serial", record.id)
        )
        if settings.get("confirmation_text") != expected_text:
            raise ValueError(
                f"开启 Emission 必须输入 {expected_text}"
            )

    rules = _laser_safety_rules(record)
    instrument = cast("DLCProInstrument", _connect(record))
    try:
        try:
            before = _read_dlc_pro_state(record, instrument)
        except Exception as exc:
            _raise_laser_state_unknown(exc)
        if enabled:
            _validate_emission_preconditions(before, rules)
        try:
            instrument.set_emission(
                enabled,
                remote_enable_allowed=remote_allowed,
            )
            after = _read_dlc_pro_state(record, instrument)
            if (
                bool(after["emission"]) is not enabled
                or bool(after["laser_emission"]) is not enabled
            ):
                raise RuntimeError(
                    "Emission 最终回读与请求状态不一致"
                )
            return after
        except Exception as exc:
            _raise_laser_state_unknown(exc)
    finally:
        instrument.disconnect()


def apply_scope(device_id: str, settings: dict[str, Any]) -> dict[str, Any]:
    record = find_device(device_id)
    if record.type != "SDS":
        raise TypeError("该接口仅用于 SDS 示波器")
    instrument = cast("SDSInstrument", _connect(record))
    try:
        if settings.get("sampling_rate") is not None:
            instrument.set_sampling_rate(float(settings["sampling_rate"]))
        if settings.get("memory_depth"):
            instrument.set_memory_depth(str(settings["memory_depth"]))
        if settings.get("acquire_type"):
            instrument.set_acquire_type(
                str(settings["acquire_type"]), settings.get("acquire_type_param")
            )
        if settings.get("timebase_scale") is not None:
            instrument.set_timebase_scale(float(settings["timebase_scale"]))
        if settings.get("timebase_delay") is not None:
            instrument.set_timebase_delay(float(settings["timebase_delay"]))
        for channel in settings.get("channels", []):
            number = int(channel["number"])
            for key, setter in (
                ("enabled", instrument.set_channel_state),
                ("scale", instrument.set_channel_scale),
                ("offset", instrument.set_channel_offset),
                ("coupling", instrument.set_channel_coupling),
                ("impedance", instrument.set_channel_impedance),
                ("probe", instrument.set_channel_probe),
            ):
                if key in channel:
                    setter(number, channel[key])
        trigger = settings.get("trigger", {})
        for key, setter in (
            ("mode", instrument.set_trigger_mode),
            ("type", instrument.set_trigger_type),
            ("source", instrument.set_trigger_source),
            ("slope", instrument.set_trigger_slope),
            ("level", instrument.set_trigger_level),
        ):
            if key in trigger:
                setter(trigger[key])
    finally:
        instrument.disconnect()
    return read_device(device_id)
