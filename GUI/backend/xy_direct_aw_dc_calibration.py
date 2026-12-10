"""本实验会话薄接线与只读历史；规则及安全恢复均在共享工作流。"""
from lab_workflows.experiment_modules.xy_direct_aw_dc_calibration import run_format
from lab_workflows.experiment_modules.xy_direct_aw_dc_calibration.definition import ADAPTER

from .session_factory import DeclaredSessionService, RunFormatGate, history_router
from .workflow_history import read_config


class XYDirectAWDCSessionService(RunFormatGate, DeclaredSessionService):
    experiment = "xy_direct_aw_dc_calibration"
    run_format = run_format

    def summary_parameters(self, path):
        return run_format.historical_parameters(read_config(path / "experiment_config.yaml"))


def create_router(service):
    return history_router(service)
