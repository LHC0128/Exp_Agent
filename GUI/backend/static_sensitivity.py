"""静磁场分步会话和独立分析接入公共服务。"""
from .workflow_sessions import create_router

from .session_factory import DeclaredSessionService


class StaticSessionService(DeclaredSessionService):
    experiment = "static_sensitivity"
    diagram = "静磁场灵敏度.excalidraw"
