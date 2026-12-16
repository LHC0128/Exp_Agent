"""路径受限型分步分析的共享骨架：参数覆盖、内容指纹、产物失效与阶段循环。

各实验保留阶段动作、产物清单和实验特有校验；本模块只统一重复的会话行为，
不连接仪器。运行期注入点按子类所在模块的全局名解析。
"""
from __future__ import annotations

import sys
from copy import deepcopy
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING, Callable, ClassVar, Sequence

from ..common import WorkflowCancelled, add_exception_note
from ..experiment_runtime import runtime_run_dir
from ..workflow_stages import initial_states
from ..workflow_state import read_state, write_state
from ..write_access import require_writable_run_directory

if TYPE_CHECKING:
    from types import ModuleType
    from ..workflow_stages import Stage


class ContainedAnalysisWorkflow:
    """结果目录经 contained 约束的离线分析；子类声明阶段动作与产物模式。"""

    stages: tuple = ()
    analysis_keys: tuple[str, ...] = ()
    first_id: str = "B01"
    override_invalidate_id: str = "B02"
    first_output: str = "inputs.json"
    output_patterns: tuple[str, ...] = ()
    refresh_statuses: tuple[str, ...] = ("completed",)
    plain_summary: bool = True
    cancel_before_load: bool = False
    persist_message: str = "分析状态已保存"
    read_changed_message: str = "分析输入在读取期间发生变化，请重新执行 B01"
    failure_note: str = "分析诊断保存另失败: "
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
    def _load_inputs(self):
        raise NotImplementedError

    def _run_stage(self, item: str, inputs) -> tuple[str, str]:
        """执行计算节点，更新摘要并返回 (状态, 错误)。"""
        raise NotImplementedError

    # ---- 共用实现 ----
    def _module_value(self, name):
        return getattr(sys.modules[type(self).__module__], name)

    def __init__(self, run_dir, analysis_parameters=None):
        self.run_dir = Path(run_dir).resolve()
        self.results = self.steps.contained(self.run_dir / "results", self.run_dir)
        self.state_path = self.steps.contained(self.run_dir / "analysis_state.json", self.run_dir)
        self.config, self.base_params = self.steps.load_config(self.run_dir)
        previous = read_state(self.state_path) or {}
        self.options = {key: self.base_params.to_external()[key] for key in self.analysis_keys} if self.base_params else {}
        self.options.update({key: value for key, value in previous.get("options", {}).items() if key in self.options})
        resolved = self.options | (analysis_parameters or {})
        self.params = self.steps.resolve_options(self.base_params, resolved)
        self.states = initial_states(self.stages) | deepcopy(previous.get("steps", {}))
        self.revision = previous.get("revision", 0)
        self.summary = deepcopy(previous.get("summary", {}))
        self.fingerprint = previous.get("fingerprint") or self.steps.fingerprint(self.run_dir)
        self._refresh()
        if resolved != self.options:
            self._invalidate(self.stages, self.states, self.override_invalidate_id)
        self.options = resolved

    def _signature(self, name):
        return self.steps.signature(self.steps.contained(self.results / name, self.run_dir))

    def _refresh(self):
        current = self.steps.fingerprint(self.run_dir)
        if current != self.fingerprint:
            self.fingerprint = current
            self._invalidate(self.stages, self.states, self.first_id)
            self.revision += 1
        for stage in self.stages:
            record = self.states[stage.id]
            files = record.get("files", {})
            if record["status"] == "running" or (record["status"] in self.refresh_statuses and (
                    not set(stage.artifacts).issubset(files) or any(self._signature(name) != value for name, value in files.items()))):
                self._invalidate(self.stages, self.states, stage.id)
                self.revision += 1
                break
        if any(record["status"] == "stale" for record in self.states.values()):
            self.summary.update(status="stale")
        elif not self.summary:
            self.summary.update(status="not_started")

    def snapshot(self):
        return dict(run_id=self.run_dir.name, revision=self.revision, options=dict(self.options),
            steps=deepcopy(self.states), fingerprint=deepcopy(self.fingerprint),
            summary=self.steps.plain(deepcopy(self.summary)) if self.plain_summary else deepcopy(self.summary))

    def persist(self):
        write_state(self.state_path, self.snapshot())
        self._module_value("report_runtime_progress")("analysis", self.persist_message, data={"analysis_workflow": self.snapshot()})

    def _outputs(self, item):
        if item == self.first_id:
            return [self.results / self.first_output]
        return sorted({path for pattern in self.output_patterns for path in self.results.glob(pattern) if path.is_file()})

    def _archive(self, item):
        files = sorted({path for stage in self._invalidated(self.stages, item)
            for path in self._outputs(stage.id) if path.is_file()})
        if not files:
            return
        for path in files:
            self.steps.contained(path, self.run_dir)
        backup = self.results / ("before_" + datetime.now().strftime("%Y%m%d_%H%M%S_%f"))
        backup.mkdir()
        for path in files:
            target = backup / path.relative_to(self.results)
            target.parent.mkdir(parents=True, exist_ok=True)
            path.replace(target)
        self.summary["backup_directory"] = backup.name

    def execute(self, selected, expected_revision=None):
        require_writable_run_directory(self.run_dir)
        self._refresh()
        if expected_revision is not None and self.revision != expected_revision:
            raise ValueError("分析修订已改变，请刷新后重试")
        selected = self._validate_selection(self.stages, self.states, selected)
        item = self.first_id
        self.revision += 1
        try:
            if self.cancel_before_load:
                self._module_value("check_cancelled")()
            # 在归档旧产物前完成全部结构验证，坏文件不会先破坏可查看的结果。
            inputs = self._load_inputs()
            if self.steps.fingerprint(self.run_dir) != self.fingerprint:
                raise self.steps.AnalysisQualityError(self.read_changed_message)
            self.results.mkdir(exist_ok=True)
            for item in selected:
                self._module_value("check_cancelled")()
                self._archive(item)
                self._invalidate(self.stages, self.states, item)
                self.states[item] = dict(status="running", error="")
                self.summary.update(status="running")
                self.summary.pop("error", None)
                self.persist()
                if item == self.first_id:
                    write_state(self.results / self.first_output, inputs | {"fingerprint": self.fingerprint})
                    self.summary.update(inputs, status="partial")
                    status, error = "completed", ""
                else:
                    status, error = self._run_stage(item, inputs)
                artifacts = [path.relative_to(self.results).as_posix() for path in self._outputs(item) if path.is_file()]
                stage = next(stage for stage in self.stages if stage.id == item)
                if not set(stage.artifacts).issubset(artifacts):
                    raise RuntimeError(f"{item} 缺少必需分析产物")
                self.states[item] = dict(status=status, error=error, artifacts=artifacts,
                    files={name: self._signature(name) for name in artifacts},
                    parameters=dict(self.options), revision=self.revision, input_fingerprint=deepcopy(self.fingerprint))
                self.persist()
        except BaseException as exc:
            status = "cancelled" if isinstance(exc, (WorkflowCancelled, KeyboardInterrupt)) else (
                "quality_failed" if isinstance(exc, (self.steps.AnalysisQualityError, ValueError)) else "failed")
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
        import json
        import os

        payload = json.loads(os.environ.get("LAB_TYPED_PARAMETERS", "{}"))
        cls.analyze(runtime_run_dir(), step_ids=payload.get("step_ids"),
                    analysis_parameters=payload.get("analysis_parameters"), expected_revision=payload.get("revision"))
        return 0
