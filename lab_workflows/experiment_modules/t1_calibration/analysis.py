"""完整/分步共用分析、输入及产物指纹、重算归档；不改写历史采集数据。

阶段循环、指纹与归档复用共享骨架；本模块只保留本实验的阶段动作与产物清单。
"""
from pathlib import Path
import json
import os
from ...experiment_runtime import check_cancelled, report_runtime_progress, runtime_run_dir
from ...experiments.analysis_workflow import OutputsAnalysisWorkflow
from . import analysis_steps as steps, analysis_plotting
from .stages import ANALYSIS, ANALYSIS_KEYS, invalidate, invalidated_stages, validate_selection


class AnalysisWorkflow(OutputsAnalysisWorkflow):
    stages = ANALYSIS
    steps = steps
    analysis_keys = ANALYSIS_KEYS
    persist_message = "T1 分析状态已保存"
    read_changed_message = "分析输入读取期间变化，请重跑 B01"
    compute_changed_message = "分析输入计算期间变化，请重跑 B01"
    failure_note = "分析诊断保存亦失败："
    _invalidate = staticmethod(invalidate)
    _invalidated = staticmethod(invalidated_stages)
    _validate_selection = staticmethod(validate_selection)

    def _names(self, item):
        names = set(next(s.artifacts for s in self.stages if s.id == item)) | set(self.states[item].get("files", {}))
        if item == "B03":
            names.update(analysis_plotting.PLOT_FILES)
        return sorted(names)

    def _run_stage(self, item, data):
        extra = []
        if item == "B01":
            result = steps.write_statistics(self.run_dir, data)
        elif item == "B02":
            result = steps.fit(self.run_dir, self.params)
        else:
            extra = analysis_plotting.render(self.run_dir)
            result = steps.write_report(self.run_dir)
        names = set(next(s.artifacts for s in self.stages if s.id == item)) | set(extra)
        if any(self._signature(name) is None for name in names):
            raise RuntimeError(f"{item} 缺少必需分析产物")
        return result, names


def analyze(run_dir: Path, *, step_ids=None, analysis_parameters=None, expected_revision=None):
    ctx = AnalysisWorkflow(run_dir, analysis_parameters)
    return ctx.execute([s.id for s in ANALYSIS] if step_ids is None else step_ids, expected_revision)


def main():
    payload = json.loads(os.environ.get("LAB_TYPED_PARAMETERS", "{}"))
    analyze(runtime_run_dir(), step_ids=payload.get("step_ids"), analysis_parameters=payload.get("analysis_parameters"),
        expected_revision=payload.get("revision"))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
