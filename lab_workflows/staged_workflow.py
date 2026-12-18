"""分步实验共用骨架：采集会话编排、离线分析编排与串行会话入口。

实验子类只声明清单与类型，并实现节点动作和安全收尾；修订、快照、发布、参数失效、
运行目录轮换、执行循环、分析指纹与归档在此统一。导入不连接硬件。
"""
from __future__ import annotations

import hashlib
import json
import os
import sys as _sys
from copy import deepcopy
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, ClassVar
from uuid import uuid4

from .common import WorkflowCancelled, data_root, find_project_root, add_exception_note
from .experiment_runtime import check_cancelled, load_runtime_params, report_runtime_progress, runtime_run_dir
from .instrument_config import instrument_config_snapshot
from .steps import create_run_directory
from .workflow_stages import DependencyRules, Stage, initial_states
from .workflow_state import read_state, write_state
from .steps.run_directory import require_run_directory
from .write_access import require_writable_run_directory

CANCELLED = (WorkflowCancelled, KeyboardInterrupt)


class StagedWorkflow:
    """采集会话。子类必填：stages、finish_id、run_id、run_format、output_keys，实现 preflight、run_step、shutdown。

    封存型（seal_after_run=True）：run_id 完成后由 after_step 调用 seal_round()，本轮目录不再写入；
    模块型（seal_after_run=False）：每个测量模块完成即把 completion_status 写为 completed。
    """

    stages: ClassVar[tuple[Stage, ...]]
    finish_id: ClassVar[str]
    run_id: ClassVar[str | None] = None
    run_format: ClassVar[Any]
    output_keys: ClassVar[tuple[str, ...]] = ()
    preflight_id: ClassVar[str] = "A01"
    hardware_free: ClassVar[tuple[str, ...]] = ("A01",)
    seal_after_run: ClassVar[bool] = True
    new_directory_on_rerun: ClassVar[bool] = True
    inherited_state_keys: ClassVar[tuple[str, ...]] = ("clock_sources",)
    quality_errors: ClassVar[tuple[type[BaseException], ...]] = ()
    cancelled_errors: ClassVar[tuple[type[BaseException], ...]] = CANCELLED
    sealed_failure_write_back: ClassVar[bool] = True
    output_source: ClassVar[str] = "最近成功模块的写入结果；未经额外回读"
    finished_message: ClassVar[str] = "会话已结束"
    finished_progress_message: ClassVar[str] = "采集会话结束"
    closed_message: ClassVar[str] = "会话已结束，请新建会话"
    busy_message: ClassVar[str] = "执行中不能应用参数"
    applied_message: ClassVar[str] = "参数已应用；请显式重跑失效模块，不会自动设置输出"
    incomplete_reason: ClassVar[str] = "本轮尚未完整采集"
    replaced_reason: ClassVar[str] = "本轮被重跑替代，已有数据保留"
    shutdown_error_prefix: ClassVar[str] = "安全收尾失败："
    marks_failed_safety_shutdown: ClassVar[bool] = False

    def __init__(self, params, *, project_root=None, session_id=None):
        self.root = Path(project_root).resolve() if project_root else self._module_value("find_project_root")()
        self.params, self.mapping = self._preflight_state(params)
        self.config_revision = self._configuration_revision()
        self.session_id, self.revision = session_id or uuid4().hex, 0
        self.rules = DependencyRules(finish_id=self.finish_id)
        self.states = initial_states(self.stages)
        self.devices: dict[str, Any] = {}
        self.directory = self.run_parameters = self.current_step = None
        self.closed = self.round_sealed = self._just_sealed = False
        self.state = self.initial_state()
        self.outputs = {key: "未知" for key in self.output_keys}

    # ---- 子类实现 ----
    def preflight(self, params):
        """无硬件预检，返回 (params, mapping)；子类可附带回传额外项，基类只使用前两项。"""
        raise NotImplementedError

    def run_step(self, item: str) -> None:
        """执行一个采集节点（不含 preflight_id 与 finish_id）。"""
        raise NotImplementedError

    def shutdown(self, failure: BaseException | None) -> list[str]:
        """结束会话的安全收尾与断开；返回全部错误，不抛出。"""
        raise NotImplementedError

    # ---- 可选钩子 ----
    def initial_state(self) -> dict[str, Any]:
        return self.run_format.initial_metadata(self.params)

    def session_fields(self) -> dict[str, Any]:
        """快照中插在 output_source 之后的会话字段。"""
        return {}

    def extra_snapshot(self) -> dict[str, Any]:
        return {}

    def failure_status(self, item: str, exc: BaseException) -> str:
        return "cancelled" if isinstance(exc, self.cancelled_errors) else (
            "quality_failed" if isinstance(exc, self.quality_errors) else "failed")

    def completion_status(self, status: str) -> str:
        return "cancelled" if status == "cancelled" else "failed"

    def on_step_failed(self, item: str, exc: BaseException, status: str) -> None:
        """节点失败后、写盘前补充实验特有状态。"""

    def final_outputs(self, errors: list[str]) -> None:
        """结束会话时更新输出摘要；与是否连接设备无关。"""

    def validate_update(self, params) -> None:
        """应用参数前的额外拒绝条件（如已连接设备时不可切换的开关）。"""

    def before_step(self, item: str) -> None:
        if not self.seal_after_run and item not in self.hardware_free:
            self.state.update(completion_status="running", failure_reason=None)
            self.save()

    def after_step(self, item: str) -> None:
        if not self.seal_after_run and item not in self.hardware_free:
            self.state.update(completion_status="completed")

    def on_new_directory(self, previous, old_state: dict[str, Any]) -> None:
        """新目录建立后、首次保存前调用；可复制仍有效的前置数据。"""

    def final_status(self, failure: BaseException | None, errors: list[str]) -> None:
        """结束时写入运行目录的 completion_status。"""
        if self.seal_after_run:
            if not self.round_sealed:
                self.state.update(
                    completion_status="cancelled" if isinstance(failure, self.cancelled_errors) else "failed",
                    failure_reason=str(failure) if failure else self.state.get("failure_reason") or self.incomplete_reason)
            if errors and self.marks_failed_safety_shutdown:
                self.state["safety_shutdown"] = dict(self.state.get("safety_shutdown") or {},
                                                     completed=False, errors=errors)
            return
        if failure is not None and self.state.get("completion_status") not in ("failed", "cancelled"):
            self.state.update(completion_status="cancelled" if isinstance(failure, self.cancelled_errors) else "failed",
                              failure_reason=str(failure))
        elif errors:
            self.state.update(completion_status="failed", failure_reason="安全收尾失败：" + "；".join(errors))
        elif self.state.get("completion_status") == "running":
            self.state.update(completion_status="failed", failure_reason="会话结束时仍有模块未完成")

    # ---- 共用实现 ----
    def _module_value(self, name):
        """按调用时解析子类模块的全局名；子类未定义时回退本模块，保持既有注入点。"""
        value = getattr(_sys.modules[type(self).__module__], name, None)
        return globals()[name] if value is None else value

    def _configuration_revision(self):
        config = instrument_config_snapshot(self.root)
        return (config["device_library_revision"], config["physical_mapping_revision"],
                (self.root / "params/safety_limits.yaml").read_bytes())

    def _preflight_state(self, params):
        """执行预检，只取基类使用的参数与映射；子类附带的额外项在此忽略。"""
        current, mapping, *_ = self.preflight(params)
        return current, mapping

    def recheck(self):
        if self.closed:
            raise ValueError(self.closed_message)
        if self._configuration_revision() != self.config_revision:
            raise ValueError("设备库、映射或安全限值已改变，请结束会话后重新连接")
        self.params, self.mapping = self._preflight_state(self.params)

    def snapshot(self):
        return dict(session_id=self.session_id, revision=self.revision,
                    status="closed" if self.closed else "running" if self.current_step else "waiting",
                    parameters=self.params.to_external(), steps=deepcopy(self.states), current_step=self.current_step,
                    run_id=self.directory.root.name if self.directory else None, outputs=dict(self.outputs),
                    output_source=self.output_source, **self.session_fields(),
                    safety_shutdown=self.state.get("safety_shutdown"),
                    clock_sources=self.state.get("clock_sources", {}), **self.extra_snapshot())

    def publish(self, message="等待选择下一模块"):
        value = self.snapshot()
        write_state(data_root(self.root) / ".gui_jobs" / self.session_id / "session.json", value)
        if self.directory and not self.round_sealed:
            write_state(self.directory.root / "acquisition_state.json", value)
        self._module_value("report_runtime_progress")(self.current_step or "waiting", message, data={"workflow_session": value})

    def save(self):
        if self.directory and not self.round_sealed:
            self.directory.update_config(**self.state)

    def update_parameters(self, values):
        if self.current_step:
            raise ValueError(self.busy_message)
        self.recheck()
        old = self.params.to_external()
        if unknown := values.keys() - old.keys():
            raise ValueError("未知参数：" + "、".join(sorted(unknown)))
        params, mapping = self._preflight_state(type(self.params).from_external(old | values))
        self.validate_update(params)
        changed = {key for key, value in params.to_external().items() if value != old[key]}
        rules = DependencyRules(finish_id=self.finish_id)
        for stage in self.stages:
            if changed.intersection(stage.parameters):
                rules.invalidate(self.stages, self.states, stage.id)
        self.params, self.mapping = params, mapping
        self.revision += 1
        self.publish(self.applied_message)

    def _needs_new_directory(self, selected):
        if not [s for s in selected if s not in (*self.hardware_free, self.finish_id)]:
            return False
        rerun = (self.new_directory_on_rerun and self.run_id is not None and self.run_id in selected
                 and self.states[self.run_id]["status"] != "pending")
        return (self.directory is None or self.round_sealed or rerun
                or self.run_parameters != self.params.to_external())

    def _new_directory(self, selected=None):
        previous, old_state = self.directory, self.state
        if previous and not self.round_sealed and old_state.get("completion_status") == "running":
            old_state.update(completion_status="failed", failure_reason=self.replaced_reason)
            self.save()
        self.directory = create_run_directory(self.run_format.DATA_TYPE, self.params.run_tag, self.params.to_external(),
                                              schema_version=self.params.schema_version, project_root=self.root)
        self.run_parameters, self.round_sealed = self.params.to_external(), False
        self.state = self.initial_state()
        for key in self.inherited_state_keys:
            if key in old_state:
                self.state[key] = old_state[key]
        self.on_new_directory(previous, old_state)
        self.save()

    def seal_round(self, errors: list[str], *, error_prefix: str | None = None) -> None:
        """封存型实验在运行节点收尾后调用：收尾失败抛出，成功则本轮目录不再写入。"""
        if errors:
            raise RuntimeError((error_prefix or self.shutdown_error_prefix) + "；".join(errors))
        self.state.update(completion_status="completed", failure_reason=None)
        self.save()
        self.round_sealed = self._just_sealed = True

    def validate(self, selected):
        selected = self.rules.validate_selection(self.stages, self.states, selected)
        if self.finish_id in selected and selected[-1] != self.finish_id:
            raise ValueError("安全结束必须最后执行")
        return selected

    def execute(self, selected):
        selected = self.validate(selected)
        if selected != [self.finish_id]:
            self.recheck()
        if self._needs_new_directory(selected):
            self._new_directory(selected)
        self.revision += 1
        for item in selected:
            if item == self.finish_id:
                self.finish()
                break
            self._module_value("check_cancelled")()
            if item != self.preflight_id:
                self.rules.invalidate(self.stages, self.states, item)
            self.current_step = item
            self.states[item] = dict(status="running", error="")
            failure = None
            try:
                self.before_step(item)
                self.publish(next(s.title for s in self.stages if s.id == item))
                if item == self.preflight_id:
                    self.recheck()
                else:
                    self.run_step(item)
                if self.states[item]["status"] == "running":
                    self.states[item] = dict(status="completed", error="")
                self.after_step(item)
                # 配置写入属于节点本身：写入失败时节点记为失败，不能先标完成再抛异常。
                self.save()
                # run_step 可在节点内声明终态（如 quality_failed）；此时不继续执行后继节点。
                if self.states[item]["status"] != "completed":
                    break
            except BaseException as exc:
                failure = exc
                status = self.failure_status(item, exc)
                self.states[item] = dict(status=status, error=str(exc))
                self.on_step_failed(item, exc, status)
                self.state.update(completion_status=self.completion_status(status), failure_reason=str(exc))
                try:
                    self.save()
                except Exception as save_error:
                    self.state["state_save_error"] = str(save_error)
                raise
            finally:
                self.current_step = None
                try:
                    if self._just_sealed and failure is None:
                        write_state(require_run_directory(self.directory).root / "acquisition_state.json", self.snapshot())
                    self._just_sealed = False
                    self.publish(f"{item} {self.states[item]['status']}")
                except Exception:
                    if failure is None:
                        raise
        return self.snapshot()

    def finish(self, failure=None):
        if self.closed:
            return
        errors = list(self.shutdown(failure))
        self.closed, self.current_step = True, None
        self.revision += 1
        self.states[self.finish_id] = dict(status="failed" if errors else "completed", error="；".join(errors))
        self.final_status(failure, errors)
        self.final_outputs(errors)
        try:
            self.save()
            if errors and self.round_sealed and self.sealed_failure_write_back:
                require_run_directory(self.directory).update_config(completion_status="failed", failure_reason="；".join(errors),
                                             safety_shutdown=self.state.get("safety_shutdown"))
            self.publish(self.finished_message)
            self._module_value("report_runtime_progress")(
                "finished", self.finished_progress_message, 100, estimated_remaining_seconds=None)
        except Exception:
            if failure is None and not errors:
                raise
        if errors and failure is None:
            raise RuntimeError(self.shutdown_error_prefix + "；".join(errors))

    # ---- 入口 ----
    @classmethod
    def run(cls, params, *, project_root=None) -> Path:
        ctx, failure = cls(params, project_root=project_root), None
        try:
            ctx.execute([s.id for s in cls.stages if s.id != cls.finish_id])
            return require_run_directory(ctx.directory).root
        except BaseException as exc:
            failure = exc
            raise
        finally:
            ctx.finish(failure)


class StagedAnalysis:
    """离线分析。子类必填：stages、analysis_keys、steps（含 output_path/load_config/resolve_options/
    signature/fingerprint）、final_id、label，实现 run_step；可选 prepare、extra_outputs、
    optional_outputs、glob_outputs、output_order、validate_outputs、parameters_for、step_outcome、
    snapshot_summary、snapshot_extra、post_init、failure_summary。"""

    # stages / steps 可由子类按实例改写（如多控制运行换清单、步骤绑定本实例），不声明为 ClassVar。
    stages: tuple[Stage, ...]
    analysis_keys: ClassVar[tuple[str, ...]]
    steps: Any
    final_id: ClassVar[str]
    label: ClassVar[str] = "分析"
    first_id: ClassVar[str] = "B01"
    refresh_statuses: ClassVar[tuple[str, ...]] = ("completed",)
    record_parameter_fingerprint: ClassVar[bool] = True
    failure_save_note: ClassVar[str] = "分析诊断保存亦失败："
    read_changed_message: ClassVar[str | None] = None
    compute_changed_message: ClassVar[str | None] = None

    def __init__(self, run_dir, analysis_parameters=None):
        self.rules = DependencyRules(finish_id=None)
        self.run_dir = Path(run_dir).resolve()
        self.results = self.steps.output_path(self.run_dir, "results")
        self.state_path = self.steps.output_path(self.run_dir, "analysis_state.json")
        self.config, self.base_params = self.steps.load_config(self.run_dir)
        previous = read_state(self.state_path) or {}
        self.states = initial_states(self.stages) | deepcopy(previous.get("steps", {}))
        self.revision = previous.get("revision", 0)
        self.summary = deepcopy(previous.get("summary", {}))
        self.fingerprint = previous.get("fingerprint") or self.steps.fingerprint(self.run_dir)
        base_options = self.base_params.to_external() if self.base_params is not None else {}
        self.options = {key: base_options[key] for key in self.analysis_keys if key in base_options}
        self.options.update({k: v for k, v in previous.get("options", {}).items() if k in self.analysis_keys})
        before = dict(self.options)
        self.params = self.steps.resolve_options(self.base_params, self.options | (analysis_parameters or {}))
        self.options = ({} if self.params is None else
                        {key: self.params.to_external()[key] for key in self.analysis_keys})
        for stage in self.stages:
            if any(self.options.get(key) != before.get(key) for key in stage.parameters):
                self.rules.invalidate(self.stages, self.states, stage.id)
        self._refresh()
        self.post_init(previous)

    # ---- 子类实现 ----
    def run_step(self, item: str) -> dict[str, Any] | None:
        """执行一个分析节点，返回并入分析摘要的字典；无摘要时返回 None。"""
        raise NotImplementedError

    def prepare(self, selected: list[str]) -> None:
        """执行前读取并核对输入；默认不预读。"""

    def extra_outputs(self, item: str) -> set[str]:
        """清单外、由该节点产生且重算时需要归档的结果文件名。"""
        return set()

    def optional_outputs(self, item: str) -> set[str]:
        """清单外、存在时才记录与归档的附加产物文件名（不要求全部存在）。"""
        return set()

    def glob_outputs(self, item: str) -> set[str]:
        """按相对 results 路径模式发现的附加产物名（支持子目录）。"""
        return set()

    def output_order(self, item: str, names: set[str]) -> list[str]:
        """该节点产物名的输出顺序；默认按名称排序。"""
        return sorted(names)

    def validate_outputs(self, selected: list[str]) -> None:
        """prepare 与指纹复验后、执行节点前校验产物路径；默认不预检。"""

    def parameters_for(self, item: str) -> dict[str, Any]:
        """该节点写入状态的参数快照；默认只记录阶段声明的参数。"""
        return {key: self.options[key] for key in self._stage(item).parameters}

    def step_outcome(self, item: str, result: Any) -> tuple[str, str]:
        """节点正常返回后的状态与错误；默认 completed、无错误。"""
        return "completed", ""

    def snapshot_summary(self, summary: dict[str, Any]) -> Any:
        """对外与落盘快照的分析摘要；默认深拷贝。"""
        return deepcopy(summary)

    def snapshot_extra(self) -> dict[str, Any]:
        """快照顶层附加字段；默认无。"""
        return {}

    def post_init(self, previous: dict[str, Any]) -> None:
        """读取历史状态并刷新后补充实验特有属性；默认无。"""
        return None

    def failure_summary(self, status: str) -> None:
        """异常收尾写入摘要状态后补充的标记。"""
        if status == "quality_failed":
            self.summary["quality_passed"] = False

    def result_value(self, summary: dict[str, Any]) -> Any:
        """execute 的返回值；默认返回摘要副本，需要返回节点原始结果时覆写。"""
        return deepcopy(summary)

    # ---- 共用实现 ----
    def _stage(self, item):
        return next(s for s in self.stages if s.id == item)

    def _path(self, name):
        return self.steps.output_path(self.run_dir, "results/" + name)

    def _signature(self, name):
        return self.steps.signature(self._path(name))

    def _refresh(self):
        current = self.steps.fingerprint(self.run_dir)
        if current != self.fingerprint:
            self.fingerprint = current
            self.rules.invalidate(self.stages, self.states, self.first_id)
            self.revision += 1
        for stage in self.stages:
            record = self.states[stage.id]
            names = record.get("files", {})
            if record["status"] == "running" or (record["status"] in self.refresh_statuses and (
                    not set(stage.artifacts).issubset(names) or any(self._signature(n) != s for n, s in names.items()))):
                self.rules.invalidate(self.stages, self.states, stage.id)
                self.revision += 1
                break
        if any(record["status"] == "stale" for record in self.states.values()):
            self.summary.update(status="stale")
        elif not self.summary:
            self.summary.update(status="not_started")

    def snapshot(self):
        return dict(run_id=self.run_dir.name, revision=self.revision, options=dict(self.options),
                    steps=deepcopy(self.states), fingerprint=deepcopy(self.fingerprint),
                    summary=self.snapshot_summary(self.summary), **self.snapshot_extra())

    def persist(self):
        write_state(self.state_path, self.snapshot())
        report_runtime_progress("analysis", f"{self.label}状态已保存", data={"analysis_workflow": self.snapshot()})

    def _outputs(self, item):
        names = (set(self._stage(item).artifacts) | set(self.states[item].get("files", {}))
                 | self.extra_outputs(item) | self.optional_outputs(item) | self.glob_outputs(item))
        return [path for name in self.output_order(item, names) if (path := self._path(name)).is_file()]

    def _archive(self, item):
        paths = sorted({p for stage in self.rules.invalidated_stages(self.stages, item) for p in self._outputs(stage.id)})
        if paths:
            backup = self.results / ("before_" + datetime.now().strftime("%Y%m%d_%H%M%S_%f"))
            backup.mkdir()
            for path in paths:
                target = backup / path.relative_to(self.results)
                target.parent.mkdir(parents=True, exist_ok=True)
                path.replace(target)
            self.summary["backup_directory"] = backup.name

    def execute(self, selected, expected_revision=None):
        require_writable_run_directory(self.run_dir)
        self._refresh()
        if expected_revision is not None and expected_revision != self.revision:
            raise ValueError("分析修订已改变，请刷新后重试")
        selected = self.rules.validate_selection(self.stages, self.states, selected)
        self.revision += 1
        item = selected[0]
        try:
            self.prepare(selected)
            if self.steps.fingerprint(self.run_dir) != self.fingerprint:
                raise ValueError(self.read_changed_message or (
                    f"分析输入读取期间发生变化，请重新执行 {self.first_id}"))
            self.results.mkdir(exist_ok=True)
            self.validate_outputs(selected)
            for item in selected:
                check_cancelled()
                self._archive(item)
                self.rules.invalidate(self.stages, self.states, item)
                self.states[item] = dict(status="running", error="")
                self.summary.update(status="running")
                self.summary.pop("error", None)
                self.persist()
                result = self.run_step(item)
                if self.steps.fingerprint(self.run_dir) != self.fingerprint:
                    raise ValueError(self.compute_changed_message or (
                        f"分析输入计算期间发生变化，请重新执行 {self.first_id}"))
                stage = self._stage(item)
                required = set(stage.artifacts) | self.extra_outputs(item)
                artifacts = [p.relative_to(self.results).as_posix() for p in self._outputs(item)]
                if not required.issubset(artifacts):
                    raise RuntimeError(f"{item} 缺少必需分析产物")
                status, error = self.step_outcome(item, result)
                parameters = self.parameters_for(item)
                record = dict(status=status, error=error, artifacts=artifacts,
                    files={name: self._signature(name) for name in artifacts}, parameters=parameters)
                if self.record_parameter_fingerprint:
                    record["parameter_fingerprint"] = hashlib.sha256(
                        json.dumps(parameters, sort_keys=True).encode()).hexdigest()
                record.update(revision=self.revision, input_fingerprint=deepcopy(self.fingerprint))
                self.states[item] = record
                summary_status = ("completed" if item == self.final_id else "partial") if status == "completed" else status
                self.summary.update(result or {}, status=summary_status)
                self.persist()
        except BaseException as exc:
            status = "cancelled" if isinstance(exc, CANCELLED) else (
                "quality_failed" if isinstance(exc, ValueError) else "failed")
            self.rules.invalidate(self.stages, self.states, item)
            self.states[item] = dict(status=status, error=str(exc))
            self.summary.update(status=status, error=str(exc))
            self.failure_summary(status)
            try:
                self.persist()
            except Exception as save_error:
                add_exception_note(exc, f"{self.failure_save_note}{save_error}")
            raise
        return self.result_value(self.summary)

    @classmethod
    def analyze(cls, run_dir: Path, *, step_ids=None, analysis_parameters=None, expected_revision=None):
        ctx = cls(run_dir, analysis_parameters)
        return ctx.execute([s.id for s in cls.stages] if step_ids is None else step_ids, expected_revision)

    @classmethod
    def main(cls):
        payload = json.loads(os.environ.get("LAB_TYPED_PARAMETERS", "{}"))
        cls.analyze(runtime_run_dir(), step_ids=payload.get("step_ids"),
                    analysis_parameters=payload.get("analysis_parameters"), expected_revision=payload.get("revision"))
        return 0


def serve_session(workflow_type: type[StagedWorkflow], params_type, stream=None,
                  factory: Callable[..., StagedWorkflow] | None = None) -> None:
    """GUI 分步会话子进程入口：读取参数与会话号，按清单串行执行命令。"""
    payload = json.loads(os.environ["LAB_TYPED_PARAMETERS"])
    session_id = payload.pop("session_id")
    os.environ["LAB_TYPED_PARAMETERS"] = json.dumps(payload)
    serve_workflow((factory or workflow_type)(load_runtime_params(params_type), session_id=session_id), stream or _sys.stdin)


def serve_workflow(ctx: StagedWorkflow, stream) -> None:
    """对已构造的会话执行串行命令协议（测试子进程可直接传入假仪器会话）。"""
    from .workflow_session import serve

    serve(ctx, stream, stages=ctx.stages, validate=lambda stages, states, selected: ctx.validate(selected),
          finish_id=ctx.finish_id)
