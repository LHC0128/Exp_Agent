"""π 脉冲宽度原子域定标的薄会话接线；历史读取复用同一格式资格。"""
from lab_workflows.experiment_modules.pi_width_scan.definition import DEFINITION

from .session_factory import DeclaredSessionService
from .workflow_history import add_history_routes
from .workflow_sessions import create_router as workflow_router


class PiWidthScanSessionService(DeclaredSessionService):
    experiment = "pi_width_scan"
    run_history = DEFINITION.run_history


def create_router(service):
    return add_history_routes(workflow_router(service), service)
