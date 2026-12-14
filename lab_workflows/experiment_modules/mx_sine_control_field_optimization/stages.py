"""Mx 正弦控制场最优幅度扫描的唯一执行清单、分析产物、参数展示和失效规则。"""
from lab_workflows.workflow_stages import Stage, bind_rules, stages_definition

from . import run_format
from .models import MxSineControlFieldOptimizationParams

# 采集链：逐频率整周相图定工作点 → 逐频率幅度扫描与最优点。A04 完成才算一整轮结束。
MEASUREMENT_IDS = ("A03", "A04")
FINISH_ID = "A05"
RUN_ID = MEASUREMENT_IDS[-1]
ANALYSIS_KEYS: tuple[str, ...] = ()

# 建立本轮共同条件：频率轴、射频、主场标定、读出与温控。改任一项都要重做整条采集链。
SETUP_KEYS = ("FREQUENCIES_HZ", "Y_RF_VPP", "X_BIAS_V", "Y_BIAS_V",
              "MAIN_FIELD_MODE", "MAIN_FIELD_CURRENT_MA", "CAL_K_HZ_PER_MA", "CAL_B_HZ")
READOUT_KEYS = ("DEMOD_IDX", "DEMOD_SIGNAL_RANGE", "DEMOD_ORDER", "DEMOD_TC", "DEMOD_RATE",
                "SYSTEM_SETTLE_S", "TEMP_SWITCH_ON_LAG_S", "SET_TEC_TARGET", "TARGET_TEMPERATURE_C")
SCAN_KEYS = ("FULL_PHASE_SCAN", "FINE_PHASE_SCAN", "DETAIL_SPAN_DEG", "PHASE_GRID_STEP_DEG", "POINT_DURATION_S")
# 估计模型与幅度网格只影响 A04 的扫描范围与 A03 的起始幅度；改任一项都要重做 A03–A04。
SWEEP_KEYS = ("AMPLITUDES_VPP", "EST_SLOPE_VPP_PER_KHZ", "EST_INTERCEPT_VPP", "AMP_STEP_VPP", "AMP_STEPS_EACH_SIDE")
MEASUREMENT_KEYS = tuple(SETUP_KEYS + READOUT_KEYS + SCAN_KEYS + SWEEP_KEYS)
assert set(MEASUREMENT_KEYS) == set(MxSineControlFieldOptimizationParams.external_names()) - {"RUN_TAG"}

ACQUISITION = (
    Stage("A01", "参数、映射与安全预检", "准备", (),
          ("RUN_TAG", *SETUP_KEYS, *SWEEP_KEYS),
          display_parameters=("RUN_TAG", *SETUP_KEYS, *SWEEP_KEYS),
          quality_gates=("不连接硬件；逐频率确定固定或标定模式下的 GS200 电流并按 "
                         "main_magnetic_field 限值校验，整条幅度网格的峰值 ±Vpp/2 按 Z_magnetic_field "
                         "限值校验，载波包络按 MFLI Signal Output 1 ±10 V 校验。",)),
    Stage("A02", "连接设备、时钟、温控与首频点初始条件", "准备", ("A01",), READOUT_KEYS,
          artifacts=("experiment_config.yaml",),
          quality_gates=("按设备库同步 10 MHz 并严格回读；温控开关 5 V DC + ON；X 偏置回读；共同触发方波与 "
                         "SYNC 回读；首频点的 GS200 主场电流、载波频率（Out1 与读出同频）、Z 正弦控制场"
                         "（幅度 = 首频点预测 Vpp）与 所选解调器 窄带读出逐项回读；PM 边带全程关闭。",)),
    Stage("A03", "扫描网格与快速模式工作点", "采集", ("A02",), SCAN_KEYS,
          artifacts=("raw/mx_sine_settle_*.npz", "raw/mx_sine_warmup_*.npz", "raw/mx_sine_diagram_*.npz",
                     "raw/mx_sine_repeat_*.npz"),
          quality_gates=("完整模式只登记网格；快速模式逐频率切换主场、载波与读出参考，等相邻相量差不超过 "
                         "0.1 mV），采一段丢弃做预热，再按整周网格逐点采集，末尾回采首点量整圈漂移；"
                         "每帧体检后写盘，圆拟合给出圆心、半径与残差，工作点取 |cos phi| 最大的相图点。",)),
    Stage("A04", "逐幅度整周相图或局部细扫", "采集", ("A03",), SWEEP_KEYS,
          artifacts=("raw/mx_sine_scan_*.npz", "raw/mx_sine_full_*.npz"),
          quality_gates=("完整模式逐频率、逐幅度采整周 XY 并回采首点，可接 41 点细扫；快速模式逐频率重设后，对每个 Vpp 用 "
                         "sine_control.adjust_amplitude 只改幅度并回读，再在工作点相位附近 ±5°、步长 1° "
                         "细扫，用实测相位角回归 |dY/dphi|；记录最优点 Vpp、斜率、网格位置与边界命中。",)),
    Stage(FINISH_ID, "安全结束会话", "结束", (),
          quality_gates=("先关闭 Z 正弦控制场（sine_control.disable），再关闭并清零 MFLI Out1 载波、"
                         "Z/X 通道归零回读、温控恢复 5 V DC + ON、恢复 GS200 运行前状态、停 解调器 传输并"
                         "断开设备；共同触发保持；收尾失败不记为安全完成。",)),
)
ANALYSIS = (
    Stage("B01", "整周数据核验或快速扫描最优点拟合", "独立分析", (), (),
          artifacts=(run_format.SUMMARY,
                     run_format.SLOPE_PLOT, run_format.SLOPE_PLOT.replace(".png", ".pdf"),
                     run_format.OPTIMUM_PLOT, run_format.OPTIMUM_PLOT.replace(".png", ".pdf"),
                     run_format.chart_name(run_format.SLOPE_PLOT),
                     run_format.chart_name(run_format.OPTIMUM_PLOT)),
          quality_gates=("完整模式核验整周帧与启用的细扫帧并写 summary.json，不推断最优幅度；快速模式从细扫帧重算 |dY/dφ|，"
                         "运行时记录值只作交叉核对；每频率取 |K| 最大的 Vpp 为最优点并在边界命中时标记 "
                         "at_grid_edge；对 (f[kHz], V_opt) 做最小二乘拟合 V_opt = k·f + b 并给出标准误、"
                         "R² 与估计值对照；输出 summary.json、斜率曲线族与最优幅度-频率图，"
                         "两图各出 PNG/PDF 与 .chart.json，图中文字用英文。",)),
)

invalidated_stages, invalidate, parameter_impacts, validate_selection = bind_rules(FINISH_ID, check_finish=False)


def definition():
    return stages_definition(ACQUISITION, ANALYSIS, run_step_id=RUN_ID, finish_id=FINISH_ID,
                             diagram_url=f"/api/experiments/{run_format.EXPERIMENT_ID}/workflow/diagram")
