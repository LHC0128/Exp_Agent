"""离线分步分析编排：目录独立覆盖值、内容指纹及过期产物归档。"""
from ...experiments.analysis_steps_helpers import ContainedAnalysisMixin, ContainedSteps
from ...staged_workflow import StagedAnalysis
from ...workflow_state import write_state
from . import analysis_steps as steps
from .analysis_steps import lorentzian_psd, fit_spin_noise_lorentzian
from .run_format import analysis_block_reason
from .stages import ANALYSIS, ANALYSIS_KEYS


class AnalysisWorkflow(ContainedAnalysisMixin, StagedAnalysis):
    stages = ANALYSIS
    steps = ContainedSteps(steps)
    analysis_keys = ANALYSIS_KEYS
    final_id = "B02"
    first_output = "projection_inputs.json"
    output_patterns = ("psd_spectra.npz", "lorentzian_fit.*", "scope_psd_overview.*", "spin_noise_lorentzian_fit.*",
                       "analysis.*", "legacy_psd_spectra.npz", "legacy_projection_noise_psd.*", "legacy_analysis.*",
                       "*.chart.json", "projection_analysis.json")
    refresh_statuses = ("completed", "quality_failed")
    label = "投影噪声分析"
    read_changed_message = "分析输入在读取期间改变，请重新执行 B01"
    compute_changed_message = "分析输入在计算期间改变，请重新执行 B01"
    failure_save_note = "分析诊断保存另失败："

    def stage_result(self, result):
        failed = not result["success"]
        write_state(self.results / "projection_analysis.json", self.steps.plain(result))
        return result, ("quality_failed", str(result.get("fit", {}).get("reason", ""))) if failed else ("completed", "")


analyze = AnalysisWorkflow.analyze
main = AnalysisWorkflow.main


if __name__ == "__main__":
    raise SystemExit(main())
