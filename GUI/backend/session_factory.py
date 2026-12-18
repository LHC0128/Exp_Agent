"""实验会话模块共用的历史资格门与只读运行历史路由。

各实验只声明 run_format 与参数迁移钩子，不再复制 run_directory 覆写及
/runs、/runs/{run_id}/summary 的路由装配。路由路径、响应模型与错误语义保持不变。
"""
from functools import partial
from types import ModuleType
from typing import TYPE_CHECKING, ClassVar

from importlib import import_module

from fastapi import Depends, HTTPException, Query

from lab_workflows.common import data_root
from lab_workflows.experiments.contracts import KEEP_HISTORY_PARAMETERS

from .workflow_history import (
    CompactRunListQuery, CompactSummaryQuery, WorkflowRunSummary, WorkflowRuns, RunHistoryGate,
    add_history_routes, compact_run_list_query, compact_run_list_response, compact_run_summary_response,
    compact_summary_query, history_list_base, history_run_parameters, list_history_runs,
    read_config, run_summary, service_history_parameters,
)
from .workflow_sessions import WorkflowSessionService, conflict, create_router as workflow_router

# 摘要参数迁移返回该标记表示沿用 run_summary 的原始参数快照。
UNCHANGED = KEEP_HISTORY_PARAMETERS


def _reject(reason, code):
    """资格不通过：有错误码按 409 返回，否则 422。"""
    if code:
        return conflict(reason, code)
    return HTTPException(422, reason)


if TYPE_CHECKING:
    # 历史契约混入类只与 WorkflowSessionService 组合，类型检查时按其子类看待。
    _SessionBase = WorkflowSessionService
else:
    _SessionBase = object


class HistoryService(_SessionBase):
    """只读历史接口的会话契约：配置读取、参数迁移与摘要补充钩子。"""

    history_config_reader = staticmethod(read_config)

    def summary_parameters(self, path):
        """历史参数迁移；未声明钩子时沿用 run_summary 的原始快照。"""
        api = getattr(self, "workflow_api", None)
        hook = api.summary_parameters if api is not None else None
        if hook is None:
            return UNCHANGED
        return hook(self.history_config_reader(path / "experiment_config.yaml"), path)

    def finalize_summary(self, value, path):
        """已装配摘要的实验特有补充；未声明钩子时不追加。"""
        api = getattr(self, "workflow_api", None)
        hook = api.finalize_summary if api is not None else None
        if hook is not None:
            hook(value, path)


class RunFormatGate(HistoryService):
    """在父类 run_directory 之上追加 run_format 资格判定。

    默认顺序：allow_running 只判原始格式，只读访问判分析资格；分析资格含原始格式。
    format_always 用于不声明分析资格的旧接口；analysis_when_readonly 用于在格式之后
    再追加只读分析资格。analysis_error_code 非空时对应分支返回 409 与错误码。
    parent_allow_running 用于既有实现固定按 allow_running=True 调用父类目录检查的接口。
    """

    if TYPE_CHECKING:
        # 子类赋值为本实验的 run_format 模块。
        run_format: ClassVar[ModuleType]
    else:
        run_format = None
    format_always = False
    analysis_when_readonly = False
    analysis_error_code = None
    parent_allow_running = False

    def run_directory(self, run_id, *, allow_running=False):
        path = super().run_directory(
            run_id, allow_running=True if self.parent_allow_running else allow_running)
        config = read_config(path / "experiment_config.yaml")
        if self.format_always or allow_running:
            if reason := self.run_format.format_block_reason(config):
                raise HTTPException(422, reason)
        elif reason := self.run_format.analysis_block_reason(config):
            raise _reject(reason, self.analysis_error_code)
        if self.analysis_when_readonly and not allow_running:
            if reason := self.run_format.analysis_block_reason(config):
                raise _reject(reason, self.analysis_error_code)
        return path


class IdentityRunFormatGate(HistoryService):
    """以实验身份与写入状态判定历史目录；不调用父类的通用目录检查。

    顺序与既有实现一致：先原始格式（422），再在非 allow_running 时判定写入状态忙。
    """

    if TYPE_CHECKING:
        # 子类赋值为本实验的 run_format 模块。
        run_format: ClassVar[ModuleType]
    else:
        run_format = None
    running_states = ("running",)
    running_message = "测量模块仍在写入数据"

    def run_directory(self, run_id, *, allow_running=False):
        base = history_list_base() or (data_root(self.root()) / self.adapter.data_type).resolve()
        path = (base / run_id).resolve()
        if path.parent != base or not path.is_dir():
            raise HTTPException(404, "运行目录不存在")
        config = self.history_config_reader(path / "experiment_config.yaml")
        if reason := self.run_format.format_block_reason(config):
            raise HTTPException(422, reason)
        if not allow_running and config.get("completion_status") in self.running_states:
            raise conflict(self.running_message, "run_busy")
        return path


def history_router(service):
    """装配会话路由与只读历史路由；各实验模块在本模块包装为该模块的 create_router。"""
    router = workflow_router(service)
    config_reader = service.history_config_reader

    @router.get("/runs", response_model=WorkflowRuns)
    def runs(
        limit: int = Query(50, ge=1, le=500),
        offset: int = Query(0, ge=0),
        query: CompactRunListQuery = Depends(compact_run_list_query),
    ):
        value = list_history_runs(service, limit, offset, config_reader=config_reader,
                                  analysis=query.view == "compact")
        compact = compact_run_list_response(
            service.adapter.id, value, query, limit=limit, offset=offset,
            parameters_of=lambda run_id: history_run_parameters(service, run_id, config_reader=config_reader),
        )
        return compact if compact is not None else value

    @router.get("/runs/{run_id}/summary", response_model=WorkflowRunSummary)
    def summary(
        run_id: str,
        query: CompactSummaryQuery = Depends(compact_summary_query),
    ):
        value = run_summary(service, run_id, config_reader=config_reader)
        path = service.run_directory(run_id, allow_running=True)
        try:
            migrated = service.summary_parameters(path)
            if migrated is not UNCHANGED:
                value["parameters"] = migrated
            config = config_reader(path / "experiment_config.yaml") or {}
            value["parameters"] = service_history_parameters(
                service, value["parameters"], config.get("schema_version", 1))
            service.finalize_summary(value, path)
        except (OSError, KeyError, TypeError, ValueError) as exc:
            raise HTTPException(422, f"历史参数迁移失败：{exc}") from exc
        compact = compact_run_summary_response(
            service, service.adapter.id, run_id, value, query
        )
        return compact if compact is not None else value

    return router


_EXPERIMENT_PACKAGE = "lab_workflows.experiment_modules"


def _experiment_parts(experiment):
    """按实验包约定解析适配器、预检、阶段与独立分析入口；对象与原显式导入一致。"""
    package = f"{_EXPERIMENT_PACKAGE}.{experiment}"
    adapter = import_module(f"{package}.definition").ADAPTER
    stages = import_module(f"{package}.stages")
    analysis_workflow = import_module(f"{package}.analysis").AnalysisWorkflow
    try:
        preflight = import_module(f"{package}.preparation").preflight
    except (ImportError, AttributeError):
        # 三个迁移实验只在工作流模块声明预检。
        preflight = import_module(f"{package}.workflow").preflight
    return adapter, preflight, stages, analysis_workflow


class DeclaredSessionService(WorkflowSessionService):
    """按实验包约定装配会话服务；声明来自 definition.workflow_api。"""

    experiment = ""
    diagram = "workflow.excalidraw"
    history_config_reader = staticmethod(read_config)
    # 覆盖实验包默认预检（示波器采集的映射条件包装）。
    preflight = None
    workflow_api = None

    def __init__(self, root, manager):
        adapter, preflight, stages, analysis_workflow = _experiment_parts(type(self).experiment)
        if type(self).preflight is not None:
            preflight = type(self).preflight
        super().__init__(root, manager, adapter=adapter, preflight=preflight, stages=stages,
                         analysis_workflow=analysis_workflow,
                         session_module=f"{_EXPERIMENT_PACKAGE}.{type(self).experiment}.session",
                         diagram_file=f"lab_workflows/experiment_modules/{type(self).experiment}/{type(self).diagram}")

    def http_error(self, status, detail, code=None):
        """供声明钩子构造与既有路由一致的 HTTPException；code 非空时写入 X-Error-Code。"""
        headers = {"X-Error-Code": code} if code else None
        return HTTPException(status, detail, headers=headers)

    def base_run_directory(self, run_id, *, allow_running=False):
        """跳过声明钩子的通用运行目录检查，供 run_directory 钩子复用。"""
        return super().run_directory(run_id, allow_running=allow_running)

    def run_directory(self, run_id, *, allow_running=False):
        api = type(self).workflow_api
        hook = api.run_directory if api is not None else None
        if hook is not None:
            return hook(self, run_id, allow_running=allow_running)
        return super().run_directory(run_id, allow_running=allow_running)

    def base_analysis_state(self, run_id):
        """跳过声明钩子的独立分析状态读取，供 analysis_state 钩子复用。"""
        return super().analysis_state(run_id)

    def analysis_state(self, run_id):
        api = type(self).workflow_api
        hook = api.analysis_state if api is not None else None
        if hook is not None:
            return hook(self, run_id)
        return super().analysis_state(run_id)


_GATES = {
    "run_history": RunHistoryGate,
    "run_format": RunFormatGate,
    "identity": IdentityRunFormatGate,
}


def experiment_module_name(definition):
    """由适配器声明的模块路径解析实验包目录名。"""
    adapter = getattr(definition.experiment_runner, "__self__", None)
    module = getattr(adapter, "acquisition_module", "")
    relative = module.removeprefix(f"{_EXPERIMENT_PACKAGE}.")
    parts = relative.split(".")
    if not module.startswith(f"{_EXPERIMENT_PACKAGE}.") or len(parts) < 2:
        raise ValueError(f"实验 {definition.id} 未声明实验包模块")
    return parts[0]


def service_for(definition, root, manager):
    """按 definition.workflow_api 装配会话服务与路由，返回 (service, router)。"""
    api = definition.workflow_api
    if api is None:
        raise ValueError(f"实验 {definition.id} 未声明 workflow_api")
    if api.gate == "run_history" and definition.run_history is None:
        raise ValueError(f"实验 {definition.id} 声明 run_history 资格门但未声明 run_history")
    experiment = experiment_module_name(definition)
    bases = [_GATES[api.gate]] if api.gate != "none" else []
    bases.append(DeclaredSessionService)
    namespace = {
        "__module__": __name__,
        "experiment": experiment,
        "diagram": api.diagram,
        "workflow_api": api,
    }
    if api.gate in ("run_format", "identity"):
        namespace["run_format"] = import_module(f"{_EXPERIMENT_PACKAGE}.{experiment}.run_format")
    if api.gate == "run_format":
        namespace.update(
            format_always=api.format_always,
            analysis_when_readonly=api.analysis_when_readonly,
            analysis_error_code=api.analysis_error_code,
            parent_allow_running=api.parent_allow_running,
        )
    elif api.gate == "identity":
        if api.running_states is not None:
            namespace["running_states"] = api.running_states
        if api.running_message is not None:
            namespace["running_message"] = api.running_message
    if api.gate == "run_history" or api.history == "add_history_routes":
        namespace["run_history"] = definition.run_history
    if api.preflight is not None:
        namespace["preflight"] = staticmethod(api.preflight)
    service_type = type(f"{experiment}_SessionService", tuple(bases), namespace)
    service = service_type(root, manager)
    if api.config_loader is not None:
        service.history_config_reader = partial(read_config, loader=api.config_loader)
    return service, _service_router(service, api)


def _service_router(service, api):
    if api.history == "history_router":
        router = history_router(service)
    elif api.history == "add_history_routes":
        router = add_history_routes(workflow_router(service), service)
    elif api.history == "include_history":
        router = workflow_router(service, include_history=True)
    elif api.history == "none":
        router = workflow_router(service)
    else:
        raise ValueError(f"未知 history 声明: {api.history}")
    if api.extra_router is not None:
        router = api.extra_router(service, router) or router
    return router