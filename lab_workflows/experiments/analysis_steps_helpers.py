"""分阶段分析共用的产物路径约束、配置读取与质量错误，不连接仪器。"""

from __future__ import annotations

import math
from pathlib import Path
from typing import Any

import numpy as np

from ..workflow_state import write_state


class AnalysisQualityError(ValueError):
    """输入或拟合不满足分析条件；诊断仍保存。"""


def output_path(run_dir, name):
    root = Path(run_dir).resolve()
    path = (root / name).resolve()
    if path != root and root not in path.parents:
        raise ValueError("输入或产物路径越出运行目录")
    return path


def load_config(run_dir, run_format):
    config = run_format.read_config(output_path(run_dir, "experiment_config.yaml"))
    if reason := run_format.analysis_block_reason(config):
        raise ValueError(reason)
    return config, run_format.parameters(config)


def builtin_value(value: Any) -> Any:
    """把 numpy 标量/数组与元组递归转换为可 JSON 序列化的内建类型。"""
    if isinstance(value, dict):
        return {str(key): builtin_value(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [builtin_value(item) for item in value]
    if isinstance(value, np.ndarray):
        return value.tolist()
    if isinstance(value, np.generic):
        return value.item()
    return value


def state_json_value(value: Any) -> Any:
    """状态协议把非有限浮点诊断转为 null；原文件与返回值保持不变。"""
    if isinstance(value, dict):
        return {key: state_json_value(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [state_json_value(item) for item in value]
    if isinstance(value, float) and not math.isfinite(value):
        return None
    return value


class _NoOverrideParams:
    """没有可覆盖分析参数时的只读参数视图。"""

    def to_external(self) -> dict[str, Any]:
        return {}


class RunFormatSteps:
    """把 run_format 的路径、配置、签名与指纹适配为 StagedAnalysis.steps 协议。

    供只读历史配置、不接受分析覆盖参数的分析模块复用；不连接仪器。
    """

    def __init__(self, run_format):
        self.run_format = run_format

    def output_path(self, run_dir, name):
        return self.run_format.safe_path(run_dir, name)

    def load_config(self, run_dir):
        return self.run_format.load_config(run_dir), _NoOverrideParams()

    @staticmethod
    def resolve_options(base_params, values):
        if values:
            raise ValueError("此实验没有可覆盖的离线参数；分析读取所选运行的原始配置")
        return base_params

    def signature(self, path):
        return self.run_format.signature(path)

    def fingerprint(self, run_dir):
        return self.run_format.fingerprint(run_dir)


class RunFormatAnalysisMixin:
    """两节点 run_format 分析共享的节点执行、可选产物与返回值逻辑。"""

    analysis_keys = ()

    def run_step(self, item):
        run_format = self.steps.run_format
        if item == self.first_id:
            validated = run_format.validate_inputs(self.run_dir)
            write_state(self.results / "input_manifest.json",
                        dict(input_fingerprint=self.fingerprint, **validated))
            self._last_result = validated
            return state_json_value(validated)
        run_format.validate_inputs(self.run_dir)
        result = self.evaluate(self.run_dir)
        names = [name for name in run_format.RESULT_FILES if (self.results / name).is_file()]
        if not names:
            raise RuntimeError("离线算法没有生成结果文件")
        result["artifacts"] = [str(self.results / name) for name in names]
        self._last_result = result
        return state_json_value(result)

    def optional_outputs(self, item):
        return set(self.steps.run_format.RESULT_FILES) if item == self.final_id else set()

    def result_value(self, summary):
        return self._last_result
