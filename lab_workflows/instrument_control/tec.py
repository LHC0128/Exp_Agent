"""TEC103 温控状态回读。"""

from __future__ import annotations

import math
from typing import Any

from .current_source import _gs200_safety_rule
from ..devices import DeviceRecord



def _read_tec_state(record: DeviceRecord, instrument, channel: int) -> dict[str, Any]:
    mapping_key = str(record.options["mapping_key"])
    rule = _gs200_safety_rule(mapping_key)
    return {
        "type": "TEC103", "id": record.id, "label": record.label,
        "resource": record.resource, "short_resource": record.short_resource,
        "options": record.options, "channel": channel,
        "target_temperature_c": instrument.get_target_temperature(channel),
        "actual_temperature_c": (
            lambda value: value if math.isfinite(value) else None
        )(float(instrument.get_temperature(channel))),
        "enabled": instrument.get_enable(channel),
        "output_mode": instrument.get_output_mode(channel),
        "resistance_kohm": instrument.get_resistance(channel),
        "min_temperature_c": float(rule["min"]),
        "max_temperature_c": float(rule["max"]),
    }
