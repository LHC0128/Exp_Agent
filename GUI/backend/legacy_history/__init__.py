"""旧路由实验的只读运行历史、摘要与交互图导出接口。

从 legacy_history_api.py 按实验族拆为子模块；路径、响应模型与错误语义不变。
依赖由 create_router(runtime) 注入，与 runs_api 共用同一 Runtime。
"""

from __future__ import annotations

from ._shared import create_router, router, runtime
from . import mx_y_optimal, static_sensitivity, noise_spectrum, bell_bloom_z, detection_chain  # noqa: E402,F401

__all__ = ["create_router", "router", "runtime"]
