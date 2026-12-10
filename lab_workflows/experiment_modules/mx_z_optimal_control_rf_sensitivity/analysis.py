"""Mx Z 的原灵敏度/剩磁分析、内容指纹与分阶段编排。

配置重读、指纹、产物刷新与阶段循环复用共享骨架；本模块保留阶段动作与产物校验。
"""
from __future__ import annotations

import hashlib
import json
import os
from copy import deepcopy
from pathlib import Path

from ...experiment_runtime import check_cancelled, report_runtime_progress, runtime_run_dir
from ...experiments.response_analysis import ResponseAnalysisWorkflow
from . import analysis_steps, run_format
from .analysis_steps import AnalysisQualityError, plain
from ..mx_y_rf_sensitivity.analysis_plotting import _load_params
from .models import MxZOptimalControlRFParams
from .stages import ANALYSIS, ANALYSIS_KEYS, invalidate, invalidated_stages, validate_selection

ANALYSIS_VERSION = "mx-z-optimal-control-sensitivity-v1"
EXPERIMENT_ID = run_format.EXPERIMENT_ID


class AnalysisWorkflow(ResponseAnalysisWorkflow):
    stages = ANALYSIS
    steps = analysis_steps
    analysis_version = ANALYSIS_VERSION
    final_id = "B03"
    _invalidate = staticmethod(invalidate)
    _invalidated = staticmethod(invalidated_stages)
    _validate_selection = staticmethod(validate_selection)

    def _load_config(self):
        return _load_params(self.run_dir, MxZOptimalControlRFParams)[1]

    def _block_reason(self):
        return run_format.analysis_block_reason(self.config)

    def _input_fingerprint(self):
        config = {key: value for key, value in self.config.items()
                  if key not in ("analysis_status", "analysis_error")}
        return dict(config_sha256=hashlib.sha256(json.dumps(config, sort_keys=True,
            ensure_ascii=False, default=str).encode()).hexdigest(), analysis_version=self.analysis_version,
            raw_files={path.relative_to(self.run_dir).as_posix(): self._file_signature(path)
                for path in [*sorted((self.run_dir / "raw").rglob("*")), self.results / "phase_calibration.yaml"]
                if path.is_file()})

    def _load_inputs(self, item):
        return self.steps.load_inputs(self.run_dir)

    def _classify(self, exc):
        from ...common import WorkflowCancelled
        cancelled = isinstance(exc, (WorkflowCancelled, KeyboardInterrupt))
        return "cancelled" if cancelled else (
            "quality_failed" if isinstance(exc, AnalysisQualityError) else "failed")

    def _run_stage(self, item):
        if item == "B02":
            self.summary.update(analysis_steps.evaluate(self.run_dir))
        elif item == "B03":
            self.summary.update(plain(analysis_steps.render_report(self.run_dir)))

    def _complete_stage(self, item):
        stage = next(stage for stage in self.stages if stage.id == item)
        files = [name for name in stage.artifacts if (self.results / name).is_file()]
        required = {"analysis.yaml", "analysis.json", "phase_calibration.png"} if item == "B03" else set(stage.artifacts)
        if item == "B03" and self.config.get("measurement_mode") != "residual_control_phase_scan":
            required.update(("response_fit.npz", "noise_psd.npz", "sensitivity.npz",
                             "amplitude_response.png", "full_analysis.png"))
        if missing := required - set(files):
            raise RuntimeError("分析阶段缺少产物：" + "、".join(sorted(missing)))
        self._record_completed(item, files)

    def _failure_record(self, item, exc):
        stage = next(stage for stage in self.stages if stage.id == item)
        files = [name for name in stage.artifacts if (self.results / name).is_file()]
        self.states[item].update(artifacts=files,
            files={name: self._file_signature(self.results / name) for name in files},
            input_fingerprint=deepcopy(self.fingerprint), parameters={},
            parameter_fingerprint=hashlib.sha256(b"{}").hexdigest(), revision=self.revision)


def analyze(run_dir):
    ctx = AnalysisWorkflow(run_dir)
    return ctx.execute([stage.id for stage in ctx.stages])


def main() -> int:
    payload = json.loads(os.environ.get("LAB_TYPED_PARAMETERS", "{}"))
    if payload.get("step_ids"):
        AnalysisWorkflow(runtime_run_dir(), payload.get("analysis_parameters")).execute(payload["step_ids"], payload.get("revision"))
    else:
        result = analyze(runtime_run_dir())
        print(f"Mx Z 最优控制 RF 灵敏度分析完成: {result.get('run_dir')}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
