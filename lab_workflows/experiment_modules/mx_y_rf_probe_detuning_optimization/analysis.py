"""Probe/PZT 独立分步分析编排；复用原网格科学算法，不连接仪器。"""
import json

from ...experiments.analysis_steps_helpers import ContainedAnalysisMixin, ContainedSteps
from ...staged_workflow import StagedAnalysis
from . import analysis_steps as steps
from .stages import ANALYSIS, ANALYSIS_KEYS

# 保留已发布分析契约的导入位置。
GRID_SPEC = steps.GRID_SPEC


class AnalysisWorkflow(ContainedAnalysisMixin, StagedAnalysis):
    stages = ANALYSIS
    steps = ContainedSteps(steps)
    analysis_keys = ANALYSIS_KEYS
    final_id = "B02"
    first_output = "grid_inputs.json"
    output_patterns = ("optimization.*", "*_heatmap.png", "*_heatmap.pdf", "best*full_analysis.png", "best*full_analysis.pdf", "points/**/*")
    plain_summary = False
    label = "Probe/PZT 分析"

    def load_inputs(self):
        return self.steps.load_inputs(self.run_dir)

    def stage_result(self, result):
        summary = json.loads((self.results / "optimization.json").read_text(encoding="utf-8"))
        return summary, ("completed", "")


analyze = AnalysisWorkflow.analyze
main = AnalysisWorkflow.main


if __name__ == "__main__":
    raise SystemExit(main())
