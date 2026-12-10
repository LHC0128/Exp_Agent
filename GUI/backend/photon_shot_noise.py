"""光子散粒噪声的薄会话接线与只读历史参数迁移。"""
from lab_workflows.experiment_modules.photon_shot_noise import run_format

from .session_factory import DeclaredSessionService, RunFormatGate, history_router
from .workflow_history import read_config


class PhotonShotNoiseSessionService(RunFormatGate, DeclaredSessionService):
    experiment = "photon_shot_noise"
    run_format = run_format

    def summary_parameters(self, path):
        return run_format.parameters(read_config(path / "experiment_config.yaml")).to_external()


def create_router(service):
    return history_router(service)
