"""采集、分析和历史接口共用的原始格式资格。"""
EXPERIMENT_ID = "mx-z-optimal-control-rf-sensitivity"
DATA_TYPE = "Mx_Z_Optimal_Control_RF_Sensitivity"
RAW_FORMAT_VERSION = 1
# 线圈键改按驱动能力核对，不再列 rf_coil；其余键沿用最优控制族的映射要求。
REQUIRED_MAPPING_KEYS = (
    "main_magnetic_field", "Z_magnetic_field", "X_magnetic_field", "Y_magnetic_field",
    "Pump_laser_power", "Probe_laser_power", "Pump_modulation", "Time_sequence",
    "Temp_Switch", "lockin_demod0", "Time_sequence_2",
)
# 线圈驱动能力（definition.drive_requirements 与预检共用）：
# - Z：闭环冻结任意波，外触发无限 Burst；
# - X：固定 DC 补偿，经驱动 set_dc / safe_off；
# - Y：带 DC 偏置的外触发无限 Burst 正弦，RFY=0 时切纯 DC；整段经 DG 句柄写入，Y 接 MFLI 时预检拒绝。
DRIVE_REQUIREMENTS = {
    "Z_magnetic_field": frozenset({"arbitrary", "burst", "infinite_burst"}),
    "X_magnetic_field": frozenset({"dc"}),
    "Y_magnetic_field": frozenset({"dc", "sine", "burst", "infinite_burst"}),
}

# 与分析结果静态图同名的历史页交互数据；历史接口只读 results/ 顶层的 *.chart.json。
CHART_SUFFIX = ".chart.json"


def format_block_reason(config):
    if not isinstance(config, dict) or not isinstance(config.get("parameters"), dict):
        return "缺少有效运行参数快照"
    if config.get("experiment_id") not in (None, EXPERIMENT_ID):
        return "运行目录属于其他实验"
    data_type = config.get("data_type", config.get("experiment_type"))
    if data_type not in (None, DATA_TYPE):
        return "运行目录实验类型不匹配"
    if config.get("experiment_id") != EXPERIMENT_ID and data_type != DATA_TYPE:
        return "无法识别为 Mx Z 最优控制 RF 灵敏度数据"
    if "raw_format_version" in config:
        if type(config["raw_format_version"]) is not int or config["raw_format_version"] != RAW_FORMAT_VERSION:
            return "不支持该原始数据格式版本"
    return ""


def analysis_block_reason(config):
    if reason := format_block_reason(config):
        return reason
    if "raw_format_version" not in config and (type(config.get("schema_version")) is not int or config["schema_version"] not in (5, 6)):
        return "无原始格式标记的历史仅支持已验证的 schema v5/v6；更早来源格式仅可只读浏览"
    if config.get("completion_status") in ("running", "acquired"):
        return "本轮尚未安全封存，不能分析"
    return ""
