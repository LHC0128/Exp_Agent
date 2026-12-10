"""线圈类实验共用的运行配置读取与原始格式资格判定，不连接仪器。"""

from __future__ import annotations

from pathlib import Path

import yaml


def read_config(path):
    try:
        return yaml.safe_load(Path(path).read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError):
        return None


def format_block_reason(config, *, experiment_id, data_type, raw_format_version, parameters) -> str:
    """返回运行配置不可分析的原因；空串表示资格通过。"""
    if not isinstance(config, dict):
        return "运行配置必须为映射"
    if config.get("experiment_id") != experiment_id or config.get("data_type") != data_type:
        return "运行目录属于其他实验"
    if config.get("raw_format_version") != raw_format_version:
        return "不支持该原始数据格式版本"
    try:
        parameters(config)
    except (KeyError, TypeError, ValueError) as exc:
        return f"历史参数快照无效：{exc}"
    return ""


def analysis_block_reason(config, *, experiment_id, data_type, raw_format_version, parameters) -> str:
    """在格式资格之外再拒绝仍在写入的运行目录。"""
    if reason := format_block_reason(config, experiment_id=experiment_id, data_type=data_type,
                                     raw_format_version=raw_format_version, parameters=parameters):
        return reason
    if config.get("completion_status") == "running":
        return "测量模块仍在写入，请等待当前模块完成"
    return ""
