"""SDS 示波器状态回读。"""

from __future__ import annotations

from typing import Any

from ..devices import DeviceRecord



def _read_scope_state(record: DeviceRecord, instrument) -> dict[str, Any]:
    channels = [{
        "number": number,
        "label": f"CH{number}",
        "enabled": instrument.get_channel_state(number),
        "scale": instrument.get_channel_scale(number),
        "offset": instrument.get_channel_offset(number),
        "coupling": instrument.get_channel_coupling(number),
        "impedance": instrument.get_channel_impedance(number),
        "probe": instrument.get_channel_probe(number),
    } for number in range(1, 5)]
    return {
        **record.to_dict(), "idn": instrument.idn(),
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
