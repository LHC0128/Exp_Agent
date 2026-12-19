"""按设备类型连接并回读状态。"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, cast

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
from .lockin import _read_hf2_state, _read_lockin_output_state
from .scope import _read_scope_state
from .tec import _read_tec_state

if TYPE_CHECKING:
    from sds_acquisition import SDSInstrument

    from ..device_types import SignalGenerator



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
            generator = cast("SignalGenerator", instrument)
            return {
                **record.to_dict(),
                "idn": generator.idn(),
                "reference_clock": generator.get_ref_clock_source(),
                "channels": channels,
            }

        # 其余设备沿用原分派，按 SDS 示波器回读。
        scope = cast("SDSInstrument", instrument)
        channels = [
            {
                "number": number,
                "label": f"CH{number}",
                "enabled": scope.get_channel_state(number),
                "scale": scope.get_channel_scale(number),
                "offset": scope.get_channel_offset(number),
                "coupling": scope.get_channel_coupling(number),
                "impedance": scope.get_channel_impedance(number),
                "probe": scope.get_channel_probe(number),
            }
            for number in range(1, 5)
        ]
        return {
            **record.to_dict(),
            "idn": scope.idn(),
            "sampling_rate": scope.get_sampling_rate(),
            "memory_depth": scope.get_memory_depth(),
            "acquire_type": scope.get_acquire_type(),
            "timebase_scale": scope.get_timebase_scale(),
            "timebase_delay": scope.get_timebase_delay(),
            "channels": channels,
            "trigger": {
                "mode": scope.get_trigger_mode(),
                "type": scope.get_trigger_type(),
                "source": scope.get_trigger_source(),
                "slope": scope.get_trigger_slope(),
                "level": scope.get_trigger_level(),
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
    if target["kind"] == "lockin_output":
        if endpoint is None or endpoint.kind != "signal_output":
            raise TypeError(f"{target['mapping_key']} 缺少锁相 Signal Output 端点")
        # 限值键同驱动层：映射键与 <设备库ID>_signal_output_<n>；record.id 即设备库 ID。
        return _read_lockin_output_state(
            record, instrument, endpoint.index, mapping_key=target["mapping_key"],
            safety_keys=[target["mapping_key"], f"{record.id}_signal_output_{endpoint.index}"],
            writable=not target["read_only"] and target["safety"].get("min") is not None,
        )
    raise TypeError(f"不支持的控制目标类型: {target['kind']}")
