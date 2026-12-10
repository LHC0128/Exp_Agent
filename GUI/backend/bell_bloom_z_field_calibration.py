"""Bell Bloom Z 分步会话、独立分析与可编辑流程图。"""
from fastapi import HTTPException

from lab_workflows.experiment_modules.bell_bloom_z_field_calibration import run_format

from .session_factory import DeclaredSessionService
from .workflow_history import read_config
from .workflow_sessions import conflict, create_router


class BellBloomZFieldCalibrationSessionService(DeclaredSessionService):
    experiment = "bell_bloom_z_field_calibration"

    def run_directory(self, run_id, *, allow_running=False):
        path = super().run_directory(run_id, allow_running=allow_running)
        config = read_config(path / "experiment_config.yaml")
        if not allow_running and config.get("completion_status") == "acquired":
            raise conflict("本轮扫描尚未完成安全收尾", "run_busy")
        if not allow_running and (reason := run_format.analysis_block_reason(config)):
            raise HTTPException(422, reason)
        return path