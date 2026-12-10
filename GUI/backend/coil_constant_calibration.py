"""Z 小线圈线圈常数（Aigtek）标定的薄会话接线；历史读取复用同一格式资格。"""
from lab_workflows.experiment_modules.coil_constant_calibration import run_format

from .session_factory import DeclaredSessionService, IdentityRunFormatGate, history_router
from .workflow_history import read_config


class CoilConstantSessionService(IdentityRunFormatGate, DeclaredSessionService):
    experiment = "coil_constant_calibration"
    run_format = run_format

    def summary_parameters(self, path):
        return run_format.recorded_parameters(read_config(path / "experiment_config.yaml"))


def create_router(service):
    return history_router(service)
