"""复用全局互斥、会话、历史、独立分析和安全文件路由。"""
from lab_workflows.experiment_modules.rf_control_scale_sensitivity import run_format

from .session_factory import DeclaredSessionService, RunFormatGate


class RFControlScaleSessionService(RunFormatGate, DeclaredSessionService):
    experiment = "rf_control_scale_sensitivity"
    diagram = "RF Control Scale.excalidraw"
    run_format = run_format
    format_always = True
