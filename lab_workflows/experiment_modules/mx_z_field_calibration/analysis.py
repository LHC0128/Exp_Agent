"""Mx 高主场 Z 频率标定 完整/分步分析共用编排；历史采集参数保持只读。

指纹、参数覆盖与阶段循环复用共享骨架；本模块保留阶段动作、报告字段与分析字段边界。
"""
from dataclasses import fields
from pathlib import Path
import json
import os
from ...experiment_runtime import check_cancelled, report_runtime_progress, runtime_run_dir
from ...experiments.analysis_steps_helpers import FingerprintAnalysisMixin, FingerprintSteps
from ...staged_workflow import StagedAnalysis
from . import analysis_steps, run_format
from .models import MxZFieldCalibrationParams
from .stages import ANALYSIS, ANALYSIS_KEYS
from .analysis_steps import (_builtin, _load_params, _load_scan_index, _discrete_peak_frequency,
    _analyze_curve, analyze_curve, _weighted_linear_fit)
from .analysis_plotting import _plot_frequency_responses, _plot_calibration

ANALYSIS_VERSION = "mx-z-field-v2-sqrt-amplitude"


def _validate_options(params):
    # 只校验分析字段的模型边界，不按当前硬件配置重新预检历史采集参数。
    errors = []
    for item in fields(params):
        name = item.metadata["external_name"]
        if name not in ANALYSIS_KEYS:
            continue
        value = getattr(params, item.name)
        minimum, maximum = item.metadata.get("minimum"), item.metadata.get("maximum")
        if minimum is not None and value < minimum:
            errors.append(f"{name}={value} 低于下限 {minimum}")
        if maximum is not None and value > maximum:
            errors.append(f"{name}={value} 高于上限 {maximum}")
    if errors:
        raise ValueError("；".join(errors))


class AnalysisWorkflow(FingerprintAnalysisMixin, StagedAnalysis):
    stages = ANALYSIS
    analysis_keys = ANALYSIS_KEYS
    analysis_version = ANALYSIS_VERSION
    steps = FingerprintSteps(
        analysis_steps,
        load_params=_load_params,
        params_type=MxZFieldCalibrationParams,
        analysis_keys=ANALYSIS_KEYS,
        analysis_version=ANALYSIS_VERSION,
        block_reason=run_format.analysis_block_reason,
        validate_options=_validate_options,
    )
    label = "Mx 高主场 Z 频率标定分析"

    def run_step(self, item):
        if item == "B01":
            analysis_steps.load_inputs(self.run_dir, self.config, self.params)
        elif item == "B02":
            return analysis_steps.fit_curves(self.run_dir, self.params, self.config)
        elif item == "B03":
            return analysis_steps.evaluate(self.run_dir, self.params, self.config)
        elif item == "B04":
            report = analysis_steps.report(self.run_dir, self.params, self.config)
            return {key: report[key] for key in ("success", "K_Z_Hz_per_V", "f_0V_Hz", "rejection_reasons")}
        return None


def analyze(run_dir: Path):
    ctx = AnalysisWorkflow(run_dir)
    ctx.execute([stage.id for stage in ctx.stages])
    return json.loads((ctx.results / "analysis.json").read_text(encoding="utf-8"))


def analyze_calibration(run_dir, config, linear_r_squared_min, *, frequency_label="Y RF frequency (kHz)"):
    """保留 Bell Bloom 调用的轴标签与旧分析接口，复用相同科学步骤。"""
    run_dir = Path(run_dir).resolve()
    entries = _load_scan_index(run_dir / "raw")
    if not entries:
        raise ValueError("没有已完成的 Z 频率扫描")
    curves = [analyze_curve(run_dir, entry) for entry in entries]
    payload = analysis_steps.evaluate_curves(run_dir, config, curves, linear_r_squared_min)
    return analysis_steps.write_report(run_dir, curves, payload, frequency_label)


def main():
    payload = json.loads(os.environ.get("LAB_TYPED_PARAMETERS", "{}"))
    if payload.get("step_ids"):
        AnalysisWorkflow(runtime_run_dir(), payload.get("analysis_parameters")).execute(payload["step_ids"], payload.get("revision"))
    else:
        analyze(runtime_run_dir())


if __name__ == "__main__":
    main()
