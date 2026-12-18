"""本实验采集、历史与离线分析共用的格式资格。"""
EXPERIMENT_ID = "mx-y-rf-sensitivity"
DATA_TYPE = "Mx_Y_RF_Sensitivity"
RAW_FORMAT_VERSION = 1
# 与分析结果静态图同名的历史页交互数据；历史接口只读 results/ 顶层的 *.chart.json。
CHART_SUFFIX = ".chart.json"
Y_FIELD_KEY = "Y_magnetic_field"
# Z/X 只写直流（保持 0 V），Y 只用普通正弦：DG 通道与 MFLI 信号输出都能驱动，由当前映射决定。
# 旧版本按别名 rf_coil 取 Y 的同一端点；历史运行读取不依赖本元组。
DRIVE_REQUIREMENTS = {
    "Z_magnetic_field": frozenset({"dc"}),
    "X_magnetic_field": frozenset({"dc"}),
    Y_FIELD_KEY: frozenset({"sine"}),
}
# Y 在 MFLI 信号输出上时的输出混频解调器（Demod 2）；与读出 DEMOD_IDX 同机时两者不能相同。
Y_OUTPUT_MIXER = 1
REQUIRED_MAPPING_KEYS = (
    "main_magnetic_field", "Z_magnetic_field", "X_magnetic_field", Y_FIELD_KEY,
    "Pump_laser_power", "Probe_laser_power", "Pump_modulation", "Time_sequence",
    "Temp_Switch", "lockin_demod0",
)


def analysis_block_reason(config):
    if not isinstance(config, dict) or not isinstance(config.get("parameters"), dict):
        return "缺少有效运行参数快照"
    if config.get("experiment_id") not in (None, EXPERIMENT_ID):
        return "运行目录属于其他实验"
    if config.get("raw_format_version") not in (None, RAW_FORMAT_VERSION):
        return "不支持该原始数据格式版本"
    # 历史采集明确写过本实验 ID；缺少身份的任意目录不猜测为旧格式。
    if config.get("experiment_id") != EXPERIMENT_ID and config.get("data_type") != DATA_TYPE:
        return "无法识别为 Mx Y RF 历史数据"
    if config.get("completion_status") in ("running", "acquired"):
        return "本轮采集仍在执行，请先完成安全收尾"
    return ""
