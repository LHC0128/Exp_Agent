"""Mx Y RF 的分步会话、独立分析与源图配置。"""
from .workflow_sessions import create_router

from .session_factory import DeclaredSessionService


class MxYRFSessionService(DeclaredSessionService):
    experiment = "mx_y_rf_sensitivity"
