"""分阶段分析共用的产物路径约束、配置读取与质量错误，不连接仪器。"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import numpy as np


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
