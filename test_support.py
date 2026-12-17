"""跨层测试共用的等待时限倍率；测试从这一处取值，不反向依赖 GUI 或实验模块。"""

from __future__ import annotations

import math
import os

# 6 个 xdist worker 并行时，子进程启动与阶段等待会把固定 deadline 拖过原有上限；
# 默认 4 倍给各阶段留余量，同时让 60 s 子进程兜底保持在单测 300 s 上限内。
DEFAULT_TIMEOUT_SCALE = 4.0
TIMEOUT_SCALE_ENV = "LAB_TEST_TIMEOUT_SCALE"


def timeout_scale() -> float:
    raw = os.environ.get(TIMEOUT_SCALE_ENV)
    if raw is None or not raw.strip():
        return DEFAULT_TIMEOUT_SCALE
    try:
        scale = float(raw)
    except ValueError as exc:
        raise ValueError(f"{TIMEOUT_SCALE_ENV} 必须是正有限倍率：{raw!r}") from exc
    if not math.isfinite(scale) or scale <= 0:
        raise ValueError(f"{TIMEOUT_SCALE_ENV} 必须是正有限倍率：{raw!r}")
    return scale


def scaled_timeout(seconds: float) -> float:
    """把兜底等待秒数按共享倍率伸缩。"""
    return seconds * timeout_scale()
