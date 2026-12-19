"""Mx 标准射频相位灵敏度测量的注册定义；导入不连接设备。"""
from ...experiments.contracts import (
    AgentReadout, ExperimentDefinition, ReadoutMetric, RunHistory, WorkflowApi,
)
from ...experiments.typed import TypedWorkflowAdapter
from ...experiments.preflight import WorkflowDefaultsMixin
from . import run_format
from .models import MxStandardRfPhaseSensitivityParams
from .preparation import preflight


class Adapter(WorkflowDefaultsMixin, TypedWorkflowAdapter):
    _workflow_preflight = staticmethod(preflight)
    preflight_errors = (OSError, KeyError, TypeError, ValueError)

    """预检与默认值保存都走本实验的无硬件预检，避免只校验字段不含映射与限值。"""

MODULE = "lab_workflows.experiment_modules.mx_standard_rf_phase_sensitivity"
ADAPTER = Adapter(run_format.EXPERIMENT_ID, run_format.DATA_TYPE, MxStandardRfPhaseSensitivityParams,
                  f"{MODULE}.workflow", f"{MODULE}.analysis")
_BAND = "3–50 Hz 带内中位"

READOUT = AgentReadout(
    metrics=(
        ReadoutMetric(
            "band_phase_noise_y_route", "µrad/√Hz",
            f"{_BAND}相位噪声，Y 通道噪声除以工作点斜率（y/K 走线，主上报口径），不做响应带宽回补",
            path="band_3_50_hz.y_over_slope_rad_per_sqrt_hz", scale=1e6),
        ReadoutMetric(
            "band_phase_noise_theta_route", "µrad/√Hz",
            f"{_BAND}相位噪声，由解调相位角 theta 直接得到的走线，用于与 y/K 走线互校",
            path="band_3_50_hz.theta_rad_per_sqrt_hz", scale=1e6),
        ReadoutMetric(
            "band_phase_noise_projected", "µrad/√Hz",
            f"{_BAND}相位噪声，沿相图切线方向投影的走线",
            path="band_3_50_hz.projected_rad_per_sqrt_hz", scale=1e6),
        ReadoutMetric(
            "theta_over_y_route_ratio", "1", "theta 走线与 y/K 走线在 3–50 Hz 的中位比值，接近 1 说明两条走线一致",
            path="band_3_50_hz.theta_over_y_route_ratio"),
        ReadoutMetric(
            "mains_phase_noise_theta", "µrad/√Hz", "最近 50 Hz 频点 theta 走线的相位噪声，衡量工频污染",
            path="band_3_50_hz.mains_theta_rad_per_sqrt_hz", scale=1e6),
        ReadoutMetric(
            "working_point_slope", "V/rad", "噪声采集工作点的 y 通道斜率，y/K 折算的分母",
            path="working_point.noise_slope_v_per_rad"),
        ReadoutMetric(
            "tangent_median_slope", "V/rad", "相图逐段切线斜率中位数；圆模型下应等于圆半径",
            path="diagram.tangent_median_v_per_rad"),
        ReadoutMetric(
            "response_fc", "Hz", "A05 频响拟合得到的 Lorentzian 半宽 fc；A05 跳过时为默认模型值或缺失",
            path="transfer.fc_hz"),
    ),
)

DEFINITION = ExperimentDefinition(
    id=run_format.EXPERIMENT_ID, title="Mx 标准射频相位灵敏度测量",
    category="measurement", family="z-chain", variant="mx-standard-no-pulse", beam_geometry="mx",
    data_type=run_format.DATA_TYPE,
    description=(
        "标准 Mx（不打脉冲）构型：GS200 常量主场 + MFLI Signal Output 1 的连续射频载波"
        "+ Z 脉冲链输出关闭 + 同频读出。索引 0 使用基础版普通正弦与 Demod 1，仅支持固定带宽；索引 3 使用 MF-MOD 与 Demod 4。"
        "A02 按主磁场标定式反算 GS200 电流并回读，随后同步时钟、开温控、写 X 偏置与共同触发、"
        "保持 Z 脉冲链 OFF（burst、调制、SYNC 与输出全关）并逐项回读、配置 窄带静态读出"
        "并启动连续载波（PM 边带关闭）；"
        "A03 先等原子响应稳定并采一段丢弃做预热，再按整周网格逐点采 XY、末尾回采首点量漂移并做圆拟合；"
        "A04 按圆模型取 |cos phi| 最大的相图点做 ±5° 细扫，用实测相位角回归 dY/dphi 并与 R|cos phi| 互校；"
        "A05 只对本段与 A06 把所选解调器 切到高带宽档（DEMOD_DYNAMIC_TC / DEMOD_DYNAMIC_RATE），"
        "A05 默认固定带宽（SKIP_FREQUENCY_RESPONSE=true）：不开 MF-MOD 边带 PM、不扫频，只切宽带档并把默认线宽"
        "（DEFAULT_RESPONSE_FC_HZ=130 Hz，HWHM）记入本轮；取消跳过时开启 2° 峰值相干边带 PM 并按 PM_FREQUENCIES_HZ 逐点采 XY；"
        "A06 保持宽带档，按独立温控窗口分段采集无调制噪声，每帧体检。"
        "B01 输出圆拟合与逐段切线斜率、三条相位噪声路径（theta、y/K、切向投影）、A05 按工频与 5 kHz 载波泄漏模型"
        "拟合并以 √Lorentzian H0 归一化的频响，以及 A06 折算相位灵敏度（µrad/√Hz，含全频段 √Lorentzian 回补；"
        "A05 已跳过时改用默认 √Lorentzian：fc 取 DEFAULT_RESPONSE_FC_HZ、H0 取工作点斜率 K0，"
        "summary 显式标记 transfer_skipped 与 response_model）；"
        "绘图与 Mx 脉冲射频相位灵敏度实验共用同一套样式与同一张频率表，便于直接对比。"
        "结束阶段：先关闭 PM 边带并清零载波；随后 Z/X 归零回读、恢复温控与 GS200 原状态并断开设备；"
        "共同触发保持。"
        "A03–A06 依赖同一轮参数快照，重复运行会新建目录，不与旧帧拼接。"),
    documentation="docs/experiments/mx_standard_rf_phase_sensitivity.md",
    required_devices=("MFLI", "GS200", "DG4000/DG900", "TEC103（可选设温）"),
    required_mapping_keys=run_format.REQUIRED_MAPPING_KEYS,
    drive_requirements=run_format.DRIVE_REQUIREMENTS,
    execution_mode="typed_workflow", schema_version=MxStandardRfPhaseSensitivityParams.schema_version,
    acquisition_program="experiments/MxStandardRfPhaseSensitivity.py",
    analysis_program="experiments/MxStandardRfPhaseSensitivity_plot.py",
    wiring_notes=(
        "Y_magnetic_field 按映射：接 MFLI Signal Output 时经串联大电阻进 Y 方向射频线圈；"
        "索引 0 声明 sine，DG 通道或 MFLI 均可（DG 写普通正弦），索引 3 声明 mfmod，只有带 MF-MOD 的 MFLI 可用；上下边带只在 A05 "
        "频响扫频期间按 2° 峰值开启，A06 前关闭并回读。"
        "MFLI Signal Input 1 接探测器，索引 0 用 Demod 1 与输出共用 Osc 1，索引 3 用 Demod 4 / Osc 4 读出。"
        "整周扫描只改变输出相位，保持解调相位不变。",
        "Z_magnetic_field 通道由 DG4000/DG900 直驱（1200B 已拆除）：本实验不打 Z 脉冲，也不写任何 Z 通道"
        "时变输出，A02 保持脉冲链 OFF（burst、调制、SYNC 与输出全关）并逐项回读；"
        "Time_sequence_2 提供 5 kHz 方波共同触发并全程保持输出与 SYNC。",
        "GS200 走 main_magnetic_field 映射（电流模式），电流只由主磁场标定式反算；"
        "温度开关 Temp_Switch 关 0 V ON、开 5 V ON，TEC 只下发界面目标温度。"),
    safety_notes=(
        "预检按 main_magnetic_field ±20 mA、MFLI Signal Output 1 ±10 V 包络（含 A05 的 2° 峰值边带）、"
        "X/共同触发/温控电平逐项校验；Z 通道保持脉冲链 OFF，只按 Z_magnetic_field 校验 0 V；"
        "反算电流写入前再校验一次，写入后按 1% 回读核对。",
        "每帧先关温控并在内存采集，恢复 5 V DC + ON 并等待后才写盘；含 100 Hz 以上单音超过直流 20% 的帧直接作废"
        "（宽带档忽略 5 kHz 载波泄漏的已知寄生频点）。",
        "结束阶段先关输出再归零：关闭已启用的边带并将 Out1 偏置与载波幅值归零；"
        "随后 Z/X 归零回读、恢复温控与 GS200 原状态、"
        "停解调传输并断开设备；收尾失败不记为安全完成，也不覆盖原始采集错误。"),
    readout=READOUT,
    run_history=RunHistory(run_format=run_format, historical_parameters=run_format.recorded_parameters),
    workflow_api=WorkflowApi(history="add_history_routes", gate="run_history"),
    schema_provider=ADAPTER.schema, defaults_saver=ADAPTER.save_defaults, preflight_runner=ADAPTER.preflight,
    derive_runner=ADAPTER.derive, experiment_runner=ADAPTER.run, analysis_runner=ADAPTER.analyze,
)
