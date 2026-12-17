"""完整/分步共用离线分析；显式目录、内容指纹、重算归档和独立诊断状态。"""
from ...experiments.analysis_steps_helpers import RunFormatAnalysisMixin, RunFormatSteps
from ...staged_workflow import StagedAnalysis
from . import run_format, analysis_steps
from .stages import ANALYSIS
from .analysis_steps import T2FitDiagnostics, damped_oscillation, fit_t2, fit_t2_diagnostics


def _evaluate(run_dir):
    analysis_steps.set_plot_style("paper")
    raw, results = analysis_steps._require_run_directory(run_dir)
    return analysis_steps._analyze_power_scan(raw, results) if (raw / "power_scan_waveforms.npz").is_file() else analysis_steps._analyze_single(raw, results)


class AnalysisWorkflow(RunFormatAnalysisMixin, StagedAnalysis):
    stages = ANALYSIS
    steps = RunFormatSteps(run_format)
    final_id = "B02"
    label = "分析阶段"

    def evaluate(self, run_dir):
        return _evaluate(run_dir)


analyze = AnalysisWorkflow.analyze
main = AnalysisWorkflow.main

if __name__ == "__main__":
    raise SystemExit(main())
