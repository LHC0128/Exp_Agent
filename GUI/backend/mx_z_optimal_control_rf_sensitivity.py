"""Mx Z 灵敏度分步会话、历史与只读科学诊断。"""
import json

from fastapi import HTTPException

from lab_workflows.experiment_modules.mx_z_optimal_control_rf_sensitivity import run_format
from lab_workflows.experiment_modules.mx_z_optimal_control_rf_sensitivity.analysis_steps import plain

from .session_factory import DeclaredSessionService, RunFormatGate
from .workflow_history import read_config
from .workflow_sessions import create_router as workflow_router


class MxZOptimalControlRFSessionService(RunFormatGate, DeclaredSessionService):
    experiment = "mx_z_optimal_control_rf_sensitivity"
    run_format = run_format
    format_always = True
    analysis_when_readonly = True
    analysis_error_code = "run_unavailable"
    parent_allow_running = True


def create_router(service, *, include_history=True):
    router = workflow_router(service, include_history=include_history)

    @router.get("/runs/{run_id}/result")
    def result(run_id: str):
        directory = service.run_directory(run_id, allow_running=True)
        state_path = directory / "analysis_state.json"
        if state_path.is_file():
            try:
                state = json.loads(state_path.read_text(encoding="utf-8"))
                if state.get("summary", {}).get("status") not in (None, "completed"):
                    return plain(state["summary"])
            except (ValueError, TypeError, AttributeError) as exc:
                raise HTTPException(422, "分析阶段记录无法读取") from exc
        path = directory / "results/analysis.yaml"
        if not path.is_file():
            return {"status": "not_started"}
        return plain(read_config(path))

    return router
