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

SCOPE_KEY = "coil_current_scope"
CURRENT_LIMIT_KEY = "z_pulse_coil_current"
# Z 线圈由 DG 直驱，Aigtek 1200B 已永久拆除，不要求 coil_drive_amplifier 映射。
REQUIRED_MAPPING_KEYS = (SOURCE_KEY, SCOPE_KEY)
# Z 写 DC、正弦与 DG4000 脉冲波形；脉冲不在能力词表内，由预检的 DG4000 型号要求保证。
DRIVE_REQUIREMENTS = {SOURCE_KEY: frozenset({"dc", "sine"})}
# raw/*.npz：time(s)、sense_v(V)、sync_v(V)、meta(JSON 字符串：kind 与该帧激励)。
# 零偏与增益核对帧只开采样电阻通道，sync_v 为空数组；2026-11-16 之前的运行这些帧也存了同步波形。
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
                predicted={"z_drive_amplifier_enabled": False,
                           "amps_per_drive_volt": p.amps_per_drive_volt,
                           "loop_resistance_ohm": p.loop_resistance_ohm, "gain": 1.0})


def predicted_amps_per_volt(config, params) -> float:
    """运行时记录的预测 I/V；1200B 时代的运行按当时的功放增益记录，不能用直驱参数重算。"""
    recorded = (config.get("predicted") or {}).get("amps_per_drive_volt") if isinstance(config, dict) else None
    return float(recorded) if recorded is not None else params.amps_per_drive_volt
