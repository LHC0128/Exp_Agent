"""内容指纹、独立覆盖值与分步分析编排；历史采集快照保持只读。"""
from ...experiment_runtime import check_cancelled, report_runtime_progress
from ...experiments.contained_analysis import ContainedAnalysisWorkflow
from . import analysis_steps as steps
from .stages import ANALYSIS, ANALYSIS_KEYS, invalidate, invalidated_stages, validate_selection


class AnalysisWorkflow(ContainedAnalysisWorkflow):
    stages = ANALYSIS
    steps = steps
    analysis_keys = ANALYSIS_KEYS
    first_output = "scope_noise_inputs.json"
    output_patterns = ["analysis.*","psd_matrix.npz","popt_fit.npz","noise_spectra.npz","noise_spectra.csv","lorentzian_fit_parameters.csv","global_2d_noise_separation.npz","global_2d_noise_spectra.csv","global_2d_analysis.*","fit_example_*.*","main_field_control_axis.*","noise_spectrum_2d.*","noise_spectra_extracted.*","lorentzian_fit_parameters.*","global_2d_noise_spectra.*","global_2d_control_background.*","global_2d_fractional_residual.*","global_2d_accuracy.*","global_2d_fit_examples.*","*.chart.json"]
    persist_message = "主场示波器 分析状态已保存"
    cancel_before_load = True
    _invalidate = staticmethod(invalidate)
    _invalidated = staticmethod(invalidated_stages)
    _validate_selection = staticmethod(validate_selection)

    def _load_inputs(self):
        return self.steps.load_inputs(self.run_dir, self.params)

    def _run_stage(self, item, inputs):
        result = self.steps.evaluate(self.run_dir, self.params)
        if self.steps.fingerprint(self.run_dir) != self.fingerprint:
            raise self.steps.AnalysisQualityError("分析输入在计算期间发生变化，请重新执行 B01")
        failed = not result["success"]
        self.summary.update(result, status="quality_failed" if failed else "completed")
        return ("quality_failed", "") if failed else ("completed", "")


analyze = AnalysisWorkflow.analyze
main = AnalysisWorkflow.main


if __name__ == "__main__":
    raise SystemExit(main())
