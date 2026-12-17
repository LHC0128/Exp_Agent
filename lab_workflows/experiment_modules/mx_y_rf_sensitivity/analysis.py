"""Mx Y RF 完整/分步分析共用编排；历史采集参数保持只读。

指纹、参数覆盖与阶段循环复用共享骨架；本模块保留阶段动作与既有变体入口。
"""
import hashlib
from dataclasses import fields
from pathlib import Path
import json
import os
from ...experiment_runtime import check_cancelled, report_runtime_progress, runtime_run_dir
from ...experiments.analysis_steps_helpers import FingerprintAnalysisMixin, FingerprintSteps
from ...staged_workflow import StagedAnalysis
from . import analysis_steps, run_format
from .models import MxYRFParams
from .stages import ANALYSIS, ANALYSIS_KEYS
from .analysis_plotting import (_builtin, _load_params, _plot_full_analysis,
    _plot_measured_amplitude_response, analyze_core, analyze as _legacy_analyze)

ANALYSIS_VERSION = "mx-y-r-v2-sqrt-amplitude"


def _file_signature(path):
    if not path.is_file():
        return None
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return [path.stat().st_size, digest.hexdigest()]


def _validate_options(params):
    # 离线分析仅复用模型的分析字段范围，不对历史采集重新执行当前硬件预检。
    for item in fields(params):
        key = item.metadata.get("external_name", item.name)
        if key not in ANALYSIS_KEYS:
            continue
        value = getattr(params, item.name)
        minimum, maximum = item.metadata.get("minimum"), item.metadata.get("maximum")
        if minimum is not None and value < minimum:
            raise ValueError(f"{key} 低于模型下限 {minimum}")
        if maximum is not None and value > maximum:
            raise ValueError(f"{key} 高于模型上限 {maximum}")


class AnalysisWorkflow(FingerprintAnalysisMixin, StagedAnalysis):
    stages = ANALYSIS
    analysis_keys = ANALYSIS_KEYS
    analysis_version = ANALYSIS_VERSION
    final_id = "B03"
    ensure_results_dir = False
    quality_errors = (analysis_steps.AnalysisQualityError,)
    steps = FingerprintSteps(
        analysis_steps,
        load_params=_load_params,
        params_type=MxYRFParams,
        analysis_keys=ANALYSIS_KEYS,
        analysis_version=ANALYSIS_VERSION,
        block_reason=run_format.analysis_block_reason,
        validate_options=_validate_options,
        file_signature=_file_signature,
        flat_raw_files=True,
    )
    label = "Mx Y RF 灵敏度分析"

    def run_step(self, item):
        if item == "B01":
            analysis_steps.load_inputs(self.run_dir, self.config, self.params)
        elif item == "B02":
            return analysis_steps.evaluate(self.run_dir, self.params)
        elif item == "B03":
            return analysis_steps.plain(analysis_steps.report(self.run_dir, self.params, self.config))
        return None


def analyze(run_dir: Path, *, params_type=MxYRFParams,
        ignore_relative_gamma_uncertainty=False, initial_center=None):
    # 既有实验变体保留其参数模型与拟合选项，不套用本实验身份规则。
    if params_type is not MxYRFParams or ignore_relative_gamma_uncertainty or initial_center is not None:
        return _legacy_analyze(run_dir, params_type=params_type,
            ignore_relative_gamma_uncertainty=ignore_relative_gamma_uncertainty, initial_center=initial_center)
    ctx = AnalysisWorkflow(run_dir)
    return ctx.execute([stage.id for stage in ctx.stages])


def main():
    payload = json.loads(os.environ.get("LAB_TYPED_PARAMETERS", "{}"))
    if payload.get("step_ids"):
        AnalysisWorkflow(runtime_run_dir(), payload.get("analysis_parameters")).execute(payload["step_ids"], payload.get("revision"))
    else:
        analyze(runtime_run_dir())


if __name__ == "__main__":
    main()
