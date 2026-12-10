"""投影噪声分步会话、独立分析与只读历史接线。"""
from lab_workflows.experiment_modules.projection_noise import analysis_steps, run_format

from .session_factory import DeclaredSessionService, RunFormatGate, history_router, UNCHANGED
from .workflow_history import read_config


class ProjectionNoiseSessionService(RunFormatGate, DeclaredSessionService):
    experiment = "projection_noise"
    run_format = run_format
    format_always = True

    def summary_parameters(self, path):
        if analysis_steps.is_legacy(path):
            return UNCHANGED
        return analysis_steps.parameters_from_config(
            read_config(path / "experiment_config.yaml")).to_external()


def create_router(service):
    return history_router(service)