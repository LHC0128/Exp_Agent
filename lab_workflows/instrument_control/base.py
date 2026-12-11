"""设备连接与通用小工具。"""

from __future__ import annotations

from sds_acquisition import SDSInstrument
from tec_controller import TECInstrument

from ..common import load_safety_limits
from ..devices import (
    CURRENT_SOURCE_DRIVERS,
    DeviceRecord,
    DeviceRecord,
    LASER_DRIVERS,
    SIGNAL_GENERATOR_DRIVERS,
    create_lockin,
    signal_generator_load_policy,
)



class ControlRevisionConflict(RuntimeError):
    """控制请求基于的设备库或物理量映射已经过期。"""


class OutputShutdownFailed(RuntimeError):
    """写入失败后关闭输出也失败；输出状态未知，需人工核对。"""


def _switch_off_after_failure(instrument, mapping_key: str, channel: int, error: Exception) -> None:
    """按 output_off_on_error 关闭输出；关断失败时上报，原写入错误作为 __cause__。"""
    if not load_safety_limits().get(mapping_key, {}).get("output_off_on_error"):
        return
    try:
        instrument.set_output(False, channel)
    except Exception as off_error:
        raise OutputShutdownFailed(
            f"{error}；[安全收尾失败] {mapping_key} CH{channel} 关闭输出失败，"
            f"输出可能仍开启，请到设备页核对：{off_error}"
        ) from error


def _connect(record: DeviceRecord):
    if record.type in SIGNAL_GENERATOR_DRIVERS:
        instrument = SIGNAL_GENERATOR_DRIVERS[record.type](
            record.resource,
            load_policy=signal_generator_load_policy(record.resource, record.options.get("mapping_key")),
        )
    elif record.type in CURRENT_SOURCE_DRIVERS:
        instrument = CURRENT_SOURCE_DRIVERS[record.type](record.resource)
    elif record.type in LASER_DRIVERS:
        instrument = LASER_DRIVERS[record.type](
            record.resource,
            laser_channel=int(record.options.get("laser_channel", 1)),
            command_port=int(record.options.get("command_port", 1998)),
            monitoring_port=int(
                record.options.get("monitoring_port", 1999)
            ),
            timeout=float(record.options.get("timeout", 5.0)),
        )
    elif record.type == "SDS":
        instrument = SDSInstrument(record.resource)
    elif record.type == "TEC103":
        instrument = TECInstrument(
            record.resource,
            baudrate=int(record.options.get("baudrate", 38400)),
            timeout=float(record.options.get("timeout", 0.5)),
        )
    elif record.type in {"HF2", "MFLI"}:
        instrument = create_lockin({"instrument": "lockin_amplifier", "model": record.type, **record.options})
    else:
        raise ValueError(f"不支持的设备类型: {record.type}")
    instrument.connect()
    return instrument


def _optional_query(errors: list[dict[str, str]], field: str, query, default=None):
    try:
        return query()
    except Exception as exc:
        errors.append({"field": field, "message": str(exc)})
        return default


def _canonical_shape(value: str) -> str:
    normalized = value.strip().strip('"').upper()
    for prefix, name in (
        ("SIN", "SINusoid"),
        ("SQU", "SQUare"),
        ("RAMP", "RAMP"),
        ("PULS", "PULSe"),
        ("NOIS", "NOISe"),
        ("DC", "DC"),
        ("USER", "USER"),
        ("ARB", "ARBitrary"),
    ):
        if normalized.startswith(prefix):
            return name
    return value.strip().strip('"')
