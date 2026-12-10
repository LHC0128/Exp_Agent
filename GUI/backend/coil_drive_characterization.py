"""线圈驱动链路电学特性的薄会话接线；历史读取复用同一格式资格。"""
from lab_workflows.experiment_modules.coil_drive_characterization import run_format

from .session_factory import DeclaredSessionService, IdentityRunFormatGate, history_router
from .workflow_history import read_config


class CoilDriveSessionService(IdentityRunFormatGate, DeclaredSessionService):
    experiment = "coil_drive_characterization"
    run_format = run_format

    def summary_parameters(self, path):
        return run_format.recorded_parameters(read_config(path / "experiment_config.yaml"))


def create_router(service):
    return history_router(service)
