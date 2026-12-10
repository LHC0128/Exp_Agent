"""射频相位响应实验的薄会话接线；历史读取复用同一格式资格。"""
from lab_workflows.experiment_modules.rf_phase_response.definition import DEFINITION

from .session_factory import DeclaredSessionService
from .workflow_history import add_history_routes
from .workflow_sessions import create_router as workflow_router


class RfPhaseResponseSessionService(DeclaredSessionService):
    experiment = "rf_phase_response"
    run_history = DEFINITION.run_history


def create_router(service):
    return add_history_routes(workflow_router(service), service)
