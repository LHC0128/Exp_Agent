"""Mx Y RF 频率响应离线分析：完整与分步共用编排。

只读取 run_dir/raw/frequency_response.npz 与实验配置，用统一布洛赫稳态
线形拟合每条幅度曲线，报告弱驱动 HWHM 或强驱动 Rabi 劈裂双峰，并输出
频率响应叠加图与饱和度-幅度平方诊断图。
配置重读、指纹、产物刷新与阶段循环复用共享骨架；本模块保留阶段动作与产物校验。
"""
from __future__ import annotations

import hashlib
import json
import math
import os
from copy import deepcopy
from dataclasses import fields
from pathlib import Path
from typing import Any

from ...experiment_runtime import check_cancelled, report_runtime_progress, runtime_run_dir
from ...experiments.response_analysis import ResponseAnalysisWorkflow
from . import analysis_steps, run_format
from .analysis_steps import AnalysisQualityError, plain
from .models import MxYRFFrequencyResponseParams
from .stages import ANALYSIS, ANALYSIS_KEYS, invalidate, invalidated_stages, validate_selection

ANALYSIS_VERSION = "mx-y-rf-frequency-response-v1"


# 旧绘图与参数加载导出仍可导入，完整和分步分析只编排职责模块。
from .analysis_plotting import _plot_frequency_response, _plot_saturation_scaling
from .analysis_steps import load_params as _load_params


class AnalysisWorkflow(ResponseAnalysisWorkflow):
    stages = ANALYSIS
    steps = analysis_steps
    analysis_version = ANALYSIS_VERSION
    final_id = "B03"
    analysis_keys = ANALYSIS_KEYS
    persist_writes_config = True
    _invalidate = staticmethod(invalidate)
    _invalidated = staticmethod(invalidated_stages)
    _validate_selection = staticmethod(validate_selection)

    def __init__(self, run_dir, analysis_parameters=None, *, params_type=MxYRFFrequencyResponseParams):
        self.params_type = params_type
        super().__init__(run_dir, analysis_parameters)

    def _load_config(self):
        params_type = type(self.base_params) if getattr(self, "base_params", None) else self.params_type
        self.base_params, config = _load_params(self.run_dir, params_type)
        return config

    def _base_params(self):
        return self.base_params

    def _block_reason(self):
        return run_format.analysis_block_reason(self.config)

    def _build_params(self):
        return type(self.base_params).from_external(self.base_params.to_external() | self.options)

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

    def _classify(self, exc):
        from ...common import WorkflowCancelled
        cancelled = isinstance(exc, (WorkflowCancelled, KeyboardInterrupt))
        return "cancelled" if cancelled else (
            "quality_failed" if isinstance(exc, AnalysisQualityError) else "failed")

    def _load_inputs(self, item):
        return self.steps.load_inputs(self.run_dir, self.config, self.params)

    def _run_stage(self, item):
        if item == "B02":
            self.summary.update(analysis_steps.evaluate(self.run_dir, self.config, self.params))
        elif item == "B03":
            self.summary.update(analysis_steps.report(self.run_dir, self.config, self.params))

    def _complete_stage(self, item):
        stage = next(stage for stage in self.stages if stage.id == item)
        files = [name for name in stage.artifacts if (self.results / name).is_file()]
        if missing := set(stage.artifacts) - set(files) - {"s_vs_amplitude.png"}:
            raise RuntimeError("分析阶段缺少产物：" + "、".join(sorted(missing)))
        self._record_completed(item, files)

    def _failure_record(self, item, exc):
        if isinstance(exc, AnalysisQualityError):
            self.summary.update(exc.diagnostics)
            stage = next(stage for stage in self.stages if stage.id == item)
            files = [name for name in stage.artifacts if (self.results / name).is_file()]
            self.states[item].update(artifacts=files,
                files={name: self._file_signature(self.results / name) for name in files},
                input_fingerprint=deepcopy(self.fingerprint), parameters=dict(self.options),
                parameter_fingerprint=hashlib.sha256(json.dumps(self.options, sort_keys=True).encode()).hexdigest(),
                revision=self.revision)


def analyze(
    run_dir: Path,
    *,
    params_type: type[MxYRFFrequencyResponseParams] = MxYRFFrequencyResponseParams,
) -> dict[str, Any]:
    run_dir = Path(run_dir).resolve()
    ctx = AnalysisWorkflow(run_dir, params_type=params_type)
    return ctx.execute([stage.id for stage in ctx.stages])


def main() -> int:
    payload = json.loads(os.environ.get("LAB_TYPED_PARAMETERS", "{}"))
    if payload.get("step_ids"):
        AnalysisWorkflow(runtime_run_dir(), payload.get("analysis_parameters")).execute(payload["step_ids"], payload.get("revision"))
    else:
        result = analyze(runtime_run_dir())
        print(f"Mx Y RF 频率响应分析完成: {result.get('run_dir')}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
