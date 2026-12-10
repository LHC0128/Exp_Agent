"""本实验会话薄接线与只读历史；规则及安全恢复均在共享工作流。"""
from lab_workflows.experiment_modules.t2_calibration.definition import ADAPTER, DEFINITION

from .session_factory import DeclaredSessionService
from .workflow_history import RunHistoryGate, add_history_routes
from .workflow_sessions import create_router as workflow_router


class T2SessionService(RunHistoryGate, DeclaredSessionService):
    experiment = "t2_calibration"
    run_history = DEFINITION.run_history


def create_router(service):
    return add_history_routes(workflow_router(service), service)
