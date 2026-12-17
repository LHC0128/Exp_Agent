"""完整/分步共用离线分析；显式目录、内容指纹、重算归档和独立诊断状态。"""
from ...experiments.analysis_steps_helpers import RunFormatAnalysisMixin, RunFormatSteps
from ...staged_workflow import StagedAnalysis
from . import run_format, analysis_steps
from .stages import ANALYSIS


class AnalysisWorkflow(RunFormatAnalysisMixin, StagedAnalysis):
    stages = ANALYSIS
    steps = RunFormatSteps(run_format)
    final_id = "B02"
    label = "分析阶段"

    def evaluate(self, run_dir):
        return analysis_steps.evaluate(run_dir)


analyze = AnalysisWorkflow.analyze
main = AnalysisWorkflow.main

if __name__ == "__main__":
    raise SystemExit(main())
