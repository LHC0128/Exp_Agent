"""Probe/PZT 独立分步分析编排；复用原网格科学算法，不连接仪器。"""
import json

from ...experiment_runtime import check_cancelled, report_runtime_progress
from ...experiments.contained_analysis import ContainedAnalysisWorkflow
from . import analysis_steps as steps
from .stages import ANALYSIS, ANALYSIS_KEYS, invalidate, invalidated_stages, validate_selection

# 保留已发布分析契约的导入位置。
GRID_SPEC = steps.GRID_SPEC


class AnalysisWorkflow(ContainedAnalysisWorkflow):
    stages = ANALYSIS
    steps = steps
    analysis_keys = ANALYSIS_KEYS
    first_output = "grid_inputs.json"
    output_patterns = ("optimization.*", "*_heatmap.png", "*_heatmap.pdf", "best*full_analysis.png", "best*full_analysis.pdf", "points/**/*")
    plain_summary = False
    persist_message = "Probe/PZT 分析状态已保存"
    _invalidate = staticmethod(invalidate)
    _invalidated = staticmethod(invalidated_stages)
    _validate_selection = staticmethod(validate_selection)

    def _load_inputs(self):
        return self.steps.load_inputs(self.run_dir)

    def _run_stage(self, item, inputs):
        self.steps.evaluate(self.run_dir, self.params)
        if self.steps.fingerprint(self.run_dir) != self.fingerprint:
            raise self.steps.AnalysisQualityError("分析输入在计算期间发生变化，请重新执行 B01")
        self.summary.update(json.loads((self.results / "optimization.json").read_text(encoding="utf-8")), status="completed")
        return "completed", ""


analyze = AnalysisWorkflow.analyze
main = AnalysisWorkflow.main


if __name__ == "__main__":
    raise SystemExit(main())
