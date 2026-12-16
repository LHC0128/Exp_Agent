"""离线分析直写运行目录前的完整性检查。"""
from __future__ import annotations

import os
import re
import subprocess
import tempfile
from pathlib import Path

_LABELS = {0x0000: "Untrusted", 0x1000: "Low", 0x2000: "Medium", 0x3000: "High", 0x4000: "System"}


class RunDirectoryNotWritable(PermissionError):
    """当前进程不能直接写入运行目录。"""


def _integrity_level() -> tuple[int | None, str | None]:
    if os.name != "nt":
        return None, None
    result = subprocess.run(
        ["whoami", "/groups"], capture_output=True, text=True, encoding="utf-8",
        errors="replace", timeout=10, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    match = re.search(r"S-1-16-(\d+)", result.stdout or "")
    if result.returncode != 0 or match is None:
        return None, "Unknown"
    rid = int(match.group(1))
    return rid, _LABELS.get(rid, f"RID 0x{rid:04X}")


def _remediation() -> str:
    repo = Path(__file__).resolve().parents[1]
    if os.name == "nt":
        return (
            f'在可写的 Medium PowerShell 中执行：icacls "{repo}" /setintegritylevel (OI)(CI)M /T /C，'
            "然后用新启动的日常解释器重试本分析。不要改用临时目录或镜像分析后复制回运行目录。"
        )
    return "修复运行目录写入权限后用日常解释器直接重试本分析。不要改用临时目录或镜像分析后复制回运行目录。"


def require_writable_run_directory(run_dir: str | Path) -> None:
    """离线分析开始前确认当前进程可在运行目录创建文件与目录。"""
    run_dir = Path(run_dir).resolve()
    if not run_dir.is_dir():
        raise RunDirectoryNotWritable(f"运行目录不存在：{run_dir}")
    rid, label = _integrity_level()
    if rid is not None and rid < 0x2000:
        raise RunDirectoryNotWritable(
            f"离线分析无法直接写入运行目录：{run_dir}\n"
            f"当前解释器完整性级别为 {label}，低于运行目录所需的 Medium。\n{_remediation()}"
        )
    target = run_dir / "results" if (run_dir / "results").is_dir() else run_dir
    try:
        with tempfile.TemporaryDirectory(prefix=".analysis_write_probe_", dir=target) as temporary:
            Path(temporary, "probe.tmp").write_text("probe", encoding="utf-8")
    except PermissionError as exc:
        raise RunDirectoryNotWritable(
            f"离线分析无法直接写入运行目录：{run_dir}\n"
            f"当前解释器完整性级别：{label or '非 Windows'}；{type(exc).__name__}: {exc}\n{_remediation()}"
        ) from exc
