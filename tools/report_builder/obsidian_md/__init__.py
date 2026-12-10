"""Obsidian Markdown 解析器与 Sidecar 交互图自动升级引擎（包门面）。

公开导入路径保持 tools.report_builder.obsidian_md 不变，实现按职责拆分到同包
子模块：数据模型、占位保护、标题骨架、内联插件、HTML 渲染器、片段后处理、
周报解析、幻灯片解析与演示草稿生成。原模块的公开与私有顶层定义都在此重导出，
旧调用方无需改动导入语句。
"""

from __future__ import annotations

from .document import (
    _FRONTMATTER_RE,
    _HEADING_LINE_RE,
    _WIKI_LINK_RE,
    _collect_headings,
    _make_anchor_slug,
    _normalize_heading_key,
    _strip_md_syntax,
    parse_frontmatter,
)
from .draft import draft_slides_from_report
from .fragments import (
    _CALLOUT_HEADER_RE,
    _CAPTION_FOLLOWUP_RE,
    _STANDALONE_FIGURE_P_RE,
    _extract_callouts,
    _postprocess_figures,
)
from .models import (
    AssetHrefResolver,
    AssetRef,
    ChartRef,
    ParsedDeck,
    ParsedDocument,
    SlideItem,
    TocItem,
)
from .plugins import _HI_RE, _KEY_RE, _build_inline_plugins
from .protection import (
    _ProtectionVault,
    _find_closing_backticks,
    _find_closing_double_dollar,
    _find_closing_single_dollar,
    _protect_code_blocks,
    _protect_inline_code,
    _protect_math,
)
from .renderer import (
    _DRIVE_PATH_RE,
    _INTERACTIVE_SUFFIXES,
    _STATIC_IMAGE_EXTS,
    _UNSAFE_SCHEME_RE,
    _ObsidianHTMLRenderer,
    _create_markdown_engine,
    _detect_interactive_engine,
    _discover_sidecar,
    _is_remote_or_anchor,
    _resolve_local_path,
)
from .report import (
    _merge_editable_caption,
    _render_single_block,
    _wrap_editable_block,
    parse_report_markdown,
)
from .slides import (
    _extract_notes_block,
    _split_slide_pages_with_lines,
    _transform_slide_containers,
    parse_slides_markdown,
)

__all__ = [
    "AssetHrefResolver",
    "AssetRef",
    "ChartRef",
    "ParsedDeck",
    "ParsedDocument",
    "SlideItem",
    "TocItem",
    "draft_slides_from_report",
    "parse_frontmatter",
    "parse_report_markdown",
    "parse_slides_markdown",
]
