"""主场标定的可执行步骤、参数归属和失效规则。"""
from dataclasses import asdict
from lab_workflows.workflow_stages import Stage, initial_states, bind_rules, stages_definition

from .run_format import CHART_SUFFIX


FINISH_ID = "A10"
ANALYSIS_KEYS = ("GYROMAGNETIC_RATIO_HZ_PER_NT", "LINEAR_R_SQUARED_MIN")
ACQUISITION = (
    Stage("A01", "启动预检", "准备", (), quality_gates=("参数、接线映射与安全限值有效",)),
    Stage("A02", "设备连接与 GS200 初态回读", "准备", ("A01",), ("RUN_TAG", "RF_SOURCE")),
    Stage("A03", "参考时钟同步与回读", "准备", ("A02",), quality_gates=("参考时钟严格回读一致",)),
    Stage("A04", "辅助场归零、光功率与 GS200 限流", "初始条件", ("A03",),
          ("FIXED_PARAMS.Pump_laser_power", "FIXED_PARAMS.Probe_laser_power")),
    Stage("A05", "TEC 目标温度", "初始条件", ("A04",), ("FIXED_PARAMS.temperature",)),
    Stage("A06", "Pump 连续载波与常开门控", "激励", ("A05",),
          ("PUMP_CARRIER_FREQUENCY_HZ", "PUMP_CARRIER_AMPLITUDE_VPP", "PUMP_GATE_VOLTAGE_V")),
    Stage("A07", "Y RF 正弦与 R 解调准备", "激励", ("A06",),
          ("RF_SOURCE", "Y_RF_AMPLITUDE_VPP", "MAIN_FIELD_REFERENCE_FREQUENCY_HZ", "DEMOD_IDX", "DEMOD_OSC_IDX",
           "HF2_SIGNAL_RANGE_V", "RESPONSE_RATE_SA_S", "RESPONSE_TIME_CONSTANT_S", "RESPONSE_DEMOD_ORDER")),
    Stage("A08", "GS200 电流与局部 Y RF 扫频", "采集", ("A07",),
          ("MAIN_FIELD_START_MA", "MAIN_FIELD_STOP_MA", "MAIN_FIELD_STEP_MA",
           "MAIN_FIELD_REFERENCE_CURRENT_MA", "MAIN_FIELD_REFERENCE_FREQUENCY_HZ",
           "MAIN_FIELD_INITIAL_HZ_PER_MA", "FREQUENCY_HALF_WIDTH_HZ", "FREQUENCY_STEP_HZ",
           "Y_RF_AMPLITUDE_VPP", "FREQUENCY_DURATION_S", "SYSTEM_SETTLE_S",
           "TEMP_SWITCH_ON_LAG_S", "R_BAD_POINT_STD_THRESHOLD_V", "R_POINT_MAX_ATTEMPTS"),
          ("raw/main_field_scan_index.npz", "raw/current_*/*.npz"),
          quality_gates=("每点 R 标准差不超过 R_BAD_POINT_STD_THRESHOLD_V；用尽 R_POINT_MAX_ATTEMPTS 后保存诊断并停止后继",)),
    Stage("A09", "恢复 GS200 与本轮安全收尾", "结束", ("A08",)),
    Stage(FINISH_ID, "安全结束会话", "结束", ()),
)
# B04 的每张结果图同时写 PNG/PDF；单面板标定图另有 <stem>.chart.json 交互数据，多面板频响网格只写静态图。
RESULT_PLOTS = ("frequency_response_fits.png", "main_field_frequency_calibration.png",
                "main_field_frequency_residuals.png")
INTERACTIVE_PLOTS = ("main_field_frequency_calibration.png", "main_field_frequency_residuals.png")
RESULT_FIGURE_FILES = (*RESULT_PLOTS, *(name.replace(".png", ".pdf") for name in RESULT_PLOTS),
                       *(name.removesuffix(".png") + CHART_SUFFIX for name in INTERACTIVE_PLOTS))

ANALYSIS = (
    Stage("B01", "配置与原始频扫资格", "独立分析", (), quality_gates=("实验身份、原始格式、索引路径和 R 频扫字段有效",)),
    Stage("B02", "逐电流 Lorentzian 共振中心", "独立分析", ("B01",), artifacts=("curve_fits.json",)),
    Stage("B03", "加权线性标定与磁场换算", "独立分析", ("B02",), ANALYSIS_KEYS,
          ("calibration_evaluation.json",),
          quality_gates=("记录有效 Lorentzian 中心与 LINEAR_R_SQUARED_MIN 判据；不合格保留掩码、NaN 和原因，仍可导出诊断",)),
    Stage("B04", "标定报告与结果图", "独立分析", ("B03",), artifacts=(
        "analysis.yaml", "analysis.json", "calibration_results.npz", *RESULT_FIGURE_FILES)),
)


invalidated_stages, invalidate, parameter_impacts, validate_selection = bind_rules(FINISH_ID, check_finish=False)


def definition():
    return stages_definition(ACQUISITION, ANALYSIS, run_step_id="A08", finish_id=FINISH_ID,
        diagram_url="/api/experiments/mx-main-field-calibration/workflow/diagram")
