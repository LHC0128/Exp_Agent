"""可由实验脚本与 GUI 共同复用的实验工作流。"""

from __future__ import annotations

from importlib import import_module
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from .clock_sync import synchronize_clocks as synchronize_clocks
    from .phase_calibration import calibrate_demod0_safely as calibrate_demod0_safely

__all__ = ["synchronize_clocks", "calibrate_demod0_safely"]

_EXPORTS = {
    "synchronize_clocks": ".clock_sync",
    "calibrate_demod0_safely": ".phase_calibration",
}


def __getattr__(name: str) -> Any:
    """按需导入包根导出函数，避免导入轻量工具或子模块时拖入全套仪器依赖。"""
    module_name = _EXPORTS.get(name)
    if module_name is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    value = getattr(import_module(module_name, __name__), name)
    globals()[name] = value
    return value


def __dir__() -> list[str]:
    return sorted({*globals(), *__all__})
