"""控制目标目录、解析、回读与应用。"""

from __future__ import annotations

import math
from datetime import datetime, timezone
from typing import TYPE_CHECKING, Any, cast

from lockin_amplifier import demod

from .apply import _apply_generator_connected
from .base import ControlRevisionConflict, OutputShutdownFailed, _connect, _switch_off_after_failure
from ..common import load_safety_limits, validate_safety_limit, validate_safety_limits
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
    MAPPING_KEY_ALIASES,
    DeviceDefinition,
    Endpoint,
    load_device_definitions,
    load_mapping_document,
    public_device_library,
    public_physical_mappings,
    resolve_mapping,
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
from ..steps.field_drive import (
    _DEFAULT_MIXER,
    BACKEND_MFLI,
    DC,
    SINE,
    drive_limit_keys,
    endpoint_backend,
    mapping_entry,
    resolve_drive,
    sine_levels,
)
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


def _canonical(mapping_key: str) -> str:
    return MAPPING_KEY_ALIASES.get(mapping_key, mapping_key)


def canonical_mapping_items(mapping: dict[str, Any]) -> list[tuple[str, dict[str, Any]]]:
    """按映射顺序列出 ``(本名, 配置)``：别名并入本名，本名已登记时跳过别名，只登记别名时按本名列出。"""
    return [
        (_canonical(key), config) for key, config in mapping.items()
        if _canonical(key) == key or _canonical(key) not in mapping
    ]


def _stored_mapping(mapping: dict[str, Any], mapping_key: str) -> dict[str, Any]:
    """按本名取映射文件中的条目；只登记了别名时取别名条目。"""
    if mapping_key in mapping:
        return mapping[mapping_key]
    for alias, canonical in MAPPING_KEY_ALIASES.items():
        if canonical == mapping_key and alias in mapping:
            return mapping[alias]
    raise KeyError(f"物理量 {mapping_key} 不存在或当前未映射")


def _shared_aliases(mapping_key: str, mapping_document: dict[str, Any]) -> list[str]:
    """同一共享通道组里的其他物理量；``rf_coil`` 这类本名的别名不算独立物理量。"""
    for members in mapping_document["constraints"]["shared_channel_groups"].values():
        if mapping_key in members or any(_canonical(key) == mapping_key for key in members):
            return [key for key in members if _canonical(key) != mapping_key]
    return []


def _output_entry(device: DeviceDefinition, endpoint: Endpoint) -> dict[str, Any]:
    """信号输出端点的最小解析条目，字段与 ``resolve_mapping`` 一致，供驱动层判定后端与限值键。"""
    return {"instrument": device.instrument, "model": device.model,
            "device_library_id": device.device_id, "signal_output_idx": endpoint.index}


def _control_kind(device: DeviceDefinition, endpoint: Endpoint | None) -> tuple[str, bool]:
    """按设备类型与端点类型分派：锁相的 signal_output 端点是线圈驱动输出，与解调器读出分开。

    信号输出只有驱动层支持的 MFLI 可写，HF2 信号输出只读。
    """
    kind, forced_read_only = _CONTROL_TYPES[device.instrument]
    if device.instrument == "lockin_amplifier" and endpoint is not None and endpoint.kind == "signal_output":
        return "lockin_output", endpoint_backend(_output_entry(device, endpoint)) != BACKEND_MFLI
    return kind, bool(forced_read_only)


def _output_safety_keys(mapping_key: str, device: DeviceDefinition, endpoint: Endpoint) -> list[str]:
    """信号输出写入须同时满足的限值键：映射键与 ``<设备库ID>_signal_output_<n>``（同驱动层）。"""
    return [mapping_key, f"{device.device_id}_signal_output_{endpoint.index}"]


def _intersected_safety(keys: list[str], limits: dict[str, Any]) -> dict[str, Any]:
    """多条限值取交集；任一条未登记完整 min/max 时不给范围，只说明哪条缺失。"""
    rules = {key: dict(limits.get(key) or {}) for key in keys}
    missing = [key for key, rule in rules.items() if rule.get("min") is None or rule.get("max") is None]
    if missing:
        return {"description": f"未登记安全限值：{'、'.join(missing)}；写入已禁用"}
    return {
        "min": max(float(rule["min"]) for rule in rules.values()),
        "max": min(float(rule["max"]) for rule in rules.values()),
        "description": f"取 {'、'.join(keys)} 的交集",
    }


def list_control_targets() -> dict[str, Any]:
    """返回按 mapping.yaml 顺序排列的可控物理量，不访问任何硬件。

    别名（如 ``rf_coil``）不单列，统一按本名（``Y_magnetic_field``）显示。
    """
    library = public_device_library()
    mapping_document = public_physical_mappings()
    devices = load_device_definitions()
    limits = load_safety_limits()
    targets: list[dict[str, Any]] = []
    for mapping_key, config in canonical_mapping_items(mapping_document["mapping"]):
        device_id = str(config.get("device_id", "")).strip()
        device = devices.get(device_id)
        if not device or device.instrument not in _CONTROL_TYPES:
            continue
        endpoint = Endpoint.from_dict(config.get("endpoint"))
        kind, read_only = _control_kind(device, endpoint)
        if kind == "lockin_output":
            assert endpoint is not None
            safety = _intersected_safety(_output_safety_keys(mapping_key, device, endpoint), limits)
        else:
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
            "shared_mapping_keys": _shared_aliases(mapping_key, mapping_document),
            "safety": safety,
            "read_only": read_only,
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
    mapping_key = _canonical(mapping_key)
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
    mapping = _stored_mapping(load_mapping_document()["mapping"], target["mapping_key"])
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


def _mapped_signal_outputs(device_id: str) -> dict[int, str]:
    """该锁相上已映射为物理量的信号输出：``{输出索引: 物理量本名}``。"""
    result: dict[int, str] = {}
    for key, config in canonical_mapping_items(load_mapping_document()["mapping"]):
        endpoint = Endpoint.from_dict(config.get("endpoint"))
        if (str(config.get("device_id", "")).strip() == device_id
                and endpoint is not None and endpoint.kind == "signal_output"):
            result[endpoint.index] = key
    return result


def apply_control_target_lockin(mapping_key: str, device_library_revision: str,
                                physical_mapping_revision: str, settings: dict) -> dict[str, Any]:
    target, device, endpoint = _resolve_control_target(mapping_key, device_library_revision, physical_mapping_revision)
    if device.instrument != "lockin_amplifier" or endpoint is None or endpoint.kind != "demod":
        raise ValueError("控制目标不是锁相放大器解调端点")
    output = settings.get("signal_output")
    if output is not None and not (output.get("enabled") is False and set(output) <= {"index", "enabled"}):
        # 已映射成物理量的信号输出只经该物理量的卡片写入，限值按映射键与端口键取交集；关闭输出不受限。
        bound = _mapped_signal_outputs(device.device_id).get(int(output["index"]))
        if bound is not None:
            raise PermissionError(
                f"Signal Output {int(output['index']) + 1} 已映射为 {bound}，请在该物理量的控制卡片中设置")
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


def _finite_setting(name: str, value: Any) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise ValueError(f"{name} {value!r} 必须是有限数值")
    return float(value)


def _normalize_output_settings(settings: dict[str, Any]) -> dict[str, Any]:
    """校验锁相信号输出的设置组合，返回本次要写的量。

    - 只关输出：``{output: False}``，返回 ``{}``；
    - 直流：``{offset_v[, output: True]}``；沿用驱动层 ``set_dc``，非零开输出、严格零关输出；
    - 正弦：``{frequency_hz, amplitude_vpp[, offset_v, output]}``，``offset_v`` 缺省 0。

    直流与正弦不给 ``output`` 时返回 ``output: None``，表示保持仪器现在的开关状态。
    """
    allowed = ("offset_v", "output", "frequency_hz", "amplitude_vpp")
    unknown = sorted(set(settings) - set(allowed))
    if unknown:
        raise ValueError(f"锁相信号输出只支持 {'、'.join(allowed)}: " + ", ".join(unknown))
    offset, output = settings.get("offset_v"), settings.get("output")
    frequency, amplitude = settings.get("frequency_hz"), settings.get("amplitude_vpp")
    if output is not None and not isinstance(output, bool):
        raise TypeError("output 必须是布尔值")
    if frequency is not None or amplitude is not None:
        if frequency is None or amplitude is None:
            raise ValueError("正弦频率与幅度必须同时给出")
        result = {
            "frequency_hz": _finite_setting("正弦频率", frequency),
            "amplitude_vpp": _finite_setting("正弦幅度", amplitude),
            "offset_v": 0.0 if offset is None else _finite_setting("直流偏置", offset),
            "output": output,
        }
        if result["frequency_hz"] <= 0 or result["amplitude_vpp"] <= 0:
            raise ValueError("正弦频率与幅度必须大于 0")
        return result
    if offset is None:
        if output is None:
            raise ValueError("锁相信号输出设置至少提供 offset_v 或 output")
        if output:
            raise ValueError("开启输出须同时给出非零直流偏置，或正弦频率与幅度")
        return {}
    offset = _finite_setting("直流偏置", offset)
    if output is False and offset != 0.0:
        raise ValueError("非零直流偏置写入后即开启输出；只关闭输出时不要同时提交偏置")
    if output is True and offset == 0.0:
        raise ValueError("0 V 偏置会关闭输出；开启输出需要非零偏置")
    return {"offset_v": offset, "output": output}


def _check_output_request(keys: tuple[str, ...], device: DeviceDefinition, request: dict[str, Any]) -> None:
    """连接前校验全部电压点与频率上限：连上后才发现超限，会连带关掉正开着的输出。"""
    limits = load_safety_limits()
    for value in sine_levels(request.get("amplitude_vpp", 0.0), request["offset_v"]):
        validate_safety_limits(keys, value, limits)
    frequency, max_hz = request.get("frequency_hz"), device.capabilities.get("max_frequency_hz")
    if frequency is not None and max_hz is not None and frequency > float(max_hz):
        raise ValueError(f"正弦频率 {frequency:g} Hz 超出 {device.model} 上限 {float(max_hz):g} Hz")


def _output_oscillator(instrument: Lockin) -> int:
    """输出混频解调器当前选的振荡器；没有 MF-MD 的 MFLI 只有振荡器 0。"""
    if int(instrument.capabilities["demodulators"]) == 1:
        return 0
    return int(instrument.get_int(f"{instrument.demod_path(_DEFAULT_MIXER)}/oscselect"))


def _safe_off_after_failure(drive, mapping_key: str, error: Exception) -> None:
    """写入失败后经驱动 ``safe_off`` 关输出并归零；收尾也失败时上报。

    在写入异常的处理块内调用：收尾异常的 ``__context__`` 即原写入错误，异常链完整保留。
    """
    try:
        drive.safe_off()
    except Exception as off_error:
        raise OutputShutdownFailed(
            f"{error}；[安全收尾失败] {mapping_key} 信号输出关闭或归零失败，"
            f"输出可能仍开启，请到设备页核对：{off_error}"
        ) from off_error


def apply_control_target_lockin_output(
    mapping_key: str, device_library_revision: str,
    physical_mapping_revision: str, settings: dict[str, Any]
) -> dict[str, Any]:
    """经 ``field_drive.resolve_drive`` 写锁相信号输出（线圈驱动）的直流、正弦或关闭输出，写后回读。

    - 限值按映射键与 ``<设备库ID>_signal_output_<n>`` 取交集，连同频率上限在连接前先校验；
    - 直流与关输出只写信号输出节点；正弦另写混频解调器（Demod 2）及其所选振荡器的频率，
      与读出共用该振荡器时读出的参考频率一并改变；读出解调器的设置不写；
    - 写入失败时 ``safe_off`` 关输出并归零。
    """
    target, device, endpoint = _resolve_control_target(
        mapping_key, device_library_revision, physical_mapping_revision
    )
    if target["kind"] != "lockin_output" or endpoint is None or endpoint.kind != "signal_output":
        raise TypeError(f"{mapping_key} 不是锁相信号输出")
    if target["read_only"]:
        raise PermissionError(f"{target['mapping_key']} 映射到 {device.model} 信号输出，驱动层只支持 MFLI，只读")
    request = _normalize_output_settings(dict(settings))
    key = target["mapping_key"]
    mapping = resolve_mapping()
    if request:
        _check_output_request(drive_limit_keys(key, mapping_entry(mapping, key)), device, request)
    record = _target_record(target, device, endpoint)
    instrument = cast("Lockin", _connect(record))
    try:
        drive = resolve_drive(key, mapping=mapping, needs={DC, SINE}, devices={"lockin": instrument})
        oscillator = _output_oscillator(instrument) if "frequency_hz" in request else None
        if request and request["output"] is None:
            # 以仪器现在的状态为准：页面读过之后输出可能已在别处关掉，改数值不能顺带把它打开。
            request["output"] = bool(instrument.get_int(f"{instrument.sig_out_path(endpoint.index)}/on"))
            if oscillator is None and request["offset_v"] != 0.0 and not request["output"]:
                raise ValueError("输出现在关着，写入非零直流会打开它；请用「打开输出」")
        try:
            if "frequency_hz" in request:
                drive.start_sine(request["frequency_hz"], request["amplitude_vpp"], offset_v=request["offset_v"],
                                 output=request["output"], oscillator=oscillator)
            elif request:
                drive.set_dc(request["offset_v"])
            else:
                drive.set_output(False)
        except Exception as exc:
            _safe_off_after_failure(drive, key, exc)
            raise
        snapshot = _read_target_connected(target, record, endpoint, instrument)
    finally:
        instrument.disconnect()
    return _control_response(target, snapshot)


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
