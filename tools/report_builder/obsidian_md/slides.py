"""组会演示 Markdown 解析：分页、分栏、备注与页面装配。"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Callable

import mistune

from .document import _HEADING_LINE_RE, _strip_md_syntax, parse_frontmatter
from .fragments import _extract_callouts, _postprocess_figures
from .models import AssetHrefResolver, AssetRef, ChartRef, ParsedDeck, SlideItem
from .protection import (
    _ProtectionVault,
    _render_html,
    _protect_code_blocks,
    _protect_inline_code,
    _protect_math,
)
from .renderer import _create_markdown_engine


def _split_slide_pages_with_lines(text: str) -> list[tuple[int, int, str]]:
    """跳过 Frontmatter，按独立 `---` 切分幻灯片并返回每页的 1-based 起止行号与原文。"""
    all_lines = text.splitlines()
    start_idx = 0
    if all_lines and all_lines[0].strip() == "---":
        for idx in range(1, len(all_lines)):
            if all_lines[idx].strip() == "---":
                start_idx = idx + 1
                break

    pages: list[tuple[int, int, str]] = []
    cur_lines: list[str] = []
    cur_start = start_idx + 1
    in_fence = False
    fence_char = ""
    fence_len = 0
    fence_re = re.compile(r"^ {0,3}(`{3,}|~{3,})")

    def _flush(end_1based: int) -> None:
        nonlocal cur_lines
        # 去除首尾空行以对齐真实内容行号
        l_trim = 0
        while l_trim < len(cur_lines) and not cur_lines[l_trim].strip():
            l_trim += 1
        r_trim = len(cur_lines)
        while r_trim > l_trim and not cur_lines[r_trim - 1].strip():
            r_trim -= 1
        if r_trim > l_trim:
            p_start = cur_start + l_trim
            p_end = cur_start + r_trim - 1
            pages.append((p_start, p_end, "\n".join(cur_lines[l_trim:r_trim])))
        cur_lines = []

    for idx in range(start_idx, len(all_lines)):
        line = all_lines[idx]
        if not in_fence:
            fm = fence_re.match(line)
            if fm:
                in_fence = True
                fence_char = fm.group(1)[0]
                fence_len = len(fm.group(1))
                cur_lines.append(line)
                continue
            if re.match(r"^---\s*$", line):
                _flush(idx)
                cur_start = idx + 2
                continue
        else:
            if re.match(rf"^ {{0,3}}{re.escape(fence_char)}{{{fence_len},}}\s*$", line):
                in_fence = False
        cur_lines.append(line)

    _flush(len(all_lines))
    return pages


def _extract_notes_block(slide_md: str) -> tuple[str, str]:
    """提取 `::: notes ... :::` 演讲者备注块。"""
    pattern = re.compile(r"(?ms)^:::\s*notes\s*\r?\n(.*?)\r?\n:::\s*$")
    notes_parts: list[str] = []

    def _collect(m: re.Match[str]) -> str:
        notes_parts.append(m.group(1).strip())
        return ""

    cleaned = pattern.sub(_collect, slide_md).strip()
    return cleaned, "\n\n".join(notes_parts).strip()


def _transform_slide_containers(
    slide_md: str,
    vault: _ProtectionVault,
    render_fragment: Callable[[str], str],
) -> str:
    """将 `::: cols [40 60]` / `::: left` / `::: right` 与 `::: grid [N]` 转换为布局 HTML 占位块。"""
    # 先处理 cols，内部支持 ::: left / ::: right 或多个 ::: col
    cols_re = re.compile(
        r"(?ms)^:::\s*cols(?:\s+([0-9 ]+))?\s*\r?\n(.*?)\r?\n:::\s*$"
    )

    def _replace_cols(m: re.Match[str]) -> str:
        widths_raw = (m.group(1) or "").strip()
        widths = [int(w) for w in widths_raw.split()] if widths_raw else []
        inner = m.group(2)
        col_pattern = re.compile(
            r"(?ms)^:::\s*(?:left|right|col)\s*\r?\n(.*?)(?=^:::\s*(?:left|right|col|\s*$)|\Z)"
        )
        blocks = [bm.group(1).strip() for bm in col_pattern.finditer(inner)]
        # 去除尾部可能孤立的 :::
        blocks = [re.sub(r"(?m)^:::\s*$", "", b).strip() for b in blocks if b.strip()]
        if not blocks:
            blocks = [inner.strip()]
        style_attr = ""
        if len(widths) == 2:
            style_attr = f' style="--col-left: {widths[0]}%; --col-right: {widths[1]}%;"'
        cols_html = "".join(f'<div class="slide-col">{render_fragment(b)}</div>' for b in blocks)
        token = vault.store("html_block", f'<div class="slide-cols"{style_attr}>{cols_html}</div>')
        return f"\n{token}\n"

    grid_re = re.compile(r"(?ms)^:::\s*grid(?:\s+(\d+))?\s*\r?\n(.*?)\r?\n:::\s*$")

    def _replace_grid(m: re.Match[str]) -> str:
        cols_num = int(m.group(1) or 2)
        inner = m.group(2).strip()
        rendered_inner = render_fragment(inner)
        token = vault.store(
            "html_block",
            f'<div class="slide-grid" style="--grid-cols: {cols_num};">{rendered_inner}</div>',
        )
        return f"\n{token}\n"

    out = cols_re.sub(_replace_cols, slide_md)
    out = grid_re.sub(_replace_grid, out)
    return out


def parse_slides_markdown(
    text: str,
    *,
    base_dir: Path | None = None,
    asset_href_resolver: AssetHrefResolver | None = None,
    editable: bool = False,
) -> ParsedDeck:
    """解析组会演示 Markdown（支持 `---` 分页、`::: cols` 分栏与 `::: notes` 备注）。"""
    resolved_dir = (base_dir or Path.cwd()).resolve()
    meta, _body = parse_frontmatter(text)
    raw_pages = _split_slide_pages_with_lines(text)

    charts: list[ChartRef] = []
    assets: list[AssetRef] = []
    warnings: list[str] = []
    slides: list[SlideItem] = []

    for idx, (page_start, page_end, raw_page) in enumerate(raw_pages, start=1):
        cleaned_page, notes_md = _extract_notes_block(raw_page)
        vault = _ProtectionVault()
        code_md = mistune.create_markdown(renderer=mistune.HTMLRenderer(escape=True))

        protected = _protect_code_blocks(cleaned_page, vault, code_md)
        protected = _protect_inline_code(protected, vault)
        protected = _protect_math(protected, vault)

        # 提取页面首行标题（# 或 ##），避免在正文中重复渲染标题。
        page_title = ""
        title_line: int | None = None
        body_lines: list[str] = []
        title_consumed = False
        for rel_idx, line in enumerate(protected.splitlines(keepends=True)):
            hm = _HEADING_LINE_RE.match(line.strip())
            if not title_consumed and hm and len(hm.group(1)) in (1, 2):
                page_title = _strip_md_syntax(vault.restore_inline_text(hm.group(2)))
                title_line = page_start + rel_idx
                title_consumed = True
                continue
            body_lines.append(line)

        page_body = "".join(body_lines).strip()
        md_engine, _renderer = _create_markdown_engine(
            base_dir=resolved_dir,
            vault=vault,
            anchor_map={},
            toc=[],
            charts=charts,
            assets=assets,
            warnings=warnings,
            asset_href_resolver=asset_href_resolver,
        )

        def _render_frag(frag: str) -> str:
            frag_callout = _extract_callouts(frag, vault, lambda s: _render_html(md_engine, s).strip())
            return _postprocess_figures(vault.restore_html(_render_html(md_engine, frag_callout)))

        page_body = _transform_slide_containers(page_body, vault, _render_frag)
        page_body = _extract_callouts(page_body, vault, lambda s: _render_html(md_engine, s).strip())
        body_html = _postprocess_figures(vault.restore_html(_render_html(md_engine, page_body))) if page_body else ""

        if editable and body_html:
            body_start = (title_line + 1) if title_line is not None else page_start
            # 仅当无交互图或非纯容器时支持整块正文快捷编辑（或按页编辑）
            if 'class="chart-card"' not in body_html and body_start <= page_end:
                body_html = (
                    f'<div class="editable-block" data-src-start="{body_start}" '
                    f'data-src-end="{page_end}" data-block-kind="slide-body">{body_html}</div>'
                )

        notes_html = ""
        if notes_md:
            notes_vault = _ProtectionVault()
            n_prot = _protect_math(_protect_inline_code(notes_md, notes_vault), notes_vault)
            n_engine, _ = _create_markdown_engine(
                base_dir=resolved_dir,
                vault=notes_vault,
                anchor_map={},
                toc=[],
                charts=[],
                assets=[],
                warnings=warnings,
                asset_href_resolver=asset_href_resolver,
            )
            notes_html = notes_vault.restore_html(_render_html(n_engine, n_prot))

        slides.append(
            SlideItem(
                index=idx,
                title=page_title or f"Page {idx}",
                body_html=body_html,
                notes_html=notes_html,
                is_cover=(idx == 1 and bool(meta.get("cover_first", False))),
                src_start=page_start,
                src_end=page_end,
                title_line=title_line,
            )
        )

    deck_title = str(meta.get("title") or (slides[0].title if slides else "组会汇报"))
    return ParsedDeck(
        meta=meta,
        title=deck_title,
        slides=slides,
        charts=charts,
        assets=assets,
        warnings=warnings,
    )
