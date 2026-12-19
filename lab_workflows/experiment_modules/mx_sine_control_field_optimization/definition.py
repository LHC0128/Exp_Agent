"""Mx 正弦控制场最优幅度扫描的注册定义；导入不连接设备。"""
from ...experiments.contracts import (AgentReadout, ExperimentDefinition, ReadoutMetric, ReadoutTable,
                                      RunHistory, WorkflowApi)
from ...experiments.typed import TypedWorkflowAdapter
from ...experiments.preflight import WorkflowDefaultsMixin
from . import run_format
from .models import MxSineControlFieldOptimizationParams
from .preparation import preflight


class Adapter(WorkflowDefaultsMixin, TypedWorkflowAdapter):
    """预检与默认值保存都走本实验的无硬件预检，避免只校验字段不含映射与限值。"""

    _workflow_preflight = staticmethod(preflight)
    preflight_errors = (OSError, KeyError, TypeError, ValueError)


_TABLE = run_format.AMPLITUDE_TABLE


def _table_metric(name, unit, meaning, column, reduce, *at, edge=("vpp",)):
    return ReadoutMetric(name, unit, meaning, table=_TABLE, column=column, reduce=reduce,
                         at=("vpp", "frequency_hz", *at), edge=edge)


# 读回声明只覆盖完整相图模式（FULL_PHASE_SCAN=true）的逐幅度表；快速模式 summary 没有该表，
# 各指标报 unavailable。表内都是实测扫描点，max/min 取扫描点上的极值，不是拟合最优。
READOUT = AgentReadout(
    tables=(ReadoutTable(
        _TABLE, _TABLE,
        columns=("frequency_hz", "vpp", "kmax_v_per_rad", "kmax_command_deg", "c0_v", "c_plus1_v",
                 "c_minus1_v", "balanced_v", "eta", "axis_ratio", "local_slope_v_per_rad",
                 "local_command_deg", "closure_pct"),
        meaning=("完整相图模式逐 (频率, 控制幅度) 一行：整周相量 fft/N 的 c₀、c₊₁、c₋₁ 模，平衡分量 "
                 "2·min(|c₊₁|,|c₋₁|)、小大比 eta、短长轴比，整周网格周期中心差分最大斜率 kmax 及其指令相位，"
                 "回采闭合差；启用细扫时另有 ±2° 复线性拟合局部斜率。其余列（major_axis_deg、"
                 "relative_phase_deg、higher_rms_v、signed_area_v2、first_point_drift_v、local_offset_deg、"
                 "local_fit_rms_v、local_at_edge）可按列名取回。"),
        units=tuple((key, unit) for key, unit in run_format.AMPLITUDE_COLUMNS if unit is not None)),),
    metrics=(
        _table_metric("max_grid_slope", "V/rad",
                      "实测扫描点中整周网格斜率 kmax 最大的幅度，非拟合最优；kmax 是整周网格周期中心差分模，"
                      "只用于定位，15° 网格下明显低于工作点局部斜率；近线段相图的所在相位有 180° 歧义。",
                      "kmax_v_per_rad", "max", "kmax_command_deg"),
        _table_metric("max_local_slope", "V/rad",
                      "实测扫描点中细扫 ±2° 复线性拟合局部斜率最大的幅度，非拟合最优；与其他实验比较斜率用此口径，"
                      "仅 FINE_PHASE_SCAN 运行有值。", "local_slope_v_per_rad", "max", "local_command_deg"),
        _table_metric("max_balanced", "V",
                      "平衡分量 2·min(|c₊₁|,|c₋₁|) 最大的扫描幅度；c₋₁ 与 c₊₁ 相当时相图塌成线段，相位整流生效。",
                      "balanced_v", "max"),
        _table_metric("min_axis_ratio", "1",
                      "去中心相图短长轴奇异值比最小的扫描幅度；越接近 0 相图越接近线段，1 为圆（静态 Mx）。",
                      "axis_ratio", "min"),
        _table_metric("max_closure", "%",
                      "回采首点相对整周首点之差占整周直径的最大百分比，衡量单幅度整周内的漂移；偏大时该幅度的"
                      "斜率与分量不可靠。", "closure_pct", "max", edge=()),
    ),
    analysis_version=run_format.ANALYSIS_VERSION,
    rerun_steps=("B01",),
)

MODULE = "lab_workflows.experiment_modules.mx_sine_control_field_optimization"
ADAPTER = Adapter(run_format.EXPERIMENT_ID, run_format.DATA_TYPE, MxSineControlFieldOptimizationParams,
                  f"{MODULE}.workflow", f"{MODULE}.analysis")
DEFINITION = ExperimentDefinition(
    id=run_format.EXPERIMENT_ID, title="Mx 正弦控制场最优幅度扫描",
    category="measurement", family="z-chain", variant="mx-standard-sine-control", beam_geometry="mx",
    data_type=run_format.DATA_TYPE,
    description=(
        "Mx 构型下的正弦控制场寻优：GS200 常量主场 + MFLI Signal Output 1 的 连续载波"
        "（全程不开启 PM 边带）+ Z 通道 DG4000/DG900 直驱的连续正弦控制场（频率恒等于载波、幅度以 Vpp 设定）"
        " + 所选解调器 读出。"
        "A02 按固定或标定模式设置首频点 GS200 电流并回读，随后同步时钟、开温控、写 X 偏置与共同触发，"
        "配 所选解调器 窄带静态读出，写入首频点正弦控制场（幅度 = 该频点预测 Vpp）并启动连续载波；"
        "完整模式 A03 登记网格，A04 逐幅度测整周 XY 和首点漂移，B01 核验帧并给出逐幅度表 amplitudes"
        "（整周三分量 c₀/c₊₁/c₋₁、平衡分量、轴比、网格最大斜率及其相位，启用细扫时加 ±2° 局部斜率），"
        "不做圆拟合或最优推断。"
        "快速模式 A03 逐频率核验主场电流并切换、载波与读出参考，等原子响应稳定并采预热帧后按整周网格逐点采 XY，"
        "末尾回采首点量漂移并做圆拟合，取 |cos phi| 最大的相图点为该频率工作点相位；"
        "A04 逐频率回到预测 Vpp 起点，对幅度网格每个 Vpp 用 sine_control.adjust_amplitude 只改幅度并回读，"
        "在工作点相位附近 ±5°（步长 1°）细扫回归 |dY/dphi|，记录最优点幅度与是否落在网格边界。"
        "B01 从原始帧重算每个 (频率, Vpp) 的斜率、挑出每频率最优点，并用最小二乘拟合 "
        "V_opt = k·f[kHz] + b，给出标准误、R² 与估计值对照，输出 summary.json、斜率曲线族与"
        "最优幅度-频率图（各出 PNG/PDF 与交互数据）。"
        "结束阶段先关闭正弦控制场，再清零载波、Z/X 归零回读、恢复温控与 GS200 原状态并断开设备。"
        "A03–A04 依赖同一轮参数快照，重复运行会新建目录，不与旧帧拼接。"),
    documentation="docs/experiments/mx_sine_control_field_optimization.md",
    required_devices=("MFLI", "GS200", "DG4000/DG900", "TEC103（可选设温）"),
    required_mapping_keys=run_format.REQUIRED_MAPPING_KEYS,
    drive_requirements=run_format.DRIVE_REQUIREMENTS,
    execution_mode="typed_workflow", schema_version=MxSineControlFieldOptimizationParams.schema_version,
    acquisition_program="experiments/MxSineControlFieldOptimization.py",
    analysis_program="experiments/MxSineControlFieldOptimization_plot.py",
    wiring_notes=(
        "Y_magnetic_field 按映射输出连续载波，全程无 PM 边带：接 MFLI Signal Output 时经串联大电阻进 Y 方向射频线圈；"
        "索引 0 声明 sine，DG 通道或 MFLI 均可，索引 3 声明 mfmod，只有带 MF-MOD 的 MFLI 可用。"
        "MFLI Signal Input 1 接探测器，基础版共享 Osc 1，解调器索引 0；"
        "增强版使用 MF-MOD 与 Demod 4 / Osc 4。",
        "Z_magnetic_field 通道由 DG4000/DG900 直驱，1200B 功放已从实验系统拆除、不在链路中：Z 通道写连续正弦"
        "（Burst 与外调制关闭、偏置 0、相位 0），频率恒等于载波频率，幅度以 Vpp 设定。"
        "Time_sequence_2 提供与载波同频方波共同触发并全程保持输出与 SYNC。",
        "GS200 走 main_magnetic_field 映射（电流模式），固定电流或逐频点按标定式反算；"
        "温度开关 Temp_Switch 关 0 V ON、开 5 V ON，TEC 只下发界面目标温度。"),
    safety_notes=(
        "预检按 main_magnetic_field ±20 mA、Z_magnetic_field ±20 V（整条幅度网格的 ±Vpp/2 峰值）、"
        "MFLI Signal Output 1 ±10 V 包络、X/共同触发/温控电平逐项校验；逐频率主场电流与每个幅度点"
        "写入前再校验一次，写入后由 sine_control 严格回读。",
        "每帧先关温控并在内存采集，恢复 5 V DC + ON 并等待后才写盘；含 100 Hz 以上单音超过直流 20% "
        "或标准差超过直流 5 倍的帧直接作废。",
        "结束阶段先关闭 Z 正弦控制场（sine_control.disable），再关闭并清零 Out1 、Z/X 归零回读、"
        "恢复温控与 GS200 原状态、停解调传输并断开设备；收尾失败不记为安全完成，也不覆盖原始采集错误。"),
    run_history=RunHistory(run_format=run_format, historical_parameters=run_format.recorded_parameters),
    workflow_api=WorkflowApi(history="add_history_routes", gate="run_history"),
    schema_provider=ADAPTER.schema, defaults_saver=ADAPTER.save_defaults, preflight_runner=ADAPTER.preflight,
    derive_runner=ADAPTER.derive, experiment_runner=ADAPTER.run, analysis_runner=ADAPTER.analyze,
    readout=READOUT,
)
