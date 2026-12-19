"""采集、离线分析与历史接口共用的实验身份和原始数据格式资格。"""
from __future__ import annotations

from typing import Any

from pathlib import Path

import yaml

from .models import CoilConstantCalibrationParams
from ...experiments import run_format_helpers

EXPERIMENT_ID = "coil-constant-calibration"
DATA_TYPE = "Coil_Constant_Calibration"
RAW_FORMAT_VERSION = 1
# 每张结果图成对写 PNG/PDF；交互数据为 <stem>.chart.json（chart_id=<stem>，历史页只读 results/ 顶层）。
CHART_SUFFIX = ".chart.json"
SOURCE_KEY = "Z_magnetic_field"

SCOPE_KEY = "coil_current_scope"
CURRENT_LIMIT_KEY = "z_pulse_coil_current"
# Y RF 只用普通正弦：DG 通道与 MFLI 信号输出都能驱动，由当前映射决定。旧版本按别名 rf_coil 取同一端点。
Y_FIELD_KEY = "Y_magnetic_field"
DRIVE_REQUIREMENTS = {Y_FIELD_KEY: frozenset({"sine"})}
# Y 在 MFLI 信号输出上时的输出混频解调器（Demod 2）；与读出 DEMOD_IDX 同机时两者不能相同。
Y_OUTPUT_MIXER = 1
REQUIRED_MAPPING_KEYS = (
    # Z 线圈由 DG 直驱，Aigtek 1200B 已永久拆除，不要求 coil_drive_amplifier 映射。
    "main_magnetic_field", SOURCE_KEY, SCOPE_KEY,
    "X_magnetic_field", Y_FIELD_KEY, "Pump_laser_power", "Probe_laser_power",
    "Pump_modulation", "Time_sequence", "Temp_Switch", "lockin_demod0",
)
# raw/*.npz：DC 核对帧（time/sense_v/meta）、引导频扫与逐电流点频扫。
FRAME_KINDS = ("zero_off", "zero_on", "dc_check", "current")


def read_config(path):
    return run_format_helpers.read_config(path)


def parameters(config) -> CoilConstantCalibrationParams:
    return CoilConstantCalibrationParams.from_external(
        config["parameters"], schema_version=config.get("schema_version", 1))


def recorded_parameters(config):
    return parameters(config).to_external()


def format_block_reason(config):
    return run_format_helpers.format_block_reason(config, experiment_id=EXPERIMENT_ID,
        data_type=DATA_TYPE, raw_format_version=RAW_FORMAT_VERSION, parameters=parameters)


def analysis_block_reason(config):
    return run_format_helpers.analysis_block_reason(config, experiment_id=EXPERIMENT_ID,
        data_type=DATA_TYPE, raw_format_version=RAW_FORMAT_VERSION, parameters=parameters)


def initial_metadata(p: CoilConstantCalibrationParams) -> dict[str, Any]:
    return dict(
        experiment_id=EXPERIMENT_ID, experiment_type=DATA_TYPE, data_type=DATA_TYPE,
        execution_mode="typed_workflow", raw_format_version=RAW_FORMAT_VERSION,
        completion_status="running", data_files=[],
        geometry={"main_field": "Z", "pump": "Z", "probe": "X", "rf_field": "Y",
                  "z_current_scan": "bidirectional" if p.bidirectional_scan else "single_pass"},
        main_field={"enabled": bool(p.main_field_enabled),
                    "current_ma": float(p.main_field_ma) if p.main_field_enabled else None},
        temperature_gating={"scope": "every_frequency_point", "off_voltage_v": 0.0, "on_voltage_v": 5.0,
                            "combined_settle_time_s": p.system_settle_s, "on_lag_s": p.temp_switch_on_lag_s},
        dc_check={},
        predicted={"z_drive_amplifier_enabled": False, "amps_per_drive_volt": p.amps_per_drive_volt,
                   "loop_resistance_ohm": p.loop_resistance_ohm, "gain": 1.0},
    )
