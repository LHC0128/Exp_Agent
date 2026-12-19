"""RF DirectAW 频率响应实验定义。"""

from ...experiments.contracts import ExperimentDefinition, WorkflowApi
from ...experiments.preflight import workflow_preflight
from ...experiments.typed import TypedWorkflowAdapter
from .models import RFDirectAWFrequencyParams
from . import run_format


ADAPTER = TypedWorkflowAdapter(
    "rf-sensitivity-direct-aw-frequency",
    "RF_Field_Sensitivity_AW_FreqSweep_DirectAW",
    RFDirectAWFrequencyParams,
    "lab_workflows.experiment_modules.rf_sensitivity_direct_aw_frequency.workflow",
    "lab_workflows.experiment_modules.rf_sensitivity_direct_aw_frequency.analysis",
)


preflight = workflow_preflight(ADAPTER)

def _summary_parameters(config, path):
    return run_format.historical_parameters(config)


DEFINITION = ExperimentDefinition(
    documentation="docs/experiments/rf_field_measurement_2.md",
    id="rf-sensitivity-direct-aw-frequency",
    title="RF 灵敏度频率扫描（DirectAW）",
    category="measurement",
    family="rf-sensitivity",
    variant="direct-aw", beam_geometry="bell-bloom",
    description="固定 Z RF 幅度，扫描频率和源相位；dg_am 提供外触发，dg_comp 两路输出正交 DirectAW。运行／历史双 Tab 提供真实可勾选步骤，节点内编辑、顶部保存／预检／完整运行；草稿应用后显式重跑，分步等待保持输出和硬件锁。双主电压物理回环仅支持 HF2，MFLI 在连接前拒绝，输入高阻／DC。恢复温控后保存，保留已读样本及原始错误；独立目录分析沿用原 R 中位数、相干分量及带宽诊断，无额外覆盖参数。分步角色由清单声明，状态与产物以执行记录为准。",    data_type="RF_Field_Sensitivity_AW_FreqSweep_DirectAW",
    required_devices=("GS200", "DG900", "DG4000", "HF2"),
    required_mapping_keys=run_format.REQUIRED_MAPPING_KEYS,
    drive_requirements=run_format.DRIVE_REQUIREMENTS,
    execution_mode="typed_workflow",
    acquisition_program="experiments/RF_Field_Sensitivity_AW_FreqSweep_DirectAW.py",
    analysis_program="experiments/RF_Field_Sensitivity_AW_FreqSweep_plot.py",
    wiring_notes=("确认 DirectAW 外触发、Z RF 连续正弦与 Demod0 Y 物理回环接线。", "X/Y 直接任意波需 DG 通道（外触发无限 Burst），映射到 MFLI 输出时预检拒绝。"),
    safety_notes=("预检波形文件、触发电平和全部输出限值后才允许启动。",),
    workflow_api=WorkflowApi(history="history_router", gate="run_format",
        summary_parameters=_summary_parameters),
    schema_provider=ADAPTER.schema, schema_version=ADAPTER.params_type.schema_version,
    defaults_saver=ADAPTER.save_defaults,
    preflight_runner=preflight,
    experiment_runner=ADAPTER.run,
    analysis_runner=ADAPTER.analyze,
)
