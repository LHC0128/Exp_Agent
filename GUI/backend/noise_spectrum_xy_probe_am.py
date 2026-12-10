"""已知不可控 Probe AM 噪声的会话与独立分析接口。"""
from .session_factory import DeclaredSessionService


class ProbeAMSessionService(DeclaredSessionService):
    experiment = "noise_spectrum_xy_probe_am"
    diagram = "XY 已知不可控 Probe AM 噪声谱.excalidraw"
