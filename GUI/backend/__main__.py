"""原子磁力仪 FastAPI 后端启动入口。"""

from __future__ import annotations

import argparse
import ctypes
import os
import sys
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Sequence

import uvicorn

import hardware_gate

from .jobs import manager, require_hardware_mode
from .job_ledger import JobLedger
from . import main as backend_main
from .main import app
from .server_runtime import Server


ROOT = backend_main.ROOT
_INITIAL_ROOT = ROOT


HOST = "127.0.0.1"
LAB_PORT = 8000
DEV_DEFAULT_PORT = 8100
PORT_ENV = "LAB_BACKEND_PORT"
_WATCH_INTERVAL_S = 0.5
_SYNCHRONIZE = 0x00100000
_WAIT_TIMEOUT = 0x00000102


def _parse_options(argv: Sequence[str]) -> argparse.Namespace:
    # 不使用 add_help，避免测试运行器的参数被入口误当成帮助请求。
    parser = argparse.ArgumentParser(prog="python -m backend", add_help=False)
    parser.add_argument("--log-file", type=Path)
    parser.add_argument("--stop-file", type=Path)
    parser.add_argument("--parent-pid", type=int)
    options, _ = parser.parse_known_args(argv)
    return options


def resolve_port(environ=os.environ) -> int:
    """运行目录固定 8000（发布脚本据此查空闲）；开发目录默认 8100，可经 LAB_BACKEND_PORT 改，但不得占 8000。"""
    lab = hardware_gate.hardware_allowed()
    text = environ.get(PORT_ENV, "").strip()
    port = int(text) if text else (LAB_PORT if lab else DEV_DEFAULT_PORT)
    if not 1024 <= port <= 65535:
        raise SystemExit(f"{PORT_ENV}={text} 不是有效端口（1024–65535）")
    if lab and port != LAB_PORT:
        raise SystemExit(f"运行目录后端必须使用 {LAB_PORT} 端口，当前 {PORT_ENV}={text}")
    if not lab and port == LAB_PORT:
        raise SystemExit(f"开发目录后端不能使用运行目录专用的 {LAB_PORT} 端口")
    return port


def _redirect_output(log_file: Path) -> None:
    log_file.parent.mkdir(parents=True, exist_ok=True)
    stream = log_file.open("a", encoding="utf-8", buffering=1)
    stamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    stream.write(f"\n===== {stamp} backend start pid={os.getpid()} =====\n")
    stream.flush()
    sys.stdout = stream
    sys.stderr = stream


def _process_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    if os.name == "nt":
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.OpenProcess.argtypes = (ctypes.c_uint32, ctypes.c_int, ctypes.c_uint32)
        kernel32.OpenProcess.restype = ctypes.c_void_p
        kernel32.WaitForSingleObject.argtypes = (ctypes.c_void_p, ctypes.c_uint32)
        kernel32.WaitForSingleObject.restype = ctypes.c_uint32
        kernel32.CloseHandle.argtypes = (ctypes.c_void_p,)
        handle = kernel32.OpenProcess(_SYNCHRONIZE, False, pid)
        if not handle:
            return False
        try:
            return kernel32.WaitForSingleObject(handle, 0) == _WAIT_TIMEOUT
        finally:
            kernel32.CloseHandle(handle)
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def _watch_exit(
    application,
    stop_file: Path | None,
    parent_pid: int | None,
    stop_requested: threading.Event,
) -> None:
    """停止文件出现或启动器退出时，请求服务走正常收尾。"""
    while True:
        if stop_file is not None and stop_file.exists():
            break
        if parent_pid is not None and not _process_alive(parent_pid):
            break
        time.sleep(_WATCH_INTERVAL_S)
    stop_requested.set()
    while True:
        server = getattr(application.state, "uvicorn_server", None)
        if server is not None:
            server.should_exit = True
            return
        time.sleep(0.05)


def _restart_arguments(options: argparse.Namespace) -> list[str]:
    arguments: list[str] = []
    if options.log_file is not None:
        arguments += ["--log-file", str(options.log_file)]
    if options.stop_file is not None:
        arguments += ["--stop-file", str(options.stop_file)]
    if options.parent_pid is not None:
        arguments += ["--parent-pid", str(options.parent_pid)]
    return arguments


def _configure_job_ledger() -> bool:
    """启动入口挂接持久任务台账并恢复中断记录；不创建空库，直接导入不触发。"""
    if manager.ledger is not None:
        manager.recover_from_ledger()
        return False
    root = ROOT if ROOT != _INITIAL_ROOT else backend_main.ROOT
    path = Path(root) / "tmp" / "gui_jobs" / "jobs.sqlite3"
    manager.attach_ledger(JobLedger(path))
    manager.recover_from_ledger()
    return True


def main(argv: Sequence[str] | None = None) -> None:
    """启动后端，并支持从运行中的服务优雅自重启。"""
    options = _parse_options(sys.argv[1:] if argv is None else argv)
    # 只有经启动入口运行的后端才按目录门控拒绝硬件任务（开发目录在入队前拒绝）。
    manager.hardware_policy = require_hardware_mode
    if not hardware_gate.hardware_allowed():
        # 开发后端：分析/对比写入前确认运行目录没在采集同类数据。
        from .main import check_lab_data_idle
        manager.data_write_policy = check_lab_data_idle
    if options.log_file is not None:
        _redirect_output(options.log_file)
    port = resolve_port()
    stop_requested = threading.Event()
    if options.stop_file is not None or options.parent_pid is not None:
        threading.Thread(
            target=_watch_exit,
            args=(app, options.stop_file, options.parent_pid, stop_requested),
            name="backend-exit-watch",
            daemon=True,
        ).start()
    attached_ledger = _configure_job_ledger()
    try:
        while True:
            app.state.restart_requested = False
            server = Server(
                uvicorn.Config(app, host=HOST, port=port, reload=False),
                manager,
            )
            app.state.uvicorn_server = server
            if stop_requested.is_set():
                server.should_exit = True
            server.run()
            if stop_requested.is_set() or not app.state.restart_requested:
                return
            os.execv(
                sys.executable,
                [sys.executable, "-m", "backend", *_restart_arguments(options)],
            )
    finally:
        if attached_ledger:
            manager.attach_ledger(None)


if __name__ == "__main__":
    main()
