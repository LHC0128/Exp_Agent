"""Bell Bloom Z 完整/分步离线分析；历史采集参数保持只读。

指纹、参数覆盖与阶段循环复用共享骨架；本模块保留阶段动作、来源签名与报告字段。
"""
import hashlib
from copy import deepcopy
from pathlib import Path
import json
import os
from ...experiment_runtime import check_cancelled, report_runtime_progress, runtime_run_dir
from ...experiments.fingerprint_analysis import FingerprintAnalysisWorkflow
from . import analysis_steps, run_format
from .models import BellBloomZFieldCalibrationParams
from .stages import ANALYSIS, ANALYSIS_KEYS, invalidate, invalidated_stages, validate_selection

ANALYSIS_VERSION = "bell-bloom-z-field-v2-sqrt-amplitude"


class AnalysisWorkflow(FingerprintAnalysisWorkflow):
    stages = ANALYSIS
    analysis_keys = ANALYSIS_KEYS
    analysis_version = ANALYSIS_VERSION
    steps = analysis_steps
    _invalidate = staticmethod(invalidate)
    _invalidated = staticmethod(invalidated_stages)
    _validate_selection = staticmethod(validate_selection)

    def _load_params(self):
        return analysis_steps.load_params(self.run_dir)

    def _block_reason(self):
        return run_format.analysis_block_reason(self.config)

    def _make_params(self):
        return BellBloomZFieldCalibrationParams.from_external(self.base_params.to_external() | self.options)

    def _validate_options(self):
        if not 0 <= self.params.linear_r_squared_min <= 1:
            raise ValueError("线性标定最低 R² 必须在 0 到 1 之间")

    def _post_init(self, previous):
        self.records = deepcopy(previous.get("source_signature") or {})

    def _file_signature(self, path):
        if not path.is_file():
            return None
        # 用摘要字节记录真实内容，仍兼容公共接口的整数列表合同。
        digest = hashlib.sha256()
        with path.open("rb") as stream:
            for block in iter(lambda: stream.read(1024 * 1024), b""):
                digest.update(block)
        return [path.stat().st_size, *digest.digest()]

    def _snapshot_extra(self):
        return dict(source_signature=deepcopy(self.records))

    def _run_stage(self, item):
        if item == "B01":
            analysis_steps.load_inputs(self.run_dir, self.config, self.params)
        elif item == "B02":
            self.summary.update(analysis_steps.fit_curves(self.run_dir, self.params, self.config))
        elif item == "B03":
            self.summary.update(analysis_steps.evaluate(self.run_dir, self.params, self.config))
        elif item == "B04":
            report = analysis_steps.report(self.run_dir, self.params, self.config)
            self.summary.update({key: report[key] for key in ("success", "K_Z_Hz_per_V", "f_0V_Hz", "rejection_reasons")})

    def _complete_stage(self, item):
        stage = next(stage for stage in self.stages if stage.id == item)
        files = list(stage.artifacts)
        if missing := [name for name in files if not (self.results / name).is_file()]:
            raise RuntimeError("分析阶段缺少产物：" + "、".join(missing))
        self.states[item] = {"status": "completed", "error": "", "artifacts": files,
            "files": {name: self._file_signature(self.results / name) for name in files}}
        self.records[item] = {"input_fingerprint": hashlib.sha256(json.dumps(self.fingerprint, sort_keys=True).encode()).hexdigest(),
            "analysis_parameters": dict(self.options),
            "revision": self.revision, "artifacts": self.states[item]["files"]}
        self.summary["status"] = "completed" if item == "B04" else "partial"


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
