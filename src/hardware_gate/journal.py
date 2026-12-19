"""驱动调用记录：把仪器驱动上成功完成的设置与标量回读交给一个可选的接收函数。

用途是让 GUI 在实验运行期间显示实验程序自己设置和回读到的仪器状态，而不另开
连接去查询仪器。约定：

- 未注册接收函数时，被装饰的方法只多一次 ``None`` 判断，行为与原方法相同。
- 只记录成功返回的调用；驱动抛出的异常原样上抛，不产生记录。
- 一次外层调用只记一条：驱动方法内部再调用的其他被装饰方法不重复记录。
- 接收函数抛出的异常被吞掉并计数，不影响驱动调用；本模块不产生任何仪器读写。
- 参数与返回值只保留标量；序列只记长度，其余类型记类型名。返回非标量的回读不记录。

本模块属于 ``src``，不依赖 ``lab_workflows``；汇总与上报在 ``lab_workflows`` 一侧实现。
"""

from __future__ import annotations

import functools
import inspect
import threading
import time
from dataclasses import dataclass, field
from typing import Any, Callable, TypeVar

SET_PREFIXES = ("set_", "apply_", "upload_", "arm_", "start_", "abort_")
SET_NAMES = frozenset({"reset", "clear_source", "trigger_run", "trigger_stop", "save_settings"})
READ_PREFIXES = ("get_",)
#: 底层通信或大块数据接口，不记录。
EXCLUDED_NAMES = frozenset({
    "get_sample", "get_waveform_data", "get_waveform_preamble", "get_parameter",
    "get_all_temperatures", "get_arbitrary_point_count",
})
#: 依次取第一个非空属性作为设备身份：VISA 资源、网络主机、串口。
IDENTITY_ATTRS = ("resource_string", "host", "port")
MAX_TEXT = 64

Scalar = bool | int | float | str | None


@dataclass(frozen=True, slots=True)
class JournalEntry:
    """一次成功完成的驱动调用。"""

    device_type: str
    resource: str
    channel: int | None
    method: str
    kind: str  # "set" 或 "read"
    args: dict[str, Scalar] = field(default_factory=dict)
    value: Scalar = None
    timestamp: float = 0.0
    device_id: str | None = None


Sink = Callable[[JournalEntry], None]
_sink: Sink | None = None
_sink_lock = threading.Lock()
_local = threading.local()
_dropped = 0

T = TypeVar("T", bound=type)


def set_sink(sink: Sink | None) -> Sink | None:
    """注册接收函数（``None`` 为关闭），返回之前注册的接收函数。"""
    global _sink
    with _sink_lock:
        previous, _sink = _sink, sink
    return previous


def dropped_count() -> int:
    """接收函数抛出异常而丢弃的记录数。"""
    return _dropped


def _summarize(value: Any) -> Scalar:
    if value is None or isinstance(value, (bool, int, float)):
        return value
    if isinstance(value, str):
        return value if len(value) <= MAX_TEXT else value[:MAX_TEXT] + "…"
    if hasattr(value, "__len__") and not isinstance(value, (dict, bytes, bytearray)):
        try:
            return f"<{len(value)} values>"
        except TypeError:
            pass
    return f"<{type(value).__name__}>"


def _is_scalar(value: Any) -> bool:
    return value is None or isinstance(value, (bool, int, float)) or (
        isinstance(value, str) and len(value) <= MAX_TEXT)


def method_kind(name: str) -> str | None:
    """按方法名判断记录类型；不记录时返回 None。"""
    if name.startswith("_") or name in EXCLUDED_NAMES:
        return None
    if name in SET_NAMES or name.startswith(SET_PREFIXES):
        return "set"
    if name.startswith(READ_PREFIXES):
        return "read"
    return None


def _identity(instance: Any) -> str:
    for attr in IDENTITY_ATTRS:
        value = getattr(instance, attr, None)
        if value:
            return str(value)
    return ""


def _emit(entry: JournalEntry) -> None:
    global _dropped
    sink = _sink
    if sink is None:
        return
    try:
        sink(entry)
    except Exception:
        _dropped += 1


def _wrap(func: Callable[..., Any], kind: str) -> Callable[..., Any]:
    signature = inspect.signature(func)
    parameter = signature.parameters.get("channel")
    # 形如 ``channel: int = 1`` 的默认通道在未显式传入时同样记下。
    default_channel = None if parameter is None or parameter.default is inspect.Parameter.empty         else parameter.default

    @functools.wraps(func)
    def wrapper(self, *args, **kwargs):
        if _sink is None or getattr(_local, "depth", 0):
            return func(self, *args, **kwargs)
        _local.depth = 1
        try:
            result = func(self, *args, **kwargs)
        finally:
            _local.depth = 0
        if kind == "read" and not _is_scalar(result):
            return result
        try:
            named = {}
            for key, value in list(signature.bind(self, *args, **kwargs).arguments.items())[1:]:
                # ``**kwargs`` 收进来的参数（如 apply_wave 的 freq、amp、offset）逐个记，不记成一个字典。
                spread = signature.parameters[key].kind is inspect.Parameter.VAR_KEYWORD
                named.update({name: _summarize(item) for name, item in (value.items() if spread else [(key, value)])})
        except TypeError:
            named = {}
        channel = named.pop("channel", None)
        if channel is None:
            channel = getattr(self, "channel", None)
        if channel is None:
            channel = default_channel
        device_id = getattr(self, "device_id", None)
        _emit(JournalEntry(
            device_type=type(self).__name__, resource=_identity(self),
            channel=channel if isinstance(channel, int) and not isinstance(channel, bool) else None,
            method=func.__name__, kind=kind, args=named,
            value=_summarize(result) if kind == "read" else None,
            timestamp=time.time(), device_id=str(device_id) if device_id else None,
        ))
        return result

    wrapper.__journaled__ = kind  # type: ignore[attr-defined]
    return wrapper


def journaled(cls: T) -> T:
    """类装饰器：包装类自身定义的设置与回读方法，继承来的方法由基类负责。"""
    for name, member in list(vars(cls).items()):
        kind = method_kind(name)
        if kind is None or not inspect.isfunction(member) or getattr(member, "__journaled__", None):
            continue
        setattr(cls, name, _wrap(member, kind))
    cls.__journaled_class__ = True  # type: ignore[attr-defined]
    return cls
