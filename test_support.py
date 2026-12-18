"""跨层测试共用的等待时限倍率与子进程清理；测试从这一处取值，不反向依赖 GUI 或实验模块。"""

from __future__ import annotations

import math
import os
import subprocess
from typing import Any

# 6 个 xdist worker 并行时，子进程启动与阶段等待会把固定 deadline 拖过原上限数倍；
# 默认 8 倍给各阶段留出余量，同时默认 240 s 封顶保证单测仍低于 pytest-timeout 300 s 上限。
DEFAULT_TIMEOUT_SCALE = 8.0
DEFAULT_TIMEOUT_CAP = 240.0
TIMEOUT_SCALE_ENV = "LAB_TEST_TIMEOUT_SCALE"
TIMEOUT_CAP_ENV = "LAB_TEST_TIMEOUT_CAP"
_UNSET: Any = object()


def _positive_finite(raw: str, *, name: str) -> float:
    try:
        value = float(raw)
    except ValueError as exc:
        raise ValueError(f"{name} 必须是正有限数：{raw!r}") from exc
    if not math.isfinite(value) or value <= 0:
        raise ValueError(f"{name} 必须是正有限数：{raw!r}")
    return value


def timeout_scale() -> float:
    """返回等待时限伸缩倍率（默认 8.0，可通过 LAB_TEST_TIMEOUT_SCALE 覆盖）。"""
    raw = os.environ.get(TIMEOUT_SCALE_ENV)
    if raw is None or not raw.strip():
        return DEFAULT_TIMEOUT_SCALE
    return _positive_finite(raw, name=TIMEOUT_SCALE_ENV)


def timeout_cap() -> float:
    """返回伸缩后等待上限秒数（默认 240.0，可通过 LAB_TEST_TIMEOUT_CAP 覆盖）。"""
    raw = os.environ.get(TIMEOUT_CAP_ENV)
    if raw is None or not raw.strip():
        return DEFAULT_TIMEOUT_CAP
    return _positive_finite(raw, name=TIMEOUT_CAP_ENV)


def scaled_timeout(seconds: float, *, max_seconds: Any = _UNSET) -> float:
    """把兜底等待秒数按共享倍率伸缩并封顶，防止超过 pytest-timeout 300 s。"""
    scaled = seconds * timeout_scale()
    if max_seconds is _UNSET:
        return min(scaled, timeout_cap())
    if max_seconds is None:
        return scaled
    if isinstance(max_seconds, bool) or not isinstance(max_seconds, (int, float)):
        raise ValueError(f"max_seconds 必须是正有限数：{max_seconds!r}")
    cap = float(max_seconds)
    if not math.isfinite(cap) or cap <= 0:
        raise ValueError(f"max_seconds 必须是正有限数：{max_seconds!r}")
    return min(scaled, cap)


def terminate_process_tree(process: subprocess.Popen[Any], *, grace_s: float = 5.0) -> None:
    """测试兜底清理未退出子进程及其后代，避免超时失败后残留进程继续争用资源。"""
    if process.poll() is not None:
        return
    try:
        process.terminate()
        process.wait(timeout=grace_s)
        return
    except (subprocess.TimeoutExpired, OSError):
        if process.poll() is not None:
            return
    if os.name == "nt":
        subprocess.run(
            ["taskkill", "/PID", str(process.pid), "/T", "/F"],
            capture_output=True,
            timeout=10,
            check=False,
        )
    else:
        try:
            process.kill()
        except OSError:
            return
    try:
        process.wait(timeout=5)
    except subprocess.TimeoutExpired:
        return
