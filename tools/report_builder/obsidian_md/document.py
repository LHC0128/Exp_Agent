"""Frontmatter 解析、标题锚点与目录骨架。"""

from __future__ import annotations

import re
from typing import Any

import yaml

from .models import TocItem
from .protection import _ProtectionVault

_FRONTMATTER_RE = re.compile(r"\A---\r?\n(.*?)\r?\n---(?:\r?\n|\Z)", re.DOTALL)
_WIKI_LINK_RE = re.compile(r"\[\[#([^\[\]\n|]+?)(?:\|([^\[\]\n]+?))?\]\]")
_HEADING_LINE_RE = re.compile(r"^(#{1,6})\s+(.+?)\s*#*\s*$")


def parse_frontmatter(text: str) -> tuple[dict[str, Any], str]:
    """解析文档开头的 YAML Frontmatter。"""
    match = _FRONTMATTER_RE.match(text)
    if not match:
        return {}, text
    raw_yaml = match.group(1)
    try:
        parsed = yaml.safe_load(raw_yaml)
    except yaml.YAMLError:
        return {}, text[match.end():]
    if not isinstance(parsed, dict):
        return {}, text[match.end():]
    return parsed, text[match.end():]


def _strip_md_syntax(raw: str) -> str:
    """移除标题中的轻量 Markdown 装饰，用于生成稳定索引键与目录显示。"""
    text = raw.strip()
    text = _WIKI_LINK_RE.sub(lambda m: m.group(2) or m.group(1), text)
    text = re.sub(r"\*\*(.+?)\*\*", r"\1", text)
    text = re.sub(r"__(.+?)__", r"\1", text)
    text = re.sub(r"==(.+?)==", r"\1", text)
    text = re.sub(r"!!(.+?)!!", r"\1", text)
    text = re.sub(r"`([^`]+)`", r"\1", text)
    return text.strip()


def _normalize_heading_key(title: str) -> str:
    """归一化标题查找键，容忍大小写、空格差异及公式 `$` 符号。"""
    cleaned = _strip_md_syntax(title).replace("$", "")
    cleaned = re.sub(r"\s+", " ", cleaned).strip().lower()
    return cleaned


def _make_anchor_slug(title: str, used: dict[str, int]) -> str:
    """为中英文混合标题生成合法且稳定的 HTML anchor ID。"""
    cleaned = _strip_md_syntax(title).replace("$", "")
    slug = re.sub(r"[^\w\u4e00-\u9fff-]+", "-", cleaned.strip(), flags=re.UNICODE)
    slug = re.sub(r"-{2,}", "-", slug).strip("-")
    if not slug:
        slug = "section"
    count = used.get(slug, 0) + 1
    used[slug] = count
    return slug if count == 1 else f"{slug}-{count}"


def _collect_headings(
    text: str,
    vault: _ProtectionVault,
) -> tuple[list[tuple[int, str, str]], dict[str, str], list[TocItem]]:
    """预先扫描全部标题以建立全局锚点索引，供文首目录 `[[#...]]` 前向引用。"""
    used_slugs: dict[str, int] = {}
    heading_anchors: list[tuple[int, str, str]] = []
    anchor_map: dict[str, str] = {}
    toc: list[TocItem] = []

    for line in text.splitlines():
        m = _HEADING_LINE_RE.match(line)
        if not m:
            continue
        level = len(m.group(1))
        raw_title = vault.restore_inline_text(m.group(2))
        clean_title = _strip_md_syntax(raw_title)
        slug = _make_anchor_slug(raw_title, used_slugs)
        heading_anchors.append((level, raw_title, slug))

        for candidate in (raw_title, clean_title, raw_title.replace("$", "")):
            key = _normalize_heading_key(candidate)
            if key and key not in anchor_map:
                anchor_map[key] = slug

        if level in (2, 3) and clean_title != "目录":
            toc.append(TocItem(level=level, title=clean_title, anchor=slug))

    return heading_anchors, anchor_map, toc
