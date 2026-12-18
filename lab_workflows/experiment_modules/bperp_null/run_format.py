"""采集、离线分析与历史接口共用的实验身份和原始数据格式资格。"""
from __future__ import annotations

from typing import Any

from pathlib import Path

import yaml

from .models import BperpNullParams
from ...experiments import run_format_helpers

EXPERIMENT_ID = "bperp-null"
DATA_TYPE = "bperp_null"
RAW_FORMAT_VERSION = 1

SOURCE_KEY = "Z_magnetic_field"
X_KEY = "X_magnetic_field"
Y_KEY = "Y_magnetic_field"
TRIGGER_KEY = "Time_sequence_2"
TEMP_SWITCH_KEY = "Temp_Switch"
LOCKIN_KEY = "lockin_demod0"

MAIN_FIELD_KEY = "main_magnetic_field"
TEC_KEY = "temperature"
CURRENT_LIMIT_KEY = "z_pulse_coil_current"
# Z 线圈由 DG 直驱，Aigtek 1200B 已永久拆除，不要求 coil_drive_amplifier 映射。
REQUIRED_MAPPING_KEYS = (SOURCE_KEY, X_KEY, Y_KEY, TRIGGER_KEY, TEMP_SWITCH_KEY, LOCKIN_KEY,
                         MAIN_FIELD_KEY)
# Z 写任意波并 arm 无限 burst；X、Y 只出直流偏置（DG 通道或 MFLI 信号输出 offset 均可）。
# 启用横向补偿波形的轴另需 arbitrary + infinite_burst，由预检按参数追加（drive_needs）。
DRIVE_REQUIREMENTS = {
    SOURCE_KEY: frozenset({"arbitrary", "infinite_burst"}),
    X_KEY: frozenset({"dc"}),
    Y_KEY: frozenset({"dc"}),
}

GRID_FILE = "raw/bias_grid.csv"
Z_WAVEFORM_COPY = "raw/z_waveform.csv"
GRID_FIELDS = ("width_us", "x_offset_mv", "y_offset_mv", "x_bias_v", "y_bias_v", "repeat",
               "x2_v", "y2_v", "x1_v", "y1_v", "temp_c", "timestamp")
SUMMARY_FILE = "results/null_summary.json"
NEXT_RUN_FILE = "results/next_run.yaml"
MAP_PLOT_FILE = "results/bias_map.png"
RESIDUAL_PLOT_FILE = "results/residuals.png"


def read_config(path):
    return run_format_helpers.read_config(path)


def require_raw_format(config: dict) -> None:
    if not isinstance(config, dict) or config.get("experiment_id") != EXPERIMENT_ID:
        raise ValueError("运行配置不属于本实验")
    version = config.get("raw_format_version")
    if type(version) is not int or version != RAW_FORMAT_VERSION:
        raise ValueError("原始数据格式未知或不受支持；历史格式须显式识别并验证")


def parameters(config) -> BperpNullParams:
    return BperpNullParams.from_external(config["parameters"],
                                         schema_version=config.get("schema_version", 1))


def recorded_parameters(config):
    return parameters(config).to_external()


def format_block_reason(config):
    return run_format_helpers.format_block_reason(config, experiment_id=EXPERIMENT_ID,
        data_type=DATA_TYPE, raw_format_version=RAW_FORMAT_VERSION, parameters=parameters)


def analysis_block_reason(config):
    return run_format_helpers.analysis_block_reason(config, experiment_id=EXPERIMENT_ID,
        data_type=DATA_TYPE, raw_format_version=RAW_FORMAT_VERSION, parameters=parameters)


def initial_metadata(p: BperpNullParams) -> dict[str, Any]:
    return dict(experiment_id=EXPERIMENT_ID, experiment_type=DATA_TYPE, data_type=DATA_TYPE,
                execution_mode="typed_workflow", raw_format_version=RAW_FORMAT_VERSION,
                completion_status="running", data_files=[], actual_rates={},
                temperature_gating={"scope": "each_temperature_group", "off_voltage_v": 0.0,
                                    "on_voltage_v": 5.0, "group_size": p.temp_group_size,
                                    "on_lag_s": p.temp_switch_on_lag_s,
                                    "reason": "普通气室采集：温控关闭窗口内只读不写盘，组末恢复温控后再保存"},
                predicted={"z_drive_amplifier_enabled": False,
                           "amps_per_drive_volt": p.amps_per_drive_volt,
                           "loop_resistance_ohm": p.loop_resistance_ohm, "pulse_vpp": p.pulse_vpp,
                           "pulse_period_us": p.pulse_period_us,
                           "predicted_width_us": p.predicted_width_us(),
                           "x_bias_mv": p.x_bias_mv, "y_bias_mv": p.y_bias_mv,
                           "x_offsets_mv": p.x_offsets_mv(), "y_offsets_mv": p.y_offsets_mv(),
                           "grid_points": len(p.scan_voltages()),
                           "z_waveform": ({"source": "file", "file": p.z_waveform_file} if p.z_waveform_from_file
                                          else {"source": "builtin"}),
                           "xy_tail_comp": ({"x_mv": p.xy_tail_x_mv, "y_mv": p.xy_tail_y_mv, "tau_e_us": p.xy_tail_tau_e_us}
                                            if p.xy_tail_comp_enabled else None)})
