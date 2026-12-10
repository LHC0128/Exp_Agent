"""旧路由实验历史模块共享的路由与依赖注入。"""

from __future__ import annotations

from fastapi import APIRouter

from ..run_paths import Runtime


_runtime: Runtime | None = None
router = APIRouter()


def create_router(runtime: Runtime) -> APIRouter:
    """注入 main 依赖并返回路由。"""
    global _runtime
    _runtime = runtime
    return router


def runtime() -> Runtime:
    if _runtime is None:
        raise RuntimeError("legacy_history_api 未注入依赖，先调用 create_router(runtime)")
    return _runtime
