"""完整/分步离线分析共用编排、内容指纹和后继产物归档。

阶段循环、指纹与归档复用共享骨架；本模块只保留本实验的阶段动作与产物清单。
"""
from ...experiment_runtime import check_cancelled, report_runtime_progress
from ...experiments.analysis_workflow import OutputsAnalysisWorkflow
from . import analysis_steps as steps, analysis_plotting
from .stages import ANALYSIS, ANALYSIS_KEYS, invalidate, invalidated_stages, validate_selection


class AnalysisWorkflow(OutputsAnalysisWorkflow):
    stages = ANALYSIS
    steps = steps
    analysis_keys = ANALYSIS_KEYS
    persist_message = "BB Burst 功率扫描分析状态已保存"
    _invalidate = staticmethod(invalidate)
    _invalidated = staticmethod(invalidated_stages)
    _validate_selection = staticmethod(validate_selection)

    def _load_inputs(self, selected):
        # 缺失、损坏和采样网格不一致先拒绝；不移动仍可查看的旧科学产物。
        return self.steps.load_inputs(self.run_dir, self.params, compute="B01" in selected)

    def _run_stage(self, item, data):
        if item == "B01":
            result = steps.write_statistics(self.run_dir, data)
        elif item == "B02":
            result = steps.fit(self.run_dir, self.params)
        else:
            analysis_plotting.render(self.run_dir)
            result = steps.write_report(self.run_dir)
        return result, set(next(stage.artifacts for stage in self.stages if stage.id == item))


analyze = AnalysisWorkflow.analyze
main = AnalysisWorkflow.main


if __name__ == "__main__":
    raise SystemExit(main())
