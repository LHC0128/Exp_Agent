"""π 脉冲面积标定的薄会话接线；历史读取复用同一格式资格。"""
from lab_workflows.experiment_modules.pi_pulse_calibration.definition import DEFINITION

from .session_factory import DeclaredSessionService
from .workflow_history import add_history_routes
from .workflow_sessions import create_router as workflow_router


class PiPulseCalibrationSessionService(DeclaredSessionService):
    experiment = "pi_pulse_calibration"
    run_history = DEFINITION.run_history


def create_router(service):
    return add_history_routes(workflow_router(service), service)
