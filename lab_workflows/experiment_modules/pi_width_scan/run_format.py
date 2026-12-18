"""采集、离线分析与历史接口共用的实验身份和原始数据格式资格。"""
from __future__ import annotations

from typing import Any

from pathlib import Path

import yaml

from .models import PiWidthScanParams

EXPERIMENT_ID = "pi-width-scan"
DATA_TYPE = "pi_width_scan"
# 2：scan.csv 增加 rf_phase_deg 列，多相位模式逐点文件名带相位；1 为单相位旧格式，分析仍可读。
RAW_FORMAT_VERSION = 2
SUPPORTED_RAW_FORMAT_VERSIONS = (1, 2)

SOURCE_KEY = "Z_magnetic_field"
X_KEY = "X_magnetic_field"
RF_KEY = "Y_magnetic_field"
TRIGGER_KEY = "Time_sequence_2"
TEMP_SWITCH_KEY = "Temp_Switch"
LOCKIN_KEY = "lockin_demod0"
SCOPE_KEY = "coil_current_scope"
MAIN_FIELD_KEY = "main_magnetic_field"
TEC_KEY = "temperature"
CURRENT_LIMIT_KEY = "z_pulse_coil_current"
# Z 线圈由 DG 直驱，Aigtek 1200B 已永久拆除，不要求 coil_drive_amplifier 映射。
REQUIRED_MAPPING_KEYS = (SOURCE_KEY, X_KEY, RF_KEY, TRIGGER_KEY, TEMP_SWITCH_KEY, LOCKIN_KEY,
                         SCOPE_KEY, MAIN_FIELD_KEY)
# Z 写任意波并 arm 无限 burst；射频按 RF_DIRECTION 落在 X 或 Y，以无限 burst 正弦 + burst 相位扫描，
# 另一轴写 DC 偏置，所以 X、Y 都声明 dc + sine + infinite_burst（只有 DG 通道具备）。
DRIVE_REQUIREMENTS = {
    SOURCE_KEY: frozenset({"arbitrary", "infinite_burst"}),
    X_KEY: frozenset({"dc", "sine", "infinite_burst"}),
    RF_KEY: frozenset({"dc", "sine", "infinite_burst"}),
}
# raw/：scan.csv 每行一个读数；逐点文件保存该次读数的完整序列——单相位为 R_<width>_<repeat>.csv，
# 多相位为 R_<width>_p<phase>_<repeat>.csv；phase_scan.csv 保存 A03 相位粗扫每个角度的读数；
# 相位曲线在 results/ 下。
SCAN_FILE = "raw/scan.csv"
PHASE_SCAN_FILE = "raw/phase_scan.csv"
PHASE_PLOT_FILE = "results/phase_vs_phase.png"
POINT_FILE_PREFIX = "raw/R_"


def point_file(width_us: float, repeat: int, phase_deg: float | None = None) -> str:
    if phase_deg is None:
        return f"{POINT_FILE_PREFIX}{width_us:g}_{repeat}.csv"
    return f"{POINT_FILE_PREFIX}{width_us:g}_p{phase_deg:g}_{repeat}.csv"


def read_config(path):
    try:
        return yaml.safe_load(Path(path).read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError):
        return None


def parameters(config) -> PiWidthScanParams:
    return PiWidthScanParams.from_external(config["parameters"],
                                           schema_version=config.get("schema_version", 1))


def recorded_parameters(config):
    return parameters(config).to_external()


def format_block_reason(config):
    if not isinstance(config, dict):
        return "运行配置必须为映射"
    if config.get("experiment_id") != EXPERIMENT_ID or config.get("data_type") != DATA_TYPE:
        return "运行目录属于其他实验"
    if config.get("raw_format_version") not in SUPPORTED_RAW_FORMAT_VERSIONS:
        return "不支持该原始数据格式版本"
    try:
        parameters(config)
    except (KeyError, TypeError, ValueError) as exc:
        return f"历史参数快照无效：{exc}"
    return ""


def analysis_block_reason(config):
    if reason := format_block_reason(config):
        return reason
    if config.get("completion_status") == "running":
        return "测量模块仍在写入，请等待当前模块完成"
    return ""


def initial_metadata(p: PiWidthScanParams) -> dict[str, Any]:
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
                           "pulse_period_us": p.pulse_period_us, "widths_us": p.widths_us(),
                           "rf_phase_deg": p.y_rf_phase_deg,
                           "rf_phase_offset_us": p.rf_phase_offset_us(),
                           "rf_phase_angles_deg": p.rf_phase_angles_deg(),
                           "scan_phases_deg": p.scan_phases_deg(),
                           "phase_check_enabled": p.phase_check_enabled,
                           "predicted_width_us": p.predicted_width_us(),
                           "phase_check_width_us": p.phase_check_width_us,
                           "x_bias_v": p.x_bias_v})
