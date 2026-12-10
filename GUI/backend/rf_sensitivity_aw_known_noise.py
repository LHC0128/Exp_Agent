"""已知噪声实验复用全局硬件会话服务。"""
from .session_factory import DeclaredSessionService


class RFKnownNoiseSessionService(DeclaredSessionService):
    experiment = "rf_sensitivity_aw_known_noise"
    diagram = "RF 已知噪声灵敏度.excalidraw"
