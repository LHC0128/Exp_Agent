"""Mx 脉冲射频相位灵敏度主场扫描的注册定义；导入不连接设备。"""
from ...experiments.contracts import ExperimentDefinition, RunHistory, WorkflowApi
from ...experiments.typed import TypedWorkflowAdapter
from ...experiments.preflight import WorkflowDefaultsMixin
from . import run_format
from .models import RfPhaseSensitivityMainFieldScanParams
from .preparation import preflight


class Adapter(WorkflowDefaultsMixin, TypedWorkflowAdapter):
    _workflow_preflight = staticmethod(preflight)
    preflight_errors = (OSError, KeyError, TypeError, ValueError)

MODULE = "lab_workflows.experiment_modules.rf_phase_sensitivity_main_field_scan"
ADAPTER = Adapter(run_format.EXPERIMENT_ID, run_format.DATA_TYPE, RfPhaseSensitivityMainFieldScanParams,
                  f"{MODULE}.workflow", f"{MODULE}.analysis")
DEFINITION = ExperimentDefinition(
    id=run_format.EXPERIMENT_ID, title="Mx 脉冲射频相位灵敏度：主磁场扫描", category="optimization",
    family="z-chain", variant="rf-phase-sensitivity-main-field-scan", beam_geometry="mx", data_type=run_format.DATA_TYPE,
    description=("在固定射频幅度与 X/Y 偏置下逐点扫描 GS200 主磁场电流，每个电流点都在同一硬件会话内重做"
                 "Mx 脉冲射频相位灵敏度的整周扫描与工作点选择、局部 K₀ 标定、基带频响与无调制噪声，"
                 "点内按 1–1000 Hz、1 Hz 一格、最低 100 格的口径给出相位灵敏度底噪，"
                 "选出底噪最低的主场工作点，并在收尾时把主场停在最优点（无合格点则恢复运行前状态）。"),
    documentation="docs/experiments/rf_phase_sensitivity_main_field_scan.md",
    required_devices=("DG4000", "MFLI", "GS200", "TEC103（可选设温）"),
    required_mapping_keys=run_format.REQUIRED_MAPPING_KEYS,
    drive_requirements=run_format.DRIVE_REQUIREMENTS,
    execution_mode="typed_workflow", schema_version=RfPhaseSensitivityMainFieldScanParams.schema_version,
    acquisition_program="experiments/RfPhaseSensitivityMainFieldScan.py",
    analysis_program="experiments/RfPhaseSensitivityMainFieldScan_plot.py",
    wiring_notes=("与 rf-phase-sensitivity 完全相同：Time_sequence_2 接 Z 外触发并与 MFLI 共用 10 MHz 外部参考时钟。",
                  "Y_magnetic_field 按映射，能力要求与单点实验相同（索引 0 为 sine，DG 通道或 MFLI 均可；索引 3 为 mfmod，只有带 MF-MOD 的 MFLI 可用）；当前接法见「装置拓扑」页。",
                  "Z_magnetic_field 由 DG 通道高阻直驱（需任意波与外触发无限 Burst；1200B 已永久拆除）；main_magnetic_field 由 GS200 输出，"
                  "是本实验的扫描轴，也是收尾时保持在最优点的输出。"),
    safety_notes=("每条主场电流在预检和写入前按 main_magnetic_field 限值校验；写入后回读电流与输出状态。",
                  "每点先经安全收尾逻辑逐项恢复，失败即停止整轮扫描并保留已完成的点。",
                  "有最优点时保持 GS200 在该电流（输出 ON 并回读）；没有合格点则恢复运行前的主场状态。"
                  "Z/X/Y 驱动输出照常归零，温控恢复 5 V ON。"),
    run_history=RunHistory(run_format=run_format, historical_parameters=run_format.recorded_parameters),
    workflow_api=WorkflowApi(history="add_history_routes", gate="run_history"),
    schema_provider=ADAPTER.schema, defaults_saver=ADAPTER.save_defaults, preflight_runner=ADAPTER.preflight,
    derive_runner=ADAPTER.derive, experiment_runner=ADAPTER.run, analysis_runner=ADAPTER.analyze,
)
