"""Markdown 块级源码行号映射与带乐观锁的原子回写工具。"""

from __future__ import annotations

import hashlib
import os
import re
from dataclasses import dataclass
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Literal

BlockKind = Literal[
    "heading",
    "paragraph",
    "list",
    "table",
    "callout",
    "blockquote",
    "code_fence",
    "math_block",
    "figure",
    "caption",
    "hr",
]

_FENCE_RE = re.compile(r"^ {0,3}(`{3,}|~{3,})(.*)$")
_HEADING_RE = re.compile(r"^#{1,6}\s+.+$")
_HR_RE = re.compile(r"^ {0,3}(?:-\s*){3,}$|^ {0,3}(?:\*\s*){3,}$|^ {0,3}(?:_\s*){3,}$")
_CALLOUT_HEADER_RE = re.compile(r"^>\s*\[![A-Za-z0-9_-]+\]([+-])?(?:\s+.*)?$")
_IMAGE_LINE_RE = re.compile(r"^\s*!\[[^\]]*\]\([^\n]+\)\s*$")
_TABLE_SEP_RE = re.compile(r"^\s*\|?\s*:?-{2,}:?(?:\s*\|\s*:?-{2,}:?)*\s*\|?\s*$")
_LIST_ITEM_RE = re.compile(r"^\s*(?:[-*+]|\d+[.)])\s+")
_CAPTION_START_RE = re.compile(r"^\s*图\s*\d+[a-zA-Z]?\s*[：:]")


@dataclass(frozen=True)
class SourceBlock:
    """Markdown 顶层块与源文件 1-based 行号映射。"""

    kind: BlockKind
    start_line: int
    end_line: int
    raw: str


class ConflictError(RuntimeError):
    """磁盘文件哈希与编辑基准不一致时抛出，防止覆盖外部并发修改。"""


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def sha256_file(path: Path) -> str:
    return sha256_text(path.read_bytes().decode("utf-8"))


def _frontmatter_end_index(lines: list[str]) -> int:
    """若存在 YAML Frontmatter，返回正文起始行 0-based 索引；否则返回 0。"""
    if not lines or lines[0].strip() != "---":
        return 0
    for idx in range(1, len(lines)):
        if lines[idx].strip() == "---":
            return idx + 1
    return 0


def _starts_table(lines: list[str], idx: int) -> bool:
    if idx + 1 >= len(lines):
        return False
    if "|" not in lines[idx]:
        return False
    return bool(_TABLE_SEP_RE.match(lines[idx + 1]))


def _interrupts_paragraph(lines: list[str], idx: int) -> bool:
    line = lines[idx]
    if not line.strip():
        return True
    if _FENCE_RE.match(line):
        return True
    if line.lstrip().startswith("$$"):
        return True
    if _HEADING_RE.match(line) or _HR_RE.match(line):
        return True
    if line.lstrip().startswith(">"):
        return True
    if _IMAGE_LINE_RE.match(line):
        return True
    if _LIST_ITEM_RE.match(line):
        return True
    if _starts_table(lines, idx):
        return True
    return False


def split_markdown_blocks(text: str) -> tuple[int, list[SourceBlock]]:
    """跳过 Frontmatter，将 Markdown 正文切分为互不重叠的块级行号区间。

    返回 ``(body_start_line_1based, blocks)``。
    """
    lines = text.splitlines()
    start_idx = _frontmatter_end_index(lines)
    blocks: list[SourceBlock] = []
    i = start_idx
    n = len(lines)

    while i < n:
        line = lines[i]
        if not line.strip():
            i += 1
            continue

        block_start = i + 1  # 1-based

        # 1. 围栏代码块
        fm = _FENCE_RE.match(line)
        if fm:
            fence_char = fm.group(1)[0]
            fence_len = len(fm.group(1))
            close_re = re.compile(rf"^ {{0,3}}{re.escape(fence_char)}{{{fence_len},}}\s*$")
            i += 1
            while i < n:
                if close_re.match(lines[i]):
                    i += 1
                    break
                i += 1
            blocks.append(SourceBlock("code_fence", block_start, i, "\n".join(lines[block_start - 1 : i])))
            continue

        # 2. 块级数学公式 $$...$$
        if line.lstrip().startswith("$$"):
            stripped = line.strip()
            if len(stripped) >= 4 and stripped.endswith("$$") and stripped != "$$":
                i += 1
            else:
                i += 1
                while i < n:
                    if lines[i].strip().endswith("$$"):
                        i += 1
                        break
                    i += 1
            blocks.append(SourceBlock("math_block", block_start, i, "\n".join(lines[block_start - 1 : i])))
            continue

        # 3. 标题
        if _HEADING_RE.match(line):
            i += 1
            blocks.append(SourceBlock("heading", block_start, i, line))
            continue

        # 4. 水平分割线
        if _HR_RE.match(line):
            i += 1
            blocks.append(SourceBlock("hr", block_start, i, line))
            continue

        # 5. Callout 与引用块
        if line.lstrip().startswith(">"):
            kind: BlockKind = "callout" if _CALLOUT_HEADER_RE.match(line.strip()) else "blockquote"
            i += 1
            while i < n and lines[i].lstrip().startswith(">"):
                i += 1
            blocks.append(SourceBlock(kind, block_start, i, "\n".join(lines[block_start - 1 : i])))
            continue

        # 6. 独立图片行
        if _IMAGE_LINE_RE.match(line):
            i += 1
            blocks.append(SourceBlock("figure", block_start, i, line))
            continue

        # 7. 表格
        if _starts_table(lines, i):
            i += 2
            while i < n and lines[i].strip() and "|" in lines[i]:
                i += 1
            blocks.append(SourceBlock("table", block_start, i, "\n".join(lines[block_start - 1 : i])))
            continue

        # 8. 列表
        if _LIST_ITEM_RE.match(line):
            i += 1
            while i < n and lines[i].strip() and not _FENCE_RE.match(lines[i]) and not _HEADING_RE.match(lines[i]):
                if _LIST_ITEM_RE.match(lines[i]) or lines[i].startswith(("  ", "\t")):
                    i += 1
                    continue
                break
            blocks.append(SourceBlock("list", block_start, i, "\n".join(lines[block_start - 1 : i])))
            continue

        # 9. 普通段落 / 图注段落
        i += 1
        while i < n and not _interrupts_paragraph(lines, i):
            i += 1
        raw = "\n".join(lines[block_start - 1 : i])
        p_kind: BlockKind = "caption" if _CAPTION_START_RE.match(raw) else "paragraph"
        blocks.append(SourceBlock(p_kind, block_start, i, raw))

    return start_idx + 1, blocks


def read_line_slice(path: Path, start_line: int, end_line: int) -> tuple[str, str]:
    """读取文件 `[start_line, end_line]`（1-based 含）原始文本及当前全文 sha256。"""
    text = path.read_bytes().decode("utf-8")
    lines = text.splitlines()
    if start_line < 1 or end_line < start_line or end_line > len(lines):
        raise ValueError(f"行号范围越界：[{start_line}, {end_line}]（总行数 {len(lines)}）")
    return sha256_text(text), "\n".join(lines[start_line - 1 : end_line])


def _atomic_write_text(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(
        mode="w",
        encoding="utf-8",
        newline="",
        dir=path.parent,
        prefix=f".{path.name}.",
        suffix=".tmp",
        delete=False,
    ) as tmp:
        tmp.write(content)
        tmp_path = Path(tmp.name)
    os.replace(tmp_path, path)


def apply_block_patch(
    path: Path,
    *,
    expected_sha256: str,
    start_line: int,
    end_line: int,
    new_markdown: str,
) -> tuple[str, str]:
    """校验 sha256 后，将 `[start_line, end_line]` 替换为 `new_markdown` 并原子写回磁盘。"""
    current_text = path.read_bytes().decode("utf-8")
    current_sha = sha256_text(current_text)
    if current_sha != expected_sha256:
        raise ConflictError("源文件已在外部更新，请刷新后再试或查看差异。")

    lines = current_text.splitlines()
    if start_line < 1 or end_line < start_line or end_line > len(lines):
        raise ValueError(f"行号范围越界：[{start_line}, {end_line}]（总行数 {len(lines)}）")

    newline = "\r\n" if "\r\n" in current_text else "\n"
    had_trailing_nl = current_text.endswith("\n")

    replacement_lines = new_markdown.splitlines()
    updated_lines = [*lines[: start_line - 1], *replacement_lines, *lines[end_line:]]
    updated_text = newline.join(updated_lines)
    if had_trailing_nl and updated_lines:
        updated_text += newline

    _atomic_write_text(path, updated_text)
    return sha256_text(updated_text), updated_text


def apply_full_save(path: Path, *, expected_sha256: str, new_text: str) -> str:
    """校验 sha256 后，原子覆盖写入完整 Markdown 文本。"""
    current_text = path.read_bytes().decode("utf-8")
    current_sha = sha256_text(current_text)
    if current_sha != expected_sha256:
        raise ConflictError("源文件已在外部更新，请先加载最新内容后再保存。")
    newline = "\r\n" if "\r\n" in current_text else "\n"
    normalized = new_text.replace("\r\n", "\n").replace("\r", "\n")
    if newline == "\r\n":
        normalized = normalized.replace("\n", "\r\n")
    _atomic_write_text(path, normalized)
    return sha256_text(normalized)
