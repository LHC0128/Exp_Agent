"""内容指纹、独立覆盖值与分步分析编排；历史采集快照保持只读。"""
from ...experiments.analysis_steps_helpers import ContainedAnalysisMixin, ContainedSteps
from ...staged_workflow import StagedAnalysis
from . import analysis_steps as steps
from .stages import ANALYSIS, ANALYSIS_KEYS


class AnalysisWorkflow(ContainedAnalysisMixin, StagedAnalysis):
    stages = ANALYSIS
    steps = ContainedSteps(steps)
    analysis_keys = ANALYSIS_KEYS
    final_id = "B02"
    first_output = "scope_noise_inputs.json"
    output_patterns = ("analysis.*","psd_matrix.npz","popt_fit.npz","noise_spectra.npz","noise_spectra.csv","lorentzian_fit_parameters.csv","global_2d_noise_separation.npz","global_2d_noise_spectra.csv","global_2d_analysis.*","fit_example_*.*","main_field_control_axis.*","noise_spectrum_2d.*","noise_spectra_extracted.*","lorentzian_fit_parameters.*","global_2d_noise_spectra.*","global_2d_control_background.*","global_2d_fractional_residual.*","global_2d_accuracy.*","global_2d_fit_examples.*","*.chart.json")
    label = "主场示波器 分析"
    cancel_before_load = True

    def stage_result(self, result):
        return result, ("completed", "") if result["success"] else ("quality_failed", "")


analyze = AnalysisWorkflow.analyze
main = AnalysisWorkflow.main


if __name__ == "__main__":
    raise SystemExit(main())
