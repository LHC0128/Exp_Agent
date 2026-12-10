"""Z 链路零点与脉冲角稳定性的薄会话接线；历史读取复用同一格式资格。"""
from lab_workflows.experiment_modules.z_chain_stability.definition import DEFINITION

from .session_factory import DeclaredSessionService
from .workflow_history import add_history_routes
from .workflow_sessions import create_router as workflow_router


class ZChainStabilitySessionService(DeclaredSessionService):
    experiment = "z_chain_stability"
    run_history = DEFINITION.run_history


def create_router(service):
    return add_history_routes(workflow_router(service), service)
