"""新模式实验使用的稳定物理量键。

``temperature``（TEC）是可选映射：TEC103 正在升级、温控暂由外部处理，映射里没有该条目时实验按外部温控运行；
新 TEC 接回后只需恢复映射条目，实验自动重新程控。所以它不在下面的必需键组里，只列在 ``OPTIONAL_MAPPING_KEYS``。
"""

from __future__ import annotations

OPTIONAL_MAPPING_KEYS = ("temperature",)

FULL_HF2 = (
    "main_magnetic_field", "Z_magnetic_field", "X_magnetic_field",
    "Y_magnetic_field", "rf_coil", "Pump_laser_power",
    "Probe_laser_power", "Pump_modulation", "Time_sequence",
    "Temp_Switch", "lockin_demod0",
)
KEITHLEY_MAIN_FIELD = (*FULL_HF2, "keithley_6221_main_field")
KEITHLEY_OPTIMAL_CONTROL = (
    "main_magnetic_field", "keithley_6221_main_field", "Time_sequence_2",
    "X_magnetic_field", "rf_coil", "Pump_laser_power", "Probe_laser_power",
    "Pump_modulation", "Time_sequence", "Temp_Switch", "lockin_demod0",
)
KEITHLEY_OPTIMAL_CONTROL_XYZ_BALANCE = (
    "main_magnetic_field", "keithley_6221_main_field", "Time_sequence_2",
    "X_magnetic_field", "Y_magnetic_field", "Pump_laser_power",
    "Probe_laser_power", "Pump_modulation", "Time_sequence", "Temp_Switch",
    "lockin_demod0",
)
KEITHLEY_OPTIMAL_CONTROL_BALANCED_SENSITIVITY = (
    "main_magnetic_field", "keithley_6221_main_field", "Time_sequence_2",
    "X_magnetic_field", "Y_magnetic_field", "rf_coil", "Pump_laser_power",
    "Probe_laser_power", "Pump_modulation", "Time_sequence", "Temp_Switch",
    "lockin_demod0",
)
SCOPE = (
    "main_magnetic_field", "Z_magnetic_field", "X_magnetic_field",
    "Y_magnetic_field", "Pump_laser_power", "Probe_laser_power",
    "Pump_modulation", "Time_sequence", "Temp_Switch",
    "scope_waveform",
)
DIRECT_AW = (
    *FULL_HF2,
    "Time_sequence_2",
    "X_magnetic_field_AM",
    "Y_magnetic_field_AM",
)
NOISE_SPECTRUM_XY = (
    "main_magnetic_field", "Z_magnetic_field", "Time_sequence_2",
    "X_magnetic_field", "Y_magnetic_field", "Pump_laser_power",
    "Probe_laser_power", "Pump_modulation", "Time_sequence",
    "Temp_Switch", "lockin_demod0",
)
RF_SENSITIVITY_DIRECT_AW = NOISE_SPECTRUM_XY
PROBE_AM_NOISE_SPECTRUM_XY = (
    *NOISE_SPECTRUM_XY,
    "Probe_AOM_Carrier", "Probe_AOM_AM",
)
OPTIMAL_CONTROL = (*FULL_HF2, "Time_sequence_2")
DG4000_BIAS_OPTIMAL_CONTROL = tuple(
    key for key in OPTIMAL_CONTROL if key != "main_magnetic_field"
)
T2 = (
    "main_magnetic_field", "X_magnetic_field", "Y_magnetic_field",
    "Z_magnetic_field", "Time_sequence_2",
    "Pump_laser_power", "Probe_laser_power", "Pump_modulation",
    "Time_sequence", "Temp_Switch", "lockin_demod0",
    "scope_waveform",
)
STATIC_SENSITIVITY = (
    "main_magnetic_field", "X_magnetic_field", "Y_magnetic_field",
    "Z_magnetic_field", "Time_sequence_2", "Pump_laser_power",
    "Probe_laser_power", "Pump_modulation", "Time_sequence",
    "Temp_Switch", "lockin_demod0",
)


ARCHIVED_MAPPING_REQUIREMENTS: dict[str, tuple[str, ...]] = {
    "z-aw-waveform-scope-check": (
        "Z_magnetic_field",
        "Time_sequence_2",
        "scope_waveform",
    ),
    "z-aw-current-waveform-scope-check": (
        "Z_magnetic_field",
        "Time_sequence_2",
        "scope_waveform",
    ),
    "z-aw-closed-loop-waveform-correction": (
        "Z_magnetic_field",
        "Time_sequence_2",
        "scope_waveform",
    ),
    "z-coil-current-frequency-response": (
        "Z_magnetic_field",
        "Time_sequence_2",
        "scope_waveform",
    ),
    "mx-z-current-coupling-calibration": (*FULL_HF2, "scope_waveform"),
    "static-sensitivity-optimize-local": STATIC_SENSITIVITY,
    "mx-keithley-6221-main-field-calibration": KEITHLEY_MAIN_FIELD,
    "mx-keithley-6221-optimal-control-rf-sensitivity": KEITHLEY_OPTIMAL_CONTROL,
    "mx-keithley-6221-optimal-control-xyz-balance": KEITHLEY_OPTIMAL_CONTROL_XYZ_BALANCE,
    "mx-keithley-6221-optimal-control-balanced-sensitivity": KEITHLEY_OPTIMAL_CONTROL_BALANCED_SENSITIVITY,
    "mx-main-field-noise-spectrum": FULL_HF2,
    "mx-xy-residual-field-calibration": SCOPE,
    "mx-y-rf-sensitivity-drift": FULL_HF2,
    "mx-z-noise-spectrum": FULL_HF2,
    "mx-z-optimal-control-xy-rf-sensitivity": OPTIMAL_CONTROL,
    "mx-z-optimal-control-xy-noise-spectrum": OPTIMAL_CONTROL,
    "mx-z-optimal-control-xy-leakage-response": OPTIMAL_CONTROL,
    "mx-z-optimal-control-xy-rf-phase-response": OPTIMAL_CONTROL,
    "mx-z-optimal-control-xyz-balance": OPTIMAL_CONTROL,
    "mx-z-optimal-control-dg4000-bias-xyz-balance": DG4000_BIAS_OPTIMAL_CONTROL,
    "rf-sensitivity-aw-r": RF_SENSITIVITY_DIRECT_AW,
}


ARBITRARY_MAPPING_KEYS: dict[str, tuple[str, ...]] = {
    experiment_id: ("X_magnetic_field", "Y_magnetic_field")
    for experiment_id in (
        "noise-spectrum-xy",
        "noise-spectrum-xy-demod3-r",
        "rf-sensitivity-direct-aw-frequency",
        "rf-sensitivity-aw",
        "rf-sensitivity-aw-r",
        "xy-direct-aw-dc-calibration",
    )
}
ARBITRARY_MAPPING_KEYS["noise-spectrum-xy-known-noise"] = ("Z_magnetic_field",)
ARBITRARY_MAPPING_KEYS["noise-spectrum-xy-uncontrolled-probe-am"] = ("Probe_AOM_AM", "Z_magnetic_field")
ARBITRARY_MAPPING_KEYS["z-aw-waveform-scope-check"] = ("Z_magnetic_field",)
ARBITRARY_MAPPING_KEYS["z-aw-current-waveform-scope-check"] = ("Z_magnetic_field",)
ARBITRARY_MAPPING_KEYS["z-aw-closed-loop-waveform-correction"] = ("Z_magnetic_field",)
ARBITRARY_MAPPING_KEYS.update({
    experiment_id: ("Z_magnetic_field",)
    for experiment_id in (
        "mx-y-optimal-control-rf-frequency-response",
        "mx-z-optimal-control-rf-sensitivity",
        "mx-z-optimal-control-xy-rf-sensitivity",
        "mx-z-optimal-control-xy-noise-spectrum",
        "mx-z-optimal-control-xy-leakage-response",
        "mx-z-optimal-control-xyz-balance",
        "mx-z-optimal-control-dg4000-bias-xyz-balance",
    )
})
ARBITRARY_MAPPING_KEYS["mx-z-optimal-control-xy-rf-phase-response"] = (
    "Z_magnetic_field",
)


INFINITE_BURST_MAPPING_KEYS: dict[str, tuple[str, ...]] = {
    experiment_id: ARBITRARY_MAPPING_KEYS[experiment_id]
    for experiment_id in ARBITRARY_MAPPING_KEYS
}
INFINITE_BURST_MAPPING_KEYS["rf-sensitivity-aw"] = ("X_magnetic_field", "Y_magnetic_field", "Z_magnetic_field")
INFINITE_BURST_MAPPING_KEYS["rf-sensitivity-aw-r"] = INFINITE_BURST_MAPPING_KEYS["rf-sensitivity-aw"]
INFINITE_BURST_MAPPING_KEYS["z-aw-waveform-scope-check"] = ("Z_magnetic_field",)
INFINITE_BURST_MAPPING_KEYS["z-coil-inductance-frequency-response"] = ("Z_magnetic_field",)
INFINITE_BURST_MAPPING_KEYS["z-aw-current-waveform-scope-check"] = ("Z_magnetic_field",)
INFINITE_BURST_MAPPING_KEYS["z-aw-closed-loop-waveform-correction"] = ("Z_magnetic_field",)
INFINITE_BURST_MAPPING_KEYS["z-coil-current-frequency-response"] = ("Z_magnetic_field",)
INFINITE_BURST_MAPPING_KEYS["mx-z-optimal-control-xy-rf-phase-response"] = (
    "Z_magnetic_field",
    "Y_magnetic_field",
)
INFINITE_BURST_MAPPING_KEYS["mx-z-optimal-control-xy-rf-sensitivity"] = (
    "Z_magnetic_field",
    "Y_magnetic_field",
)
INFINITE_BURST_MAPPING_KEYS["mx-z-optimal-control-xy-noise-spectrum"] = (
    "Z_magnetic_field",
)
INFINITE_BURST_MAPPING_KEYS["mx-y-optimal-control-rf-frequency-response"] = (
    "Z_magnetic_field",
    "rf_coil",
)


MAPPING_INSTRUMENTS = {
    "main_magnetic_field": "gs200",
    "keithley_6221_main_field": "keithley_6221",
    "temperature": "tec_controller",
    "lockin_demod0": "lockin_amplifier",
    "lockin_demod1": "lockin_amplifier",
    "scope_waveform": "sds_acquisition",
    "probe_laser": "toptica_dlc_pro",

    "coil_current_scope": "oscilloscope",
}


MAPPING_ENDPOINT_FIELDS = {
    "lockin_demod0": "demod_idx",
    "lockin_demod1": "demod_idx",
    "probe_laser": "laser_channel",
    "temperature": "channel",
}
