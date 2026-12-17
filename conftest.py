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
    """未显式指定 `--basetemp` 时分配独立系统临时目录，避免并发 pytest 进程互删 `pytest-of-<user>`。"""
    if not hasattr(config, "workerinput") and not getattr(config.option, "basetemp", None):
        temp_dir = TemporaryDirectory(prefix="exp-agent-pytest-")
        config.option.basetemp = str(Path(temp_dir.name) / "tmp")
        config._exp_agent_basetemp = temp_dir


def pytest_unconfigure(config):
    """退出时尽力清理本轮自动分配的 basetemp；残留占用不覆盖真实测试结论。"""
    temp_dir = getattr(config, "_exp_agent_basetemp", None)
    if temp_dir is not None:
        delattr(config, "_exp_agent_basetemp")
        try:
            temp_dir.cleanup()
        except OSError:
            return
