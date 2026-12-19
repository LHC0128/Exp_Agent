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
SCOPE = (
    "main_magnetic_field", "Z_magnetic_field", "X_magnetic_field",
    "Y_magnetic_field", "Pump_laser_power", "Probe_laser_power",
    "Pump_modulation", "Time_sequence", "Temp_Switch",
    "scope_waveform",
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


# 未列出的键默认要求 signal_generator 的 channel 端点；模块在 definition.py 的 drive_requirements 中声明的
# 键改按能力判定，DG 通道与锁相 signal_output 端点都可以。
MAPPING_INSTRUMENTS = {
    "main_magnetic_field": "gs200",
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
