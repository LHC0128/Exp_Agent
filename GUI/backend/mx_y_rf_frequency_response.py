"""Mx Y RF 频率响应的分步会话、独立分析与源图配置。"""
from fastapi import HTTPException

from lab_workflows.experiment_modules.mx_y_rf_frequency_response import run_format
from lab_workflows.experiment_modules.mx_y_rf_frequency_response.analysis_steps import plain
from lab_workflows.workflow_state import read_state

from .workflow_sessions import create_router

from .session_factory import DeclaredSessionService, RunFormatGate


class MxYRFFrequencyResponseSessionService(RunFormatGate, DeclaredSessionService):
    experiment = "mx_y_rf_frequency_response"
    run_format = run_format
    format_always = True
    analysis_when_readonly = True
    analysis_error_code = "run_busy"
    parent_allow_running = True

    def analysis_state(self, run_id):
        snapshot = super().analysis_state(run_id)
        directory = self.run_directory(run_id)
        report = directory / "results/analysis.json"
        # 无阶段记录的旧报告仅用于展示，不能冒充已完成的分析步骤。
        if not (directory / "analysis_state.json").exists() and report.is_file():
            if directory not in report.resolve().parents:
                raise HTTPException(404, "产物不存在")
            try:
                diagnostics = read_state(report)
            except (OSError, ValueError) as exc:
                raise HTTPException(422, "拟合诊断无法读取") from exc
            if not isinstance(diagnostics, dict):
                raise HTTPException(422, "拟合诊断必须为映射")
            snapshot["summary"] = diagnostics
        return plain(snapshot)
