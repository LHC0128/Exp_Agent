"""相位中位数、可选常数对照与报告的完整/分步共用编排。

配置重读、指纹、产物刷新与阶段循环复用共享骨架；本模块保留阶段动作与产物校验。
"""
from __future__ import annotations

import hashlib
import json
import os
from copy import deepcopy
from pathlib import Path

from ...experiment_runtime import check_cancelled, report_runtime_progress, runtime_run_dir
from ...experiments.response_analysis import ResponseAnalysisWorkflow
from . import analysis_steps, run_format
from .analysis_steps import (AnalysisQualityError, plain, _phase_median, _plot_heatmap,
    _plot_comparison, _builtin, _load_config, OPTIMAL_CONTROL_NPZ, CONSTANT_CONTROL_NPZ)
from .stages import ANALYSIS, ANALYSIS_KEYS, invalidate, invalidated_stages, validate_selection

ANALYSIS_VERSION = "mx-y-optimal-control-frequency-v1"
EXPERIMENT_ID = run_format.EXPERIMENT_ID


class AnalysisWorkflow(ResponseAnalysisWorkflow):
    stages = ANALYSIS
    steps = analysis_steps
    analysis_version = ANALYSIS_VERSION
    final_id = "B03"
    _invalidate = staticmethod(invalidate)
    _invalidated = staticmethod(invalidated_stages)
    _validate_selection = staticmethod(validate_selection)

    def _load_config(self):
        return _load_config(self.run_dir)

    def _block_reason(self):
        return run_format.analysis_block_reason(self.config)

    def _classify(self, exc):
        from ...common import WorkflowCancelled
        cancelled = isinstance(exc, (WorkflowCancelled, KeyboardInterrupt))
        return "cancelled" if cancelled else (
            "quality_failed" if isinstance(exc, AnalysisQualityError) else "failed")

    def _run_stage(self, item):
        if item == "B02":
            self.summary.update(analysis_steps.evaluate(self.run_dir, self.config))
        elif item == "B03":
            self.summary.update(analysis_steps.report(self.run_dir))

    def _complete_stage(self, item):
        stage = next(stage for stage in self.stages if stage.id == item)
        files = [name for name in stage.artifacts if (self.results / name).is_file()]
        optional = {"rf_frequency_response_comparison.png", "rf_frequency_response_comparison.pdf"}             if not self.config.get("comparison", {}).get("enabled") else set()
        if missing := set(stage.artifacts) - set(files) - optional:
            raise RuntimeError("分析阶段缺少产物：" + "、".join(sorted(missing)))
        self._record_completed(item, files)

    def _failure_record(self, item, exc):
        stage = next(stage for stage in self.stages if stage.id == item)
        files = [name for name in stage.artifacts if (self.results / name).is_file()]
        self.states[item].update(artifacts=files,
            files={name: self._file_signature(self.results / name) for name in files},
            input_fingerprint=deepcopy(self.fingerprint), parameters={},
            parameter_fingerprint=hashlib.sha256(b"{}").hexdigest(), revision=self.revision)


def analyze(run_dir):
    ctx = AnalysisWorkflow(run_dir)
    return ctx.execute([stage.id for stage in ctx.stages])


def main() -> int:
    payload = json.loads(os.environ.get("LAB_TYPED_PARAMETERS", "{}"))
    if payload.get("step_ids"):
        AnalysisWorkflow(runtime_run_dir(), payload.get("analysis_parameters")).execute(payload["step_ids"], payload.get("revision"))
    else:
        result = analyze(runtime_run_dir())
        print(f"Mx Y 最优控制 RF 频率响应分析完成: {result.get('run_dir')}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
