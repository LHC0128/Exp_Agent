"""实验定义共用的预检组合：类型适配器校验 + 工作流模块同一份无硬件业务校验。"""

from __future__ import annotations

from importlib import import_module


def workflow_preflight(adapter):
    """返回直接调用适配器与真实工作流预检的 preflight(values) 入口。"""

    def preflight(values):
        errors = adapter.preflight(values)
        if not errors:
            check = import_module(adapter.acquisition_module).preflight
            try:
                check(adapter._resolved(values), adapter.root)
            except (OSError, KeyError, TypeError, ValueError, PermissionError) as exc:
                errors.append(str(exc))
        return errors

    return preflight
