"""π 脉冲面积标定的正式强类型定义；schema 和预检均无硬件副作用。"""
from ...experiments.contracts import ExperimentDefinition, RunHistory, WorkflowApi
from ...experiments.typed import TypedWorkflowAdapter
from ...experiments.preflight import WorkflowDefaultsMixin
from . import run_format
from .models import PiPulseCalibrationParams
from .preparation import preflight

DESCRIPTION = (
    "只用电学链路（Z 通道高阻档直驱 → 阻尼电阻 → 线圈 → 采样电阻，无功放）标定 π 脉冲：固定峰值电流，"
    "逐个单脉冲宽度打 ±π 双脉冲，每次捕获存原始波形并逐发积分，由 θ = 2πK∫(I−I_base)dt 得到角度，"
    "线性内插出 θ = 目标角（默认 π）对应的宽度，并与按线圈常数预测的宽度对比。"
    "写入幅度按目标峰值电流与回路电阻换算（Vpp = 2·I·R_loop，叠加偏置后在 ±10 V 内），实际电流以采样电阻波形为准。"
    "全程不连接原子、TEC 或 GS200；结束把 Z 通道归零并关闭同步/输出。"
)


class PiPulseCalibrationAdapter(WorkflowDefaultsMixin, TypedWorkflowAdapter):
    _workflow_preflight = staticmethod(preflight)
    preflight_errors = (OSError, KeyError, TypeError, ValueError)

    def analyze(self, run_dir, progress=None, *, cancellation=None):
        from ...common import WorkflowCancelled, emit
        if cancellation and cancellation.cancelled:
            raise WorkflowCancelled("分析已取消，原始数据保留")
        emit(progress, "analysis", f"分析 {run_dir.name}", 90, estimated_remaining_seconds=None)
        self._execute_analysis(run_dir=run_dir, progress=progress, cancellation=cancellation)
        return {"run_dir": str(run_dir), "artifacts": [str(p) for p in (run_dir / "results").iterdir() if p.is_file()]}


MODULE = "lab_workflows.experiment_modules.pi_pulse_calibration"
ADAPTER = PiPulseCalibrationAdapter(run_format.EXPERIMENT_ID, run_format.DATA_TYPE, PiPulseCalibrationParams,
                                    f"{MODULE}.workflow", f"{MODULE}.analysis")
DEFINITION = ExperimentDefinition(
    documentation="docs/experiments/pi_pulse_calibration.md",
    id=run_format.EXPERIMENT_ID, title="π 脉冲面积标定", category="calibration",
    family="z-chain", variant="pi-area", description=DESCRIPTION, data_type=run_format.DATA_TYPE,
    required_devices=("信号发生器", "DHO900"),
    required_mapping_keys=run_format.REQUIRED_MAPPING_KEYS,
    drive_requirements=run_format.DRIVE_REQUIREMENTS,
    acquisition_exception=True,
    execution_mode="typed_workflow", schema_version=PiPulseCalibrationParams.schema_version,
    acquisition_program="experiments/PiPulseCalibration.py",
    analysis_program="experiments/PiPulseCalibration_plot.py",
    wiring_notes=(
        "Z_magnetic_field 主输出 → 阻尼电阻 → 线圈 → 采样电阻 → 信号源返回地；A02 把信号源负载配成高阻，"
        "写入幅度即开路电动势，回路电阻计入 Z_DRIVE_SOURCE_IMPEDANCE_OHM（DG 固定 50 Ω）。",
        "DHO900 SCOPE_CURRENT_CHANNEL 接线圈与采样电阻之间，SCOPE_SYNC_CHANNEL 接 Z 通道同步输出并作触发。",
    ),
    safety_notes=(
        "z_pulse_coil_current 与 Z_magnetic_field 必须有有限上下界；脉冲峰值、偏置与电阻功耗在连接前预检。",
        "DG 直驱时线圈电流上限由开路电动势 ±10 V 与回路电阻决定（72 Ω 回路约 139 mA）；预检拒绝超出的电平。",
        "每帧实测电流越限或同步缺失即中止并安全收尾；结束先归零 Z 通道切断线圈电流。",
    ),
    run_history=RunHistory(run_format=run_format, historical_parameters=run_format.recorded_parameters),
    workflow_api=WorkflowApi(history="add_history_routes"),
    schema_provider=ADAPTER.schema, defaults_saver=ADAPTER.save_defaults, preflight_runner=ADAPTER.preflight,
    derive_runner=ADAPTER.derive, experiment_runner=ADAPTER.run, analysis_runner=ADAPTER.analyze)
