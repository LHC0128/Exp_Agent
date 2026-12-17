"""后端测试共享夹具：隔离进程级单例，避免用例间状态泄漏。"""

from __future__ import annotations

import sys

import pytest


def service(experiment_id, root, manager):
    """按注册定义装配实验会话服务与路由，供测试在临时根目录上独立挂载。"""
    from lab_workflows.experiments import get_experiment

    from .session_factory import service_for

    return service_for(get_experiment(experiment_id), root, manager)

# `backend/__main__.main()` 会把硬件策略写入模块级 `manager` 单例；测试里调用启动入口后
# 必须恢复，否则同一 worker 的后续用例被 `_dev_backend()` 判成开发后端，历史运行改名、
# 删除被 403 `dev_data_protected` 拒绝。单独跑某一文件时不会遇到，`-n auto` 多文件混跑才复现。
_MANAGER_SINGLETON_ATTRS = ("hardware_policy", "data_write_policy")


def _loaded_main():
    """仅在后端主模块已被加载时返回，避免 xdist 主控与未用到它的用例提前触发全量导入。"""
    return sys.modules.get("GUI.backend.main") or sys.modules.get("backend.main")


@pytest.fixture(autouse=True)
def isolate_backend_manager_singleton():
    """每个后端用例结束后恢复 `manager` 单例的策略字段。"""
    before = _loaded_main()
    saved = (
        {name: getattr(before.manager, name) for name in _MANAGER_SINGLETON_ATTRS}
        if before is not None
        else {name: None for name in _MANAGER_SINGLETON_ATTRS}
    )
    yield
    after = _loaded_main()
    if after is not None:
        for name, value in saved.items():
            setattr(after.manager, name, value)
