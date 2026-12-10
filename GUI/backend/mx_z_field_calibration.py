"""Mx Z 电压频率标定的分步会话、独立分析与源图配置。"""
from .workflow_sessions import create_router

from .session_factory import DeclaredSessionService


class MxZFieldCalibrationSessionService(DeclaredSessionService):
    experiment = "mx_z_field_calibration"
