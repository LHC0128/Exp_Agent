"""频率响应类离线分析的共享骨架：配置重读、内容指纹、产物刷新与阶段循环。

各实验保留参数模型、阶段动作与产物清单；本模块只统一重复的会话行为，不连接仪器。
运行期注入点按子类所在模块的全局名解析。
"""

from __future__ import annotations

import hashlib
import json
import math
import sys
from copy import deepcopy
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable, ClassVar, Sequence

from ..common import WorkflowCancelled
from ..workflow_stages import initial_states
from ..workflow_state import read_state, write_state
from ..write_access import require_writable_run_directory

if TYPE_CHECKING:
    from types import ModuleType
    from ..workflow_stages import Stage


class ResponseAnalysisWorkflow:
    """内容指纹与逐阶段输入复验的离线分析；子类声明阶段动作与产物校验。"""

    stages: tuple = ()
    analysis_version: str = ""
    final_id: str = "B03"
    analysis_keys: tuple[str, ...] = ()
    reject_analysis_message: str = "本实验没有可调分析覆盖参数"
    load_inputs_each_stage: bool = True
    persist_writes_config: bool = False
    validate_finite_before_params: bool = False
    # 本实验参数模型实例；没有参数模型的实验为 None。具体类型由子类决定。
    base_params: Any
    params: Any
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
    def _load_config(self):
        raise NotImplementedError

    def _block_reason(self) -> str:
        raise NotImplementedError

    def _run_stage(self, item: str) -> None:
        raise NotImplementedError

    # ---- 可选钩子 ----
    def _base_params(self) -> Any:
        """返回运行配置中的参数模型；None 表示本实验没有参数模型。"""
        return None

    def _build_params(self) -> Any:
        """返回叠加分析覆盖值后的参数模型；None 表示本实验没有参数模型。"""
        return None

    def _init_options(self, previous: dict) -> None:
        self.base_params = self._base_params()
        self.options = ({key: self.base_params.to_external()[key] for key in self.analysis_keys}
                        if self.base_params else {})
        self.options.update({key: value for key, value in previous.get("options", {}).items()
                             if key in self.options})

    def _apply_analysis_parameters(self, previous: dict, analysis_parameters) -> None:
        if not analysis_parameters:
            return
        if not self.analysis_keys:
            raise ValueError(self.reject_analysis_message)
        if unknown := analysis_parameters.keys() - set(self.analysis_keys):
            raise ValueError("不支持的分析覆盖参数：" + "、".join(sorted(unknown)))
        if any(self.options[key] != value for key, value in analysis_parameters.items()):
            self._invalidate(self.stages, self.states, "B02")
            self.options.update(analysis_parameters)

    def _check_finite_options(self) -> None:
        if any(isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value)
                for value in self.options.values()):
            raise ValueError("分析覆盖参数必须为有限数值")

    def _validate_options(self) -> None:
        if self.params is not None:
            self._validate_model_bounds()

    def _validate_model_bounds(self) -> None:
        """按参数模型字段边界校验分析覆盖值。"""

    def _input_fingerprint(self) -> dict:
        config = {key: value for key, value in self.config.items()
                  if key not in ("analysis_status", "analysis_error")}
        return dict(config_sha256=hashlib.sha256(json.dumps(config, sort_keys=True,
            ensure_ascii=False, default=str).encode()).hexdigest(), analysis_version=self.analysis_version,
            raw_files={path.relative_to(self.run_dir).as_posix(): self._file_signature(path)
                for path in sorted((self.run_dir / "raw").rglob("*")) if path.is_file()})

    def _file_signature(self, path):
        if not path.is_file():
            return None
        digest = hashlib.sha256()
        with path.open("rb") as stream:
            for block in iter(lambda: stream.read(1024 * 1024), b""):
                digest.update(block)
        return [path.stat().st_size, digest.hexdigest()]

    def _load_inputs(self, item: str):
        return self.steps.load_inputs(self.run_dir, self.config)

    def _reload_config(self) -> None:
        self.config = self._load_config()

    def _classify(self, exc: BaseException) -> str:
        return "cancelled" if isinstance(exc, (WorkflowCancelled, KeyboardInterrupt)) else "failed"

    def _complete_stage(self, item: str) -> None:
        stage = next(stage for stage in self.stages if stage.id == item)
        files = [name for name in stage.artifacts if (self.results / name).is_file()]
        required = set(stage.artifacts)
        if missing := required - set(files):
            raise RuntimeError("分析阶段缺少产物：" + "、".join(sorted(missing)))
        self._record_completed(item, files)

    def _failure_record(self, item: str, exc: BaseException) -> None:
        """失败时记录已产生的诊断产物。"""

    def _record_completed(self, item: str, files: list[str]) -> None:
        self.states[item] = {"status": "completed", "error": "", "artifacts": files,
            "files": {name: self._file_signature(self.results / name) for name in files},
            "input_fingerprint": deepcopy(self.fingerprint), "parameters": dict(self.options),
            "parameter_fingerprint": hashlib.sha256(json.dumps(self.options, sort_keys=True).encode()).hexdigest(),
            "revision": self.revision}
        self.summary["status"] = "completed" if item == self.final_id else "partial"

    # ---- 共用实现 ----
    def _module_value(self, name):
        return getattr(sys.modules[type(self).__module__], name)

    def __init__(self, run_dir, analysis_parameters=None):
        self.run_dir = Path(run_dir).resolve()
        self.results = self.run_dir / "results"
        self.state_path = self.run_dir / "analysis_state.json"
        self.config_path = self.run_dir / "experiment_config.yaml"
        self.config = self._load_config()
        if reason := self._block_reason():
            raise ValueError(reason)
        previous = read_state(self.state_path) or {}
        self._init_options(previous)
        self.states = initial_states(self.stages) | deepcopy(previous.get("steps") or {})
        self.revision = previous.get("revision", 0)
        self.summary = deepcopy(previous.get("summary", {}))
        self.fingerprint = self._input_fingerprint()
        if previous and previous.get("fingerprint") != self.fingerprint:
            self._invalidate(self.stages, self.states, "B01")
            self.revision += 1
        self.refresh_products()
        self._apply_analysis_parameters(previous, analysis_parameters)
        if self.validate_finite_before_params:
            self._check_finite_options()
        self.params = self._build_params()
        if not self.validate_finite_before_params:
            self._check_finite_options()
        self._validate_options()

    def input_fingerprint(self) -> dict:
        """公开输入指纹，供历史界面与验收复用。"""
        return self._input_fingerprint()

    def refresh_products(self) -> None:
        for stage in self.stages:
            record = self.states[stage.id]
            if record["status"] == "running" or (record["status"] == "completed" and any(
                    self._file_signature(self.results / name) != signature
                    for name, signature in record.get("files", {}).items())):
                self._invalidate(self.stages, self.states, stage.id)
                self.revision += 1
                break

    def snapshot(self):
        return dict(run_id=self.run_dir.name, revision=self.revision, options=dict(self.options),
            steps=deepcopy(self.states), fingerprint=deepcopy(self.fingerprint), summary=deepcopy(self.summary))

    def persist(self):
        write_state(self.state_path, self.steps.plain(self.snapshot()))
        if self.persist_writes_config:
            import yaml

            from ..steps.run_directory import write_run_config
            config = yaml.safe_load(self.config_path.read_text(encoding="utf-8"))
            config.update(analysis_status=self.summary.get("status", "not_started"),
                          analysis_error=self.summary.get("error"))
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
        self._reload_config()
        fingerprint = self._input_fingerprint()
        if fingerprint != self.fingerprint:
            self._invalidate(self.stages, self.states, "B01")
            self.fingerprint = fingerprint
            self.revision += 1
        self.refresh_products()
        if expected_revision is not None and expected_revision != self.revision:
            raise ValueError("分析修订已改变，请刷新后重试")
        selected = self._validate_selection(self.stages, self.states, selected)
        self.revision += 1
        for item in selected:
            self._module_value("check_cancelled")()
            self._invalidate(self.stages, self.states, item)
            self.states[item] = {"status": "running", "error": ""}
            self.summary = {"status": "running", "options": dict(self.options)}
            self.persist()
            failure = None
            try:
                # 每次重算先验收当前输入，坏数据不能移动上次完整科学产物。
                self._load_inputs(item)
                self._archive_from(item)
                self._run_stage(item)
                self._complete_stage(item)
            except BaseException as exc:
                failure = exc
                status = self._classify(exc)
                self.states[item] = {"status": status, "error": str(exc)}
                self._failure_record(item, exc)
                self.summary.update(status=status, error=str(exc))
                raise
            finally:
                try:
                    self.persist()
                except Exception:
                    if failure is None:
                        raise
        return self.summary
