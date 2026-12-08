"""实验子进程内的仪器状态汇总：把驱动调用记录整理成最新状态并经进度协议上报。

数据流：驱动 ``@journaled`` 方法 → ``hardware_gate.journal`` 接收函数 → 本模块汇总 →
``__LAB_PROGRESS__`` JSONL 行（``stage="instrument_state"``）→ GUI 后端合并成任务快照。

约定：

- 只在 GUI 启动的子进程里启用（父进程设置 ``LAB_INSTRUMENT_MONITOR=1`` 且进度协议为 JSONL）；
  命令行直接运行时模块级接口全部是空操作。
- 不产生任何仪器读写，也不开线程；上报在记录、进度上报、取消检查和阶段切换时顺带完成，
  同一类状态 1 秒内最多上报一次增量。
- ``deferred()`` 范围内（关温控的采集窗口）只汇总不上报，退出范围后补发。
- 上报失败只计数，不影响实验。
"""

from __future__ import annotations

import atexit
import json
import os
import sys
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from typing import Any

from hardware_gate import journal
from hardware_gate.journal import JournalEntry

MONITOR_ENV = "LAB_INSTRUMENT_MONITOR"
STAGE = "instrument_state"
FLUSH_INTERVAL_S = 1.0
MAX_CHANGES_PER_FLUSH = 50
#: 选择“设置哪一项”而不是“设成多少”的参数名，例如锁相节点路径。
SELECTOR_ARGS = ("path", "node", "parameter")
#: 这些前缀的方法是动作，名字整体作为状态项；``set_`` / ``get_`` 去掉前缀后配对。
STRIP_PREFIX = {"set": "set_", "read": "get_"}

Payload = dict[str, Any]
Emitter = Callable[[Payload], None]


def _quantity_and_value(entry: JournalEntry) -> tuple[str, Any]:
    args = dict(entry.args)
    selector = next((args.pop(name) for name in SELECTOR_ARGS if name in args), None)
    prefix = STRIP_PREFIX[entry.kind]
    if selector is not None:
        quantity = str(selector)
    elif entry.method.startswith(prefix):
        quantity = entry.method[len(prefix):]
    else:
        quantity = entry.method
    if entry.kind == "read":
        return quantity, entry.value
    if not args:
        return quantity, None
    if len(args) == 1:
        return quantity, next(iter(args.values()))
    return quantity, args


class InstrumentMonitor:
    """线程安全的状态汇总器；``emit`` 收到的是 ``instrument_state`` 增量。"""

    def __init__(self, emit: Emitter, *, clock: Callable[[], float] = time.monotonic,
                 interval_s: float = FLUSH_INTERVAL_S):
        self._emit = emit
        self._clock = clock
        self._interval = interval_s
        self._lock = threading.RLock()
        self._state: dict[tuple, Payload] = {}
        self._dirty: set[tuple] = set()
        self._values: dict[str, Payload] = {}
        self._dirty_values: set[str] = set()
        self._changes: list[Payload] = []
        self._changes_dropped = 0
        self._phase = "run"
        self._phase_dirty = True
        self._deferred = 0
        self._last_flush = float("-inf")
        self.emit_failures = 0

    # ----- 采集 -----
    def record(self, entry: JournalEntry) -> None:
        quantity, value = _quantity_and_value(entry)
        key = (entry.resource, entry.device_id, entry.channel, quantity)
        with self._lock:
            item = self._state.setdefault(key, {
                "device_type": entry.device_type, "resource": entry.resource,
                "device_id": entry.device_id, "channel": entry.channel,
                "quantity": quantity, "set": None, "read": None,
            })
            item["device_type"] = entry.device_type
            if entry.kind == "set":
                item["set"] = {"value": value, "method": entry.method,
                               "timestamp": entry.timestamp, "phase": self._phase}
                if len(self._changes) < MAX_CHANGES_PER_FLUSH:
                    self._changes.append({
                        "timestamp": entry.timestamp, "device_type": entry.device_type,
                        "resource": entry.resource, "device_id": entry.device_id,
                        "channel": entry.channel, "quantity": quantity, "value": value,
                        "phase": self._phase,
                    })
                else:
                    self._changes_dropped += 1
            else:
                item["read"] = {"value": value, "method": entry.method, "timestamp": entry.timestamp}
            self._dirty.add(key)
        self.pump()

    def report_value(self, key: str, value: Any, unit: str | None = None, *,
                     label: str | None = None) -> None:
        """实验主动上报的标量（例如当前扫描点、实时 K0）。"""
        if not isinstance(value, (bool, int, float, str)) and value is not None:
            value = str(value)
        with self._lock:
            self._values[key] = {"key": key, "value": value, "unit": unit, "label": label,
                                 "timestamp": time.time()}
            self._dirty_values.add(key)
        self.pump()

    # ----- 阶段 -----
    @contextmanager
    def phase(self, name: str) -> Iterator[None]:
        with self._lock:
            previous = self._phase
        self.flush()
        with self._lock:
            self._phase, self._phase_dirty = name, True
        try:
            yield
        finally:
            self.flush()
            with self._lock:
                self._phase, self._phase_dirty = previous, True

    @contextmanager
    def deferred(self) -> Iterator[None]:
        with self._lock:
            self._deferred += 1
        try:
            yield
        finally:
            with self._lock:
                self._deferred -= 1
            self.pump()

    # ----- 上报 -----
    def pump(self) -> None:
        """距上次上报超过间隔且有新内容时上报一次。"""
        with self._lock:
            if self._deferred or self._clock() - self._last_flush < self._interval:
                return
        self.flush()

    def flush(self, *, final: bool = False) -> None:
        with self._lock:
            if self._deferred and not final:
                return
            if not (final or self._dirty or self._dirty_values or self._changes
                    or self._phase_dirty or self._changes_dropped):
                return
            payload = {
                "phase": self._phase,
                "final": final,
                "entries": [dict(self._state[key]) for key in sorted(self._dirty, key=repr)],
                "values": [dict(self._values[key]) for key in sorted(self._dirty_values)],
                "changes": self._changes,
                "changes_dropped": self._changes_dropped,
                "journal_dropped": journal.dropped_count(),
            }
            self._dirty, self._dirty_values = set(), set()
            self._changes, self._changes_dropped = [], 0
            self._phase_dirty = False
            self._last_flush = self._clock()
            try:
                self._emit(payload)
            except Exception:
                self.emit_failures += 1

    def snapshot(self) -> Payload:
        with self._lock:
            return {"phase": self._phase,
                    "entries": [dict(item) for item in self._state.values()],
                    "values": [dict(item) for item in self._values.values()]}


def jsonl_emitter(prefix: str) -> Emitter:
    """按进度协议写一行；整行一次写出，避免与普通日志交错。"""

    def emit(payload: Payload) -> None:
        line = prefix + json.dumps({
            "stage": STAGE, "message": "", "percent": None, "level": "info",
            "data": {STAGE: payload},
        }, ensure_ascii=False, default=str)
        sys.stdout.write(line + "\n")
        sys.stdout.flush()

    return emit


_monitor: InstrumentMonitor | None = None


def current() -> InstrumentMonitor | None:
    return _monitor


def install(monitor: InstrumentMonitor) -> InstrumentMonitor:
    """注册为驱动记录接收端，并在进程退出前补发最终状态。"""
    global _monitor
    _monitor = monitor
    journal.set_sink(monitor.record)
    atexit.register(monitor.flush, final=True)
    return monitor


def uninstall() -> None:
    global _monitor
    if _monitor is not None:
        journal.set_sink(None)
        atexit.unregister(_monitor.flush)
        _monitor = None


def install_from_environment() -> InstrumentMonitor | None:
    """GUI 子进程按环境变量启用；重复调用复用已有汇总器。"""
    from .experiment_runtime import PROGRESS_PREFIX, PROGRESS_PROTOCOL_ENV

    if _monitor is not None:
        return _monitor
    if os.environ.get(MONITOR_ENV) != "1" or os.environ.get(PROGRESS_PROTOCOL_ENV) != "jsonl":
        return None
    return install(InstrumentMonitor(jsonl_emitter(PROGRESS_PREFIX)))


# ----- 模块级接口：未启用时为空操作，实验代码可直接调用 -----
def report_value(key: str, value: Any, unit: str | None = None, *, label: str | None = None) -> None:
    if _monitor is not None:
        _monitor.report_value(key, value, unit, label=label)


def pump() -> None:
    if _monitor is not None:
        _monitor.pump()


def flush() -> None:
    """立即上报待发内容（例如进入采集窗口前先发出温控关闭）。"""
    if _monitor is not None:
        _monitor.flush()


@contextmanager
def phase(name: str) -> Iterator[None]:
    if _monitor is None:
        yield
        return
    with _monitor.phase(name):
        yield


@contextmanager
def deferred() -> Iterator[None]:
    if _monitor is None:
        yield
        return
    with _monitor.deferred():
        yield
