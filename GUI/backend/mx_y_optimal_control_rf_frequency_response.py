"""Mx Y 最优控制 RF 频率响应的分步会话、独立分析与源图配置。"""
from lab_workflows.experiment_modules.mx_y_optimal_control_rf_frequency_response import run_format

from .workflow_sessions import create_router

from .session_factory import DeclaredSessionService, RunFormatGate


class MxYOptimalControlFrequencySessionService(RunFormatGate, DeclaredSessionService):
    experiment = "mx_y_optimal_control_rf_frequency_response"
    run_format = run_format
    format_always = True
    analysis_when_readonly = True
    analysis_error_code = "run_busy"
    parent_allow_running = True
