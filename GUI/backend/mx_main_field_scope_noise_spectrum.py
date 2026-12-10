"""主场示波器噪声谱的分步会话、独立分析与历史接线。"""
from lab_workflows.experiment_modules.mx_main_field_scope_noise_spectrum import run_format
from lab_workflows.experiment_modules.mx_main_field_scope_noise_spectrum.models import MxMainFieldScopeNoiseSpectrumParams

from .session_factory import DeclaredSessionService, RunFormatGate, history_router
from .workflow_history import read_config


class MxMainFieldScopeNoiseSessionService(RunFormatGate, DeclaredSessionService):
    experiment = "mx_main_field_scope_noise_spectrum"
    run_format = run_format
    format_always = True

    def summary_parameters(self, path):
        config = read_config(path / "experiment_config.yaml")
        return MxMainFieldScopeNoiseSpectrumParams.from_external(
            config["parameters"], schema_version=int(config.get("schema_version", 1))).to_external()


def create_router(service):
    return history_router(service)
