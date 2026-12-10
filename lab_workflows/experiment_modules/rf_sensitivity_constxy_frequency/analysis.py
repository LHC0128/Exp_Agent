"""完整与分阶段离线分析；采集配置只读，按内容指纹使产物失效。

阶段循环、指纹与归档复用共享骨架；本模块只保留本实验的阶段动作与产物清单。
"""
from pathlib import Path
import json
import os
from ...experiment_runtime import check_cancelled, report_runtime_progress, runtime_run_dir
from ...experiments.analysis_workflow import OutputsAnalysisWorkflow
from . import analysis_steps as steps, analysis_plotting, run_format
from .stages import (ANALYSIS, ANALYSIS_KEYS, INTERACTIVE_PLOTS, PLOTS, invalidate,
                     invalidated_stages, validate_selection)


class AnalysisWorkflow(OutputsAnalysisWorkflow):
    stages = ANALYSIS
    steps = steps
    analysis_keys = ANALYSIS_KEYS
    persist_message = "ConstXY 扫频分析状态已保存"
    read_changed_message = "读取期间输入发生变化，请重新执行 B01"
    compute_changed_message = "计算期间输入发生变化，请重新执行 B01"
    failure_note = "分析诊断保存失败："
    _invalidate = staticmethod(invalidate)
    _invalidated = staticmethod(invalidated_stages)
    _validate_selection = staticmethod(validate_selection)

    def _names(self, item):
        names = list(next(stage.artifacts for stage in self.stages if stage.id == item))
        if item == "B03":
            names += [name+suffix for name in PLOTS for suffix in (".png", ".pdf")]
            names += [name + run_format.CHART_SUFFIX for name in INTERACTIVE_PLOTS]
        return names

    def _load_inputs(self, selected):
        return self.steps.load_inputs(self.run_dir)

    def _run_stage(self, item, data):
        points = data
        if item == "B01":
            result = steps.write_responses(self.run_dir, points, self.params)
        elif item == "B02":
            result = steps.write_fits(self.run_dir, self.config, self.params, points)
        else:
            responses = steps.read_product(self.results / "responses.json")
            fits = steps.read_product(self.results / "fit_data.json")
            analysis_plotting.render(responses, fits, self.config, self.params, points, self.results)
            names = [name for name in self._names(item) if name != "plot_manifest.json" and (self.results / name).is_file()]
            steps.write_product(self.results / "plot_manifest.json", dict(artifacts=names))
            result = dict(plot_count=len(names))
        return result, set(next(stage.artifacts for stage in self.stages if stage.id == item))


def analyze(run_dir: Path, *, step_ids=None, analysis_parameters=None, expected_revision=None):
    return AnalysisWorkflow(run_dir, analysis_parameters).execute(
        [stage.id for stage in ANALYSIS] if step_ids is None else step_ids, expected_revision)


def main():
    payload = json.loads(os.environ.get("LAB_TYPED_PARAMETERS", "{}"))
    analyze(runtime_run_dir(), step_ids=payload.get("step_ids"), analysis_parameters=payload.get("analysis_parameters"), expected_revision=payload.get("revision"))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
