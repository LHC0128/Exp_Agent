"""Mx 主磁场标定 的分步会话、独立分析与源图配置。"""
from .workflow_sessions import create_router

from .session_factory import DeclaredSessionService


class MxMainFieldCalibrationSessionService(DeclaredSessionService):
    experiment = "mx_main_field_calibration"
