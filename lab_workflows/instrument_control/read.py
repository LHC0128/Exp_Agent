"""按设备类型连接并回读状态。"""

from __future__ import annotations

from typing import Any

from .base import _connect
from .current_source import (
    _gs200_mapping_key,
    _raise_after_6221_error,
    _raise_after_gs200_error,
    _read_6221_state,
    _read_gs200_state,
)
from ..devices import DeviceRecord, find_device
from .generator import _read_generator_channel
from ..instrument_config import Endpoint
from .laser import _raise_laser_state_unknown, _read_dlc_pro_state
from .lockin import _read_hf2_state
from .scope import _read_scope_state
from .tec import _read_tec_state



def read_device(device_id: str) -> dict[str, Any]:
    """连接设备并返回页面需要的完整状态。"""
    record = find_device(device_id)
    instrument = _connect(record)
    try:
        if record.type == "DLC_PRO":
            try:
                return _read_dlc_pro_state(record, instrument)
            except Exception as exc:
                _raise_laser_state_unknown(exc)

        if record.type == "GS200":
            try:
                return _read_gs200_state(record, instrument)
            except Exception as exc:
                _raise_after_gs200_error(
                    instrument,
                    _gs200_mapping_key(record),
                    exc,
                )

        if record.type == "6221":
            try:
                return _read_6221_state(record, instrument)
            except Exception as exc:
                _raise_after_6221_error(instrument, exc)

        if record.type in {"DG4000", "DG900"}:
            channels = [
                _read_generator_channel(instrument, record.type, channel)
                for channel in record.channels
            ]
            return {
                **record.to_dict(),
                "idn": instrument.idn(),
                "reference_clock": instrument.get_ref_clock_source(),
                "channels": channels,
            }

        channels = [
            {
                "number": number,
                "label": f"CH{number}",
                "enabled": instrument.get_channel_state(number),
                "scale": instrument.get_channel_scale(number),
                "offset": instrument.get_channel_offset(number),
                "coupling": instrument.get_channel_coupling(number),
                "impedance": instrument.get_channel_impedance(number),
                "probe": instrument.get_channel_probe(number),
            }
            for number in range(1, 5)
        ]
        return {
            **record.to_dict(),
            "idn": instrument.idn(),
            "sampling_rate": instrument.get_sampling_rate(),
            "memory_depth": instrument.get_memory_depth(),
            "acquire_type": instrument.get_acquire_type(),
            "timebase_scale": instrument.get_timebase_scale(),
            "timebase_delay": instrument.get_timebase_delay(),
            "channels": channels,
            "trigger": {
                "mode": instrument.get_trigger_mode(),
                "type": instrument.get_trigger_type(),
                "source": instrument.get_trigger_source(),
                "slope": instrument.get_trigger_slope(),
                "level": instrument.get_trigger_level(),
            },
        }
    finally:
        instrument.disconnect()


def _read_target_connected(
    target: dict[str, Any], record: DeviceRecord, endpoint: Endpoint | None, instrument
) -> dict[str, Any]:
    if target["kind"] == "generator":
        if endpoint is None or endpoint.kind != "channel":
            raise TypeError(f"{target['mapping_key']} 缺少信号源通道端点")
        return {
            **record.to_dict(), "idn": instrument.idn(),
            "reference_clock": instrument.get_ref_clock_source(),
            "channels": [_read_generator_channel(instrument, record.type, record.channels[0])],
        }
    if target["kind"] == "current_source":
        if record.type == "GS200":
            return _read_gs200_state(record, instrument)
        if record.type == "6221":
            return _read_6221_state(record, instrument)
        raise TypeError(f"不支持的电流源型号: {record.type}")
    if target["kind"] == "laser":
        return _read_dlc_pro_state(record, instrument)
    if target["kind"] == "scope":
        return _read_scope_state(record, instrument)
    if target["kind"] == "tec":
        if endpoint is None or endpoint.kind != "channel":
            raise TypeError(f"{target['mapping_key']} 缺少 TEC 通道端点")
        return _read_tec_state(record, instrument, endpoint.index)
    if target["kind"] == "hf2":
        if endpoint is None or endpoint.kind != "demod":
            raise TypeError(f"{target['mapping_key']} 缺少 HF2 Demod 端点")
        return _read_hf2_state(record, instrument, endpoint.index)
    raise TypeError(f"不支持的控制目标类型: {target['kind']}")
