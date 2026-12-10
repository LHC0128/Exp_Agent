"""探测链路频率响应标定的会话与独立分析接口。"""
from .workflow_sessions import create_router

from .session_factory import DeclaredSessionService


class DetectionChainFrequencyResponseSessionService(DeclaredSessionService):
    experiment = "detection_chain_frequency_response"
    diagram = "探测链路频率响应标定.excalidraw"
