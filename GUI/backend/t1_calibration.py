"""T1 会话薄接线与只读历史参数迁移。"""
from lab_workflows.experiment_modules.t1_calibration import run_format

from .session_factory import DeclaredSessionService, RunFormatGate, history_router
from .workflow_history import read_config


class T1SessionService(RunFormatGate, DeclaredSessionService):
    experiment = "t1_calibration"
    run_format = run_format

    def summary_parameters(self, path):
        return run_format.parameters(read_config(path / "experiment_config.yaml"), path).to_external()


def create_router(service):
    return history_router(service)
