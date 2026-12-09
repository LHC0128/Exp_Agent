"""主场扫描的离线分析入口：逐点重算后汇总最优点并出图。"""
from pathlib import Path

from ...staged_workflow import StagedAnalysis
from . import analysis_steps
from .stages import ANALYSIS, ANALYSIS_KEYS

FINAL_ID = ANALYSIS[-1].id


class AnalysisWorkflow(StagedAnalysis):
    """B01 重算每个主场点并发布底噪、K₀ 与最优点汇总。"""

    stages, analysis_keys, steps, final_id = ANALYSIS, ANALYSIS_KEYS, analysis_steps, FINAL_ID
    label = "主场扫描相位灵敏度分析"

    def prepare(self, selected):
        # 同一对象也允许重新执行；以此次指纹对应的配置快照为准。
        self.config, self.params = self.steps.load_config(self.run_dir)

    def run_step(self, item):
        result = self.steps.analyze_points(self.run_dir, self.config, self.params)
        return self.steps.publish_summary(self.run_dir, self.config, self.params, result,
                                          expected_fingerprint=self.fingerprint)


def analyze(run_dir: Path, *, step_ids=None, analysis_parameters=None, expected_revision=None):
    """分析指定的运行目录；不连接采集设备。"""
    return AnalysisWorkflow.analyze(run_dir, step_ids=step_ids, analysis_parameters=analysis_parameters,
                                    expected_revision=expected_revision)


def main() -> int:
    """按共享分析子进程协议运行 B01。"""
    return AnalysisWorkflow.main()


if __name__ == "__main__":
    raise SystemExit(main())
