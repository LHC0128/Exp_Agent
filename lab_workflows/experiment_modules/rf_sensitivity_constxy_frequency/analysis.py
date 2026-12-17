"""完整与分阶段离线分析；采集配置只读，按内容指纹使产物失效。

阶段循环、指纹与归档复用共享骨架；本模块只保留本实验的阶段动作与产物清单。
"""
from ...staged_workflow import StagedAnalysis
from . import analysis_steps as steps, analysis_plotting, run_format
from .stages import ANALYSIS, ANALYSIS_KEYS, INTERACTIVE_PLOTS, PLOTS


class AnalysisWorkflow(StagedAnalysis):
    stages = ANALYSIS
    steps = steps
    analysis_keys = ANALYSIS_KEYS
    final_id = "B03"
    label = "ConstXY 扫频分析"
    read_changed_message = "读取期间输入发生变化，请重新执行 B01"
    compute_changed_message = "计算期间输入发生变化，请重新执行 B01"
    failure_save_note = "分析诊断保存失败："

    def prepare(self, selected):
        self._data = self.steps.load_inputs(self.run_dir)

    def run_step(self, item):
        points = self._data
        if item == "B01":
            return steps.write_responses(self.run_dir, points, self.params)
        if item == "B02":
            return steps.write_fits(self.run_dir, self.config, self.params, points)
        responses = steps.read_product(self.results / "responses.json")
        fits = steps.read_product(self.results / "fit_data.json")
        analysis_plotting.render(responses, fits, self.config, self.params, points, self.results)
        names = [name for name in self._names(item) if name != "plot_manifest.json" and (self.results / name).is_file()]
        steps.write_product(self.results / "plot_manifest.json", dict(artifacts=names))
        return dict(plot_count=len(names))

    def _names(self, item):
        names = list(next(stage.artifacts for stage in self.stages if stage.id == item))
        if item == "B03":
            names += [name + suffix for name in PLOTS for suffix in (".png", ".pdf")]
            names += [name + run_format.CHART_SUFFIX for name in INTERACTIVE_PLOTS]
        return names

    def optional_outputs(self, item):
        return set(self._names(item)) if item == "B03" else set()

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
