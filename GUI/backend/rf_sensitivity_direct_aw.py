"""RF DirectAW 的分步会话与离线分析配置。"""
from .workflow_sessions import create_router

from .session_factory import DeclaredSessionService


class RFSessionService(DeclaredSessionService):
    experiment = "rf_sensitivity_direct_aw"
    diagram = "RF 灵敏度（DirectAW）.excalidraw"
