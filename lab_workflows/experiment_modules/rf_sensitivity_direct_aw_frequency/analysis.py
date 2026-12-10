"""完整/分步共用离线分析；显式目录、内容指纹、重算归档和独立诊断状态。"""
from ...analysis.two_stage_analysis import TwoStageAnalysis
from . import run_format, analysis_steps
from .stages import ANALYSIS


class AnalysisWorkflow(TwoStageAnalysis):
    stages = ANALYSIS
    run_format = run_format
    analysis_steps = analysis_steps


analyze = AnalysisWorkflow.analyze
main = AnalysisWorkflow.main

if __name__ == "__main__":
    raise SystemExit(main())
