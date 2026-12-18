"""仓库级 pytest 配置：限制 `-n auto` 并行进程数、收敛数值库线程并隔离并发临时目录。"""

from __future__ import annotations

import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory

# 联接虚拟环境里的 editable 查找器固定指向主仓库；测试进程与子进程优先把当前工作树与 src/ 放到路径最前。
_REPO_ROOT = Path(__file__).resolve().parent
_PRIORITY_PATHS = (str(_REPO_ROOT), str(_REPO_ROOT / "src"))
for _entry in reversed(_PRIORITY_PATHS):
    if _entry not in sys.path:
        sys.path.insert(0, _entry)

_PRIORITY_KEYS = {os.path.normcase(item) for item in _PRIORITY_PATHS}
_EXISTING_PYTHONPATH = [item for item in os.environ.get("PYTHONPATH", "").split(os.pathsep) if item]
os.environ["PYTHONPATH"] = os.pathsep.join([
    *_PRIORITY_PATHS,
    *[item for item in _EXISTING_PYTHONPATH if os.path.normcase(item) not in _PRIORITY_KEYS],
])

# 每个 xdist worker 与子进程导入 numpy/scipy 时若各自拉起全核 BLAS 线程池，会严重放大切换开销；
# 测试进程在导入数值库前默认收束为单线程（允许外部环境变量显式覆盖）。
for _env_key in (
    "OPENBLAS_NUM_THREADS",
    "OMP_NUM_THREADS",
    "MKL_NUM_THREADS",
    "NUMEXPR_NUM_THREADS",
    "VECLIB_MAXIMUM_THREADS",
):
    os.environ.setdefault(_env_key, "1")

# 每个 xdist worker 都会独立导入 numpy/scipy/matplotlib/FastAPI；按满核数启动会占满 CPU，
# 并把依赖真实时间的异步用例拖过超时线。显式 `-n <数量>` 不经过此钩子，照常生效。
AUTO_WORKER_LIMIT = 6


def pytest_xdist_auto_num_workers(config):
    """`-n auto`/`-n logical` 时取 min(核数, 上限)；设置了 PYTEST_XDIST_AUTO_NUM_WORKERS 则交给 xdist 默认处理。"""
    if os.environ.get("PYTEST_XDIST_AUTO_NUM_WORKERS"):
        return None
    return max(1, min(os.cpu_count() or 1, AUTO_WORKER_LIMIT))


def pytest_configure(config):
    """主控进程：未显式指定 `--basetemp` 时分配独立系统临时目录，避免并发 pytest 进程互删 `pytest-of-<user>`；
    `-n` 的 load 调度未显式指定 `--maxschedchunk` 时每次只派一个用例。

    xdist 默认把相邻的几十个用例整块派给同一 worker，同文件的真实子进程用例会压在一个 worker 上，
    收尾阶段只剩它在跑。逐个派发配合 `slow` 用例先收集（见 `pytest_collection_modifyitems`），
    让慢用例先在各 worker 间摊开、快用例填尾。
    """
    if hasattr(config, "workerinput"):
        return
    if not getattr(config.option, "basetemp", None):
        temp_dir = TemporaryDirectory(prefix="exp-agent-pytest-")
        config.option.basetemp = str(Path(temp_dir.name) / "tmp")
        config._exp_agent_basetemp = temp_dir
    if getattr(config.option, "dist", "no") == "load" and getattr(config.option, "maxschedchunk", 0) is None:
        config.option.maxschedchunk = 1


def pytest_collection_modifyitems(config, items):
    """xdist worker 上把标记 `slow` 的用例稳定地移到最前，供主控逐个优先派发；单进程运行保持原顺序。

    各 worker 收集顺序必须一致，这里只做确定的稳定分组，不按耗时或随机排序。
    """
    if not hasattr(config, "workerinput"):
        return
    items[:] = sorted(items, key=lambda item: item.get_closest_marker("slow") is None)


def pytest_unconfigure(config):
    """退出时尽力清理本轮自动分配的 basetemp；残留占用不覆盖真实测试结论。"""
    temp_dir = getattr(config, "_exp_agent_basetemp", None)
    if temp_dir is not None:
        delattr(config, "_exp_agent_basetemp")
        try:
            temp_dir.cleanup()
        except OSError:
            return
