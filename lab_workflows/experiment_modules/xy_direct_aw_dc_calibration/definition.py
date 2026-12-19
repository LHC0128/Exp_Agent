"""XY DirectAW DC 标定实验定义。"""

from ...experiments.contracts import ExperimentDefinition, WorkflowApi
from ...experiments.preflight import workflow_preflight
from ...experiments.typed import TypedWorkflowAdapter
from .models import XYDirectAWDCCalibrationParams
from . import run_format


ADAPTER = TypedWorkflowAdapter(
    "xy-direct-aw-dc-calibration",
    "XY_DirectAW_DC_Calibration",
    XYDirectAWDCCalibrationParams,
    "lab_workflows.experiment_modules.xy_direct_aw_dc_calibration.workflow",
    "lab_workflows.experiment_modules.xy_direct_aw_dc_calibration.analysis",
)


preflight = workflow_preflight(ADAPTER)

def _summary_parameters(config, path):
    return run_format.historical_parameters(config)


DEFINITION = ExperimentDefinition(
    documentation="docs/experiments/xy_direct_aw_dc_calibration.md",
    id="xy-direct-aw-dc-calibration",
    title="XY DirectAW DC 标定",
    category="calibration",
    family="xy-calibration",
    variant="direct-aw", beam_geometry="bell-bloom",
    description="以 DirectAW 恒定包络电压扫描 Z RF 频率，拟合峰位以标定控制。运行／历史双 Tab 提供真实可勾选步骤，节点内编辑、顶部保存／预检／完整运行；完整与分步共用业务，草稿应用后显式重跑。物理回环仅支持 HF2，MFLI 在连接前拒绝，输入高阻／DC；恢复温控后保存并抢救已读样本。独立目录分析保留原 Bloch 幅度模型／平方根洛伦兹单峰回退；新结果明确 γ、功率 −3 dB 宽与幅度半高宽，历史结果不自动改写；其余保留、固定杂散排除、边界筛选及正负支路／绝对电压标定，无额外覆盖参数。分步角色由清单声明，状态与产物以执行记录为准。",    data_type="XY_DirectAW_DC_Calibration",
    required_devices=("GS200", "DG900", "DG4000", "HF2"),
    required_mapping_keys=run_format.REQUIRED_MAPPING_KEYS,
    drive_requirements=run_format.DRIVE_REQUIREMENTS,
    execution_mode="typed_workflow",
    acquisition_program="experiments/XY_DirectAW_DC_Calibration.py",
    analysis_program="experiments/XY_DirectAW_DC_Calibration_plot.py",
    wiring_notes=("运行前按实验文档和 mapping.yaml 核对 DirectAW、Z RF 与物理回环接线。", "X/Y 直接任意波需 DG 通道（外触发无限 Burst），映射到 MFLI 输出时预检拒绝。"),
    safety_notes=("预检通过后才允许启动输出；异常和取消时恢复温控并关闭磁场输出。",),
    workflow_api=WorkflowApi(history="history_router", gate="run_format",
        summary_parameters=_summary_parameters),
    schema_provider=ADAPTER.schema, schema_version=ADAPTER.params_type.schema_version,
    defaults_saver=ADAPTER.save_defaults,
    preflight_runner=preflight,
    experiment_runner=ADAPTER.run,
    analysis_runner=ADAPTER.analyze,
)
