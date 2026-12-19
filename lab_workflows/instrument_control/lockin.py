"""锁相放大器解调状态与信号输出端点回读。"""

from __future__ import annotations

import math
from typing import Any

from lockin_amplifier import demod

from ..devices import DeviceRecord
from ..lockin_control import read_outputs
from ..steps.field_drive import _DEFAULT_MIXER, installed_lockin_options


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


def _output_mixers(instrument) -> tuple[int, ...]:
    """信号输出的混频分量编号；无 MF-MD 的 MFLI 用 1 号分量（与 ``MfliOutputDrive`` 一致）。"""
    demods = int(instrument.capabilities["demodulators"])
    if instrument.model == "MFLI" and demods == 1:
        return (1,)
    return tuple(range(demods))


def _read_lockin_output_state(
    record: DeviceRecord, instrument, output_idx: int, *,
    mapping_key: str, safety_keys: list[str], writable: bool,
) -> dict[str, Any]:
    """只读回读一路锁相信号输出：开关、偏置、量程、各混频分量的幅度与频率、MF-MOD 状态。

    频率按混频分量所选振荡器读取；只读节点，不写任何解调器。``shared_demods`` 是与输出混频分量选了
    同一振荡器的其他解调器，改输出频率时它们的参考频率一并改变。
    """
    device_id = instrument.device_id
    path = instrument.sig_out_path(output_idx)
    output_range = float(instrument.get_double(f"{path}/range"))
    factor = demod._output_voltage_factor(instrument, output_idx, output_range)
    mfli = instrument.model == "MFLI"
    mixers = []
    for mixer in _output_mixers(instrument):
        oscillator = int(instrument.get_int(f"/{device_id}/demods/{mixer}/oscselect"))
        mixers.append({
            "index": mixer,
            "enabled": bool(instrument.get_int(f"{path}/enables/{mixer}")),
            "amplitude_peak_v": float(instrument.get_double(f"{path}/amplitudes/{mixer}")) * factor,
            "oscillator": oscillator,
            "frequency_hz": float(instrument.get_double(f"/{device_id}/oscs/{oscillator}/freq")),
        })
    active = [item for item in mixers if item["enabled"] and item["amplitude_peak_v"] != 0.0]
    # MFLI 的正弦固定写 _DEFAULT_MIXER 分量；HF2 只读，以正在用的第一个分量为准。
    carrier = (active[0] if active and not mfli
               else next(item for item in mixers if item["index"] == _DEFAULT_MIXER))
    shared_demods = [
        idx for idx in range(int(instrument.capabilities["demodulators"]))
        if idx != carrier["index"]
        and int(instrument.get_int(f"{instrument.demod_path(idx)}/oscselect")) == carrier["oscillator"]
    ]
    mod_enabled = (
        bool(instrument.get_int(f"/{device_id}/mods/0/enable"))
        if mfli and "MOD" in installed_lockin_options(instrument.capabilities) else None
    )
    return {
        "type": "LOCKIN_SIGNAL_OUTPUT", "id": record.id, "label": record.label,
        "resource": record.resource, "short_resource": record.short_resource,
        "options": record.options, "model": instrument.model,
        "mapping_key": mapping_key, "output_index": output_idx,
        "enabled": bool(instrument.get_int(f"{path}/on")),
        "offset_v": float(instrument.get_double(f"{path}/offset")) * factor,
        "range_v": output_range,
        "autorange": bool(instrument.get_int(f"{path}/autorange")) if mfli else None,
        "load": ("50 Ohm" if instrument.get_int(f"{path}/imp50") else "HiZ") if mfli else "HiZ reference",
        "differential": bool(instrument.get_int(f"{path}/diff")) if mfli else False,
        "add": bool(instrument.get_int(f"{path}/add")),
        "mixers": mixers,
        "amplitude_vpp": 2.0 * sum(item["amplitude_peak_v"] for item in active),
        "frequency_hz": active[0]["frequency_hz"] if active else None,
        "mod_enabled": mod_enabled,
        "shared_demods": shared_demods,
        "max_frequency_hz": float(instrument.capabilities["max_frequency_hz"]),
        "safety_keys": list(safety_keys),
        "writable": writable,
    }
