"""Bell Bloom Z 完整/分步离线分析；历史采集参数保持只读。

指纹、参数覆盖与阶段循环复用共享骨架；本模块保留阶段动作、来源签名与报告字段。
"""
import hashlib
from pathlib import Path
import json
import os
from ...experiment_runtime import check_cancelled, report_runtime_progress, runtime_run_dir
from ...experiments.analysis_steps_helpers import FingerprintAnalysisMixin, FingerprintSteps
from ...staged_workflow import StagedAnalysis
from . import analysis_steps, run_format
from .models import BellBloomZFieldCalibrationParams
from .stages import ANALYSIS, ANALYSIS_KEYS

ANALYSIS_VERSION = "bell-bloom-z-field-v2-sqrt-amplitude"


def _file_signature(path):
    if not path.is_file():
        return None
    # 用摘要字节记录真实内容，仍兼容公共接口的整数列表合同。
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return [path.stat().st_size, *digest.digest()]


def _validate_options(params):
    if not 0 <= params.linear_r_squared_min <= 1:
        raise ValueError("线性标定最低 R² 必须在 0 到 1 之间")


class AnalysisWorkflow(FingerprintAnalysisMixin, StagedAnalysis):
    stages = ANALYSIS
    analysis_keys = ANALYSIS_KEYS
    analysis_version = ANALYSIS_VERSION
    steps = FingerprintSteps(
        analysis_steps,
        load_params=analysis_steps.load_params,
        params_type=BellBloomZFieldCalibrationParams,
        analysis_keys=ANALYSIS_KEYS,
        analysis_version=ANALYSIS_VERSION,
        block_reason=run_format.analysis_block_reason,
        validate_options=_validate_options,
        file_signature=_file_signature,
    )
    require_all_artifacts = True
    uses_source_signature = True
    label = "Bell Bloom Z 标定分析"

    def run_step(self, item):
        if item == "B01":
            analysis_steps.load_inputs(self.run_dir, self.config, self.params)
        elif item == "B02":
            return analysis_steps.fit_curves(self.run_dir, self.params, self.config)
        elif item == "B03":
            return analysis_steps.evaluate(self.run_dir, self.params, self.config)
        elif item == "B04":
            report = analysis_steps.report(self.run_dir, self.params, self.config)
            return {key: report[key] for key in ("success", "K_Z_Hz_per_V", "f_0V_Hz", "rejection_reasons")}
        return None


def analyze(run_dir: Path):
    ctx = AnalysisWorkflow(run_dir)
    ctx.execute([stage.id for stage in ctx.stages])
    return json.loads((ctx.results / "analysis.json").read_text(encoding="utf-8"))


def main() -> int:
    payload = json.loads(os.environ.get("LAB_TYPED_PARAMETERS", "{}"))
    if payload.get("step_ids"):
        AnalysisWorkflow(runtime_run_dir(), payload.get("analysis_parameters")).execute(payload["step_ids"], payload.get("revision"))
    else:
        analyze(runtime_run_dir())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
