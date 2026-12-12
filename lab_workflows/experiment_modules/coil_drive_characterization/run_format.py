"""采集、离线分析与历史接口共用的实验身份和原始数据格式资格。"""
from __future__ import annotations

from typing import Any

from pathlib import Path

import yaml

from .models import CoilDriveCharacterizationParams
from ...experiments import run_format_helpers

EXPERIMENT_ID = "coil-drive-characterization"
DATA_TYPE = "coil_drive_characterization"
RAW_FORMAT_VERSION = 1
SOURCE_KEY = "Z_magnetic_field"
AMPLIFIER_KEY = "coil_drive_amplifier"
SCOPE_KEY = "coil_current_scope"
CURRENT_LIMIT_KEY = "z_pulse_coil_current"
REQUIRED_MAPPING_KEYS = (SOURCE_KEY, AMPLIFIER_KEY, SCOPE_KEY)
# raw/*.npz：time(s)、sense_v(V)、sync_v(V)、meta(JSON 字符串：kind 与该帧激励)。
FRAME_KINDS = ("zero_off", "zero_on", "gain_check", "sine", "pulse")


def read_config(path):
    return run_format_helpers.read_config(path)


def parameters(config) -> CoilDriveCharacterizationParams:
    return CoilDriveCharacterizationParams.from_external(config["parameters"], schema_version=config.get("schema_version", 1))


def recorded_parameters(config):
    return parameters(config).to_external()


def format_block_reason(config):
    return run_format_helpers.format_block_reason(config, experiment_id=EXPERIMENT_ID,
        data_type=DATA_TYPE, raw_format_version=RAW_FORMAT_VERSION, parameters=parameters)


def analysis_block_reason(config):
    return run_format_helpers.analysis_block_reason(config, experiment_id=EXPERIMENT_ID,
        data_type=DATA_TYPE, raw_format_version=RAW_FORMAT_VERSION, parameters=parameters)


def initial_metadata(p: CoilDriveCharacterizationParams) -> dict[str, Any]:
    return dict(experiment_id=EXPERIMENT_ID, experiment_type=DATA_TYPE, data_type=DATA_TYPE,
                execution_mode="typed_workflow", raw_format_version=RAW_FORMAT_VERSION,
                completion_status="running", data_files=[],
                temperature_gating={"scope": "none", "reason": "纯电学工具，不连接气室温控"},
                predicted={"amps_per_drive_volt": p.amps_per_drive_volt,
                           "loop_resistance_ohm": p.loop_resistance_ohm, "gain": p.gain})
