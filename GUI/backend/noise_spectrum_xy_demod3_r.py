"""Demod3 R 的薄会话接线；共享队列、历史与独立分析协议。"""
from lab_workflows.experiment_modules.noise_spectrum_xy_demod3_r import run_format
from lab_workflows.experiment_modules.noise_spectrum_xy_demod3_r.models import NoiseSpectrumXYDemod3RParams

from .session_factory import DeclaredSessionService, RunFormatGate, history_router
from .workflow_history import read_config


class NoiseSpectrumXYDemod3RSessionService(RunFormatGate, DeclaredSessionService):
    experiment = "noise_spectrum_xy_demod3_r"
    run_format = run_format

    def summary_parameters(self, path):
        config = read_config(path / "experiment_config.yaml")
        return NoiseSpectrumXYDemod3RParams.from_external(
            config["parameters"], schema_version=config.get("schema_version", 1)).to_external()


def create_router(service):
    return history_router(service)
