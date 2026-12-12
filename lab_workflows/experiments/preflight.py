"""实验定义共用的预检组合：类型适配器校验 + 工作流模块同一份无硬件业务校验。"""

from __future__ import annotations

from importlib import import_module
from typing import TYPE_CHECKING, Any, Callable, ClassVar

if TYPE_CHECKING:
    from .typed import TypedWorkflowAdapter

    # 混入类只与 TypedWorkflowAdapter 组合，类型检查时按其子类看待以获得 root、_resolved 等成员。
    _AdapterBase = TypedWorkflowAdapter[Any]
else:
    _AdapterBase = object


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


class WorkflowPreflightMixin(_AdapterBase):
    """适配器预检复用工作流模块同一份无硬件业务校验，异常按原契约转成错误列表。"""

    if TYPE_CHECKING:
        # 子类以 staticmethod 绑定本实验 workflow 模块的 preflight(params, root)。
        _workflow_preflight: ClassVar[Callable[..., Any]]
    else:
        _workflow_preflight = None
    preflight_errors = (OSError, KeyError, TypeError, ValueError)

    def preflight(self, values):
        try:
            self._workflow_preflight(self._resolved(values), self.root)
        except self.preflight_errors as exc:
            return [str(exc)]
        return []


class WorkflowDefaultsMixin(WorkflowPreflightMixin):
    """默认值保存也先过工作流预检，避免绕过业务边界。"""

    def save_defaults(self, values):
        params = self._resolved(values)
        self._workflow_preflight(params, self.root)
        params.save_yaml(self.defaults_path)
