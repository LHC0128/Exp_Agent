"""Mx 正弦控制场最优幅度扫描的完整/分步离线分析；骨架来自 StagedAnalysis。"""
from dataclasses import replace
import json
import os
from pathlib import Path

from lab_workflows.staged_workflow import StagedAnalysis

from ...experiment_runtime import runtime_run_dir
from . import analysis_steps
from .stages import ANALYSIS, ANALYSIS_KEYS


class AnalysisWorkflow(StagedAnalysis):
    stages, analysis_keys, steps, final_id = ANALYSIS, ANALYSIS_KEYS, analysis_steps, "B01"
    label = "Mx 正弦控制场最优幅度分析"

    def __init__(self, run_dir, analysis_parameters=None):
        # 完整模式没有细扫斜率和最优点，故不要求快速模式的图件。
        _, params = analysis_steps.load_config(run_dir)
        if params.full_phase_scan:
            self.stages = (replace(ANALYSIS[0], artifacts=(analysis_steps.SUMMARY,)),)
        super().__init__(run_dir, analysis_parameters)

    def run_step(self, item):
        return analysis_steps.analyze_data(self.run_dir, self.config)


def analyze(run_dir: Path, *, step_ids=None, analysis_parameters=None, expected_revision=None):
    return AnalysisWorkflow.analyze(run_dir, step_ids=step_ids, analysis_parameters=analysis_parameters,
                                    expected_revision=expected_revision)


def main() -> None:
    """读取子进程运行目录与分步选择并调用离线分析。"""
    payload = json.loads(os.environ.get("LAB_TYPED_PARAMETERS", "{}"))
    analyze(runtime_run_dir(), step_ids=payload.get("step_ids"),
            analysis_parameters=payload.get("analysis_parameters"), expected_revision=payload.get("revision"))


if __name__ == "__main__":
    main()
