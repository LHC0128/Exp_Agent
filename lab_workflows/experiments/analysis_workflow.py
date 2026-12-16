"""多阶段离线分析的共享骨架：状态恢复、内容指纹、产物归档与阶段循环。

各实验保留阶段动作、产物清单和实验特有校验；本模块只统一各分析模块重复的会话行为，
不连接仪器。运行期注入点（取消检查、进度上报）按子类所在模块的全局名解析。
"""

from __future__ import annotations

import hashlib
import json
import os
import sys
from copy import deepcopy
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable, ClassVar, Sequence

from ..common import WorkflowCancelled, add_exception_note
from ..experiment_runtime import runtime_run_dir
from ..workflow_stages import initial_states
from ..workflow_state import read_state, write_state
from ..write_access import require_writable_run_directory

if TYPE_CHECKING:
    from types import ModuleType
    from ..workflow_stages import Stage


class OutputsAnalysisWorkflow:
    """按阶段产物记录进度的离线分析；子类声明阶段清单与阶段动作。"""

    stages: tuple = ()
    analysis_keys: tuple[str, ...] = ()
    first_id: str = "B01"
    final_id: str = "B03"
    persist_message: str = "离线分析状态已保存"
    persist_eta: bool = False
    read_changed_message: str = "分析输入读取期间发生变化，请重新执行 B01"
    compute_changed_message: str = "分析输入计算期间发生变化，请重新执行 B01"
    failure_note: str = "分析诊断保存亦失败："
    if TYPE_CHECKING:
        # 子类以 staticmethod 绑定本实验清单的规则（见 workflow_stages.bind_rules）；基类不提供默认实现。
        _invalidate: ClassVar[Callable[..., None]]
        _invalidated: ClassVar[Callable[..., Sequence[Stage]]]
        _validate_selection: ClassVar[Callable[..., list[str]]]
        # 子类赋值为本实验的分析步骤模块。
        steps: ClassVar[ModuleType]
    else:
        _invalidate = None
        _invalidated = None
        _validate_selection = None
        steps = None

    # ---- 子类实现 ----
    def _run_stage(self, item: str, data) -> tuple[dict, set[str]]:
        """执行一个阶段，返回摘要更新与必需产物文件名。"""
        raise NotImplementedError

    # ---- 可选钩子 ----
    def _load_inputs(self, selected: list[str]):
        return self.steps.load_inputs(self.run_dir, self.params)

    def _resolve_options(self, previous: dict, analysis_parameters) -> None:
        self.options = {key: self.base_params.to_external()[key] for key in self.analysis_keys}
        self.options.update({key: value for key, value in previous.get("options", {}).items()
                             if key in self.analysis_keys})
        before = dict(self.options)
        self.params = self.steps.resolve_options(self.base_params, self.options | (analysis_parameters or {}))
        self.options = {key: self.params.to_external()[key] for key in self.analysis_keys}
        for stage in self.stages:
            if any(self.options[key] != before[key] for key in stage.parameters):
                self._invalidate(self.stages, self.states, stage.id)

    def _names(self, item: str) -> list[str]:
        return list(next(stage.artifacts for stage in self.stages if stage.id == item))

    def _stage_record(self, item: str) -> dict:
        parameters = {key: self.options[key] for key in next(
            stage.parameters for stage in self.stages if stage.id == item)}
        return dict(parameters=parameters,
                    parameter_fingerprint=hashlib.sha256(json.dumps(parameters, sort_keys=True).encode()).hexdigest())

    def _persist_data(self) -> dict:
        data: dict[str, Any] = {"analysis_workflow": self.snapshot()}
        if self.persist_eta:
            data["estimated_remaining_seconds"] = None
        return data

    # ---- 共用实现 ----
    def _module_value(self, name):
        return getattr(sys.modules[type(self).__module__], name)

    def __init__(self, run_dir, analysis_parameters=None):
        self.run_dir = Path(run_dir).resolve()
        self.results = self.steps.output_path(self.run_dir, "results")
        self.state_path = self.steps.output_path(self.run_dir, "analysis_state.json")
        self.config, self.base_params = self.steps.load_config(self.run_dir)
        previous = read_state(self.state_path) or {}
        self.states = initial_states(self.stages) | deepcopy(previous.get("steps", {}))
        self.revision = previous.get("revision", 0)
        self.summary = deepcopy(previous.get("summary", {}))
        self.fingerprint = previous.get("fingerprint") or self.steps.fingerprint(self.run_dir)
        self._resolve_options(previous, analysis_parameters)
        self._refresh()

    def _signature(self, name):
        return self.steps.signature(self.steps.output_path(self.run_dir, "results/" + name))

    def _refresh(self):
        current = self.steps.fingerprint(self.run_dir)
        if current != self.fingerprint:
            self.fingerprint = current
            self._invalidate(self.stages, self.states, self.first_id)
            self.revision += 1
        for stage in self.stages:
            record = self.states[stage.id]
            names = record.get("files", {})
            if record["status"] == "running" or (record["status"] == "completed" and (
                    not set(stage.artifacts).issubset(names) or any(self._signature(n) != sig for n, sig in names.items()))):
                self._invalidate(self.stages, self.states, stage.id)
                self.revision += 1
                break
        if any(record["status"] == "stale" for record in self.states.values()):
            self.summary.update(status="stale")
        elif not self.summary:
            self.summary.update(status="not_started")

    def snapshot(self):
        return dict(run_id=self.run_dir.name, revision=self.revision, options=dict(self.options),
            steps=deepcopy(self.states), fingerprint=deepcopy(self.fingerprint), summary=deepcopy(self.summary))

    def persist(self):
        write_state(self.state_path, self.snapshot())
        self._module_value("report_runtime_progress")("analysis", self.persist_message,
                                                      data=self._persist_data())

    def _outputs(self, item):
        return [self.steps.output_path(self.run_dir, "results/" + name) for name in self._names(item)
                if self.steps.output_path(self.run_dir, "results/" + name).is_file()]

    def _artifacts(self, item):
        return [path.name for path in self._outputs(item)]

    def _archive(self, item):
        paths = sorted({path for stage in self._invalidated(self.stages, item) for path in self._outputs(stage.id)})
        if paths:
            backup = self.results / ("before_" + datetime.now().strftime("%Y%m%d_%H%M%S_%f"))
            backup.mkdir()
            for path in paths:
                path.replace(backup / path.name)
            self.summary["backup_directory"] = backup.name

    def execute(self, selected, expected_revision=None):
        require_writable_run_directory(self.run_dir)
        self._refresh()
        if expected_revision is not None and expected_revision != self.revision:
            raise ValueError("分析修订已改变，请刷新后重试")
        selected = self._validate_selection(self.stages, self.states, selected)
        self.revision += 1
        item = selected[0]
        try:
            data = self._load_inputs(selected)
            if self.steps.fingerprint(self.run_dir) != self.fingerprint:
                raise ValueError(self.read_changed_message)
            self.results.mkdir(exist_ok=True)
            for stage in self.stages:
                for name in self._names(stage.id):
                    self.steps.output_path(self.run_dir, "results/" + name)
            for item in selected:
                self._module_value("check_cancelled")()
                self._archive(item)
                self._invalidate(self.stages, self.states, item)
                self.states[item] = dict(status="running", error="")
                self.summary.update(status="running")
                self.summary.pop("error", None)
                self.persist()
                result, required = self._run_stage(item, data)
                if self.steps.fingerprint(self.run_dir) != self.fingerprint:
                    raise ValueError(self.compute_changed_message)
                artifacts = self._artifacts(item)
                if not required.issubset(artifacts):
                    raise RuntimeError(f"{item} 缺少必需分析产物")
                self.states[item] = dict(status="completed", error="", artifacts=artifacts,
                    files={name: self._signature(name) for name in artifacts},
                    revision=self.revision, input_fingerprint=deepcopy(self.fingerprint),
                    **self._stage_record(item))
                self.summary.update(result, status="completed" if item == self.final_id else "partial")
                self.persist()
        except BaseException as exc:
            status = "cancelled" if isinstance(exc, (WorkflowCancelled, KeyboardInterrupt)) else (
                "quality_failed" if isinstance(exc, ValueError) else "failed")
            self._invalidate(self.stages, self.states, item)
            self.states[item] = dict(status=status, error=str(exc))
            self.summary.update(status=status, error=str(exc))
            try:
                self.persist()
            except Exception as save_error:
                add_exception_note(exc, f"{self.failure_note}{save_error}")
            raise
        return deepcopy(self.summary)

    @classmethod
    def analyze(cls, run_dir: Path, *, step_ids=None, analysis_parameters=None, expected_revision=None):
        return cls(run_dir, analysis_parameters).execute(
            [stage.id for stage in cls.stages] if step_ids is None else step_ids, expected_revision)

    @classmethod
    def main(cls):
        payload = json.loads(os.environ.get("LAB_TYPED_PARAMETERS", "{}"))
        cls.analyze(runtime_run_dir(), step_ids=payload.get("step_ids"),
                    analysis_parameters=payload.get("analysis_parameters"), expected_revision=payload.get("revision"))
        return 0
