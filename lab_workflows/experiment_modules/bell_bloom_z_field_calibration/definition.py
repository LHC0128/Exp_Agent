"""Bell-Bloom 小线圈 Z 场（Z DC）频率标定注册。"""

from ...experiments.contracts import ExperimentDefinition, WorkflowApi
from ...experiments.typed import TypedWorkflowAdapter
from ...common import load_mapping
from ...steps.field_drive import BACKEND_MFLI, endpoint_backend
from .models import BellBloomZFieldCalibrationParams

from . import run_format
from .run_format import EXPERIMENT_ID, DATA_TYPE, REQUIRED_MAPPING_KEYS

MAPPING_KEYS = REQUIRED_MAPPING_KEYS
ADAPTER = TypedWorkflowAdapter(
    EXPERIMENT_ID, DATA_TYPE, BellBloomZFieldCalibrationParams,
    "lab_workflows.experiment_modules.bell_bloom_z_field_calibration.workflow",
    "lab_workflows.experiment_modules.bell_bloom_z_field_calibration.analysis",
)


GATE_MODELS = ("DG4000", "DG900")


def validate_hardware(mapping):
    keys = ("Pump_modulation", "Time_sequence")
    # Z 接信号源时沿用 DG4000/DG900 约束（扫描中回读 DC 波形与输出）；接 MFLI 信号输出由驱动层能力预检与写后回读负责。
    if endpoint_backend(mapping["Z_magnetic_field"]) != BACKEND_MFLI:
        keys = ("Z_magnetic_field", *keys)
    for key in keys:
        model = str(mapping[key].get("model", "")).strip().upper()
        if model not in GATE_MODELS:
            raise ValueError(f"{key} 需要 DG4000 或 DG900 硬件方案（当前 {model or '未配置'}）")
    if mapping["lockin_demod0"]["demod_idx"] != 0:
        raise ValueError("本实验只使用锁相放大器 Demod0，请将 lockin_demod0 映射到 Demod0")


def preflight(values):
    errors = ADAPTER.preflight(values)
    try:
        validate_hardware(load_mapping())
    except (KeyError, ValueError) as exc:
        errors.append(str(exc))
    return errors


def _run_directory(service, run_id, *, allow_running=False):
    path = service.base_run_directory(run_id, allow_running=allow_running)
    config = service.history_config_reader(path / "experiment_config.yaml")
    if not allow_running and config.get("completion_status") == "acquired":
        raise service.http_error(409, "本轮扫描尚未完成安全收尾", "run_busy")
    if not allow_running and (reason := run_format.analysis_block_reason(config)):
        raise service.http_error(422, reason)
    return path


DEFINITION = ExperimentDefinition(
    documentation="docs/experiments/bell_bloom_z_field_calibration.md",
    id=EXPERIMENT_ID, title="Bell-Bloom 小线圈 Z 场（Z DC）频率标定",
    category="calibration", family="z-field-calibration", variant="bell-bloom-gated", beam_geometry="bell-bloom",
    description="扫描 Z DC 与 Pump 调制/解调频率，仅采集 Demod0 R，离线以平方根洛伦兹幅度模型拟合共振中心并标定带符号 Hz/V；γ 为幅度 −3 dB 半宽，历史结果不自动改写。运行页按节点编辑、应用并显式重跑，完整运行共用步骤；历史分析覆盖与下一次实验设置独立。每个频点配置后关闭温控，按 SYSTEM_SETTLE_S 稳定并采集至内存，恢复后保存；TEC 仅设 UI 目标温度。结束按最近已执行配置恢复零偏参考 Pump 脉冲与锁相，保留主场和光功率。分步角色由清单声明，状态与产物以执行记录为准。",
    data_type=DATA_TYPE, required_devices=("GS200", "DG4000/DG900", "锁相放大器"),
    required_mapping_keys=MAPPING_KEYS, drive_requirements=run_format.DRIVE_REQUIREMENTS,
    execution_mode="typed_workflow",
    acquisition_program="experiments/Bell_Bloom_Z_Field_Calibration.py",
    analysis_program="experiments/Bell_Bloom_Z_Field_Calibration_plot.py",
    wiring_notes=("Pump 100 MHz 载波采用 Gated/External Burst，CH2 的 0–5 V 脉冲接外部门控输入。",
                  "Z DC 由映射指定的 DG4000/DG900 通道或 MFLI 信号输出控制（驱动层按映射解析）；锁相放大器 Demod0 同步解调并只采集 R，X/Y 输出关闭。"),
    safety_notes=("每频点关闭温控采集后恢复 5 V ON；TEC 不可用时由外部软件控温。",
                  "结束时 Z 归零关闭，Pump 脉冲和锁相放大器恢复零偏参考频率，保留主场及光功率。"),
    workflow_api=WorkflowApi(run_directory=_run_directory),
    schema_version=ADAPTER.params_type.schema_version, schema_provider=ADAPTER.schema, defaults_saver=ADAPTER.save_defaults,
    preflight_runner=preflight, experiment_runner=ADAPTER.run,
    analysis_runner=ADAPTER.analyze, auto_analyze=True,
)
