"""完整与分步分析共用编排、内容指纹和产物归档；采集快照只读。

阶段循环、指纹与归档复用共享骨架；本实验没有可调分析覆盖参数。
"""
from ...staged_workflow import StagedAnalysis
from . import analysis_steps, analysis_plotting
from .stages import ANALYSIS

PLOTS = ("demod3_r_matrix", "calibration", "r_spectra")


class _Steps:
    """demod3 没有覆盖参数解析入口；其余 steps 协议直接委托原模块。"""

    def __init__(self, module):
        self.module = module

    def __getattr__(self, name):
        return getattr(self.module, name)

    def resolve_options(self, base_params, values):
        if values:
            raise ValueError("本实验没有分析覆盖参数")
        return base_params


class AnalysisWorkflow(StagedAnalysis):
    stages = ANALYSIS
    steps = _Steps(analysis_steps)
    analysis_keys = ()
    final_id = "B03"
    label = "Demod3 R 分析"
    failure_save_note = "分析诊断保存亦失败: "
    record_parameter_fingerprint = False

    def __init__(self, run_dir, analysis_parameters=None):
        if analysis_parameters:
            raise ValueError("本实验没有分析覆盖参数")
        super().__init__(run_dir, analysis_parameters)

    def prepare(self, selected):
        # 坏输入先拒绝，不移动仍可浏览的旧科学结果。
        self._data = self.steps.load_data(self.run_dir)

    def run_step(self, item):
        if item == "B01":
            return analysis_steps.write_inputs(self.run_dir, self._data)
        if item == "B02":
            return analysis_steps.evaluate(self.run_dir, self._data)
        analysis_plotting.render(self.run_dir, self._data)
        return analysis_steps.write_report(self.run_dir, self._data)

    def _names(self, item):
        names = list(next(stage.artifacts for stage in self.stages if stage.id == item))
        if item == "B03":
            names += [name + ".pdf" for name in PLOTS]
        return names

    def optional_outputs(self, item):
        return {name + ".pdf" for name in PLOTS} if item == "B03" else set()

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
