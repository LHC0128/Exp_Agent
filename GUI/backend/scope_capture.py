"""示波器采集的会话与独立分析接口配置。"""
from fastapi import HTTPException

from lab_workflows.experiment_modules.scope_capture import run_format, workflow
from lab_workflows.experiment_modules.scope_capture.definition import ADAPTER

from .session_factory import DeclaredSessionService
from .workflow_history import read_config
from .workflow_sessions import conflict, create_router


def _preflight(values, root):
    """会话服务契约：返回以参数对象开头的元组；复用工作流的映射条件检查。"""
    params = ADAPTER._resolved(values) if isinstance(values, dict) else values
    return workflow.preflight(params, root)


class ScopeCaptureSessionService(DeclaredSessionService):
    experiment = "scope_capture"
    diagram = "示波器采集.excalidraw"
    preflight = staticmethod(_preflight)

    def run_directory(self, run_id, *, allow_running=False):
        path = super().run_directory(run_id, allow_running=True)
        config = read_config(path / "experiment_config.yaml")
        if reason := run_format.format_block_reason(config):
            raise HTTPException(422, reason)
        if not allow_running and config.get("completion_status") == "running":
            raise conflict("本轮扫描仍在写入数据", "run_busy")
        return path