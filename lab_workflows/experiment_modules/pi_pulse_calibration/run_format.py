"""采集、离线分析与历史接口共用的实验身份和原始数据格式资格。"""
from __future__ import annotations

from typing import Any

from pathlib import Path

import yaml

from .models import PiPulseCalibrationParams
from ...experiments import run_format_helpers

EXPERIMENT_ID = "pi-pulse-calibration"
DATA_TYPE = "pi_pulse_calibration"
RAW_FORMAT_VERSION = 1
SOURCE_KEY = "Z_magnetic_field"
SCOPE_KEY = "coil_current_scope"
CURRENT_LIMIT_KEY = "z_pulse_coil_current"
# Z 线圈由 DG 直驱，Aigtek 1200B 已永久拆除，不要求 coil_drive_amplifier 映射。
REQUIRED_MAPPING_KEYS = (SOURCE_KEY, SCOPE_KEY)
# Z 写 DC 基线与 ±π 双脉冲任意波（同步输出触发示波器），任意波只有 DG 通道具备。
DRIVE_REQUIREMENTS = {SOURCE_KEY: frozenset({"dc", "arbitrary"})}
# raw/：scan.csv 为逐发结果；scan_<width>_<shot>.npz 为原始帧。
FRAME_KINDS = ("scan",)


def read_config(path):
    return run_format_helpers.read_config(path)


def parameters(config) -> PiPulseCalibrationParams:
    return PiPulseCalibrationParams.from_external(config["parameters"],
                                                  schema_version=config.get("schema_version", 1))


def recorded_parameters(config):
    return parameters(config).to_external()


def format_block_reason(config):
    return run_format_helpers.format_block_reason(config, experiment_id=EXPERIMENT_ID,
        data_type=DATA_TYPE, raw_format_version=RAW_FORMAT_VERSION, parameters=parameters)


def analysis_block_reason(config):
    return run_format_helpers.analysis_block_reason(config, experiment_id=EXPERIMENT_ID,
        data_type=DATA_TYPE, raw_format_version=RAW_FORMAT_VERSION, parameters=parameters)


def initial_metadata(p: PiPulseCalibrationParams) -> dict[str, Any]:
    return dict(experiment_id=EXPERIMENT_ID, experiment_type=DATA_TYPE, data_type=DATA_TYPE,
                execution_mode="typed_workflow", raw_format_version=RAW_FORMAT_VERSION,
                completion_status="running", data_files=[],
                temperature_gating={"scope": "none", "reason": "纯电学工具，不连接气室温控"},
                predicted={"z_drive_amplifier_enabled": False,
                           "amps_per_drive_volt": p.amps_per_drive_volt,
                           "loop_resistance_ohm": p.loop_resistance_ohm, "pulse_vpp": p.pulse_vpp,
                           "predicted_width_us": p.predicted_width_us(), "widths": p.pulse_widths_us})
