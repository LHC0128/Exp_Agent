"""完整与分步分析共用编排、内容指纹和产物归档；采集快照只读。

阶段循环、指纹与归档复用共享骨架；本实验没有可调分析覆盖参数。
"""
from pathlib import Path
import json
import os
from ...experiment_runtime import check_cancelled, report_runtime_progress, runtime_run_dir
from ...experiments.analysis_workflow import OutputsAnalysisWorkflow
from . import analysis_steps as steps, analysis_plotting
from .stages import ANALYSIS, invalidate, invalidated_stages, validate_selection

PLOTS = ("demod3_r_matrix", "calibration", "r_spectra")


class AnalysisWorkflow(OutputsAnalysisWorkflow):
    stages = ANALYSIS
    steps = steps
    persist_message = "Demod3 R 分析状态已保存"
    persist_eta = True
    failure_note = "分析诊断保存亦失败: "
    _invalidate = staticmethod(invalidate)
    _invalidated = staticmethod(invalidated_stages)
    _validate_selection = staticmethod(validate_selection)

    def __init__(self, run_dir, analysis_parameters=None):
        if analysis_parameters:
            raise ValueError("本实验没有分析覆盖参数")
        super().__init__(run_dir)

    def _resolve_options(self, previous, analysis_parameters):
        self.params, self.options = self.base_params, {}

    def _names(self, item):
        names = list(next(stage.artifacts for stage in self.stages if stage.id == item))
        if item == "B03":
            names += [name + ".pdf" for name in PLOTS]
        return names

    def _load_inputs(self, selected):
        # 坏输入先拒绝，不移动仍可浏览的旧科学结果。
        return self.steps.load_data(self.run_dir)

    def _stage_record(self, item):
        return dict(parameters={})

    def _run_stage(self, item, data):
        if item == "B01":
            result = steps.write_inputs(self.run_dir, data)
        elif item == "B02":
            result = steps.evaluate(self.run_dir, data)
        else:
            analysis_plotting.render(self.run_dir, data)
            result = steps.write_report(self.run_dir, data)
        return result, set(next(stage.artifacts for stage in self.stages if stage.id == item))


def analyze(run_dir: Path, *, step_ids=None, analysis_parameters=None, expected_revision=None):
    ctx = AnalysisWorkflow(run_dir, analysis_parameters)
    return ctx.execute([s.id for s in ANALYSIS] if step_ids is None else step_ids, expected_revision)


def main():
    payload = json.loads(os.environ.get("LAB_TYPED_PARAMETERS", "{}"))
    analyze(runtime_run_dir(), step_ids=payload.get("step_ids"), analysis_parameters=payload.get("analysis_parameters"),
        expected_revision=payload.get("revision"))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
