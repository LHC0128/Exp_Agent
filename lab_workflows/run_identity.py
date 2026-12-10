"""运行目录身份与格式资格：实验只声明身份，判定与路径防护在此统一。

面向"未发布原始版本号、只接受本实验身份"的只读历史与离线分析；不导入实验模块，
不读取当前工作目录。配置快照只用于资格判定，不改写历史运行。
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import yaml

from .analysis_execution import file_signature


class SimpleRunFormat:
    """按实验身份与明确的旧配置形状判定运行目录资格。

    实验模块保留同名函数作为公开入口，实际判定、路径越界防护、配置读取、
    文件签名与内容指纹都由本类统一实现。
    """

    def __init__(self, experiment_id, data_type, analysis_version):
        self.experiment_id = experiment_id
        self.data_type = data_type
        self.analysis_version = analysis_version

    def format_block_reason(self, config):
        if not isinstance(config, dict):
            return "运行配置必须为映射"
        identity = config.get("experiment_id")
        kind = config.get("experiment_type", config.get("data_type"))
        if identity not in (None, self.experiment_id) or kind not in (None, self.data_type) or identity is None and kind is None:
            return "运行目录与实验身份不匹配"
        if config.get("raw_format_version") is not None:
            return "此实验未发布带版本标记的新原始格式"
        return None

    def analysis_block_reason(self, config):
        return self.format_block_reason(config) or (
            "采集仍在写入，请先安全结束会话" if config.get("completion_status") == "running" else None)

    def safe_path(self, run_dir, name):
        root = Path(run_dir).resolve()
        path = (root / name).resolve()
        if root not in path.parents:
            raise ValueError("输入或产物路径不能越出运行目录")
        return path

    def load_config(self, run_dir):
        path = self.safe_path(run_dir, "experiment_config.yaml")
        # 早期只有 raw 的运行，仍必须通过下面的精确字段与形状检查。
        config = yaml.safe_load(path.read_text(encoding="utf-8")) if path.is_file() else {
            "experiment_id": self.experiment_id}
        if reason := self.analysis_block_reason(config):
            raise ValueError(reason)
        return config

    def signature(self, path):
        return file_signature(path)

    def fingerprint(self, run_dir, raw_files):
        """内容指纹：排除分析诊断键，只记录配置摘要与本轮原始文件签名。"""
        config = dict(self.load_config(run_dir))
        for key in ("analysis_status", "analysis_error"):
            config.pop(key, None)
        config_digest = hashlib.sha256(json.dumps(config, sort_keys=True, default=str, allow_nan=False).encode()).hexdigest()
        return dict(analysis_version=self.analysis_version, config=config_digest,
            raw={p.relative_to(Path(run_dir).resolve()).as_posix(): self.signature(p) for p in raw_files})
