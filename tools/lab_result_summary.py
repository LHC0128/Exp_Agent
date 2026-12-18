"""运行结果摘要投影的兼容入口；实现位于 lab_workflows/agent_views.py。"""
from __future__ import annotations

if __package__:
    from .lab_metrics import _agent_views
else:
    from lab_metrics import _agent_views

summarize_run = _agent_views.summarize_run
validate_run_identity = _agent_views.validate_run_identity

__all__ = ["summarize_run", "validate_run_identity"]
