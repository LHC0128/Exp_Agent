"""离线分步分析编排：目录独立覆盖值、内容指纹及过期产物归档。"""
from ...experiment_runtime import check_cancelled, report_runtime_progress
from ...experiments.contained_analysis import ContainedAnalysisWorkflow
from ...workflow_state import write_state
from . import analysis_steps as steps
from .analysis_steps import lorentzian_psd, fit_spin_noise_lorentzian
from .run_format import analysis_block_reason
from .stages import ANALYSIS, ANALYSIS_KEYS, invalidate, invalidated_stages, validate_selection


class AnalysisWorkflow(ContainedAnalysisWorkflow):
    stages = ANALYSIS
    steps = steps
    analysis_keys = ANALYSIS_KEYS
    first_output = "projection_inputs.json"
    output_patterns = ("psd_spectra.npz", "lorentzian_fit.*", "scope_psd_overview.*", "spin_noise_lorentzian_fit.*",
                       "analysis.*", "legacy_psd_spectra.npz", "legacy_projection_noise_psd.*", "legacy_analysis.*",
                       "*.chart.json", "projection_analysis.json")
    override_invalidate_id = "B01"
    refresh_statuses = ("completed", "quality_failed")
    persist_message = "投影噪声分析状态已保存"
    read_changed_message = "分析输入在读取期间改变，请重新执行 B01"
    failure_note = "分析诊断保存另失败："
    _invalidate = staticmethod(invalidate)
    _invalidated = staticmethod(invalidated_stages)
    _validate_selection = staticmethod(validate_selection)

    def _load_inputs(self):
        return self.steps.load_inputs(self.run_dir, self.params)

    def _run_stage(self, item, inputs):
        result = self.steps.evaluate(self.run_dir, self.params)
        if self.steps.fingerprint(self.run_dir) != self.fingerprint:
            raise self.steps.AnalysisQualityError("分析输入在计算期间改变，请重新执行 B01")
        failed = not result["success"]
        self.summary.update(result, status="quality_failed" if failed else "completed")
        write_state(self.results / "projection_analysis.json", self.steps.plain(result))
        return ("quality_failed", str(result.get("fit", {}).get("reason", ""))) if failed else ("completed", "")


analyze = AnalysisWorkflow.analyze
main = AnalysisWorkflow.main


if __name__ == "__main__":
    raise SystemExit(main())
