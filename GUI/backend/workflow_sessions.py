"""实验会话共用的队列、修订、恢复、取消和独立分析接口。"""
from contextlib import nullcontext
from copy import deepcopy
from pathlib import Path
from queue import Queue
from threading import RLock
from typing import Any, Literal
from uuid import uuid4
from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import FileResponse
from pydantic import Field, StrictInt, model_validator
from lab_workflows.workflow_stages import initial_states
from lab_workflows.workflow_state import read_state
from lab_workflows.setups import bound_setup
from .file_responses import artifact_response
from .schemas import StrictModel
from .workflow_history import (
    WorkflowRuns, WorkflowRunSummary, history_list_base, history_refresh_requested, list_history_runs, read_config,
    run_summary,
)
from lab_workflows.common import data_root

def conflict(message, code="session_busy"):
    return HTTPException(409, message, headers={"X-Error-Code": code})


class XYStage(StrictModel):
    id: str
    title: str
    group: str
    dependencies: list[str]
    parameters: list[str]
    display_parameters: list[str]
    artifacts: list[str]
    quality_gates: list[str] = Field(default_factory=list)


class XYFlow(StrictModel):
    run_step_id: str
    finish_step_id: str
    acquisition: list[XYStage]
    analysis: list[XYStage]
    parameter_impacts: dict[str, dict[str, list[str]]]
    diagram_url: str

    @model_validator(mode="after")
    def valid_definition(self):
        """只校验清单契约，不执行或补选任何业务节点。"""
        all_ids = [stage.id for stage in (*self.acquisition, *self.analysis)]
        if len(set(all_ids)) != len(all_ids):
            raise ValueError("流程节点 ID 必须唯一")
        for stages in (self.acquisition, self.analysis):
            preceding = set()
            for stage in stages:
                if not set(stage.dependencies).issubset(preceding):
                    raise ValueError(f"{stage.id} 的前置必须存在于同列且排列在前")
                preceding.add(stage.id)
        acquisition = {stage.id: stage for stage in self.acquisition}
        if (self.run_step_id == self.finish_step_id
                or self.run_step_id not in acquisition or self.finish_step_id not in acquisition):
            raise ValueError("运行与结束角色必须指向不同的有效采集节点")
        if acquisition[self.finish_step_id].dependencies:
            raise ValueError("安全结束节点必须无前置")
        return self


class XYStageState(StrictModel):
    status: str
    error: str = ""
    files: dict[str, list[int | str] | None] = Field(default_factory=dict)
    artifacts: list[str] = Field(default_factory=list)
    input_fingerprint: dict[str, Any] | None = None
    parameter_fingerprint: str | None = None
    parameters: dict[str, Any] | None = None
    revision: StrictInt | None = Field(default=None, ge=0)


class XYSession(StrictModel):
    session_id: str
    job_id: str
    revision: int
    status: Literal["queued", "starting", "waiting", "running", "closed"]
    parameters: dict[str, Any]
    steps: dict[str, XYStageState]
    current_step: str | None = None
    run_id: str | None = None
    outputs: dict[str, str] = Field(default_factory=dict)
    output_source: str = "最近成功模块的写入结果；未经额外回读"
    demod_mode: str = "unknown"
    rf_source: dict[str, Any] | None = None
    rf_readback: dict[str, Any] | None = None
    rf_phase_calibration: dict[str, Any] | None = None
    xy_phase_calibration: dict[str, Any] | None = None
    safety_shutdown: dict[str, Any] | None = None
    clock_sources: dict[str, Any] = Field(default_factory=dict)
    demod_phase_deg: float | None = None
    daq_settings: dict[str, Any] | None = None
    drift_records: list[dict[str, Any]] = Field(default_factory=list)
    scan_progress: dict[str, Any] | None = None
    phase_check: dict[str, Any] | None = None
    main_field: dict[str, Any] | None = None
    pending_request: str | None = None
    error: str | None = None


class XYCreateBody(StrictModel):
    parameters: dict[str, Any] = Field(default_factory=dict)


class XYRevisionBody(StrictModel):
    revision: StrictInt = Field(ge=0)


class XYParametersBody(XYRevisionBody):
    parameters: dict[str, Any]


class XYStepsBody(XYRevisionBody):
    step_ids: list[str] = Field(min_length=1)


class XYAnalysisBody(XYStepsBody):
    analysis_parameters: dict[str, Any] = Field(default_factory=dict)


class XYAnalysisState(StrictModel):
    run_id: str
    revision: int
    options: dict[str, float | str | bool | None]
    steps: dict[str, XYStageState]
    fingerprint: dict[str, Any]
    summary: dict[str, Any]
    source_signature: dict[str, Any] | None = None


class WorkflowSessionService:
    def __init__(self, root, manager, *, adapter, preflight, stages, analysis_workflow, session_module, diagram_file):
        self.adapter, self.preflight, self.stages = adapter, preflight, stages
        self.analysis_workflow, self.session_module, self.diagram_file = analysis_workflow, session_module, diagram_file
        self.root = root
        self.manager = manager
        self.lock = RLock()
        self.sessions = {}

    def active(self):
        with self.lock:
            for session_id in reversed(self.sessions):
                value = self.get(session_id)
                if value["status"] != "closed":
                    return value
        return None

    def get(self, session_id):
        with self.lock:
            item = self.sessions.get(session_id)
            if item is None:
                raise HTTPException(404, "会话不存在；后台重启后请新建会话")
            value = deepcopy(item["state"])
            try:
                job = self.manager.get(value["job_id"])
            except KeyError:
                value.update(status="closed", pending_request=None)
                return value
            if job.status in ("completed", "cancelled", "failed"):
                value.update(status="closed", pending_request=None)
                value["error"] = job.error or value.get("error")
            return value

    def create(self, parameters):
        unknown = parameters.keys() - self.adapter.defaults().to_external().keys()
        if unknown:
            raise HTTPException(422, "未知参数：" + "、".join(sorted(unknown)))
        try:
            params = self.preflight(self.adapter._resolved(parameters), self.root())[0]
        except (OSError, KeyError, TypeError, ValueError, PermissionError) as exc:
            raise HTTPException(422, str(exc)) from exc
        with self.lock:
            if self.active():
                raise conflict("已有存活的实验会话，请继续或结束该会话")
            session_id = uuid4().hex
            queue = Queue()
            state = dict(session_id=session_id, job_id="", revision=0, status="queued",
                parameters=params.to_external(), steps=initial_states(self.stages.ACQUISITION),
                pending_request=None, error=None)
            item = self.sessions[session_id] = {"state": state, "queue": queue}

            def progress(job, event):
                with self.lock:
                    if snapshot := event.data.get("workflow_session"):
                        item["state"].update(snapshot)
                    if result := event.data.get("command_result"):
                        if result["request_id"] == item["state"].get("pending_request"):
                            item["state"].update(pending_request=None, error=result.get("error"))
                    self.manager.event(job, event)

            def run(job):
                with self.lock:
                    state["status"] = "starting"
                try:
                    self.adapter._execute(self.session_module,
                        parameters=params.to_external() | {"session_id": session_id},
                        commands=queue, cancellation=job.cancellation,
                        progress=lambda event: progress(job, event))
                    return self.get(session_id)
                finally:
                    with self.lock:
                        item["state"].update(status="closed", pending_request=None)

            try:
                job = self.manager.create(f"session:{self.adapter.id}", run)
            except BaseException:
                # 入队被拒（如开发目录禁用硬件）时撤销登记，避免留下永远“存活”的会话。
                self.sessions.pop(session_id, None)
                raise
            state["job_id"] = job.id
            return self.get(session_id)

    def command(self, session_id, revision, action, **payload):
        with self.lock:
            state = self.get(session_id)  # 会话不存在时 404
            item = self.sessions[session_id]
            if revision != state["revision"]:
                raise conflict("会话修订已改变，请刷新后重试", "revision_conflict")
            if item.get("communication_closed") or state["status"] != "waiting" or state.get("pending_request"):
                raise conflict("会话正在执行、排队或已结束")
            job = self.manager.get(state["job_id"])
            if job.cancellation.cancelled:
                raise conflict("会话已请求安全停止，请等待收尾")
            if action == "steps":
                try:
                    payload["step_ids"] = self.stages.validate_selection(self.stages.ACQUISITION, state["steps"], payload["step_ids"])
                except ValueError as exc:
                    raise HTTPException(422, str(exc)) from exc
            elif action == "parameters":
                unknown = payload["parameters"].keys() - state["parameters"].keys()
                try:
                    if unknown:
                        raise ValueError("未知参数：" + "、".join(sorted(unknown)))
                    with bound_setup(job.setup_id) if job.setup_id is not None else nullcontext():
                        self.preflight(self.adapter.params_type.from_external(state["parameters"] | payload["parameters"]), self.root())
                except (OSError, KeyError, TypeError, ValueError, PermissionError) as exc:
                    raise HTTPException(422, str(exc)) from exc
            request_id = uuid4().hex
            item["state"].update(pending_request=request_id, error=None)
            item["queue"].put(dict(request_id=request_id, revision=revision, action=action, **payload))
            return self.get(session_id)

    def close_communication(self):
        with self.lock:
            for item in self.sessions.values():
                if not item.get("communication_closed"):
                    item["communication_closed"] = True
                    item["queue"].put(None)

    def shutdown(self):
        from time import sleep
        self.close_communication()
        for item in list(self.sessions.values()):
            try:
                job = self.manager.get(item["state"]["job_id"])
            except KeyError:
                continue
            if job.status == "queued":
                job.cancellation.cancel()
            while job.status in ("queued", "running"):
                sleep(0.1)

    def run_directory(self, run_id, *, allow_running=False):
        # 批量列表读取已解析出数据目录，逐项重算 data_root()（硬件门控 + 路径解析）没有意义。
        base = history_list_base() or (data_root(self.root()) / self.adapter.data_type).resolve()
        path = (base / run_id).resolve()
        if path.parent != base or not path.is_dir():
            raise HTTPException(404, "运行目录不存在")
        config = read_config(path / "experiment_config.yaml")
        if config.get("experiment_id") not in (None, self.adapter.id):
            raise HTTPException(422, "运行目录与实验不匹配")
        if not allow_running and config.get("completion_status") == "running":
            raise conflict("本轮扫描仍在写入数据", "run_busy")
        return path

    def analysis_state(self, run_id):
        if self.analysis_workflow is None:
            raise conflict("该实验没有独立离线分析器", "no_analyzer")
        try:
            path = self.run_directory(run_id)
            if self.manager.has_active_kind(f"analysis:{self.adapter.id}:{run_id}"):
                if snapshot := read_state(path / "analysis_state.json"):
                    return {**snapshot, "run_id": path.name}
            return self.analysis_workflow(path).snapshot()
        except (ValueError, OSError) as exc:
            raise HTTPException(422, str(exc)) from exc

    def analyze(self, run_id, body):
        if self.analysis_workflow is None:
            raise conflict("该实验没有独立离线分析器", "no_analyzer")
        with self.manager.jobs_lock:
            kind = f"analysis:{self.adapter.id}:{run_id}"
            if self.manager.has_active_kind(f"comparison:{self.adapter.id}"):
                raise conflict("对比任务正在执行", "comparison_running")
            if self.manager.has_active_kind(kind):
                raise conflict("该运行目录的分析正在执行", "analysis_running")
            path = self.run_directory(run_id)
            try:
                original = self.analysis_workflow(path)
                if original.revision != body.revision:
                    raise conflict("分析修订已改变，请刷新后重试", "revision_conflict")
                ctx = self.analysis_workflow(path, body.analysis_parameters)
                selected = self.stages.validate_selection(self.stages.ANALYSIS, ctx.states, body.step_ids)
            except (OSError, KeyError, TypeError, ValueError, PermissionError) as exc:
                raise HTTPException(422, str(exc)) from exc

            def run(job):
                self.adapter._execute(self.adapter.analysis_module, run_dir=path,
                    parameters=dict(step_ids=selected, analysis_parameters=body.analysis_parameters, revision=body.revision),
                    progress=lambda event: self.manager.event(job, event), cancellation=job.cancellation)
                return {"run_dir": str(path), "analysis_state": self.analysis_state(run_id)}

            return self.manager.create(kind, run, hardware_required=False).public()

def create_router(service, *, include_history=False):
    router = APIRouter(prefix=f"/api/experiments/{service.adapter.id}")

    @router.get("/workflow", response_model=XYFlow)
    def workflow_definition():
        return service.stages.definition()

    @router.get("/workflow/diagram")
    def diagram():
        path = service.root() / service.diagram_file
        return FileResponse(path, media_type="application/json", filename=path.name)

    @router.get("/sessions/active", response_model=XYSession | None)
    def active():
        return service.active()

    @router.post("/sessions", response_model=XYSession)
    def create(body: XYCreateBody):
        return service.create(body.parameters)

    @router.get("/sessions/{session_id}", response_model=XYSession)
    def get(session_id: str):
        return service.get(session_id)

    @router.patch("/sessions/{session_id}/parameters", response_model=XYSession)
    def parameters(session_id: str, body: XYParametersBody):
        return service.command(session_id, body.revision, "parameters", parameters=body.parameters)

    @router.post("/sessions/{session_id}/steps", response_model=XYSession)
    def steps(session_id: str, body: XYStepsBody):
        return service.command(session_id, body.revision, "steps", step_ids=body.step_ids)

    @router.post("/sessions/{session_id}/finish", response_model=XYSession)
    def finish(session_id: str, body: XYRevisionBody):
        return service.command(session_id, body.revision, "finish")

    if service.analysis_workflow is not None:
        @router.get("/runs/{run_id}/analysis", response_model=XYAnalysisState)
        def analysis_state(run_id: str):
            return service.analysis_state(run_id)

        @router.post("/runs/{run_id}/analysis")
        def analyze(run_id: str, body: XYAnalysisBody):
            return service.analyze(run_id, body)

    if include_history:
        @router.get("/runs", response_model=WorkflowRuns)
        def runs(request: Request, limit: int = Query(50, ge=1, le=500), offset: int = Query(0, ge=0)):
            return list_history_runs(service, limit, offset, refresh=history_refresh_requested(request))

        @router.get("/runs/{run_id}/summary", response_model=WorkflowRunSummary)
        def summary(run_id: str):
            return run_summary(service, run_id)

    @router.get("/runs/{run_id}/files/{name:path}")
    def run_file(run_id: str, name: str):
        directory = service.run_directory(run_id, allow_running=True)
        path = (directory / name).resolve()
        if directory not in path.parents or not path.is_file():
            raise HTTPException(404, "产物不存在")
        return artifact_response(path)

    return router
