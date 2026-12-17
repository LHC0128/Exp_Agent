"""实验会话模块共用的历史资格门与只读运行历史路由。

各实验只声明 run_format 与参数迁移钩子，不再复制 run_directory 覆写及
/runs、/runs/{run_id}/summary 的路由装配。路由路径、响应模型与错误语义保持不变。
"""
from types import ModuleType
from typing import TYPE_CHECKING, ClassVar

from importlib import import_module

from fastapi import Depends, HTTPException, Query

from lab_workflows.common import data_root

from .workflow_history import (
    CompactSummaryQuery, CompactViewQuery, WorkflowRunSummary, WorkflowRuns,
    compact_run_list_response, compact_run_summary_response, compact_summary_query,
    compact_view_query, history_list_base, list_history_runs, read_config, run_summary,
    service_history_parameters,
)
from .workflow_sessions import WorkflowSessionService, conflict, create_router as workflow_router

# 摘要参数迁移返回该标记表示沿用 run_summary 的原始参数快照。
UNCHANGED = object()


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
        """历史参数迁移；默认沿用 run_summary 的原始快照。"""
        return UNCHANGED

    def finalize_summary(self, value, path):
        """已装配摘要的实验特有补充；默认不追加。"""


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
        query: CompactViewQuery = Depends(compact_view_query),
    ):
        value = list_history_runs(service, limit, offset, config_reader=config_reader)
        compact = compact_run_list_response(
            service.adapter.id, value, query, limit=limit, offset=offset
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
    """按实验包约定装配会话服务；子类只声明 experiment、源图与可选覆盖。"""

    experiment = ""
    diagram = "workflow.excalidraw"
    # 覆盖实验包默认预检（示波器采集的映射条件包装）。
    preflight = None

    def __init__(self, root, manager):
        adapter, preflight, stages, analysis_workflow = _experiment_parts(type(self).experiment)
        if type(self).preflight is not None:
            preflight = type(self).preflight
        super().__init__(root, manager, adapter=adapter, preflight=preflight, stages=stages,
                         analysis_workflow=analysis_workflow,
                         session_module=f"{_EXPERIMENT_PACKAGE}.{type(self).experiment}.session",
                         diagram_file=f"lab_workflows/experiment_modules/{type(self).experiment}/{type(self).diagram}")