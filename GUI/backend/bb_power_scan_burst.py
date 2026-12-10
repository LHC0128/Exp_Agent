"""BB Burst 功率扫描的薄会话接线与只读历史兼容。"""
from lab_workflows.experiment_modules.bb_power_scan_burst import run_format

from .session_factory import DeclaredSessionService, RunFormatGate, history_router
from .workflow_history import read_config


class BBPowerScanBurstSessionService(RunFormatGate, DeclaredSessionService):
    experiment = "bb_power_scan_burst"
    run_format = run_format

    def summary_parameters(self, path):
        return run_format.parameters(read_config(path / "experiment_config.yaml"), path).to_external()


def create_router(service):
    return history_router(service)
