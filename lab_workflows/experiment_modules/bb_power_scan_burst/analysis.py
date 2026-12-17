"""完整/分步离线分析共用编排、内容指纹和后继产物归档。

阶段循环、指纹与归档复用共享骨架；本模块只保留本实验的阶段动作与产物清单。
"""
from ...staged_workflow import StagedAnalysis
from . import analysis_steps as steps, analysis_plotting
from .stages import ANALYSIS, ANALYSIS_KEYS


class AnalysisWorkflow(StagedAnalysis):
    stages = ANALYSIS
    steps = steps
    analysis_keys = ANALYSIS_KEYS
    final_id = "B03"
    label = "BB Burst 功率扫描分析"

    def prepare(self, selected):
        # 缺失、损坏和采样网格不一致先拒绝；不移动仍可查看的旧科学产物。
        self._data = self.steps.load_inputs(self.run_dir, self.params, compute="B01" in selected)

    def run_step(self, item):
        if item == "B01":
            return steps.write_statistics(self.run_dir, self._data)
        if item == "B02":
            return steps.fit(self.run_dir, self.params)
        analysis_plotting.render(self.run_dir)
        return steps.write_report(self.run_dir)

    def _names(self, item):
        return list(next(stage.artifacts for stage in self.stages if stage.id == item))

    def output_order(self, item, names):
        return [name for name in self._names(item) if name in names]

    def validate_outputs(self, selected):
        for stage in self.stages:
            for name in self._names(stage.id):
                self.steps.output_path(self.run_dir, "results/" + name)

    def failure_summary(self, status):
        return None


analyze = AnalysisWorkflow.analyze
main = AnalysisWorkflow.main


if __name__ == "__main__":
    raise SystemExit(main())
