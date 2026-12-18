"""示波器采集的统一实验定义。"""

from ...experiments.contracts import ExperimentDefinition, WorkflowApi
from ...experiments.typed import TypedWorkflowAdapter
from ...common import load_mapping
from .models import ScopeCaptureParams
from . import run_format

ADAPTER = TypedWorkflowAdapter(
    "scope-capture", "Scope_Capture", ScopeCaptureParams,
    "lab_workflows.experiment_modules.scope_capture.workflow",
    "lab_workflows.experiment_modules.scope_capture.analysis",
)


def _preflight(values: dict[str, object]) -> list[str]:
    """在通用参数预检之外，按条件检查温控开关映射。"""
    errors = ADAPTER.preflight(values)
    if errors:
        return errors
    try:
        params = ScopeCaptureParams.from_external({**ADAPTER.defaults().to_external(), **values})
    except (TypeError, ValueError):
        return errors
    if not params.disable_temperature_control:
        return errors
    mapping = load_mapping()
    config = mapping.get("Temp_Switch")
    if (
        not config
        or config.get("instrument") != "signal_generator"
        or not config.get("resource")
        or config.get("channel") is None
    ):
        errors.append("启用关闭温控采集时，Temp_Switch 必须解析为有效信号发生器通道")
    return errors

def _session_preflight(values, root):
    from . import workflow
    params = ADAPTER._resolved(values) if isinstance(values, dict) else values
    return workflow.preflight(params, root)


def _run_directory(service, run_id, *, allow_running=False):
    path = service.base_run_directory(run_id, allow_running=True)
    config = service.history_config_reader(path / "experiment_config.yaml")
    if reason := run_format.format_block_reason(config):
        raise service.http_error(422, reason)
    if not allow_running and config.get("completion_status") == "running":
        raise service.http_error(409, "本轮扫描仍在写入数据", "run_busy")
    return path


DEFINITION = ExperimentDefinition(
    documentation="docs/experiments/scope_capture.md",
    id="scope-capture", title="示波器采集", category="measurement",
    family="scope", variant="single-channel",
    description=("单通道时域采集与固定 Welch PSD，运行页按依赖分步执行，历史波形可叠加比较。"
                 "节点内编辑参数，应用后显式重跑新目录；可选 Temp_Switch 门控，"
                 "按 SYSTEM_SETTLE_S 稳定，完整帧恢复温控后原子保存，独立分析绑定具体目录。分步角色由清单声明，状态与产物以执行记录为准。"),
    data_type="Scope_Capture", required_devices=("SDS",),
    required_mapping_keys=("scope_waveform",), execution_mode="typed_workflow",
    acquisition_program="experiments/Scope_Capture.py",
    analysis_program="experiments/Scope_Capture_plot.py",
    wiring_notes=(
        "将待测信号接入选定的 SDS 通道。",
        "启用关闭温控采集时，Temp_Switch 映射通道必须连接温度开关信号。",
    ),
    safety_notes=(
        "结束时停止 SDS 采集并断开连接。",
        "关闭温控采集在正常、异常和取消路径均尝试恢复为 5V ON。",
    ),
    workflow_api=WorkflowApi(history="include_history", diagram="示波器采集.excalidraw",
        preflight=_session_preflight, run_directory=_run_directory),
    schema_version=ADAPTER.params_type.schema_version,
    schema_provider=ADAPTER.schema, defaults_saver=ADAPTER.save_defaults,
    preflight_runner=_preflight, experiment_runner=ADAPTER.run,
    analysis_runner=ADAPTER.analyze,
)
