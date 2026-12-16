"""内容指纹型离线分析的共享骨架：参数覆盖、输入指纹、产物失效与阶段循环。

各实验保留参数模型、阶段动作、报告字段和实验特有校验；本模块只统一重复的会话行为，
不连接仪器。运行期注入点按子类所在模块的全局名解析。
"""

from __future__ import annotations

import hashlib
import json
import math
import sys
from copy import deepcopy
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING, Callable, ClassVar, Sequence

import yaml

from ..common import WorkflowCancelled
from ..steps.run_directory import write_run_config
from ..workflow_stages import initial_states
from ..workflow_state import read_state, write_state
from ..write_access import require_writable_run_directory

if TYPE_CHECKING:
    from types import ModuleType
    from ..workflow_stages import Stage


class FingerprintAnalysisWorkflow:
    """指纹覆盖配置与 raw 文件；阶段产物签名漂移即失效。"""

    stages: tuple = ()
    analysis_keys: tuple[str, ...] = ()
    analysis_version: str = ""
    final_id: str = "B04"
    override_invalidate_id: str = "B03"
    ensure_results_dir: bool = True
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
    def _load_params(self):
        raise NotImplementedError

    def _block_reason(self) -> str:
        raise NotImplementedError

    def _make_params(self):
        raise NotImplementedError

    def _run_stage(self, item: str) -> None:
        raise NotImplementedError

    # ---- 可选钩子 ----
    def _file_signature(self, path):
        if not path.is_file():
            return None
        return [path.stat().st_size, path.stat().st_mtime_ns]

    def _input_fingerprint(self) -> dict:
        config = {key: value for key, value in self.config.items()
                  if key not in ("analysis_status", "analysis_error")}
        return dict(config_sha256=hashlib.sha256(json.dumps(config, sort_keys=True,
            ensure_ascii=False).encode()).hexdigest(), analysis_version=self.analysis_version,
            raw_files={path.relative_to(self.run_dir).as_posix(): self._file_signature(path)
                for path in sorted((self.run_dir / "raw").rglob("*")) if path.is_file()})

    def _validate_options(self) -> None:
        """按模型边界校验分析字段；默认只要求有限数值。"""

    def _post_init(self, previous: dict) -> None:
        """读取历史状态后补充实验特有属性。"""

    def _snapshot_extra(self) -> dict:
        return {}

    def _classify(self, exc: BaseException) -> str:
        return "cancelled" if isinstance(exc, (WorkflowCancelled, KeyboardInterrupt)) else "failed"

    def _complete_stage(self, item: str) -> None:
        stage = next(stage for stage in self.stages if stage.id == item)
        files = [name for name in stage.artifacts if (self.results / name).is_file()]
        self.states[item] = {"status": "completed", "error": "", "artifacts": files,
            "files": {name: self._file_signature(self.results / name) for name in files}}
        self.summary["status"] = "completed" if item == self.final_id else "partial"

    # ---- 共用实现 ----
    def _module_value(self, name):
        return getattr(sys.modules[type(self).__module__], name)

    def __init__(self, run_dir, analysis_parameters=None):
        self.run_dir = Path(run_dir).resolve()
        self.results = self.run_dir / "results"
        self.state_path = self.run_dir / "analysis_state.json"
        self.config_path = self.run_dir / "experiment_config.yaml"
        self.base_params, self.config = self._load_params()
        if reason := self._block_reason():
            raise ValueError(reason)
        previous = read_state(self.state_path) or {}
        self.options = {key: self.base_params.to_external()[key] for key in self.analysis_keys}
        self.options.update({key: value for key, value in previous.get("options", {}).items()
                             if key in self.analysis_keys})
        self.states = deepcopy(previous.get("steps") or initial_states(self.stages))
        self.revision = previous.get("revision", 0)
        self.summary = deepcopy(previous.get("summary", {}))
        self.fingerprint = self._input_fingerprint()
        if previous and previous.get("fingerprint") != self.fingerprint:
            self._invalidate(self.stages, self.states, "B01")
            self.revision += 1
        for stage in self.stages:
            record = self.states[stage.id]
            if record["status"] == "running" or (record["status"] == "completed" and any(
                    self._file_signature(self.results / name) != signature
                    for name, signature in record.get("files", {}).items())):
                self._invalidate(self.stages, self.states, stage.id)
                self.revision += 1
                break
        if analysis_parameters:
            if unknown := analysis_parameters.keys() - set(self.analysis_keys):
                raise ValueError("不支持的分析覆盖参数：" + "、".join(sorted(unknown)))
            if any(self.options[key] != value for key, value in analysis_parameters.items()):
                self._invalidate(self.stages, self.states, self.override_invalidate_id)
                self.options.update(analysis_parameters)
        self.params = self._make_params()
        if any(isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value)
                for value in self.options.values()):
            raise ValueError("分析覆盖参数必须为有限数值")
        self._validate_options()
        self._post_init(previous)

    def snapshot(self):
        return dict(run_id=self.run_dir.name, revision=self.revision, options=dict(self.options),
            steps=deepcopy(self.states), fingerprint=deepcopy(self.fingerprint),
            summary=deepcopy(self.summary), **self._snapshot_extra())

    def persist(self):
        write_state(self.state_path, self.steps.plain(self.snapshot()))
        # 只更新分析状态，不把历史目录的分析覆盖值写入采集快照。
        config = yaml.safe_load(self.config_path.read_text(encoding="utf-8"))
        config.update(analysis_status=self.summary.get("status", "not_started"), analysis_error=self.summary.get("error"))
        write_run_config(self.config_path, config)
        self._module_value("report_runtime_progress")(
            "analysis", "离线分析状态已保存", data={"analysis_workflow": self.steps.plain(self.snapshot())})

    def _archive_from(self, item):
        names = {name for stage in self._invalidated(self.stages, item) for name in stage.artifacts}
        files = [self.results / name for name in names if (self.results / name).is_file()]
        if files:
            backup = self.results / ("before_" + datetime.now().strftime("%Y%m%d_%H%M%S_%f"))
            backup.mkdir()
            for path in files:
                path.replace(backup / path.name)

    def execute(self, selected, expected_revision=None):
        require_writable_run_directory(self.run_dir)
        if expected_revision is not None and expected_revision != self.revision:
            raise ValueError("分析修订已改变，请刷新后重试")
        selected = self._validate_selection(self.stages, self.states, selected)
        if self.ensure_results_dir:
            self.results.mkdir(parents=True, exist_ok=True)
        self.revision += 1
        for item in selected:
            self._module_value("check_cancelled")()
            self._invalidate(self.stages, self.states, item)
            self._archive_from(item)
            self.states[item] = {"status": "running", "error": ""}
            self.summary = {"status": "running", "options": dict(self.options)}
            self.persist()
            failure = None
            try:
                self._run_stage(item)
                self._complete_stage(item)
            except BaseException as exc:
                failure = exc
                status = self._classify(exc)
                self.states[item] = {"status": status, "error": str(exc)}
                self.summary.update(status=status, error=str(exc))
                raise
            finally:
                try:
                    self.persist()
                except Exception:
                    if failure is None:
                        raise
        return self.summary
