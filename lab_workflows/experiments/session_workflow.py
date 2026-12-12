"""手写分步采集会话的共享骨架：配置修订、状态发布、参数失效、运行目录轮换与节点循环。

各实验保留构造之外的初始状态、节点动作与安全收尾；本模块只统一跨实验相同的会话行为，
不连接仪器。子类所在模块仍是注入边界：取消检查、进度上报与项目根解析按子类模块的全局名
在调用时解析，既有 monkeypatch 测试替身继续生效。
"""

from __future__ import annotations

import shutil
import sys
from copy import deepcopy
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING, Callable, ClassVar, Sequence
from uuid import uuid4

from ..common import WorkflowCancelled, data_root
from ..instrument_config import instrument_config_snapshot
from ..steps import DeviceSession, create_run_directory, disconnect_device_mapping
from ..workflow_stages import initial_states
from ..workflow_state import write_state
from ..steps.run_directory import require_run_directory

if TYPE_CHECKING:
    from ..workflow_stages import Stage


class SessionWorkflow:
    """实验子类声明清单、输出名与失效键，并实现节点动作和安全收尾。"""

    stages: tuple = ()
    finish_id: str = ""
    preflight_id: str = "A01"
    data_type: str = ""
    output_keys: tuple[str, ...] = ()
    output_source: str = "最近成功模块的写入结果；未经额外回读"
    quality_errors: tuple[type[BaseException], ...] = ()
    quality_raises: bool = True
    hardware_excluded: tuple[str, ...] = ()
    rerun_step_ids: tuple[str, ...] = ()
    inherited_state_keys: tuple[str, ...] = ()
    copy_stage_artifacts: bool = True
    sealed_state_extra: bool = False
    config_changed_message: str = "设备库、映射或安全限值已改变，请结束会话后重新连接"
    applied_message: str = "参数已应用；请显式重跑受影响模块"
    busy_message: str = "执行中不能应用参数"
    reject_update_while_running: bool = False

    # 由实验模块注入的纯函数：依赖规则与选择校验。
    if TYPE_CHECKING:
        # 子类以 staticmethod 绑定本实验清单的规则（见 workflow_stages.bind_rules）；基类不提供默认实现。
        _invalidate: ClassVar[Callable[..., None]]
        _invalidated: ClassVar[Callable[..., Sequence[Stage]]]
        _validate_selection: ClassVar[Callable[..., list[str]]]
    else:
        _invalidate = None
        _invalidated = None
        _validate_selection = None

    # ---- 子类实现 ----
    def _initial_state(self) -> dict:
        raise NotImplementedError

    def _execute_step(self, item: str) -> None:
        raise NotImplementedError

    def _shutdown(self, *, disconnect_tec: bool = True):
        """执行本轮安全收尾；返回带 errors/disconnect_errors 的报告。"""
        raise NotImplementedError

    # ---- 可选钩子 ----
    def _init_extra(self) -> None:
        """构造中、配置修订之前设置实验特有属性。"""

    def _snapshot_extra(self) -> dict:
        return {}

    def _publish_payload(self, snapshot: dict) -> dict:
        """写入 acquisition_state.json 的载荷；封存前补上实验额外字段。"""
        return snapshot

    def _validate_update(self, params, values) -> None:
        """应用参数前的额外拒绝条件。"""

    def _before_execute(self, selected: list[str]) -> None:
        """节点循环开始前的实验特有拒绝条件。"""

    def _step_completed(self, item: str) -> None:
        """节点完成后、发布前记录实验特有状态。"""

    def _step_failed(self, item: str, exc: BaseException) -> None:
        """节点失败后、保存前抢救实验特有状态。"""

    def _pre_shutdown(self, errors: list[str]) -> None:
        """安全收尾前恢复实验特有模式；错误追加到 errors。"""

    def _final_outputs(self, errors: list[str]) -> None:
        """收尾后更新输出摘要；仅在已连接设备时调用。"""

    # ---- 共用实现 ----
    def _preflight(self, params, root):
        """按子类模块的动态属性解析无硬件预检，保持既有测试注入点。"""
        return self._module_value("preparation").preflight(params, root)

    def _module_value(self, name):
        """按调用时解析子类所在模块的全局名，保持既有注入点可被测试替换。"""
        return getattr(sys.modules[type(self).__module__], name)

    def __init__(self, params, *, project_root=None, session_id=None):
        self.root = Path(project_root).resolve() if project_root else self._module_value("find_project_root")()
        self.params, self.mapping = self._preflight(params, self.root)
        self._init_extra()
        self.config_revision = self._configuration_revision()
        self.session_id = session_id or uuid4().hex
        self.revision = 0
        self.states = initial_states(self.stages)
        self.devices, self.channels = {}, {}
        self.device_session = DeviceSession()
        self.directory = None
        self.run_parameters = None
        self.current_step = None
        self.closed = self.round_sealed = self.clock_failed = False
        self.quality_error = None
        self.demod_mode = "unknown"
        self.state = self._initial_state()
        self.outputs = {key: "未知" for key in self.output_keys}

    def _configuration_revision(self):
        config = instrument_config_snapshot(self.root)
        return (config["device_library_revision"], config["physical_mapping_revision"],
                (self.root / "params/safety_limits.yaml").read_bytes())

    def recheck(self):
        if self.closed:
            raise ValueError("会话已经结束，请新建会话")
        if self._configuration_revision() != self.config_revision:
            raise RuntimeError(self.config_changed_message)
        self.params, self.mapping = self._preflight(self.params, self.root)

    def snapshot(self):
        return dict(session_id=self.session_id, revision=self.revision,
            status="closed" if self.closed else "running" if self.current_step else "waiting",
            parameters=self.params.to_external(), steps=deepcopy(self.states), current_step=self.current_step,
            run_id=self.directory.root.name if self.directory else None, outputs=dict(self.outputs),
            output_source=self.output_source, demod_mode=self.demod_mode,
            safety_shutdown=self.state.get("safety_shutdown"),
            clock_sources=self.state.get("clock_sources", {}),
            daq_settings={"actual_response_rate_sa_s": self.state.get("actual_rates", {}).get("response_sa_s")},
            **self._snapshot_extra())

    def publish(self, message="等待选择下一模块"):
        snapshot = self.snapshot()
        write_state(data_root(self.root) / ".gui_jobs" / self.session_id / "session.json", snapshot)
        if self.directory and not self.round_sealed:
            write_state(self.directory.root / "acquisition_state.json", self._publish_payload(snapshot))
        self._module_value("report_runtime_progress")(
            self.current_step or "waiting", message, data={"workflow_session": snapshot})

    def save(self):
        if self.directory and not self.round_sealed:
            self.directory.update_config(**self.state)

    def update_parameters(self, values):
        if self.reject_update_while_running and self.current_step:
            raise ValueError(self.busy_message)
        self.recheck()
        old = self.params.to_external()
        self._validate_update(self.params, values)
        if unknown := values.keys() - old.keys():
            raise ValueError("未知参数：" + "、".join(sorted(unknown)))
        params, mapping = self._preflight(type(self.params).from_external(old | values), self.root)
        changed = {name for name, value in params.to_external().items() if value != old[name]}
        for stage in self.stages:
            if changed.intersection(stage.parameters):
                self._invalidate(self.stages, self.states, stage.id)
        self.params, self.mapping = params, mapping
        self.revision += 1
        self.publish(self.applied_message)

    def _needs_new_directory(self, selected, hardware) -> bool:
        return bool(hardware) and (
            self.directory is None or self.round_sealed
            or self.run_parameters != self.params.to_external()
            or any(self.states[item]["status"] != "pending" for item in hardware
                   if item in self.rerun_step_ids))

    def _new_directory(self, selected):
        previous, inherited = self.directory, deepcopy(self.state)
        if previous and not self.round_sealed:
            self.state.update(completion_status="failed", failure_reason="本轮被重跑替代，保留已有数据")
            self.save()
        suffix = 0
        while True:
            try:
                tag = self.params.run_tag if not suffix else f"{self.params.run_tag}_{suffix:02d}"
                self.directory = create_run_directory(self.data_type, tag, self.params.to_external(),
                    schema_version=self.params.schema_version, project_root=self.root)
                break
            except FileExistsError:
                suffix += 1
        self.round_sealed = False
        self.state = self._initial_state()
        self.run_parameters = self.params.to_external()
        if previous:
            affected = {stage.id for item in selected if item != self.preflight_id
                        for stage in self._invalidated(self.stages, item)}
            for key in self.inherited_state_keys:
                if key in inherited:
                    self.state[key] = inherited[key]
            if self.copy_stage_artifacts:
                for stage in self.stages:
                    if stage.id not in affected and self.states[stage.id]["status"] == "completed":
                        for pattern in stage.artifacts:
                            for source in previous.root.glob(pattern):
                                if source.is_file():
                                    target = self.directory.root / source.relative_to(previous.root)
                                    target.parent.mkdir(parents=True, exist_ok=True)
                                    shutil.copy2(source, target)
            self.state["source_run_id"] = previous.root.name
        self.save()

    def _step_artifacts(self, item) -> list[str]:
        if not self.directory:
            return []
        stage = next(stage for stage in self.stages if stage.id == item)
        return [path.relative_to(self.directory.root).as_posix()
                for pattern in stage.artifacts for path in self.directory.root.glob(pattern)
                if path.is_file()]

    def execute(self, selected):
        selected = self._validate_selection(self.stages, self.states, selected)
        if selected != [self.finish_id]:
            self.recheck()
        self._before_execute(selected)
        hardware = [item for item in selected
                    if item not in (self.preflight_id, *self.hardware_excluded, self.finish_id)]
        if self._needs_new_directory(selected, hardware):
            self._new_directory(selected)
        self.revision += 1
        self.quality_error = None
        for item in selected:
            if item == self.finish_id:
                self.finish()
                break
            self._module_value("check_cancelled")()
            if item != self.preflight_id:
                self._invalidate(self.stages, self.states, item)
            self.current_step = item
            self.states[item] = {"status": "running", "error": ""}
            failure = None
            try:
                self.publish(next(stage.title for stage in self.stages if stage.id == item))
                self._execute_step(item)
                self.states[item] = {"status": "completed", "error": "", "artifacts": self._step_artifacts(item)}
                self._step_completed(item)
            except BaseException as exc:
                failure = exc
                quality = isinstance(exc, self.quality_errors)
                self.states[item] = {"status": "quality_failed" if quality else "failed", "error": str(exc)}
                self.state["failure_reason"] = str(exc)
                self._step_failed(item, exc)
                try:
                    self.save()
                except Exception as save_error:
                    self.state["state_save_error"] = str(save_error)
                if quality:
                    self.quality_error = exc
                    if self.quality_raises:
                        raise
                    break
                raise
            finally:
                self.current_step = None
                try:
                    self.publish(f"{item} {self.states[item]['status']}")
                except Exception:
                    if failure is None:
                        raise
        return self.snapshot()

    def finish(self, failure=None):
        if self.closed:
            return
        errors = []
        if self.devices:
            try:
                self._pre_shutdown(errors)
                if self.round_sealed:
                    errors.extend(disconnect_device_mapping({"tec": self.devices.get("tec")}))
                else:
                    report = self._shutdown()
                    self.state["safety_shutdown"] = report.to_dict()
                    errors.extend(report.errors)
                if self.clock_failed:
                    errors.extend(disconnect_device_mapping(self.devices))
            except Exception as exc:
                errors.append(str(exc))
        if errors:
            self.state["safety_shutdown"] = dict(self.state.get("safety_shutdown") or {}, completed=False, errors=errors)
        if not self.round_sealed:
            reason = str(failure) if failure else self.state.get("failure_reason") or "本轮采集未完整完成"
            if errors:
                reason += "；安全恢复失败：" + "；".join(errors)
            self.state.update(completion_status="cancelled" if isinstance(failure, WorkflowCancelled) else "failed",
                failure_reason=reason, finished_at=datetime.now().isoformat())
            try:
                self.save()
            except Exception as save_error:
                self.state["state_save_error"] = str(save_error)
                if failure is None and not errors:
                    raise
        elif errors:
            # 已封存目录不改写采集参数；清理失败仍保留在会话快照并向调用者报告。
            self.state["cleanup_errors"] = list(errors)
        self.closed = True
        self.current_step = None
        self.revision += 1
        self.states[self.finish_id] = {"status": "failed" if errors else "completed", "error": "；".join(errors)}
        if self.devices:
            self._final_outputs(errors)
        try:
            self.publish("会话已结束")
            self._module_value("report_runtime_progress")("finished", "采集会话已结束", 100)
        except Exception:
            if failure is None and not errors:
                raise
        if errors and failure is None:
            raise RuntimeError("安全收尾失败：" + "；".join(errors))

    @classmethod
    def run(cls, params, *, project_root=None):
        ctx, failure = cls(params, project_root=project_root), None
        try:
            ctx.execute([stage.id for stage in ctx.stages if stage.id != cls.finish_id])
            if ctx.quality_error:
                raise ctx.quality_error
            return require_run_directory(ctx.directory).root
        except BaseException as exc:
            failure = exc
            raise
        finally:
            ctx.finish(failure)
