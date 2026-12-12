"""控制目标目录、解析、回读与应用。"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import TYPE_CHECKING, Any, cast

from lockin_amplifier import demod

from .apply import _apply_generator_connected
from .base import ControlRevisionConflict, _connect, _switch_off_after_failure
from ..common import load_safety_limits, validate_safety_limit
from .current_source import (
    _apply_6221_dc_connected,
    _apply_6221_waveform_connected,
    _finite_float,
    _gs200_safety_rule,
    _normalize_6221_waveform,
    _raise_after_6221_error,
    _raise_after_gs200_error,
    _read_6221_state,
    _read_gs200_state,
)
from ..devices import ChannelRecord, DeviceRecord, short_resource
from ..instrument_config import (
    DeviceDefinition,
    Endpoint,
    load_device_definitions,
    load_mapping_document,
    public_device_library,
    public_physical_mappings,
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
from .lockin import _read_hf2_state
from ..lockin_control import apply_settings as apply_lockin_settings, capture as capture_lockin
from .read import _read_target_connected
from .scope import _read_scope_state
from .tec import _read_tec_state

if TYPE_CHECKING:
    from gs200 import GS200Instrument
    from sds_acquisition import SDSInstrument
    from tec_controller import TECInstrument
    from toptica_laser import DLCProInstrument

    from ..device_types import Lockin



_CONTROL_TYPES = {
    "signal_generator": ("generator", None),
    "gs200": ("current_source", None),
    "keithley_6221": ("current_source", None),
    "toptica_dlc_pro": ("laser", None),
    "sds_acquisition": ("scope", None),
    "tec_controller": ("tec", None),
    "lockin_amplifier": ("hf2", False),
}


def _short_device_resource(device: DeviceDefinition) -> str:
    if not device.resource:
        return str(device.connection.get("device_id", device.device_id))
    return short_resource(device.resource)


def _shared_aliases(mapping_key: str, mapping_document: dict[str, Any]) -> list[str]:
    for members in mapping_document["constraints"]["shared_channel_groups"].values():
        if mapping_key in members:
            return [key for key in members if key != mapping_key]
    return []


def list_control_targets() -> dict[str, Any]:
    """返回按 mapping.yaml 顺序排列的可控物理量，不访问任何硬件。"""
    library = public_device_library()
    mapping_document = public_physical_mappings()
    devices = load_device_definitions()
    limits = load_safety_limits()
    targets: list[dict[str, Any]] = []
    for mapping_key, config in mapping_document["mapping"].items():
        # rf_coil 是 Y_magnetic_field 的历史别名，控制页只保留一个入口。
        if mapping_key == "rf_coil":
            continue
        device_id = str(config.get("device_id", "")).strip()
        device = devices.get(device_id)
        if not device or device.instrument not in _CONTROL_TYPES:
            continue
        kind, forced_read_only = _CONTROL_TYPES[device.instrument]
        endpoint = Endpoint.from_dict(config.get("endpoint"))
        safety = dict(limits.get(mapping_key) or {})
        targets.append({
            "mapping_key": mapping_key,
            "label": str(config.get("label", mapping_key)),
            "description": "",
            "kind": kind,
            "device_id": device_id,
            "device_label": device.label,
            "model": device.model,
            "short_resource": _short_device_resource(device),
            "endpoint": (
                {"kind": endpoint.kind, "index": endpoint.index}
                if endpoint else None
            ),
            "shared_mapping_keys": (
                [] if mapping_key == "Y_magnetic_field"
                else _shared_aliases(mapping_key, mapping_document)
            ),
            "safety": safety,
            "read_only": bool(forced_read_only),
        })
    return {
        "device_library_revision": library["revision"],
        "physical_mapping_revision": mapping_document["revision"],
        "targets": targets,
    }


def _resolve_control_target(
    mapping_key: str,
    device_library_revision: str,
    physical_mapping_revision: str,
) -> tuple[dict[str, Any], DeviceDefinition, Endpoint | None]:
    catalog = list_control_targets()
    if (
        catalog["device_library_revision"] != device_library_revision
        or catalog["physical_mapping_revision"] != physical_mapping_revision
    ):
        raise ControlRevisionConflict("设备库或物理量映射已变化，请重新加载后再操作")
    target = next(
        (item for item in catalog["targets"] if item["mapping_key"] == mapping_key),
        None,
    )
    if target is None:
        raise KeyError(f"物理量 {mapping_key} 不存在或当前未映射")
    device = load_device_definitions()[target["device_id"]]
    endpoint_payload = target.get("endpoint")
    endpoint = Endpoint.from_dict(endpoint_payload)
    return target, device, endpoint


def _target_record(
    target: dict[str, Any], device: DeviceDefinition, endpoint: Endpoint | None
) -> DeviceRecord:
    type_by_instrument = {
        "signal_generator": device.model.upper(),
        "gs200": "GS200",
        "keithley_6221": "6221",
        "toptica_dlc_pro": "DLC_PRO",
        "sds_acquisition": "SDS",
        "tec_controller": "TEC103",
        "lockin_amplifier": device.model.upper(),
    }
    options = {"device_id": device.device_id, **device.connection}
    mapping = load_mapping_document()["mapping"][target["mapping_key"]]
    options.update({
        key: value
        for key, value in mapping.items()
        if key.endswith("_safety_key") or key in {
            "source_function", "remote_emission_control_enabled"
        }
    })
    options["mapping_key"] = target["mapping_key"]
    channel = []
    if endpoint and endpoint.kind == "channel":
        channel = [ChannelRecord(
            endpoint.index,
            target["mapping_key"],
            target["label"],
            mapping_keys=[target["mapping_key"], *target["shared_mapping_keys"]],
        )]
    if endpoint and endpoint.kind == "laser_channel":
        options["laser_channel"] = endpoint.index
    return DeviceRecord(
        id=device.device_id,
        type=type_by_instrument[device.instrument],
        label=device.label,
        resource=device.resource or "",
        short_resource=_short_device_resource(device),
        channels=channel,
        options=options,
    )


def read_control_target(
    mapping_key: str, device_library_revision: str, physical_mapping_revision: str
) -> dict[str, Any]:
    target, device, endpoint = _resolve_control_target(
        mapping_key, device_library_revision, physical_mapping_revision
    )
    record = _target_record(target, device, endpoint)
    instrument = _connect(record)
    try:
        try:
            snapshot = _read_target_connected(target, record, endpoint, instrument)
        except Exception as exc:
            if record.type == "6221":
                _raise_after_6221_error(instrument, exc)
            raise
    finally:
        instrument.disconnect()
    return {
        "target": target, "snapshot": snapshot,
        "read_at": datetime.now(timezone.utc).isoformat(),
    }


def apply_control_target_lockin(mapping_key: str, device_library_revision: str,
                                physical_mapping_revision: str, settings: dict) -> dict[str, Any]:
    target, device, endpoint = _resolve_control_target(mapping_key, device_library_revision, physical_mapping_revision)
    if device.instrument != "lockin_amplifier" or endpoint is None or endpoint.kind != "demod":
        raise ValueError("控制目标不是锁相放大器解调端点")
    record = _target_record(target, device, endpoint)
    instrument = cast("Lockin", _connect(record))
    try:
        apply_lockin_settings(instrument, device.device_id, endpoint.index, settings)
        try:
            snapshot = _read_hf2_state(record, instrument, endpoint.index)
        except Exception as exc:
            if "signal_output" in settings:
                try:
                    demod.set_output_enable(instrument, settings["signal_output"]["index"], False)
                except Exception as cleanup:
                    raise RuntimeError(f"{exc}；Signal Output 关闭失败，状态未知: {cleanup}") from exc
            raise
        return _control_response(target, snapshot)
    finally:
        instrument.disconnect()


def capture_control_target_lockin(mapping_key: str, device_library_revision: str,
                                  physical_mapping_revision: str, settings: dict, *, cancellation_check=None) -> dict:
    target, device, endpoint = _resolve_control_target(mapping_key, device_library_revision, physical_mapping_revision)
    if device.instrument != "lockin_amplifier" or endpoint is None or endpoint.kind != "demod":
        raise ValueError("采集目标不是锁相放大器解调端点")
    instrument = cast("Lockin", _connect(_target_record(target, device, endpoint)))
    try:
        return capture_lockin(instrument, device.device_id, endpoint.index, settings, cancellation_check=cancellation_check)
    finally:
        instrument.disconnect()


def read_control_targets(
    device_library_revision: str, physical_mapping_revision: str
) -> list[dict[str, Any]]:
    """在一次配置校验中顺序读取全部控制目标。"""
    catalog = list_control_targets()
    if (
        catalog["device_library_revision"] != device_library_revision
        or catalog["physical_mapping_revision"] != physical_mapping_revision
    ):
        raise ControlRevisionConflict("设备库或物理量映射已变化，请重新加载后再操作")
    results = []
    for target in catalog["targets"]:
        instrument = None
        try:
            device = load_device_definitions()[target["device_id"]]
            endpoint = Endpoint.from_dict(target.get("endpoint"))
            record = _target_record(target, device, endpoint)
            instrument = _connect(record)
            try:
                snapshot = _read_target_connected(target, record, endpoint, instrument)
            except Exception as exc:
                if record.type == "6221":
                    _raise_after_6221_error(instrument, exc)
                raise
            results.append(_control_response(target, snapshot))
        except Exception as exc:
            results.append({"target": target, "snapshot": None, "read_at": None, "error": str(exc)})
        finally:
            if instrument is not None:
                instrument.disconnect()
    return results


def _control_response(target: dict[str, Any], snapshot: dict[str, Any]) -> dict[str, Any]:
    return {
        "target": target, "snapshot": snapshot,
        "read_at": datetime.now(timezone.utc).isoformat(),
    }


def apply_control_target_generator(
    mapping_key: str, device_library_revision: str,
    physical_mapping_revision: str, settings: dict[str, Any]
) -> dict[str, Any]:
    target, device, endpoint = _resolve_control_target(
        mapping_key, device_library_revision, physical_mapping_revision
    )
    if target["kind"] != "generator" or endpoint is None or endpoint.kind != "channel":
        raise TypeError(f"{mapping_key} 不是信号发生器通道")
    record = _target_record(target, device, endpoint)
    instrument = _connect(record)
    try:
        try:
            _apply_generator_connected(target, record, instrument, dict(settings))
            snapshot = _read_target_connected(target, record, endpoint, instrument)
        except Exception as exc:
            _switch_off_after_failure(instrument, mapping_key, endpoint.index, exc)
            raise
    finally:
        instrument.disconnect()
    return _control_response(target, snapshot)


def apply_control_target_current_source(
    mapping_key: str, device_library_revision: str,
    physical_mapping_revision: str, settings: dict[str, Any]
) -> dict[str, Any]:
    target, device, endpoint = _resolve_control_target(
        mapping_key, device_library_revision, physical_mapping_revision
    )
    if target["kind"] != "current_source":
        raise TypeError(f"{mapping_key} 不是电流源")
    record = _target_record(target, device, endpoint)
    rule = _gs200_safety_rule(mapping_key)

    if record.type == "GS200":
        allowed = {"current_ma", "output", "confirm_output_enable"}
        unsupported = sorted(set(settings) - allowed)
        if unsupported:
            raise ValueError(
                "GS200 不支持 Keithley 6221 专属字段: " + ", ".join(unsupported)
            )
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
                    if current_ma is None or settings.get("confirm_output_enable") is not True:
                        raise ValueError("开启 GS200 输出必须提供电流并完成二次确认")
                if requested_output is False:
                    instrument.set_output(False)
                if current_ma is not None:
                    instrument.set_current(current_ma / 1000.0)
                if requested_output is True:
                    instrument.set_output(True)
                snapshot = _read_gs200_state(record, instrument)
            except Exception as exc:
                _raise_after_gs200_error(instrument, mapping_key, exc)
        finally:
            instrument.disconnect()
        return _control_response(target, snapshot)

    if record.type != "6221":
        raise TypeError(f"不支持的电流源型号: {record.type}")

    waveform = settings.get("waveform")
    dc_fields = set(settings) - {"waveform"}
    if waveform is not None and dc_fields:
        raise ValueError("Keithley 6221 的直流字段与 waveform 不能同时设置")
    if waveform is not None:
        normalized_waveform = _normalize_6221_waveform(
            mapping_key, dict(waveform), rule
        )
    elif not dc_fields:
        raise ValueError("Keithley 6221 设置至少需要一个直流字段或 waveform")
    else:
        normalized_waveform = None
        allowed = {
            "current_ma", "output", "confirm_output_enable",
            "current_range_ma", "autorange", "compliance_v",
            "analog_filter", "output_response",
        }
        unsupported = sorted(dc_fields - allowed)
        if unsupported:
            raise ValueError("Keithley 6221 不支持字段: " + ", ".join(unsupported))

    instrument = _connect(record)
    try:
        try:
            if normalized_waveform is not None:
                _apply_6221_waveform_connected(instrument, normalized_waveform)
            else:
                _apply_6221_dc_connected(mapping_key, instrument, settings, rule)
            snapshot = _read_6221_state(record, instrument)
        except Exception as exc:
            _raise_after_6221_error(instrument, exc)
    finally:
        instrument.disconnect()
    return _control_response(target, snapshot)


def apply_control_target_laser(
    mapping_key: str, device_library_revision: str,
    physical_mapping_revision: str, settings: dict[str, Any]
) -> dict[str, Any]:
    target, device, endpoint = _resolve_control_target(
        mapping_key, device_library_revision, physical_mapping_revision
    )
    if target["kind"] != "laser":
        raise TypeError(f"{mapping_key} 不是 DLC pro 激光器")
    record = _target_record(target, device, endpoint)
    rules = _laser_safety_rules(record)
    normalized = _normalize_laser_settings(record, settings, rules)
    instrument = cast("DLCProInstrument", _connect(record))
    try:
        before = _read_dlc_pro_state(record, instrument)
        _validate_laser_targets(normalized, before, rules)
        if "current_set_ma" in normalized:
            instrument.set_laser_current_ma(normalized["current_set_ma"])
        if "temperature_set_c" in normalized:
            instrument.set_laser_temperature_c(normalized["temperature_set_c"])
        _apply_laser_scan_targets(instrument, normalized, before, rules)
        if "scan_enabled" in normalized:
            instrument.set_scan_enabled(normalized["scan_enabled"])
        snapshot = _read_dlc_pro_state(record, instrument)
    except Exception as exc:
        _raise_laser_state_unknown(exc)
    finally:
        instrument.disconnect()
    return _control_response(target, snapshot)


def apply_control_target_emission(
    mapping_key: str, device_library_revision: str,
    physical_mapping_revision: str, settings: dict[str, Any]
) -> dict[str, Any]:
    target, device, endpoint = _resolve_control_target(
        mapping_key, device_library_revision, physical_mapping_revision
    )
    if target["kind"] != "laser":
        raise TypeError(f"{mapping_key} 不是 DLC pro 激光器")
    record = _target_record(target, device, endpoint)
    enabled = settings.get("enabled")
    if not isinstance(enabled, bool):
        raise TypeError("Emission 设置必须包含布尔值 enabled")
    remote_allowed = bool(record.options.get("remote_emission_control_enabled", False))
    if enabled:
        if not remote_allowed:
            raise PermissionError("远程 Emission ON 当前未在设备库中开放")
        if settings.get("safety_acknowledged") is not True or settings.get("confirm_emission_enable") is not True:
            raise ValueError("开启 Emission 必须完成两次安全确认")
        expected = str(record.options.get("controller_serial", record.id))
        if settings.get("confirmation_text") != expected:
            raise ValueError(f"开启 Emission 必须输入 {expected}")
    instrument = cast("DLCProInstrument", _connect(record))
    try:
        before = _read_dlc_pro_state(record, instrument)
        if enabled:
            _validate_emission_preconditions(before, _laser_safety_rules(record))
        instrument.set_emission(enabled, remote_enable_allowed=remote_allowed)
        snapshot = _read_dlc_pro_state(record, instrument)
    except Exception as exc:
        _raise_laser_state_unknown(exc)
    finally:
        instrument.disconnect()
    return _control_response(target, snapshot)


def apply_control_target_tec(
    mapping_key: str, device_library_revision: str,
    physical_mapping_revision: str, settings: dict[str, Any]
) -> dict[str, Any]:
    target, device, endpoint = _resolve_control_target(
        mapping_key, device_library_revision, physical_mapping_revision
    )
    if target["kind"] != "tec" or endpoint is None or endpoint.kind != "channel":
        raise TypeError(f"{mapping_key} 不是 TEC 温控通道")
    if set(settings) != {"target_temperature_c"}:
        raise ValueError("TEC 控制页只允许设置目标温度")
    value = float(settings["target_temperature_c"])
    validate_safety_limit(mapping_key, value, load_safety_limits())
    record = _target_record(target, device, endpoint)
    instrument = cast("TECInstrument", _connect(record))
    try:
        instrument.set_target_temperature(value, endpoint.index)
        snapshot = _read_tec_state(record, instrument, endpoint.index)
    finally:
        instrument.disconnect()
    return _control_response(target, snapshot)


def apply_control_target_scope(
    mapping_key: str, device_library_revision: str,
    physical_mapping_revision: str, settings: dict[str, Any]
) -> dict[str, Any]:
    target, device, endpoint = _resolve_control_target(
        mapping_key, device_library_revision, physical_mapping_revision
    )
    if target["kind"] != "scope":
        raise TypeError(f"{mapping_key} 不是 SDS 示波器")
    record = _target_record(target, device, endpoint)
    instrument = cast("SDSInstrument", _connect(record))
    try:
        if settings.get("sampling_rate") is not None:
            instrument.set_sampling_rate(float(settings["sampling_rate"]))
        if settings.get("memory_depth"):
            instrument.set_memory_depth(str(settings["memory_depth"]))
        if settings.get("acquire_type"):
            instrument.set_acquire_type(str(settings["acquire_type"]), settings.get("acquire_type_param"))
        if settings.get("timebase_scale") is not None:
            instrument.set_timebase_scale(float(settings["timebase_scale"]))
        if settings.get("timebase_delay") is not None:
            instrument.set_timebase_delay(float(settings["timebase_delay"]))
        for channel in settings.get("channels", []):
            number = int(channel["number"])
            for key, setter in (("enabled", instrument.set_channel_state), ("scale", instrument.set_channel_scale), ("offset", instrument.set_channel_offset), ("coupling", instrument.set_channel_coupling), ("impedance", instrument.set_channel_impedance), ("probe", instrument.set_channel_probe)):
                if key in channel:
                    setter(number, channel[key])
        trigger = settings.get("trigger", {})
        for key, setter in (("mode", instrument.set_trigger_mode), ("type", instrument.set_trigger_type), ("source", instrument.set_trigger_source), ("slope", instrument.set_trigger_slope), ("level", instrument.set_trigger_level)):
            if key in trigger:
                setter(trigger[key])
        snapshot = _read_scope_state(record, instrument)
    finally:
        instrument.disconnect()
    return _control_response(target, snapshot)
