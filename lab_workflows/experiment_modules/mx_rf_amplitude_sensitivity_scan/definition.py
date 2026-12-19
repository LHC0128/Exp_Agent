"""双构型逐幅配对测量的无硬件注册入口。"""
from ...experiments.contracts import (
    AgentReadout, ExperimentDefinition, ReadoutMetric, ReadoutTable, RunHistory, WorkflowApi,
)
from ...experiments.typed import TypedWorkflowAdapter
from ...experiments.preflight import WorkflowDefaultsMixin
from . import run_format
from .models import MxRfAmplitudeSensitivityScanParams
from .preparation import preflight


class Adapter(WorkflowDefaultsMixin, TypedWorkflowAdapter):
    _workflow_preflight = staticmethod(preflight)
    preflight_errors = (OSError, KeyError, TypeError, ValueError)

    """预检与默认值保存都走本实验的无硬件预检，避免只校验字段不含映射与限值。"""

MODULE = "lab_workflows.experiment_modules.mx_rf_amplitude_sensitivity_scan"
ADAPTER = Adapter(run_format.EXPERIMENT_ID, run_format.DATA_TYPE, MxRfAmplitudeSensitivityScanParams,
                  f"{MODULE}.workflow", f"{MODULE}.analysis")
_FLOOR = "1–1000 Hz 内按 1 Hz 分箱取最低若干箱的相位噪声（含 √Lorentzian 回补）"
_BAND = "3–50 Hz 带内中位相位噪声（含 √Lorentzian 回补，fc 取各构型固定模型值 130 Hz，非实测频响）"

READOUT = AgentReadout(
    metrics=(
        ReadoutMetric(
            "standard_floor_min", "µrad/√Hz", f"标准构型各幅度点中最低的底噪：{_FLOOR}",
            table="points", column="floor_urad", reduce="min", where=(("mode", "standard"),),
            at=("vpp", "repeat"), edge=("vpp",)),
        ReadoutMetric(
            "sine_floor_min", "µrad/√Hz", f"正弦控制各幅度点中最低的底噪：{_FLOOR}",
            table="points", column="floor_urad", reduce="min", where=(("mode", "sine"),),
            at=("vpp", "repeat"), edge=("vpp",)),
        ReadoutMetric(
            "standard_band_min", "µrad/√Hz", f"标准构型各幅度点中最低的{_BAND}",
            table="points", column="band_urad", reduce="min", where=(("mode", "standard"),),
            at=("vpp", "repeat"), edge=("vpp",)),
        ReadoutMetric(
            "sine_band_min", "µrad/√Hz", f"正弦控制各幅度点中最低的{_BAND}",
            table="points", column="band_urad", reduce="min", where=(("mode", "sine"),),
            at=("vpp", "repeat"), edge=("vpp",)),
        ReadoutMetric(
            "standard_slope_max", "V/rad", "标准构型各幅度点中最大的工作点局部切向斜率（解调输出对相位的响应）",
            table="points", column="slope_v_per_rad", reduce="max", where=(("mode", "standard"),),
            at=("vpp", "repeat"), edge=("vpp",)),
        ReadoutMetric(
            "sine_slope_max", "V/rad", "正弦控制各幅度点中最大的工作点局部切向斜率（解调输出对相位的响应）",
            table="points", column="slope_v_per_rad", reduce="max", where=(("mode", "sine"),),
            at=("vpp", "repeat"), edge=("vpp",)),
        ReadoutMetric(
            "best_floor_gain", "1", "控制收益（底噪）：同批两构型各取最佳底噪之比 标准/正弦，大于 1 表示正弦更低",
            ratio=("standard_floor_min", "sine_floor_min")),
        ReadoutMetric(
            "best_band_gain", "1", "控制收益（3–50 Hz 频段）：同批两构型各取最佳频段噪声之比 标准/正弦",
            ratio=("standard_band_min", "sine_band_min")),
        ReadoutMetric(
            "best_slope_gain", "1", "控制收益（斜率）：同批两构型各取最大斜率之比 正弦/标准",
            ratio=("sine_slope_max", "standard_slope_max")),
        ReadoutMetric(
            "sine_floor_inverse_coefficient", "mVpp·µrad/√Hz",
            "正弦控制底噪按 floor = 系数 / Vpp（Vpp 以 mVpp 计，指数固定 -1）在拟合幅度区间内的几何平均系数",
            path="inverse_fit.coefficient_mvpp_urad"),
        ReadoutMetric(
            "sine_floor_inverse_log_se", "1",
            "上述系数的自然对数标准误，约等于系数的相对不确定度",
            path="inverse_fit.log_se"),
    ),
    tables=(
        ReadoutTable(
            "points", "points",
            ("mode", "repeat", "vpp", "slope_v_per_rad", "floor_urad", "band_urad", "static_band_urad",
             "voltage_uv"),
            "逐构型、逐 Y 射频幅度、逐轮的测量点；band 与 floor 含模型回补，static_band 不含回补，"
            "voltage 为带内输出电压噪声；另有 *_se_urad 标准误、quality_passed 等列可按名取回",
            (("vpp", "Vpp"), ("slope_v_per_rad", "V/rad"), ("floor_urad", "µrad/√Hz"),
             ("band_urad", "µrad/√Hz"), ("static_band_urad", "µrad/√Hz"),
             ("voltage_uv", "µV/√Hz"))),
        ReadoutTable(
            "gains", "gains",
            ("repeat", "vpp", "floor_gain", "band_gain", "voltage_gain", "slope_gain"),
            "同一轮同一幅度下标准与正弦的配对比值：floor、band、voltage 为 标准/正弦（大于 1 表示正弦噪声更低），"
            "slope 为 正弦/标准（大于 1 表示正弦斜率更大）。同幅度比值含标准构型在高幅度下的功率展宽，"
            "不是控制收益；控制收益用 best_*_gain（同批各取最佳）",
            (("vpp", "Vpp"), ("floor_gain", "1"), ("band_gain", "1"), ("voltage_gain", "1"),
             ("slope_gain", "1"))),
    ),
    analysis_version=run_format.ANALYSIS_VERSION,
    rerun_steps=("B01",),
)

DEFINITION = ExperimentDefinition(
    id=run_format.EXPERIMENT_ID, title="Mx 射频幅度与相位灵敏度扫描",
    category="measurement", family="z-chain", variant="mx-rf-amplitude", beam_geometry="mx",
    data_type=run_format.DATA_TYPE,
    description=(
        "标准 Mx、正弦控制可单独扫描，也可在每个 Y 射频幅度依次测两种构型后再换档。"
        "标准 Mx 由标定反算主场并关闭 Z，正弦控制使用指定主场及同频连续 Z 正弦。"
        "整周定位后连续细扫，正弦峰触边补扫、首轮残差超限时同中心复核宽窗，未收敛再加密，以局部切向斜率折算噪声。标准圆半径只作对照。"
        "两路响应带宽为独立模型，非实测频响。输出灵敏度、斜率、未回补切向噪声及配对比较。"),
    documentation="docs/experiments/mx_rf_amplitude_sensitivity_scan.md",
    required_devices=("MFLI", "GS200", "DG4000/DG900"),
    required_mapping_keys=run_format.REQUIRED_MAPPING_KEYS,
    drive_requirements=run_format.DRIVE_REQUIREMENTS,
    execution_mode="typed_workflow", schema_version=MxRfAmplitudeSensitivityScanParams.schema_version,
    acquisition_program="experiments/MxRfAmplitudeSensitivityScan.py", analysis_program="experiments/MxRfAmplitudeSensitivityScan_plot.py",
    wiring_notes=(
        "Y_magnetic_field 按映射驱动 Y 射频（MFLI Signal Output 或 DG 通道，声明 sine），MFLI In1 接探测器，"
        "Demod 1 与载波共用 Osc 1，扫描输出相位而非解调参考；当前接法见「装置拓扑」页。",
        "GS200 接主场，Z_magnetic_field 映射的 DG 通道直驱 Z，X_magnetic_field 供直流偏置；共同触发保持。"),
    safety_notes=(
        "执行前校验整个计划的主场和输出包络；同一时刻只施加一种构型，切换前核对关断。",
        "温控恢复后写盘；取消或异常时关控制场及射频，恢复温控与主场并检查断开结果。"),
    readout=READOUT,
    run_history=RunHistory(run_format=run_format, historical_parameters=run_format.recorded_parameters),
    workflow_api=WorkflowApi(history="add_history_routes", gate="run_history"),
    schema_provider=ADAPTER.schema, defaults_saver=ADAPTER.save_defaults, preflight_runner=ADAPTER.preflight,
    derive_runner=ADAPTER.derive, experiment_runner=ADAPTER.run, analysis_runner=ADAPTER.analyze,
)
