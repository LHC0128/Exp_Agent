"""入库文档路径守卫：README、AGENTS 与 docs/experiments 引用的仓库路径必须存在。

检查反引号与相对链接中的仓库根路径；跳过 `.agents/` 本地协作资产和 git 忽略的路径
（本地排除的 `docs/` 文件、运行时 `data/`、`results/` 与构建产物）。
"""

from __future__ import annotations

import re
import subprocess
from pathlib import Path
from urllib.parse import unquote

import pytest

from test_support import scaled_timeout
ROOT = Path(__file__).resolve().parent.parent

DOC_PATHS = ("README.md", "AGENTS.md", "docs/experiments/*.md")
REPO_PREFIXES = (
    "src/", "lab_workflows/", "experiments/", "GUI/", "params/", "tools/",
    "old/", "docs/", "scripts/", "examples/", "constraints/", "research/",
)
LOCAL_PREFIXES = (".agents/",)
# 归档实验说明提到但按约定不再创建的默认参数文件。
ALLOWED_MISSING = frozenset({"params/experiments/xy-dc-voltage-calibration.yaml"})
LINK = re.compile(r"\[[^\]]*\]\(([^)]+)\)")
CODE = re.compile(r"`([^`\n]+)`")
PLACEHOLDER_CHARS = frozenset("<>*?{}|$[]")
TRIM = ".,;:!?\"'，。；：、）)」；"

_IGNORED: dict[str, bool] = {}


def _tracked_documents() -> list[Path]:
    result = subprocess.run(
        ["git", "ls-files", "-z", "--", *DOC_PATHS],
        cwd=ROOT, capture_output=True, timeout=scaled_timeout(30), check=True,
    )
    return [ROOT / name for name in result.stdout.decode("utf-8").split("\0") if name]


def _ignored(rel: str) -> bool:
    if rel not in _IGNORED:
        result = subprocess.run(
            ["git", "check-ignore", "--", rel, rel + "/"],
            cwd=ROOT, stdout=subprocess.DEVNULL, timeout=scaled_timeout(30),
        )
        _IGNORED[rel] = result.returncode == 0
    return _IGNORED[rel]


def _link_target(doc: Path, target: str) -> str | None:
    """把相对链接解析为仓库根相对路径；外部链接与仓库外目标返回 None。"""
    if target.startswith("<") and target.endswith(">"):
        target = target[1:-1]
    if target.startswith(("http://", "https://", "mailto:", "#")):
        return None
    target = target.split("#", 1)[0]
    if not target:
        return None
    resolved = (doc.parent / unquote(target).replace("\\", "/")).resolve()
    try:
        return resolved.relative_to(ROOT.resolve()).as_posix()
    except ValueError:
        return None


def _code_path(token: str) -> str | None:
    """从反引号片段中提取仓库根相对路径；不是仓库路径或含占位符时返回 None。"""
    token = token.strip().strip(TRIM)
    if not token:
        return None
    token = token.replace("\\", "/").strip(TRIM)
    if token.startswith("./"):
        token = token[2:]
    token = re.sub(r":\d+$", "", token).split("#", 1)[0]
    if not token or any(char in PLACEHOLDER_CHARS for char in token):
        return None
    if not token.startswith(REPO_PREFIXES):
        return None
    return token.rstrip("/")


def _missing_references() -> list[str]:
    problems: list[str] = []
    root = ROOT.resolve()
    for doc in _tracked_documents():
        rel_doc = doc.resolve().relative_to(root).as_posix()
        text = doc.read_text(encoding="utf-8-sig")
        for lineno, line in enumerate(text.splitlines(), 1):
            for match in LINK.finditer(line):
                rel = _link_target(doc, match.group(1).strip())
                if rel is None or rel.startswith(LOCAL_PREFIXES) or rel in ALLOWED_MISSING:
                    continue
                if not (ROOT / rel).exists() and not _ignored(rel):
                    problems.append(f"{rel_doc}:{lineno}: 相对链接目标不存在：{rel}")
            for match in CODE.finditer(line):
                for word in match.group(1).split():
                    rel = _code_path(word)
                    if rel is None or rel.startswith(LOCAL_PREFIXES) or rel in ALLOWED_MISSING:
                        continue
                    if not (ROOT / rel).exists() and not _ignored(rel):
                        problems.append(f"{rel_doc}:{lineno}: 反引号路径不存在：{rel}")
    return problems


def test_tracked_document_paths_exist() -> None:
    """入库文档引用的仓库路径都必须存在。"""
    assert _tracked_documents(), "git ls-files 未返回入库文档"
    problems = _missing_references()
    if problems:
        pytest.fail("入库文档引用了不存在的仓库路径：\n" + "\n".join(problems))
