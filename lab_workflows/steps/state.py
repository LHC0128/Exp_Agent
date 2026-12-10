"""实验步骤的状态快照与异常恢复工具。"""

from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass
from typing import Callable, Iterator


@dataclass(slots=True)
class RestoreAction:
    label: str
    callback: Callable[[], None]


class StateGuard:
    def __init__(self) -> None:
        self._actions: list[RestoreAction] = []
        self.restore_errors: list[str] = []

    def add(self, label: str, callback: Callable[[], None]) -> None:
        self._actions.append(RestoreAction(label, callback))

    def restore(self) -> list[str]:
        for action in reversed(self._actions):
            try:
                action.callback()
            except Exception as exc:
                self.restore_errors.append(f"{action.label}: {exc}")
        self._actions.clear()
        return self.restore_errors


@contextmanager
def guarded_state() -> Iterator[StateGuard]:
    guard = StateGuard()
    try:
        yield guard
    finally:
        guard.restore()
