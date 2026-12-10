"""光功率优化复用全局队列、会话与历史接口，不复制实验规则。"""
from lab_workflows.experiment_modules.mx_y_rf_power_optimization import run_format

from .workflow_sessions import create_router

from .session_factory import DeclaredSessionService, RunFormatGate


class MxYRFPowerOptimizationSessionService(RunFormatGate, DeclaredSessionService):
    experiment = "mx_y_rf_power_optimization"
    run_format = run_format
    format_always = True
    analysis_when_readonly = True
    analysis_error_code = "run_busy"
