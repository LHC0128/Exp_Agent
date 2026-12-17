"""离线分析写入边界：真实低完整性复现、自动触发与可操作报错。"""
from __future__ import annotations

import ast
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from test_support import scaled_timeout
from . import write_access
from .write_access import RunDirectoryNotWritable, require_writable_run_directory

ROOT = Path(__file__).resolve().parents[1]

_LOW_INTEGRITY_CHILD = r'''
import ctypes
import json
import sys
from ctypes import wintypes
from pathlib import Path

from lab_workflows.staged_workflow import StagedAnalysis
from lab_workflows.write_access import RunDirectoryNotWritable


def lower_to_low():
    advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.GetCurrentProcess.restype = wintypes.HANDLE
    token = wintypes.HANDLE()
    advapi32.OpenProcessToken.argtypes = [wintypes.HANDLE, wintypes.DWORD, ctypes.POINTER(wintypes.HANDLE)]
    advapi32.OpenProcessToken.restype = wintypes.BOOL
    if not advapi32.OpenProcessToken(kernel32.GetCurrentProcess(), 0x0008 | 0x0080, ctypes.byref(token)):
        raise ctypes.WinError(ctypes.get_last_error())
    advapi32.ConvertStringSidToSidW.argtypes = [wintypes.LPCWSTR, ctypes.POINTER(ctypes.c_void_p)]
    advapi32.ConvertStringSidToSidW.restype = wintypes.BOOL
    sid = ctypes.c_void_p()
    if not advapi32.ConvertStringSidToSidW("S-1-16-4096", ctypes.byref(sid)):
        raise ctypes.WinError(ctypes.get_last_error())

    class SidAndAttributes(ctypes.Structure):
        _fields_ = [("Sid", ctypes.c_void_p), ("Attributes", wintypes.DWORD)]

    class TokenMandatoryLabel(ctypes.Structure):
        _fields_ = [("Label", SidAndAttributes)]

    advapi32.GetLengthSid.argtypes = [ctypes.c_void_p]
    advapi32.GetLengthSid.restype = wintypes.DWORD
    advapi32.SetTokenInformation.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
    advapi32.SetTokenInformation.restype = wintypes.BOOL
    label = TokenMandatoryLabel()
    label.Label.Sid = sid.value
    label.Label.Attributes = 0x20
    if not advapi32.SetTokenInformation(token, 25, ctypes.byref(label),
                                         ctypes.sizeof(label) + advapi32.GetLengthSid(sid.value)):
        raise ctypes.WinError(ctypes.get_last_error())
    kernel32.LocalFree.argtypes = [ctypes.c_void_p]
    kernel32.LocalFree(sid)
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel32.CloseHandle(token)


run_dir = Path(sys.argv[1])
results = run_dir / "results"
report = {}
lower_to_low()
try:
    (results / "before_probe").mkdir()
except PermissionError as exc:
    report.update(raw_error=type(exc).__name__, raw_winerror=exc.winerror, raw_errno=exc.errno)

try:
    class Boundary:
        pass
    Boundary.run_dir = run_dir
    StagedAnalysis.execute(Boundary(), [])
except RunDirectoryNotWritable as exc:
    report.update(guard_error=type(exc).__name__, guard_message=str(exc))
print(json.dumps(report, ensure_ascii=False))
'''


def test_real_low_integrity_reproduces_original_denial_and_explains_fix(tmp_path):
    if os.name != "nt":
        pytest.skip("Windows 完整性级别回归仅在 Windows 执行")
    run_dir = tmp_path / "run"
    results = run_dir / "results"
    results.mkdir(parents=True)
    environment = os.environ | {"PYTHONUTF8": "1", "PYTHONIOENCODING": "utf-8"}
    completed = subprocess.run(
        [sys.executable, "-c", _LOW_INTEGRITY_CHILD, str(run_dir)],
        cwd=ROOT, env=environment, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=scaled_timeout(30),
    )
    assert completed.returncode == 0, completed.stderr
    report = json.loads(completed.stdout.strip().splitlines()[-1])
    assert report["raw_error"] == "PermissionError"
    assert report["raw_winerror"] == 5 and report["raw_errno"] == 13
    assert report["guard_error"] == "RunDirectoryNotWritable"
    message = report["guard_message"]
    assert "完整性级别为 Low" in message
    assert f'icacls "{ROOT}" /setintegritylevel (OI)(CI)M /T /C' in message
    assert "不要改用临时目录或镜像分析后复制回运行目录" in message
    assert list(results.iterdir()) == []


def test_writable_run_directory_passes_and_cleans_up(tmp_path):
    run_dir = tmp_path / "run"
    results = run_dir / "results"
    results.mkdir(parents=True)
    require_writable_run_directory(run_dir)
    assert list(results.iterdir()) == []


def test_write_denial_at_medium_integrity_is_also_actionable(tmp_path, monkeypatch):
    run_dir = tmp_path / "run"
    results = run_dir / "results"
    results.mkdir(parents=True)
    monkeypatch.setattr(write_access, "_integrity_level", lambda: (0x2000, "Medium"))

    def deny(*args, **kwargs):
        raise PermissionError(13, "拒绝访问")

    monkeypatch.setattr(write_access.tempfile, "TemporaryDirectory", deny)
    with pytest.raises(RunDirectoryNotWritable) as caught:
        require_writable_run_directory(run_dir)
    message = str(caught.value)
    assert "当前解释器完整性级别：Medium" in message
    assert "icacls" in message and "不要改用临时目录或镜像分析后复制回运行目录" in message
    assert list(results.iterdir()) == []


def test_every_analysis_execute_entry_checks_write_access():
    entries = []
    for path in (ROOT / "lab_workflows").rglob("*.py"):
        if path.name.startswith("test_") or path.name == "write_access.py":
            continue
        if not ("analysis" in path.name or path.name == "staged_workflow.py"):
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for cls in (node for node in ast.walk(tree) if isinstance(node, ast.ClassDef)):
            if cls.name != "StagedAnalysis" and "Analysis" not in cls.name:
                continue
            for fn in cls.body:
                if isinstance(fn, ast.FunctionDef) and fn.name == "execute":
                    called = {node.id for node in ast.walk(fn) if isinstance(node, ast.Name)}
                    entries.append((str(path.relative_to(ROOT)), cls.name, "require_writable_run_directory" in called))
    assert len(entries) >= 11
    unguarded = [f"{path}::{cls}.execute" for path, cls, guarded in entries if not guarded]
    assert unguarded == []
