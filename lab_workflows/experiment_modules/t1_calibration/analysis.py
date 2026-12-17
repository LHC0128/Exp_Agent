"""完整/分步共用分析、输入及产物指纹、重算归档；不改写历史采集数据。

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
    label = "T1 分析"
    read_changed_message = "分析输入读取期间变化，请重跑 B01"
    compute_changed_message = "分析输入计算期间变化，请重跑 B01"

    def prepare(self, selected):
        self._data = self.steps.load_inputs(self.run_dir, self.params)

    def run_step(self, item):
        extra = set()
        if item == "B01":
            result = steps.write_statistics(self.run_dir, self._data)
        elif item == "B02":
            result = steps.fit(self.run_dir, self.params)
        else:
            extra = set(analysis_plotting.render(self.run_dir))
            result = steps.write_report(self.run_dir)
        self._required_extra = extra
        return result

    def extra_outputs(self, item):
        return set(getattr(self, "_required_extra", ())) if item == "B03" else set()

    def optional_outputs(self, item):
        return set(analysis_plotting.PLOT_FILES) if item == "B03" else set()

    def _names(self, item):
        names = set(next(s.artifacts for s in self.stages if s.id == item)) | set(self.states[item].get("files", {}))
        if item == "B03":
            names.update(analysis_plotting.PLOT_FILES)
        return sorted(names)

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
