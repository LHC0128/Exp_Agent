"""XY 正弦实验的会话配置。"""
from .workflow_sessions import create_router

from .session_factory import DeclaredSessionService


class XYSessionService(DeclaredSessionService):
    experiment = "noise_spectrum_xy"
    diagram = "XY 控制测量噪声谱（正弦）.excalidraw"
