"""共享测试等待倍率、进程树清理与根 conftest 隔离契约。"""

from __future__ import annotations

import os
from pathlib import Path
import subprocess
import sys
import tempfile
from types import SimpleNamespace

import pytest

import conftest as root_conftest
import test_support


def test_scaled_timeout_defaults_cap_and_overrides(monkeypatch):
    monkeypatch.delenv(test_support.TIMEOUT_SCALE_ENV, raising=False)
    monkeypatch.delenv(test_support.TIMEOUT_CAP_ENV, raising=False)
    assert test_support.timeout_scale() == 8.0
    assert test_support.timeout_cap() == 240.0
    assert test_support.scaled_timeout(5) == 40.0
    assert test_support.scaled_timeout(30) == 240.0
    assert test_support.scaled_timeout(180) == 240.0
    assert test_support.scaled_timeout(180, max_seconds=120) == 120.0
    assert test_support.scaled_timeout(60, max_seconds=None) == 480.0

    monkeypatch.setenv(test_support.TIMEOUT_SCALE_ENV, "2.5")
    monkeypatch.setenv(test_support.TIMEOUT_CAP_ENV, "100")
    assert test_support.scaled_timeout(30) == 75.0
    assert test_support.scaled_timeout(60) == 100.0
    assert test_support.scaled_timeout(60, max_seconds=None) == 150.0


@pytest.mark.parametrize("raw", ["0", "-1", "nan", "inf", "-inf", "abc"])
def test_invalid_timeout_env_and_max_seconds_rejected(monkeypatch, raw):
    monkeypatch.setenv(test_support.TIMEOUT_SCALE_ENV, raw)
    with pytest.raises(ValueError):
        test_support.timeout_scale()
    monkeypatch.delenv(test_support.TIMEOUT_SCALE_ENV, raising=False)

    monkeypatch.setenv(test_support.TIMEOUT_CAP_ENV, raw)
    with pytest.raises(ValueError):
        test_support.timeout_cap()
    monkeypatch.delenv(test_support.TIMEOUT_CAP_ENV, raising=False)

    with pytest.raises(ValueError):
        test_support.scaled_timeout(10, max_seconds=float("nan"))
    with pytest.raises(ValueError):
        test_support.scaled_timeout(10, max_seconds=0)


def test_terminate_process_tree_reaps_running_child_and_ignores_exited():
    proc = subprocess.Popen([sys.executable, "-B", "-S", "-c", "import time; time.sleep(30)"])
    try:
        assert proc.poll() is None
        test_support.terminate_process_tree(proc, grace_s=1.0)
        assert proc.poll() is not None
        # 已退出进程再次调用应快速幂等返回。
        test_support.terminate_process_tree(proc, grace_s=0.1)
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=5)


def test_root_conftest_blas_threads_and_isolated_basetemp(tmp_path):
    import hardware_gate
    import lab_workflows

    repo_root = Path(root_conftest.__file__).resolve().parent
    assert Path(hardware_gate.__file__).resolve().is_relative_to(repo_root / "src")
    assert Path(lab_workflows.__file__).resolve().is_relative_to(repo_root)

    # 在临时工作目录下启动的默认子进程也应通过 PYTHONPATH 优先解析当前工作树，不回落到主仓 editable 路径。
    probe = subprocess.run(
        [
            sys.executable,
            "-B",
            "-c",
            "import hardware_gate, lab_workflows; print(hardware_gate.__file__); print(lab_workflows.__file__)",
        ],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=test_support.scaled_timeout(30),
        check=True,
    )
    hw_file, lw_file = [Path(line).resolve() for line in probe.stdout.strip().splitlines()[-2:]]
    assert hw_file.is_relative_to(repo_root / "src")
    assert lw_file.is_relative_to(repo_root)

    assert root_conftest.AUTO_WORKER_LIMIT == 6
    for key in (
        "OPENBLAS_NUM_THREADS",
        "OMP_NUM_THREADS",
        "MKL_NUM_THREADS",
        "NUMEXPR_NUM_THREADS",
        "VECLIB_MAXIMUM_THREADS",
    ):
        assert os.environ.get(key) == "1"

    config = SimpleNamespace(option=SimpleNamespace(basetemp=None))
    root_conftest.pytest_configure(config)
    try:
        basetemp = Path(config.option.basetemp)
        assert basetemp.parent.name.startswith("exp-agent-pytest-")
        assert Path(tempfile.gettempdir()).resolve() in basetemp.resolve().parents
    finally:
        root_conftest.pytest_unconfigure(config)
    assert not basetemp.parent.exists()

    explicit = SimpleNamespace(option=SimpleNamespace(basetemp="C:/explicit/tmp"))
    root_conftest.pytest_configure(explicit)
    assert explicit.option.basetemp == "C:/explicit/tmp"
    assert not hasattr(explicit, "_exp_agent_basetemp")
    root_conftest.pytest_unconfigure(explicit)
