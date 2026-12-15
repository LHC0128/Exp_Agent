"""Mx 射频幅度与相位灵敏度扫描的会话接线；历史、产物和分析使用同一运行格式资格。"""
from lab_workflows.experiment_modules.mx_rf_amplitude_sensitivity_scan.definition import DEFINITION

from .session_factory import DeclaredSessionService
from .workflow_history import RunHistoryGate, add_history_routes
from .workflow_sessions import create_router as workflow_router


class MxRfAmplitudeSensitivityScanSessionService(RunHistoryGate, DeclaredSessionService):
    experiment = "mx_rf_amplitude_sensitivity_scan"
    run_history = DEFINITION.run_history


def create_router(service):
    return add_history_routes(workflow_router(service), service)
