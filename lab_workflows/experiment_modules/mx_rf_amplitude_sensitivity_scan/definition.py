"""双构型逐幅配对测量的无硬件注册入口。"""
from ...experiments.contracts import ExperimentDefinition, RunHistory, WorkflowApi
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
DEFINITION = ExperimentDefinition(
    id=run_format.EXPERIMENT_ID, title="Mx 射频幅度与相位灵敏度扫描",
    category="measurement", family="z-chain", variant="mx-rf-amplitude",
    data_type=run_format.DATA_TYPE,
    description=(
        "标准 Mx、正弦控制可单独扫描，也可在每个 Y 射频幅度依次测两种构型后再换档。"
        "标准 Mx 由标定反算主场并关闭 Z，正弦控制使用指定主场及同频连续 Z 正弦。"
        "整周定位后连续细扫，正弦峰触边补扫、首轮残差超限时同中心复核宽窗，未收敛再加密，以局部切向斜率折算噪声。标准圆半径只作对照。"
        "两路响应带宽为独立模型，非实测频响。输出灵敏度、斜率、未回补切向噪声及配对比较。"),
    documentation="docs/experiments/mx_rf_amplitude_sensitivity_scan.md",
    required_devices=("MFLI", "GS200", "DG4000/DG900"),
    required_mapping_keys=run_format.REQUIRED_MAPPING_KEYS,
    execution_mode="typed_workflow", schema_version=MxRfAmplitudeSensitivityScanParams.schema_version,
    acquisition_program="experiments/MxRfAmplitudeSensitivityScan.py", analysis_program="experiments/MxRfAmplitudeSensitivityScan_plot.py",
    wiring_notes=(
        "MFLI Out1 驱动 Y 射频，In1 接探测器，Demod 1 与载波共用 Osc 1，扫描输出相位而非解调参考。",
        "GS200 接主场，DG4000/DG900 直驱 Z，X 通道供直流偏置；共同触发保持。"),
    safety_notes=(
        "执行前校验整个计划的主场和输出包络；同一时刻只施加一种构型，切换前核对关断。",
        "温控恢复后写盘；取消或异常时关控制场及射频，恢复温控与主场并检查断开结果。"),
    run_history=RunHistory(run_format=run_format, historical_parameters=run_format.recorded_parameters),
    workflow_api=WorkflowApi(history="add_history_routes", gate="run_history"),
    schema_provider=ADAPTER.schema, defaults_saver=ADAPTER.save_defaults, preflight_runner=ADAPTER.preflight,
    derive_runner=ADAPTER.derive, experiment_runner=ADAPTER.run, analysis_runner=ADAPTER.analyze,
)
