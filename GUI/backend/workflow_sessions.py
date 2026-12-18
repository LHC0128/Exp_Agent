"""实验会话共用的队列、修订、恢复、取消和独立分析接口。"""
from contextlib import nullcontext
from copy import deepcopy
from dataclasses import dataclass
from queue import Queue
from threading import RLock
from typing import Any, Literal
from uuid import uuid4
from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import FileResponse
from pydantic import Field, StrictInt, model_validator
from lab_workflows.analysis_execution import cached_digests
from lab_workflows.workflow_stages import initial_states
from lab_workflows.workflow_state import read_state
from lab_workflows.setups import bound_setup
from .file_responses import artifact_response
from .jobs import IdempotencyConflict
from .schemas import StrictModel
from .workflow_history import (
    CompactAnalysisQuery, CompactRunListQuery, CompactSummaryQuery, WorkflowRuns, WorkflowRunSummary,
    compact_analysis_query, compact_analysis_response, compact_run_list_query, compact_run_list_response,
    compact_run_summary_response, compact_summary_query, history_list_base,
    history_refresh_requested, history_run_parameters, list_history_runs, read_config, run_summary,
)
from lab_workflows.common import data_root


@dataclass
class _BackgroundPlan:
    """只接受相应命令的回执。进度快照和子进程退出都不能代替结束回执。"""

    steps: list[str]
    finish_id: str
    action: str | None = None
    error: str | None = None
    finished: bool = False

    def acknowledge(self, state, error):
        ids = self.steps if self.action == "steps" else [self.finish_id]
        self.error = self.error or error
        for step_id in ids:
            step = state["steps"].get(step_id) or {}
            status = step.get("status")
            if status != "completed":
                self.error = self.error or f"自动步骤 {step_id} 未成功（{status}）：{step.get('error') or '无错误信息'}"
                break
        if self.action == "finish":
            self.finished = state["status"] == "closed" and not self.error
            shutdown = state.get("safety_shutdown")
            if shutdown and shutdown.get("completed") is False:
                self.error = self.error or "会话报告安全收尾未完成"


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
    step_ids: list[str] | None = None
    request_id: str | None = Field(
        default=None,
        pattern=r"^[\x21-\x7e]{1,128}$",
        description="可选幂等键：1-128 个可见 ASCII 字符，禁止空白；仅用于后台自动会话",
    )


class XYRevisionBody(StrictModel):
    revision: StrictInt = Field(ge=0)


class XYParametersBody(XYRevisionBody):
    parameters: dict[str, Any]


class XYStepsBody(XYRevisionBody):
    step_ids: list[str] = Field(min_length=1)


class XYAnalysisBody(XYStepsBody):
    analysis_parameters: dict[str, Any] = Field(default_factory=dict)
    request_id: str | None = Field(
        default=None,
        pattern=r"^[\x21-\x7e]{1,128}$",
        description="可选幂等键：1-128 个可见 ASCII 字符，禁止空白",
    )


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

    @staticmethod
    def _idempotency_http_error(exc: IdempotencyConflict) -> HTTPException:
        return conflict(str(exc), getattr(exc, "code", "idempotency_conflict"))

    def _live_session_for_job_locked(self, job_id: str) -> str | None:
        for session_id, item in self.sessions.items():
            if item["state"].get("job_id") == job_id:
                return session_id
        return None

    def create(self, parameters, *, step_ids=None, request_id=None):
        if request_id is not None and step_ids is None:
            raise HTTPException(422, "request_id 仅支持后台自动会话，必须同时提供 step_ids")
        unknown = parameters.keys() - self.adapter.defaults().to_external().keys()
        if unknown:
            raise HTTPException(422, "未知参数：" + "、".join(sorted(unknown)))
        try:
            params = self.preflight(self.adapter._resolved(parameters), self.root())[0]
        except (OSError, KeyError, TypeError, ValueError, PermissionError) as exc:
            raise HTTPException(422, str(exc)) from exc
        selected = None
        finish_id = None
        if step_ids is not None:
            try:
                selected = self.stages.validate_selection(
                    self.stages.ACQUISITION, initial_states(self.stages.ACQUISITION), step_ids)
            except ValueError as exc:
                raise HTTPException(422, str(exc)) from exc
            finish_id = self.stages.definition()["finish_step_id"]
            if finish_id in selected:
                raise HTTPException(422, "结束节点由后台自动执行，不能包含在 step_ids 中")
        with self.lock:
            kind = f"session:{self.adapter.id}"
            binding = None
            if selected is not None:
                binding = {
                    "action": "background_session",
                    "experiment_id": self.adapter.id,
                    "step_ids": list(selected),
                    "parameters": params.to_external(),
                }
            if request_id is not None:
                try:
                    existing = self.manager.lookup_idempotent(kind, request_id, binding)
                except IdempotencyConflict as exc:
                    raise self._idempotency_http_error(exc) from exc
                if existing is not None:
                    live_session_id = self._live_session_for_job_locked(existing["id"])
                    if live_session_id is not None:
                        return self.get(live_session_id)
                    session_detail = existing.get("session_id") or "未知"
                    raise conflict(
                        f"request_id 对应的原任务 job_id={existing['id']}"
                        f"（status={existing.get('status')}，session_id={session_detail}）"
                        "已不在当前会话进程中且不可恢复；未创建新任务，请查询原任务记录",
                        "idempotency_replay_unavailable",
                    )
            if self.active():
                raise conflict("已有存活的实验会话，请继续或结束该会话")
            session_id = uuid4().hex
            queue = Queue()
            state = dict(session_id=session_id, job_id="", revision=0, status="queued",
                parameters=params.to_external(), steps=initial_states(self.stages.ACQUISITION),
                pending_request=None, error=None)
            item = self.sessions[session_id] = {"state": state, "queue": queue}
            auto = None
            if selected is not None:
                auto = _BackgroundPlan(selected, finish_id)
                item["auto"] = auto

            def progress(job, event):
                with self.lock:
                    snapshot = event.data.get("workflow_session")
                    result = event.data.get("command_result")
                    if snapshot:
                        state.update(snapshot)
                    if result and result["request_id"] == state.get("pending_request"):
                        state.update(pending_request=None, error=result.get("error"))
                        if auto is not None:
                            auto.acknowledge(state, state["error"])
                    if auto is not None and (snapshot or result):
                        self._advance_background_locked(job, item, snapshot, result)
                        if auto.error:
                            state["error"] = auto.error
                    self.manager.event(job, event)

            def run(job):
                with self.lock:
                    state["status"] = "starting"
                try:
                    self.adapter._execute(self.session_module,
                        parameters=params.to_external() | {"session_id": session_id},
                        commands=queue, cancellation=job.cancellation,
                        progress=lambda event: progress(job, event))
                    if auto is not None and (auto.error or not auto.finished):
                        raise RuntimeError(auto.error or "后台会话未收到有效的结束回执")
                    return self.get(session_id)
                finally:
                    with self.lock:
                        item["state"].update(status="closed", pending_request=None)

            if selected is None:
                try:
                    job = self.manager.create(kind, run)
                except BaseException:
                    # 入队被拒（如开发目录禁用硬件）时撤销登记，避免留下永远“存活”的会话。
                    self.sessions.pop(session_id, None)
                    raise
            else:
                try:
                    job, created = self.manager.create_tracked(
                        kind,
                        run,
                        request_id=request_id,
                        request_binding=binding,
                        record=True,
                        session_id=session_id,
                    )
                except IdempotencyConflict as exc:
                    self.sessions.pop(session_id, None)
                    raise self._idempotency_http_error(exc) from exc
                except BaseException:
                    self.sessions.pop(session_id, None)
                    raise
                if not created:
                    self.sessions.pop(session_id, None)
                    live_session_id = self._live_session_for_job_locked(job.id)
                    if live_session_id is not None:
                        return self.get(live_session_id)
                    raise conflict(
                        f"request_id 对应的原任务 job_id={job.id}（status={job.status}）"
                        "已丢失会话上下文且不可恢复；未创建新任务",
                        "idempotency_replay_unavailable",
                    )
            state["job_id"] = job.id
            return self.get(session_id)

    def _advance_background_locked(self, job, item, snapshot, result):
        """在会话锁内按当前修订发出选步和结束指令，异常协议走原有断流收尾。"""
        if job.cancellation.cancelled or item.get("communication_closed"):
            return
        auto, state = item["auto"], item["state"]
        status = (snapshot or {}).get("status")
        if (status not in ("waiting", "running", "closed")
                or result and (state["pending_request"] or status == "running"
                               or auto.action == "finish" and status != "closed")):
            auto.error = auto.error or "后台会话收到异常命令回执或快照"
            item["communication_closed"] = True
            item["queue"].put(None)
            return
        if status != "waiting" or state.get("pending_request") or auto.action == "finish":
            return
        auto.action = "steps" if auto.action is None else "finish"
        payload = {"step_ids": auto.steps} if auto.action == "steps" else {}
        self._enqueue_command(item, state["revision"], auto.action, payload)

    @staticmethod
    def _enqueue_command(item, revision, action, payload):
        request_id = uuid4().hex
        item["state"]["pending_request"] = request_id
        item["queue"].put(dict(request_id=request_id, revision=revision, action=action, **payload))

    def command(self, session_id, revision, action, **payload):
        with self.lock:
            state = self.get(session_id)  # 会话不存在时 404
            item = self.sessions[session_id]
            if item.get("auto") is not None:
                raise conflict("该会话由后台自动执行，不接受外部命令，请查询任务状态或取消任务", "session_auto")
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
            item["state"]["error"] = None
            self._enqueue_command(item, revision, action, payload)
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
            # 只读快照复用已稳定 raw 文件的摘要；执行分析不经此处，仍逐字节核对。
            with cached_digests():
                return self.analysis_workflow(path).snapshot()
        except (ValueError, OSError) as exc:
            raise HTTPException(422, str(exc)) from exc

    def analysis_view(self, run_id):
        """只读查询用的分析状态：经默认视图响应模型补齐缺省字段，紧凑视图与摘要 readout 与默认视图同源。"""
        return XYAnalysisState.model_validate(self.analysis_state(run_id)).model_dump()

    def analyze(self, run_id, body):
        if self.analysis_workflow is None:
            raise conflict("该实验没有独立离线分析器", "no_analyzer")
        kind = f"analysis:{self.adapter.id}:{run_id}"
        binding = {
            "action": "analysis",
            "experiment_id": self.adapter.id,
            "run_id": run_id,
            "revision": body.revision,
            "step_ids": list(body.step_ids),
            "analysis_parameters": body.analysis_parameters,
        }
        with self.manager.jobs_lock:
            if body.request_id is not None:
                try:
                    existing = self.manager.lookup_idempotent(kind, body.request_id, binding)
                except IdempotencyConflict as exc:
                    raise self._idempotency_http_error(exc) from exc
                if existing is not None:
                    live = self.manager.jobs.get(existing["id"])
                    if live is None and existing.get("status") in {"queued", "running"}:
                        raise conflict(
                            f"request_id 对应的原任务 job_id={existing['id']}"
                            f"（记录状态 {existing.get('status')}）不在本进程且未确认结束；"
                            "禁止重跑，请核查原任务记录",
                            "idempotency_replay_unavailable",
                        )
                    return self.manager.get(existing["id"]).public()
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

            try:
                job, _ = self.manager.create_tracked(
                    kind,
                    run,
                    hardware_required=False,
                    request_id=body.request_id,
                    request_binding=binding,
                    record=True,
                )
            except IdempotencyConflict as exc:
                raise self._idempotency_http_error(exc) from exc
            return job.public()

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
        return service.create(
            body.parameters,
            step_ids=body.step_ids,
            request_id=body.request_id,
        )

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
        def analysis_state(
            run_id: str,
            query: CompactAnalysisQuery = Depends(compact_analysis_query),
        ):
            compact = compact_analysis_response(service, run_id, query)
            return compact if compact is not None else service.analysis_state(run_id)

        @router.post("/runs/{run_id}/analysis")
        def analyze(run_id: str, body: XYAnalysisBody):
            return service.analyze(run_id, body)

    if include_history:
        @router.get("/runs", response_model=WorkflowRuns)
        def runs(
            request: Request,
            limit: int = Query(50, ge=1, le=500),
            offset: int = Query(0, ge=0),
            query: CompactRunListQuery = Depends(compact_run_list_query),
        ):
            value = list_history_runs(service, limit, offset, refresh=history_refresh_requested(request),
                                      analysis=query.view == "compact")
            compact = compact_run_list_response(
                service.adapter.id, value, query, limit=limit, offset=offset,
                parameters_of=lambda run_id: history_run_parameters(service, run_id),
            )
            return compact if compact is not None else value

        @router.get("/runs/{run_id}/summary", response_model=WorkflowRunSummary)
        def summary(
            run_id: str,
            query: CompactSummaryQuery = Depends(compact_summary_query),
        ):
            value = run_summary(service, run_id)
            compact = compact_run_summary_response(
                service, service.adapter.id, run_id, value, query
            )
            return compact if compact is not None else value

    @router.get("/runs/{run_id}/files/{name:path}")
    def run_file(run_id: str, name: str):
        directory = service.run_directory(run_id, allow_running=True)
        path = (directory / name).resolve()
        if directory not in path.parents or not path.is_file():
            raise HTTPException(404, "产物不存在")
        return artifact_response(path)

    return router
