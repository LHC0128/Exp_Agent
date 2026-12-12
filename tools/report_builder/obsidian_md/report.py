"""周报 Markdown 解析：块级渲染、可编辑标注与文档装配。"""

from __future__ import annotations

import re
from pathlib import Path

import mistune

from tools.report_builder.source_map import SourceBlock, split_markdown_blocks

from .document import _collect_headings, _strip_md_syntax, parse_frontmatter
from .fragments import _extract_callouts, _postprocess_figures
from .models import AssetHrefResolver, AssetRef, ChartRef, ParsedDocument
from .protection import (
    _ProtectionVault,
    _render_html,
    _protect_code_blocks,
    _protect_inline_code,
    _protect_math,
)
from .renderer import _create_markdown_engine


def _render_single_block(
    block: SourceBlock,
    *,
    resolved_dir: Path,
    anchor_map: dict[str, str],
    heading_anchors: list[tuple[int, str, str]],
    heading_cursor_ref: list[int],
    charts: list[ChartRef],
    assets: list[AssetRef],
    warnings: list[str],
    asset_href_resolver: AssetHrefResolver | None,
) -> str:
    vault = _ProtectionVault()
    code_md = mistune.create_markdown(renderer=mistune.HTMLRenderer(escape=True))
    protected = _protect_code_blocks(block.raw, vault, code_md)
    protected = _protect_inline_code(protected, vault)
    protected = _protect_math(protected, vault)

    md_engine, renderer = _create_markdown_engine(
        base_dir=resolved_dir,
        vault=vault,
        anchor_map=anchor_map,
        toc=[],
        charts=charts,
        assets=assets,
        warnings=warnings,
        asset_href_resolver=asset_href_resolver,
    )
    if block.kind == "heading" and heading_cursor_ref[0] < len(heading_anchors):
        renderer.set_precomputed_headings([heading_anchors[heading_cursor_ref[0]]])
        heading_cursor_ref[0] += 1

    callout_md, _ = _create_markdown_engine(
        base_dir=resolved_dir,
        vault=vault,
        anchor_map=anchor_map,
        toc=[],
        charts=charts,
        assets=assets,
        warnings=warnings,
        asset_href_resolver=asset_href_resolver,
    )
    prepared = _extract_callouts(protected, vault, lambda s: _render_html(callout_md, s).strip())
    raw_html = _render_html(md_engine, prepared)
    restored = vault.restore_html(raw_html)
    return _postprocess_figures(restored).strip()


def _wrap_editable_block(block: SourceBlock, html_fragment: str) -> str:
    return (
        f'<div class="editable-block" data-src-start="{block.start_line}" '
        f'data-src-end="{block.end_line}" data-block-kind="{block.kind}">'
        f"{html_fragment}</div>\n"
    )


def _merge_editable_caption(figure_html: str, cap_block: SourceBlock, cap_html: str) -> str:
    inner = cap_html.strip()
    if inner.startswith("<p>") and inner.endswith("</p>"):
        inner = inner[3:-4].strip()
    editable_cap = (
        f'<figcaption class="editable-block" data-src-start="{cap_block.start_line}" '
        f'data-src-end="{cap_block.end_line}" data-block-kind="caption">{inner}</figcaption>'
    )
    if re.search(r"<figcaption>[\s\S]*?</figcaption>", figure_html):
        return re.sub(
            r"<figcaption>[\s\S]*?</figcaption>",
            lambda _: editable_cap,
            figure_html,
            count=1,
        )
    return figure_html.replace("</figure>", f"{editable_cap}</figure>", 1)


def parse_report_markdown(
    text: str,
    *,
    base_dir: Path | None = None,
    asset_href_resolver: AssetHrefResolver | None = None,
    editable: bool = False,
) -> ParsedDocument:
    """解析周报长文 Markdown 为带目录、公式保护与 Sidecar 交互图的结构化文档。"""
    resolved_dir = (base_dir or Path.cwd()).resolve()
    meta, body = parse_frontmatter(text)
    vault = _ProtectionVault()
    code_md = mistune.create_markdown(renderer=mistune.HTMLRenderer(escape=True))

    protected = _protect_code_blocks(body, vault, code_md)
    protected = _protect_inline_code(protected, vault)
    protected = _protect_math(protected, vault)

    heading_anchors, anchor_map, toc = _collect_headings(protected, vault)
    charts: list[ChartRef] = []
    assets: list[AssetRef] = []
    warnings: list[str] = []

    if editable:
        _body_start, blocks = split_markdown_blocks(text)
        heading_cursor_ref = [0]
        parts: list[str] = []
        idx = 0
        while idx < len(blocks):
            blk = blocks[idx]
            rendered = _render_single_block(
                blk,
                resolved_dir=resolved_dir,
                anchor_map=anchor_map,
                heading_anchors=heading_anchors,
                heading_cursor_ref=heading_cursor_ref,
                charts=charts,
                assets=assets,
                warnings=warnings,
                asset_href_resolver=asset_href_resolver,
            )
            if blk.kind == "figure" and idx + 1 < len(blocks) and blocks[idx + 1].kind == "caption":
                cap_blk = blocks[idx + 1]
                cap_rendered = _render_single_block(
                    cap_blk,
                    resolved_dir=resolved_dir,
                    anchor_map=anchor_map,
                    heading_anchors=heading_anchors,
                    heading_cursor_ref=heading_cursor_ref,
                    charts=charts,
                    assets=assets,
                    warnings=warnings,
                    asset_href_resolver=asset_href_resolver,
                )
                parts.append(_merge_editable_caption(rendered, cap_blk, cap_rendered) + "\n")
                idx += 2
                continue
            if blk.kind in {"figure", "hr"}:
                parts.append(rendered + "\n")
            else:
                parts.append(_wrap_editable_block(blk, rendered))
            idx += 1
        final_html = "".join(parts)
    else:
        md_engine, renderer = _create_markdown_engine(
            base_dir=resolved_dir,
            vault=vault,
            anchor_map=anchor_map,
            toc=toc,
            charts=charts,
            assets=assets,
            warnings=warnings,
            asset_href_resolver=asset_href_resolver,
        )
        renderer.set_precomputed_headings(heading_anchors)

        # Callout 内部同样支持 Markdown、公式与双色强调，但不参与主标题光标推进。
        callout_md, _ = _create_markdown_engine(
            base_dir=resolved_dir,
            vault=vault,
            anchor_map=anchor_map,
            toc=[],
            charts=charts,
            assets=assets,
            warnings=warnings,
            asset_href_resolver=asset_href_resolver,
        )
        prepared = _extract_callouts(protected, vault, lambda s: _render_html(callout_md, s).strip())
        raw_html = _render_html(md_engine, prepared)
        restored = vault.restore_html(raw_html)
        final_html = _postprocess_figures(restored)

    doc_title = str(meta.get("title") or "").strip()
    if not doc_title:
        for level, raw_title, _slug in heading_anchors:
            if level == 1:
                doc_title = _strip_md_syntax(raw_title)
                break
    if not doc_title:
        doc_title = "工作总结"

    return ParsedDocument(
        meta=meta,
        title=doc_title,
        toc=toc,
        html=final_html,
        charts=charts,
        assets=assets,
        warnings=warnings,
    )
