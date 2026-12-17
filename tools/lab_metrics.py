"""按需物理量描述与提取的兼容入口；实现位于 lab_workflows/agent_views.py。"""
from __future__ import annotations

import importlib.util
import sys
from pathlib import Path


def _load_agent_views():
    """按文件路径加载共享纯函数，避免触发 lab_workflows 包的硬件依赖导入。"""
    name = "_exp_agent_agent_views"
    module = sys.modules.get(name)
    if module is not None:
        return module
    path = Path(__file__).resolve().parents[1] / "lab_workflows" / "agent_views.py"
    spec = importlib.util.spec_from_file_location(name, path)
    if spec is None or spec.loader is None:
        raise ImportError(f"无法加载共享视图模块：{path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


_agent_views = _load_agent_views()

MetricSpec = _agent_views.MetricSpec
METRIC_SPECS = _agent_views.METRIC_SPECS
describe_metrics = _agent_views.describe_metrics
extract_metrics = _agent_views.extract_metrics
metric_specs = _agent_views.metric_specs
native_quality = _agent_views.native_quality
project_extensions = _agent_views.project_extensions
project_parameters = _agent_views.project_parameters
validate_metric_paths = _agent_views.validate_metric_paths
validate_parameter_names = _agent_views.validate_parameter_names

__all__ = [
    "MetricSpec",
    "METRIC_SPECS",
    "describe_metrics",
    "extract_metrics",
    "metric_specs",
    "native_quality",
    "project_extensions",
    "project_parameters",
    "validate_metric_paths",
    "validate_parameter_names",
]
