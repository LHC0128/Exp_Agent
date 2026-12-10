"""已知可控噪声的会话与独立分析接口。"""
from .session_factory import DeclaredSessionService


class KnownNoiseSessionService(DeclaredSessionService):
    experiment = "noise_spectrum_xy_known_noise"
    diagram = "XY 已知可控噪声谱.excalidraw"
