"""锁相放大器解调状态回读。"""

from __future__ import annotations

import math
from typing import Any

from lockin_amplifier import demod

from ..devices import DeviceRecord
from ..lockin_control import read_outputs



def _read_hf2_state(record: DeviceRecord, instrument, demod_idx: int) -> dict[str, Any]:
    sample = demod.read_demod_sample(instrument, demod_idx)
    base = instrument.demod_path(demod_idx)
    return {
        "type": record.type, "id": record.id, "label": record.label,
        "resource": record.resource, "short_resource": record.short_resource,
        "options": record.options, "demod_idx": demod_idx,
        "x": float(sample["x"]), "y": float(sample["y"]),
        "r": float(sample["r"]), "phase": math.degrees(float(sample["theta"])),
        "frequency": float(instrument.get_double(f"{base}/freq")),
        "enabled": bool(instrument.get_int(f"{base}/enable")),
        "sample_rate": float(instrument.get_double(f"{base}/rate")),
        "time_constant": float(instrument.get_double(f"{base}/timeconstant")),
        "order": int(instrument.get_int(f"{base}/order")),
        "harmonic": int(instrument.get_int(f"{base}/harmonic")),
        "phase_shift": float(instrument.get_double(f"{base}/phaseshift")),
        "oscillator": instrument.get_int(f"{base}/oscselect"),
        "shared_demodulators": [idx for idx in range(instrument.capabilities["demodulators"])
                                 if instrument.get_int(f"{instrument.demod_path(idx)}/oscselect") == instrument.get_int(f"{base}/oscselect")],
        "capabilities": instrument.capabilities,
        "input_select": instrument.get_int(f"{base}/adcselect"),
        **read_outputs(instrument, record.id, demod_idx),
    }
