"""信号发生器通道回读、波形与调制写入原语。"""

from __future__ import annotations

from typing import Any

from signal_generator.types import normalize_output_load

from .base import _canonical_shape, _optional_query



def _read_modulation(instrument, device_type: str, channel: int,
                     errors: list[dict[str, str]]) -> dict[str, Any]:
    state = {
        "enabled": False,
        "type": None,
        "source": None,
        "internal_frequency": None,
        "internal_function": None,
        "am_depth": None,
        "fm_deviation": None,
        "pm_deviation": None,
        "fsk_frequency": None,
        "fsk_rate": None,
        "fsk_polarity": None,
        "pwm_duty_deviation": None,
    }
    if device_type == "DG4000":
        state["enabled"] = _optional_query(
            errors, "mod.enabled", lambda: instrument.get_mod_state(channel), False
        )
        state["type"] = _optional_query(
            errors, "mod.type", lambda: instrument.get_mod_type(channel)
        )
    else:
        for mod_type in instrument.MOD_TYPES:
            enabled = _optional_query(
                errors,
                f"mod.{mod_type}.enabled",
                lambda current=mod_type: instrument.get_mod_type_state(current, channel),
                False,
            )
            if enabled and state["type"] is None:
                state["enabled"] = True
                state["type"] = mod_type

    mod_type = state["type"]
    if not mod_type:
        return state

    if device_type == "DG4000":
        source_getters = {
            "AM": instrument.get_mod_am_source,
            "FM": instrument.get_mod_fm_source,
            "PM": instrument.get_mod_pm_source,
            "FSKey": instrument.get_mod_fsk_source,
            "PWM": instrument.get_mod_pwm_source,
        }
        frequency_getters = {
            "AM": instrument.get_mod_am_internal_freq,
            "FM": instrument.get_mod_fm_internal_freq,
            "PM": instrument.get_mod_pm_internal_freq,
            "FSKey": instrument.get_mod_fsk_rate,
            "PWM": instrument.get_mod_pwm_internal_freq,
        }
        function_getters = {
            "AM": instrument.get_mod_am_internal_func,
            "FM": instrument.get_mod_fm_internal_func,
            "PM": instrument.get_mod_pm_internal_func,
            "PWM": instrument.get_mod_pwm_internal_func,
        }
        source_getter = source_getters.get(mod_type)
        frequency_getter = frequency_getters.get(mod_type)
        function_getter = function_getters.get(mod_type)
        if source_getter:
            state["source"] = _optional_query(
                errors, "mod.source", lambda: source_getter(channel)
            )
        if frequency_getter and state["source"] != "EXTernal":
            state["internal_frequency"] = _optional_query(
                errors, "mod.internal_frequency", lambda: frequency_getter(channel)
            )
        if function_getter and state["source"] != "EXTernal":
            state["internal_function"] = _optional_query(
                errors, "mod.internal_function", lambda: function_getter(channel)
            )
    else:
        state["source"] = _optional_query(
            errors,
            "mod.source",
            lambda: instrument.get_mod_source(channel),
        )
        if state["source"] != "EXTernal":
            state["internal_frequency"] = _optional_query(
                errors,
                "mod.internal_frequency",
                lambda: instrument.get_mod_internal_frequency(mod_type, channel),
            )
        if mod_type != "FSKey" and state["source"] != "EXTernal":
            state["internal_function"] = _optional_query(
                errors,
                "mod.internal_function",
                lambda: instrument.get_mod_internal_function(mod_type, channel),
            )

    value_getters = {
        "AM": ("am_depth", instrument.get_mod_am_depth),
        "FM": ("fm_deviation", instrument.get_mod_fm_deviation),
        "PM": ("pm_deviation", instrument.get_mod_pm_deviation),
        "FSKey": ("fsk_frequency", instrument.get_mod_fsk_frequency),
        "PWM": ("pwm_duty_deviation", instrument.get_mod_pwm_deviation_dcycle),
    }
    field_getter = value_getters.get(mod_type)
    if field_getter:
        field, getter = field_getter
        state[field] = _optional_query(
            errors, f"mod.{field}", lambda: getter(channel)
        )
    if mod_type == "FSKey":
        state["fsk_rate"] = state["internal_frequency"]
        state["fsk_polarity"] = _optional_query(
            errors,
            "mod.fsk_polarity",
            lambda: instrument.get_mod_fsk_polarity(channel),
        )
    return state


def _read_burst(instrument, channel: int,
                errors: list[dict[str, str]]) -> dict[str, Any]:
    getters = {
        "enabled": instrument.get_burst_state,
        "mode": instrument.get_burst_mode,
        "ncycles": instrument.get_burst_ncycles,
        "phase": instrument.get_burst_phase,
        "period": instrument.get_burst_period,
        "delay": instrument.get_burst_delay,
        "trigger_source": instrument.get_burst_trigger_source,
        "trigger_slope": instrument.get_burst_trigger_slope,
    }
    return {
        field: _optional_query(
            errors,
            f"burst.{field}",
            lambda current=getter: current(channel),
            False if field == "enabled" else None,
        )
        for field, getter in getters.items()
    }


def _read_generator_channel(instrument, device_type: str, channel) -> dict[str, Any]:
    errors: list[dict[str, str]] = []
    if device_type == "DG900":
        waveform = instrument.get_wave_parameters(channel.number)
        shape = _canonical_shape(str(waveform["shape"]))
        state = {
            **waveform,
            "shape": shape,
            "voltage_unit": _optional_query(
                errors, "voltage_unit",
                lambda: instrument.get_voltage_unit(channel.number),
            ),
            "load": _optional_query(
                errors, "load",
                lambda: instrument.get_output_load(channel.number),
            ),
        }
    else:
        shape = _canonical_shape(instrument.get_shape(channel.number))
        if shape == "DC":
            # 使用型号驱动的 DC 查询路径；该值是仪器报告值，不等同于
            # 示波器测得的物理输出电压。
            offset = _optional_query(
                errors, "offset",
                lambda: instrument.get_dc_voltage(channel.number),
            )
        else:
            offset = instrument.get_offset(channel.number)
        state = {
            "shape": shape,
            "frequency": instrument.get_frequency(channel.number),
            "amplitude": instrument.get_amplitude(channel.number),
            "offset": offset,
            "phase": instrument.get_phase_adjust(channel.number),
            "voltage_unit": instrument.get_voltage_unit(channel.number),
            "load": instrument.get_output_load(channel.number),
        }
    state.update({
        "number": channel.number,
        "mapping_key": channel.mapping_key,
        "mapping_keys": list(
            getattr(channel, "mapping_keys", [channel.mapping_key])
        ),
        "label": channel.label,
        "read_only": channel.read_only,
        "output": instrument.get_output(channel.number),
        "square_duty": None,
        "ramp_symmetry": None,
        "pulse_width": None,
        "pulse_delay": None,
    })
    if shape.startswith("SQU"):
        state["square_duty"] = _optional_query(
            errors, "square_duty",
            lambda: instrument.get_square_dcycle(channel.number),
        )
    elif shape.startswith("RAMP"):
        state["ramp_symmetry"] = _optional_query(
            errors, "ramp_symmetry",
            lambda: instrument.get_ramp_symmetry(channel.number),
        )
    elif shape.startswith("PULS"):
        state["pulse_width"] = _optional_query(
            errors, "pulse_width",
            lambda: instrument.get_pulse_width(channel.number),
        )
        if device_type == "DG4000":
            state["pulse_delay"] = _optional_query(
                errors, "pulse_delay",
                lambda: instrument.get_pulse_delay(channel.number),
            )
    state["mod"] = _read_modulation(
        instrument, device_type, channel.number, errors
    )
    state["burst"] = _read_burst(instrument, channel.number, errors)
    state["readback_errors"] = errors
    return state


def _apply_basic_waveform(instrument, device_type: str, channel: int,
                          settings: dict[str, Any]) -> None:
    shape = settings.get("shape")
    is_dc = str(shape).upper() == "DC"
    # DC 波形只有偏置电压有效；非 DC 波形不解析 offset。
    dc_voltage = float(settings.get("offset") or 0.0) if is_dc else 0.0
    # 所有幅度写入均已按 Vpp 校验，先统一单位和负载，最后恢复显示单位。
    instrument.set_voltage_unit("VPP", channel)
    if settings.get("load") is not None:
        instrument.set_output_load(normalize_output_load(settings["load"]), channel)
    if shape:
        if is_dc:
            # DC 波形只有偏置电压有效。DG900 用 :APPLy:DC 写电平；
            # DG4000 在其他基础配置之后选择 DC 并使用 APPLy:USER。
            # 这里只写电平（setup_dc 会顺带开输出），输出开关由调用方随后单独设置。
            if device_type == "DG900":
                instrument.set_dc_voltage(dc_voltage, channel)
        else:
            instrument.set_shape(str(shape), channel)
    if not is_dc:
        setters = (
            ("frequency", instrument.set_frequency),
            ("amplitude", instrument.set_amplitude),
            ("offset", instrument.set_offset),
        )
        for key, setter in setters:
            if settings.get(key) is not None:
                setter(float(settings[key]), channel)
        if settings.get("phase") is not None:
            phase_setter = (
                instrument.set_phase
                if device_type == "DG900"
                else instrument.set_phase_adjust
            )
            phase_setter(float(settings["phase"]), channel)
    waveform_specific = [
        ("square_duty", instrument.set_square_dcycle),
        ("ramp_symmetry", instrument.set_ramp_symmetry),
        ("pulse_width", instrument.set_pulse_width),
    ]
    if device_type == "DG4000":
        waveform_specific.append(("pulse_delay", instrument.set_pulse_delay))
    for key, setter in waveform_specific:
        if not (is_dc and device_type == "DG4000") and settings.get(key) is not None:
            setter(float(settings[key]), channel)
    if settings.get("voltage_unit"):
        instrument.set_voltage_unit(settings["voltage_unit"], channel)
    if is_dc and device_type == "DG4000":
        instrument.set_shape("DC", channel)
        instrument.set_dc_voltage(dc_voltage, channel)


def _apply_modulation(instrument, device_type: str, channel: int,
                      mod: dict[str, Any]) -> None:
    mod_type = mod.get("type") or "AM"
    if str(mod_type).upper() == "FSK":
        mod_type = "FSKey"
    source = mod.get("source") or "INTernal"

    if device_type == "DG4000":
        instrument.set_mod_type(mod_type, channel)
        source_setters = {
            "AM": instrument.set_mod_am_source,
            "FM": instrument.set_mod_fm_source,
            "PM": instrument.set_mod_pm_source,
            "FSKey": instrument.set_mod_fsk_source,
            "PWM": instrument.set_mod_pwm_source,
        }
        source_setters[mod_type](source, channel)
    else:
        instrument.set_mod_type(mod_type, channel)
        instrument.set_mod_source(source, channel)

    values = {
        "AM": ("am_depth", instrument.set_mod_am_depth),
        "FM": ("fm_deviation", instrument.set_mod_fm_deviation),
        "PM": ("pm_deviation", instrument.set_mod_pm_deviation),
        "FSKey": ("fsk_frequency", instrument.set_mod_fsk_frequency),
        "PWM": ("pwm_duty_deviation", instrument.set_mod_pwm_deviation_dcycle),
    }
    key, setter = values[mod_type]
    if mod.get(key) is not None:
        setter(float(mod[key]), channel)

    internal_frequency = mod.get("internal_frequency")
    if mod_type == "FSKey" and mod.get("fsk_rate") is not None:
        internal_frequency = mod["fsk_rate"]
    if source != "EXTernal" and internal_frequency is not None:
        if device_type == "DG900":
            instrument.set_mod_internal_frequency(
                mod_type, float(internal_frequency), channel
            )
        else:
            frequency_setters = {
                "AM": instrument.set_mod_am_internal_freq,
                "FM": instrument.set_mod_fm_internal_freq,
                "PM": instrument.set_mod_pm_internal_freq,
                "FSKey": instrument.set_mod_fsk_rate,
                "PWM": instrument.set_mod_pwm_internal_freq,
            }
            frequency_setters[mod_type](float(internal_frequency), channel)

    internal_function = mod.get("internal_function")
    if (source != "EXTernal" and internal_function
            and mod_type != "FSKey"):
        if device_type == "DG900":
            instrument.set_mod_internal_function(
                mod_type, internal_function, channel
            )
        else:
            function_setters = {
                "AM": instrument.set_mod_am_internal_func,
                "FM": instrument.set_mod_fm_internal_func,
                "PM": instrument.set_mod_pm_internal_func,
                "PWM": instrument.set_mod_pwm_internal_func,
            }
            function_setters[mod_type](internal_function, channel)
    if mod_type == "FSKey" and mod.get("fsk_polarity"):
        instrument.set_mod_fsk_polarity(mod["fsk_polarity"], channel)


def _apply_burst(instrument, channel: int, burst: dict[str, Any]) -> None:
    values = (
        ("mode", instrument.set_burst_mode, str),
        ("ncycles", instrument.set_burst_ncycles, lambda value: value),
        ("phase", instrument.set_burst_phase, float),
        ("period", instrument.set_burst_period, float),
        ("delay", instrument.set_burst_delay, float),
        ("trigger_source", instrument.set_burst_trigger_source, str),
        ("trigger_slope", instrument.set_burst_trigger_slope, str),
    )
    for key, setter, convert in values:
        if burst.get(key) is not None:
            setter(convert(burst[key]), channel)
