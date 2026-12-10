"""双斜率网格分析的分阶段编排、内容指纹与独立覆盖值。

配置重读、指纹、产物刷新与阶段循环复用共享骨架；本模块保留阶段动作与目录产物校验。
"""
from __future__ import annotations

import hashlib
import json
import os
from copy import deepcopy
from dataclasses import fields
from pathlib import Path

from ...experiment_runtime import check_cancelled, report_runtime_progress, runtime_run_dir
from ...experiments.response_analysis import ResponseAnalysisWorkflow
from . import analysis_steps
from .analysis_steps import GRID_SPEC, AnalysisQualityError, plain
from .models import MxYRFPowerOptimizationParams
from .stages import ANALYSIS, ANALYSIS_KEYS, invalidate, invalidated_stages, validate_selection

ANALYSIS_VERSION = "mx-y-power-grid-v1"


class AnalysisWorkflow(ResponseAnalysisWorkflow):
    stages = ANALYSIS
    steps = analysis_steps
    analysis_version = ANALYSIS_VERSION
    final_id = "B03"
    analysis_keys = ANALYSIS_KEYS
    validate_finite_before_params = True
    _invalidate = staticmethod(invalidate)
    _invalidated = staticmethod(invalidated_stages)
    _validate_selection = staticmethod(validate_selection)

    def _load_config(self):
        return analysis_steps.load_config(self.run_dir)

    def _base_params(self):
        return MxYRFPowerOptimizationParams.from_external(
            self.config["parameters"], schema_version=self.config.get("schema_version", 1))

    def _block_reason(self):
        # load_config 已按运行目录资格拒绝；此处无需重复判定。
        return ""

    def _build_params(self):
        return MxYRFPowerOptimizationParams.from_external(self.base_params.to_external() | self.options)

    def _validate_model_bounds(self):
        # 离线分析仅复用模型的分析字段范围，不对历史采集重新执行当前硬件预检。
        for item in fields(self.params):
            key = item.metadata.get("external_name", item.name)
            if key not in ANALYSIS_KEYS:
                continue
            value = getattr(self.params, item.name)
            minimum, maximum = item.metadata.get("minimum"), item.metadata.get("maximum")
            if minimum is not None and value < minimum:
                raise ValueError(f"{key} 低于模型下限 {minimum}")
            if maximum is not None and value > maximum:
                raise ValueError(f"{key} 高于模型上限 {maximum}")
        if errors := self.params._analysis_validation_errors():
            raise ValueError("；".join(errors))

    def _classify(self, exc):
        from ...common import WorkflowCancelled
        cancelled = isinstance(exc, (WorkflowCancelled, KeyboardInterrupt))
        return "cancelled" if cancelled else (
            "quality_failed" if isinstance(exc, AnalysisQualityError) else "failed")

    def _load_inputs(self, item):
        return self.steps.load_inputs(self.run_dir)

    def product_files(self, stage):
        files = []
        for name in stage.artifacts:
            path = self.results / name
            if path.is_file():
                files.append(name)
            elif path.is_dir():
                files.extend(p.relative_to(self.results).as_posix() for p in sorted(path.rglob("*")) if p.is_file())
        return files

    def _archive_from(self, item):
        paths = [self.results / name for name in dict.fromkeys(
            name for stage in self._invalidated(self.stages, item) for name in stage.artifacts)
            if (self.results / name).exists()]
        if paths:
            backup = self.results / ("before_" + self._timestamp())
            backup.mkdir()
            for path in paths:
                path.replace(backup / path.name)

    @staticmethod
    def _timestamp():
        from datetime import datetime
        return datetime.now().strftime("%Y%m%d_%H%M%S_%f")

    def _run_stage(self, item):
        if item == "B02":
            self.summary.update(plain(analysis_steps.evaluate(self.run_dir, self.params)))
        elif item == "B03":
            self.summary.update(analysis_steps.write_report(self.run_dir, self.options))

    def _complete_stage(self, item):
        stage = next(stage for stage in self.stages if stage.id == item)
        files = self.product_files(stage)
        required = {"optimization.npz", "optimization.yaml", "optimization.json", "sensitivity_heatmap.png"}             if item == "B02" else set(stage.artifacts)
        if missing := required - set(files):
            raise RuntimeError("分析阶段缺少产物：" + "、".join(sorted(missing)))
        self._record_completed(item, files)

    def _failure_record(self, item, exc):
        stage = next(stage for stage in self.stages if stage.id == item)
        files = self.product_files(stage)
        self.states[item].update(artifacts=files,
            files={name: self._file_signature(self.results / name) for name in files},
            input_fingerprint=deepcopy(self.fingerprint), parameters=dict(self.options),
            parameter_fingerprint=hashlib.sha256(json.dumps(self.options, sort_keys=True).encode()).hexdigest(),
            revision=self.revision)


def analyze(run_dir):
    return AnalysisWorkflow(run_dir).execute([stage.id for stage in ANALYSIS])


def main():
    payload = json.loads(os.environ.get("LAB_TYPED_PARAMETERS", "{}"))
    if payload.get("step_ids"):
        AnalysisWorkflow(runtime_run_dir(), payload.get("analysis_parameters")).execute(payload["step_ids"], payload.get("revision"))
    else:
        analyze(runtime_run_dir())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
