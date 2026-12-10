"""扫描与重复块检测：遍历仓库读取源码，按窗口比较跨文件重复代码。"""

from __future__ import annotations

import hashlib
import os
from dataclasses import dataclass
from collections import defaultdict
from pathlib import Path
import re

# 生成文件不参与度量：它们由 OpenAPI 导出生成，行数不反映可维护性。
GENERATED_FILES = ("GUI/frontend/src/types/openapi.d.ts",)


# 归档、运行数据、厂商资料与外部依赖目录：不是本仓库维护的代码。
EXCLUDED_DIR_NAMES = frozenset({
    "old", "data", "results", "tmp", "manuals", "agent_exp_env", "node_modules",
    "dist", "build", "venv", "__pycache__", "exp_agent.egg-info",
    "site-packages", ".tox", ".mypy_cache", ".ruff_cache", ".pytest_cache", ".scratch",
})


# 引用扫描额外包含归档与示例代码，但不读运行数据与厂商资料。
REFERENCE_EXCLUDED_DIR_NAMES = EXCLUDED_DIR_NAMES - {"old"}


PYTHON_SUFFIX = ".py"


FRONTEND_SUFFIXES = frozenset({".ts", ".tsx", ".js", ".jsx", ".vue"})


CONFIG_SUFFIXES = frozenset({".yaml", ".yml", ".toml", ".ps1", ".sh", ".cfg", ".ini"})


SOURCE_SUFFIXES = frozenset({PYTHON_SUFFIX, *FRONTEND_SUFFIXES})


REFERENCE_SUFFIXES = frozenset({*SOURCE_SUFFIXES, *CONFIG_SUFFIXES, ".ipynb"})


_IMPORT_LINE = re.compile(
    r"^(?:import\b|from\b.*\bimport\b|from\s+['\"]|export\s+(?:type\s+)?(?:\{|\*)"
    r"|import\s+type\b|\}\s+from\s+['\"])"
)


@dataclass(frozen=True)
class SourceFile:
    """参与代码度量的一个源码文件。"""

    path: Path
    rel: str  # 相对扫描根目录的 POSIX 路径
    language: str  # python 或 frontend
    category: str  # production 或 test
    lines: int
    text: str

    @property
    def area(self) -> str:
        return _area(self.rel)


@dataclass(frozen=True)
class DuplicateBlock:
    """同一段代码在多个生产文件中出现的重复块。"""

    language: str
    lines: int
    files: tuple[str, ...]
    occurrences: tuple[tuple[str, int, int], ...]  # (相对路径, 起始行, 结束行)
    preview: tuple[str, ...]


def _area(rel: str) -> str:
    parts = rel.split("/")
    if parts[0] == "lab_workflows":
        return "/".join(parts[:2]) if parts[1:2] == ["experiment_modules"] else (
            f"lab_workflows/{parts[1]}" if parts[1:2] == ["steps"] else "lab_workflows"
        )
    if parts[0] in {"scripts", "GUI"} and len(parts) > 1:
        return "/".join(parts[:2])
    return parts[0]


def _is_generated(rel: str) -> bool:
    return any(rel == marker or rel.endswith("/" + marker) for marker in GENERATED_FILES)


def _is_test_name(name: str) -> bool:
    return (
        name.startswith("test_")
        or name == "conftest.py"
        or ".test." in name
        or ".spec." in name
    )


def _read_text(path: Path) -> str | None:
    try:
        return path.read_text(encoding="utf-8-sig", errors="replace")
    except OSError:
        return None


def walk_repository(
    root: Path,
) -> tuple[list[SourceFile], list[tuple[str, str]], list[str]]:
    """一次遍历读取源码与引用文本，返回源码文件、引用文本与警告。"""
    sources: list[SourceFile] = []
    references: list[tuple[str, str]] = []
    warnings: list[str] = []
    for dirpath, dirnames, filenames in os.walk(root):
        relative_dir = Path(dirpath).relative_to(root)
        dirnames[:] = sorted(
            name for name in dirnames
            if not name.startswith(".") and name not in REFERENCE_EXCLUDED_DIR_NAMES
        )
        for name in sorted(filenames):
            suffix = Path(name).suffix.lower()
            if suffix not in REFERENCE_SUFFIXES:
                continue
            path = Path(dirpath) / name
            rel = (relative_dir / name).as_posix()
            if _is_generated(rel):
                continue
            text = _read_text(path)
            if text is None:
                warnings.append(f"{rel} 读取失败，跳过")
                continue
            references.append((rel, text))
            if suffix not in SOURCE_SUFFIXES:
                continue
            if any(part in EXCLUDED_DIR_NAMES for part in relative_dir.parts):
                continue
            sources.append(SourceFile(
                path=path,
                rel=rel,
                language="python" if suffix == PYTHON_SUFFIX else "frontend",
                category="test" if _is_test_name(name) else "production",
                lines=len(text.splitlines()),
                text=text,
            ))
    return sources, references, warnings


def _significant_lines(text: str) -> list[tuple[int, str]]:
    """取比较用的有效行：去行首尾空白，跳过空行、纯注释行与 import 行。"""
    result: list[tuple[int, str]] = []
    for number, raw in enumerate(text.splitlines(), 1):
        line = raw.strip()
        if not line or line.startswith("#") or _IMPORT_LINE.match(line):
            continue
        result.append((number, line))
    return result


def _substantive(line: str) -> bool:
    """有效行是否含足够标识符内容，避免把纯括号/纯符号窗口当成重复代码。"""
    return sum(1 for char in line if char.isalnum()) >= 2


def _window(lines: list[tuple[int, str]], start: int, size: int) -> tuple[str, ...]:
    return tuple(line for _, line in lines[start:start + size])


def _qualify_windows(
    candidates: list[SourceFile],
    source_lines: dict[str, list[tuple[int, str]]],
    *,
    window: int,
    min_files: int,
) -> dict[tuple[str, ...], tuple[str, ...]]:
    """返回达到文件数阈值的窗口及其出现文件集合。"""
    files_by_window: dict[tuple[str, ...], list[int]] = {}
    for file_index, item in enumerate(candidates):
        lines = source_lines[item.rel]
        total = len(lines) - window + 1
        seen: set[tuple[str, ...]] = set()
        for start in range(max(total, 0)):
            key = _window(lines, start, window)
            if key in seen:
                continue
            seen.add(key)
            files_by_window.setdefault(key, []).append(file_index)
    return {
        key: tuple(sorted(candidates[index].rel for index in indexes))
        for key, indexes in files_by_window.items()
        if len(indexes) >= min_files
    }


def _merge_windows(
    candidates: list[SourceFile],
    source_lines: dict[str, list[tuple[int, str]]],
    qualified: dict[tuple[str, ...], tuple[str, ...]],
    *,
    window: int,
) -> list[DuplicateBlock]:
    """把同一文件内连续且文件集合一致的窗口并成最大块，并按内容去重。"""
    blocks: dict[tuple[tuple[str, ...], str], dict] = {}
    for item in candidates:
        lines = source_lines[item.rel]
        total = len(lines) - window + 1
        start = 0
        while start < max(total, 0):
            shared = qualified.get(_window(lines, start, window))
            if shared is None:
                start += 1
                continue
            end = start
            while end + 1 < total:
                if qualified.get(_window(lines, end + 1, window)) != shared:
                    break
                end += 1
            _record_block(blocks, item, lines, shared, start, end, window)
            start = end + 1
    return [
        DuplicateBlock(
            language=record["language"],
            lines=record["lines"],
            files=record["files"],
            occurrences=tuple(sorted(record["occurrences"])),
            preview=tuple(line[:120] for line in record["preview"]),
        )
        for record in blocks.values()
    ]


def _record_block(
    blocks: dict[tuple[tuple[str, ...], str], dict],
    item: SourceFile,
    lines: list[tuple[int, str]],
    shared: tuple[str, ...],
    start: int,
    end: int,
    window: int,
) -> None:
    block_lines = [line for _, line in lines[start:end + window]]
    substantive = sum(1 for line in block_lines if _substantive(line))
    if substantive < max(3, len(block_lines) // 2):
        return
    content = "\x00".join(block_lines).encode("utf-8")
    signature = (shared, hashlib.sha1(content).hexdigest())
    record = blocks.setdefault(signature, {
        "language": item.language,
        "lines": len(block_lines),
        "files": shared,
        "occurrences": [],
        "preview": tuple(block_lines[:3]),
    })
    record["occurrences"].append((item.rel, lines[start][0], lines[end + window - 1][0]))


def _insert_interval(intervals: list[tuple[int, int]], start: int, end: int) -> None:
    """把区间并入有序区间表，相邻或重叠区间合并。"""
    intervals.append((start, end))
    intervals.sort()
    merged: list[tuple[int, int]] = []
    for left, right in intervals:
        if merged and left <= merged[-1][1] + 1:
            merged[-1] = (merged[-1][0], max(merged[-1][1], right))
        else:
            merged.append((left, right))
    intervals[:] = merged


def _drop_covered_blocks(blocks: list[DuplicateBlock]) -> list[DuplicateBlock]:
    """去掉已被更大重复块完全覆盖的片段，同一区域只报告一次。"""
    covered: dict[str, list[tuple[int, int]]] = defaultdict(list)

    def is_covered(path: str, start: int, end: int) -> bool:
        return any(left <= start and end <= right for left, right in covered.get(path, ()))

    kept: list[DuplicateBlock] = []
    for block in sorted(blocks, key=lambda item: (-item.lines, -len(item.files), item.files)):
        if all(is_covered(*occurrence) for occurrence in block.occurrences):
            continue
        kept.append(block)
        for path, start, end in block.occurrences:
            _insert_interval(covered[path], start, end)
    return kept


def find_duplicate_blocks(
    files: list[SourceFile],
    thresholds: dict[str, int],
    *,
    max_blocks: int,
) -> tuple[list[DuplicateBlock], int, list[str]]:
    """找出跨文件重复块，返回（块列表, 命中总数, 警告）。"""
    window = thresholds["duplicate_block"]
    candidates = [item for item in files if item.category == "production"]
    source_lines = {item.rel: _significant_lines(item.text) for item in candidates}
    qualified = _qualify_windows(
        candidates, source_lines, window=window, min_files=thresholds["duplicate_files"]
    )
    if not qualified:
        return [], 0, []
    blocks = _drop_covered_blocks(
        _merge_windows(candidates, source_lines, qualified, window=window)
    )
    blocks.sort(key=lambda block: (-block.lines, -len(block.files), block.files, block.occurrences))
    warnings: list[str] = []
    total = len(blocks)
    if total > max_blocks:
        warnings.append(
            f"重复块共 {total} 处，JSON 只保留前 {max_blocks} 处；用 --max-blocks 调大"
        )
        blocks = blocks[:max_blocks]
    return blocks, total, warnings
