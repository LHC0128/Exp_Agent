"""线圈驱动链路电学特性的正式强类型定义；schema 和预检均无硬件副作用。"""
from ...common import WorkflowCancelled, emit
from ...experiments.contracts import ExperimentDefinition, WorkflowApi
from ...experiments.typed import TypedWorkflowAdapter
from ...experiments.preflight import WorkflowDefaultsMixin
from . import run_format
from .models import CoilDriveCharacterizationParams
from .preparation import preflight

DESCRIPTION = (
    "π 脉冲准备第 1 步：不需要原子，测 Z 通道高阻档直驱 → 阻尼电阻 → 线圈 → 采样电阻回路的电学特性（无功放）。"
    "A02 让 Z 通道停输出并配成高阻档，写入电平即开路电动势；"
    "A03 在 DG 输出关/开两态、DC 0 V 下测信号源零偏，并用小直流核对实测 I/V 落在按回路总电阻"
    "（含 DG 50 Ω 源阻抗）预测的 1/R_loop 的下偏比例与上偏倍数之间；"
    "A04 正弦扫频得到 |I/V_drive|、相对同步沿的相位与 −3 dB 带宽；A05 用 0→I 矩形脉冲测上升/下降时间、过冲与 ∫I dt。"
    "离线分析给出零偏、传递函数，以及面积偏差与平台峰值同时满足容差的最短实测脉宽。"
    "计划电流须在 z_pulse_coil_current 限值内、信号源电平在 ±10 V 内，每帧实测越限即中止；"
    "纯电学工具，不连接 TEC、不操作温控。"
    "结束先将 Z 通道 DC 0 V、关闭同步与输出，再停止并断开 DHO900。"
)


class CoilDriveAdapter(WorkflowDefaultsMixin, TypedWorkflowAdapter):
    _workflow_preflight = staticmethod(preflight)
    preflight_errors = (OSError, KeyError, TypeError, ValueError)

    def analyze(self, run_dir, progress=None, *, cancellation=None):
        if cancellation and cancellation.cancelled:
            raise WorkflowCancelled("分析已取消，原始数据保留")
        emit(progress, "analysis", f"分析 {run_dir.name}", 90, estimated_remaining_seconds=None)
        self._execute_analysis(run_dir=run_dir, progress=progress, cancellation=cancellation)
        return {"run_dir": str(run_dir), "artifacts": [str(p) for p in (run_dir / "results").iterdir() if p.is_file()]}


def _summary_parameters(config, path):
    return run_format.recorded_parameters(config)


MODULE = "lab_workflows.experiment_modules.coil_drive_characterization"
ADAPTER = CoilDriveAdapter(run_format.EXPERIMENT_ID, run_format.DATA_TYPE, CoilDriveCharacterizationParams,
                           f"{MODULE}.workflow", f"{MODULE}.analysis")
DEFINITION = ExperimentDefinition(
    documentation="docs/experiments/coil_drive_characterization.md",
    id=run_format.EXPERIMENT_ID, wiring_target=run_format.EXPERIMENT_ID, title="线圈驱动链路电学特性", category="calibration",
    family="coil-drive", variant="dg-direct", description=DESCRIPTION, data_type=run_format.DATA_TYPE,
    required_devices=("信号发生器", "DHO900"), required_mapping_keys=run_format.REQUIRED_MAPPING_KEYS,
    drive_requirements=run_format.DRIVE_REQUIREMENTS,
    acquisition_exception=True,
    execution_mode="typed_workflow", schema_version=CoilDriveCharacterizationParams.schema_version,
    acquisition_program="experiments/Coil_Drive_Characterization.py",
    analysis_program="experiments/Coil_Drive_Characterization_plot.py",
    wiring_notes=(
        "Z_magnetic_field 主输出 → 阻尼电阻 → 线圈 → 采样电阻 → 信号源返回地；A02 把信号源负载配成高阻，"
        "回路电阻计入 Z_DRIVE_SOURCE_IMPEDANCE_OHM（DG 固定 50 Ω）。",
        "DHO900 SCOPE_CURRENT_CHANNEL 正端接线圈与采样电阻之间、地夹接返回地；SCOPE_SYNC_CHANNEL 接 Z 通道同步输出。",
    ),
    safety_notes=(
        "z_pulse_coil_current 必须有有限上下界；计划电流、信号源电平和电阻平均功耗在连接前预检。",
        "DG 直驱时线圈电流上限由开路电动势 ±10 V 与回路电阻决定（72 Ω 回路约 139 mA）；预检拒绝超出的电平。",
        "每帧实测越限、I/V 上偏超过 GAIN_TOLERANCE 或下偏低于 GAIN_LOWER_RATIO、最大量程仍削顶即中止并安全收尾。",
    ),
    workflow_api=WorkflowApi(history="history_router", gate="identity",
        summary_parameters=_summary_parameters),
    schema_provider=ADAPTER.schema, defaults_saver=ADAPTER.save_defaults, preflight_runner=ADAPTER.preflight,
    derive_runner=ADAPTER.derive, experiment_runner=ADAPTER.run, analysis_runner=ADAPTER.analyze)
