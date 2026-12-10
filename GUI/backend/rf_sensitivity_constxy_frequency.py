"""ConstXY 的薄会话、只读历史与独立分析接线。"""
from lab_workflows.experiment_modules.rf_sensitivity_constxy_frequency import run_format

from .session_factory import DeclaredSessionService, RunFormatGate, history_router
from .workflow_history import read_config


class ConstXYSessionService(RunFormatGate, DeclaredSessionService):
    experiment = "rf_sensitivity_constxy_frequency"
    run_format = run_format

    def summary_parameters(self, path):
        return run_format.parameters(read_config(path / "experiment_config.yaml")).to_external()


def create_router(service):
    return history_router(service)
