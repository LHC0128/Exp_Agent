"""复用 DirectAW 家族的分析修订、指纹、归档和分阶段执行协议。

分析引擎在 ``lab_workflows.analysis.direct_aw_analysis``；本模块只声明本实验的阶段清单、
运行格式、算法模块与分析参数，并覆写本实验自己的选项处理与输入指纹。
"""
import hashlib
import json
from ...analysis.direct_aw_analysis import ANALYSIS_OPTIONS, OPTION_DEFAULTS, DirectAWAnalysis
from ...analysis.direct_aw_analysis import analyze as run_analysis
from ...analysis.direct_aw_analysis import main as run_main
from . import stages, run_format, analysis_steps


class AnalysisWorkflow(DirectAWAnalysis):
    identity = run_format
    stages = stages.ANALYSIS
    steps_module = analysis_steps
    analysis_version = "rf-control-scale-v7-sqrt-amplitude"
    label = "RF 灵敏度分析"
    # 子运行由 analysis_steps.load_inputs 直接遍历 controls/*/scales/*，不走家族的子控制
    # 输入协议，所以不切换整轮多控制清单、也不登记子控制产物。
    multi_stages = None
    child_artifacts = {}
    # 旧实验缺少筛选策略时默认启用保守剔除；旧分析请求的局部拟合点数不再参与。
    option_defaults = {**OPTION_DEFAULTS, "NOISE_OUTLIER_POLICY": "mad_high"}
    ignored_options = frozenset({"SLOPE_FIT_POINTS"})

    def identity_options(self):
        return dict(ANALYSIS_OPTIONS)

    def _archive_from(self, item):
        super()._archive_from(item)
        for key in ("controls", "points", "plot_labels", "comparison_band_Hz", "common_band_valid", "noise_enabled",
                    "slope_definition", "dispersive_linewidth_definition", "gyromagnetic_ratio_Hz_per_nT",
                    "full_analysis_panels", "raw_format_version", "phase_calibration_scope", "noise_rejection",
                    "rf_phase_mode", "rf_manual_phase_deg",
                    "sensitivity_statistic", "sensitivity_assumption", "uncertainty"):
            self.summary.pop(key, None)

    def input_fingerprint(self):
        result = {}
        for path in sorted(self.run_dir.rglob("*")):
            relative = path.relative_to(self.run_dir)
            if path.is_file() and ("raw" in relative.parts or path.name == "experiment_config.yaml"):
                if self.run_dir not in path.resolve().parents:
                    raise ValueError("原始输入越出运行目录")
                if path.name == "experiment_config.yaml":
                    import yaml
                    cfg = yaml.safe_load(path.read_text(encoding="utf-8"))
                    cfg = {key: value for key, value in cfg.items() if key not in ("analysis_status", "analysis_error")}
                    result[relative.as_posix()] = hashlib.sha256(json.dumps(cfg, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
                else:
                    result[relative.as_posix()] = self._file_signature(path)
        return result


def analyze(run_dir):
    return run_analysis(run_dir, workflow_type=AnalysisWorkflow)


def main():
    run_main(workflow_type=AnalysisWorkflow)


if __name__ == "__main__":
    main()
