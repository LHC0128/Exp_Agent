"""Obsidian Markdown 解析器与 Sidecar 交互图自动升级引擎。

负责在不破坏现有 Obsidian 写法的前提下，将周报 `main.md` 与组会演示 `slides.md`
解析为规范化 HTML 片段，完成：
1. YAML Frontmatter 解析；
2. 代码块与 LaTeX 数学公式（`$$...$$` / `$...$`）安全保护；
3. Obsidian 标题锚点、`[[#标题|短名]]` 内链与 `> [!type]-` 折叠块转换；
4. 双色强调（`==...==` -> `.hi`、`!!...!!` -> `.key`）；
5. Windows 盘符路径（`D:/Code/...` 与 `<...>`）兼容处理；
6. Sidecar 交互图（`*.plotly.json` / `*.echarts.json`）自动发现与契约二 DOM 输出；
7. 幻灯片分页/分栏（`::: cols` / `::: notes`）解析与 `draft_slides_from_report` 骨架生成。
"""

from __future__ import annotations

import html
import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Literal
from urllib.parse import unquote

import mistune
import yaml

from tools.report_builder.source_map import SourceBlock, split_markdown_blocks

AssetHrefResolver = Callable[[Path], str]

_STATIC_IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".svg", ".webp", ".gif"}
_INTERACTIVE_SUFFIXES = ((".plotly.json", "plotly"), (".echarts.json", "echarts"))
_DRIVE_PATH_RE = re.compile(r"^[A-Za-z]:[/\\]")
_UNSAFE_SCHEME_RE = re.compile(r"^\s*(?:javascript|vbscript)\s*:", re.IGNORECASE)
_FRONTMATTER_RE = re.compile(r"\A---\r?\n(.*?)\r?\n---(?:\r?\n|\Z)", re.DOTALL)
_WIKI_LINK_RE = re.compile(r"\[\[#([^\[\]\n|]+?)(?:\|([^\[\]\n]+?))?\]\]")
_HI_RE = re.compile(r"==([^\s=\n](?:[^\n]*?[^\s=\n])?)==(?!=)")
_KEY_RE = re.compile(r"!!([^\s!\n](?:[^\n]*?[^\s!\n])?)!!(?!!)")
_CALLOUT_HEADER_RE = re.compile(r"^>\s*\[!([A-Za-z0-9_-]+)\]([+-])?(?:\s+(.*))?$")
_HEADING_LINE_RE = re.compile(r"^(#{1,6})\s+(.+?)\s*#*\s*$")
_STANDALONE_FIGURE_P_RE = re.compile(
    r"<p>\s*(<figure\b[\s\S]*?</figure>)\s*</p>",
    re.DOTALL,
)
_CAPTION_FOLLOWUP_RE = re.compile(
    r"(<figure\b[^>]*>[\s\S]*?)</figure>\s*<p>\s*(图\s*\d+[a-zA-Z]?\s*[：:][\s\S]*?)\s*</p>",
    re.DOTALL,
)


@dataclass(frozen=True)
class TocItem:
    """文档目录节点。"""

    level: int
    title: str
    anchor: str


@dataclass(frozen=True)
class ChartRef:
    """文档中挂载的交互图引用信息。"""

    chart_id: str
    engine: Literal["plotly", "echarts"]
    json_path: Path
    static_path: Path | None
    title: str


@dataclass(frozen=True)
class AssetRef:
    """文档引用的本地静态资源（图片或外部本地文件）。"""

    kind: Literal["image", "link"]
    path: Path
    exists: bool


@dataclass
class ParsedDocument:
    """周报长文解析结果。"""

    meta: dict[str, Any]
    title: str
    toc: list[TocItem]
    html: str
    charts: list[ChartRef] = field(default_factory=list)
    assets: list[AssetRef] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)


@dataclass
class SlideItem:
    """单页幻灯片解析结果。"""

    index: int
    title: str
    body_html: str
    notes_html: str = ""
    is_cover: bool = False
    src_start: int | None = None
    src_end: int | None = None
    title_line: int | None = None


@dataclass
class ParsedDeck:
    """幻灯片文稿解析结果。"""

    meta: dict[str, Any]
    title: str
    slides: list[SlideItem]
    charts: list[ChartRef] = field(default_factory=list)
    assets: list[AssetRef] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)


class _ProtectionVault:
    """在 Markdown 渲染前后暂存代码块、数学公式与折叠块。"""

    def __init__(self) -> None:
        self._items: dict[str, tuple[str, Any]] = {}
        self._seq = 0

    def store(self, kind: str, payload: Any) -> str:
        self._seq += 1
        token = f"RBPROTECT{kind.upper()}{self._seq:05d}TOKEN"
        self._items[token] = (kind, payload)
        return token

    def restore_inline_text(self, text: str) -> str:
        """恢复纯文本标题中的数学表达式或代码字面量，供目录与标题匹配使用。"""
        out = text
        for _ in range(3):
            changed = False
            for token, (kind, payload) in self._items.items():
                if token not in out:
                    continue
                changed = True
                if kind == "math_inline":
                    out = out.replace(token, f"${payload}$")
                elif kind == "math_block":
                    out = out.replace(token, f"$${payload}$$")
                elif kind == "code_inline":
                    out = out.replace(token, payload)
                else:
                    out = out.replace(token, "")
            if not changed:
                break
        return out

    def restore_html(self, rendered: str) -> str:
        """把所有占位令牌恢复为最终 HTML 节点。"""
        out = rendered
        # 迭代多轮以支持嵌套（例如 callout 内部含公式或代码）。
        for _ in range(6):
            changed = False
            for token, (kind, payload) in self._items.items():
                if token not in out:
                    continue
                changed = True
                replacement = self._render_token(kind, payload)
                # 块级元素若被 mistune 包在 <p>TOKEN</p> 内，先解包再替换。
                if kind in {"math_block", "callout", "code_block", "html_block"}:
                    out = re.sub(
                        rf"<p>\s*{re.escape(token)}\s*</p>",
                        lambda _: replacement,
                        out,
                    )
                out = out.replace(token, replacement)
            if not changed:
                break
        return out

    def _render_token(self, kind: str, payload: Any) -> str:
        if kind == "code_block":
            return payload
        if kind == "code_inline":
            return payload
        if kind == "math_block":
            escaped = html.escape(payload, quote=True)
            return f'<div class="math-block" data-latex="{escaped}">\\[{escaped}\\]</div>'
        if kind == "math_inline":
            escaped = html.escape(payload, quote=True)
            return f'<span class="math-inline" data-latex="{escaped}">\\({escaped}\\)</span>'
        if kind in {"callout", "html_block"}:
            return payload
        return str(payload)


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


def _protect_code_blocks(text: str, vault: _ProtectionVault, code_md: mistune.Markdown) -> str:
    """用线性扫描保护围栏代码块，避免后续正则误伤内部 `$`、heading 或 `>`。"""
    lines = text.splitlines(keepends=True)
    out: list[str] = []
    i = 0
    fence_re = re.compile(r"^ {0,3}(`{3,}|~{3,})(.*)$")
    while i < len(lines):
        m = fence_re.match(lines[i].rstrip("\r\n"))
        if not m:
            out.append(lines[i])
            i += 1
            continue
        fence_seq = m.group(1)
        fence_char = fence_seq[0]
        fence_len = len(fence_seq)
        block_lines = [lines[i]]
        i += 1
        close_re = re.compile(rf"^ {{0,3}}{re.escape(fence_char)}{{{fence_len},}}\s*$")
        while i < len(lines):
            block_lines.append(lines[i])
            if close_re.match(lines[i].rstrip("\r\n")):
                i += 1
                break
            i += 1
        raw_block = "".join(block_lines)
        rendered_block = code_md(raw_block).strip()
        token = vault.store("code_block", rendered_block)
        out.append(f"\n{token}\n")
    return "".join(out)


def _protect_inline_code(text: str, vault: _ProtectionVault) -> str:
    """保护行内反引号代码片段。"""
    out: list[str] = []
    i = 0
    n = len(text)
    while i < n:
        if text[i] == "\\":
            out.append(text[i : i + 2])
            i += 2
            continue
        if text[i] != "`":
            out.append(text[i])
            i += 1
            continue
        tick_start = i
        while i < n and text[i] == "`":
            i += 1
        tick_len = i - tick_start
        close_idx = _find_closing_backticks(text, i, tick_len)
        if close_idx == -1:
            out.append("`" * tick_len)
            continue
        inner = text[i:close_idx]
        if inner.startswith(" ") and inner.endswith(" ") and len(inner.strip()) > 0:
            inner = inner[1:-1]
        token = vault.store("code_inline", f"<code>{html.escape(inner)}</code>")
        out.append(token)
        i = close_idx + tick_len
    return "".join(out)


def _find_closing_backticks(text: str, start: int, tick_len: int) -> int:
    i = start
    n = len(text)
    while i < n:
        if text[i] != "`":
            i += 1
            continue
        run_start = i
        while i < n and text[i] == "`":
            i += 1
        if i - run_start == tick_len:
            return run_start
    return -1


def _protect_math(text: str, vault: _ProtectionVault) -> str:
    """保护 `$$...$$` 块级公式与 `$...$` 行内公式（避开 `\\$` 与货币数字）。"""
    out: list[str] = []
    i = 0
    n = len(text)
    while i < n:
        ch = text[i]
        if ch == "\\":
            out.append(text[i : i + 2])
            i += 2
            continue
        if ch != "$":
            out.append(ch)
            i += 1
            continue
        # 块级公式 $$...$$
        if i + 1 < n and text[i + 1] == "$":
            close_idx = _find_closing_double_dollar(text, i + 2)
            if close_idx != -1:
                formula = text[i + 2 : close_idx].strip()
                token = vault.store("math_block", formula)
                out.append(f"\n{token}\n")
                i = close_idx + 2
                continue
        # 行内公式 $...$（遵循 Pandoc 边界约定以避开货币符号）
        if i + 1 < n and not text[i + 1].isspace() and text[i + 1] != "$":
            close_idx = _find_closing_single_dollar(text, i + 1)
            if close_idx != -1:
                formula = text[i + 1 : close_idx]
                token = vault.store("math_inline", formula)
                out.append(token)
                i = close_idx + 1
                continue
        out.append(ch)
        i += 1
    return "".join(out)


def _find_closing_double_dollar(text: str, start: int) -> int:
    i = start
    n = len(text)
    while i < n - 1:
        if text[i] == "\\":
            i += 2
            continue
        if text[i] == "$" and text[i + 1] == "$":
            return i
        i += 1
    return -1


def _find_closing_single_dollar(text: str, start: int) -> int:
    i = start
    n = len(text)
    while i < n:
        ch = text[i]
        if ch == "\\":
            i += 2
            continue
        if ch == "\n":
            # 行内公式不跨空行，也避免跨段误匹配
            return -1
        if ch == "$":
            if i == start or text[i - 1].isspace():
                return -1
            if i + 1 < n and text[i + 1].isdigit():
                return -1
            return i
        i += 1
    return -1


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


class _ObsidianHTMLRenderer(mistune.HTMLRenderer):
    """支持 Windows 本地路径、标题锚点与 Sidecar 自动升级的 HTML 渲染器。"""

    def __init__(
        self,
        *,
        base_dir: Path,
        vault: _ProtectionVault,
        anchor_map: dict[str, str],
        toc: list[TocItem],
        charts: list[ChartRef],
        assets: list[AssetRef],
        warnings: list[str],
        asset_href_resolver: AssetHrefResolver | None = None,
    ) -> None:
        super().__init__(escape=False)
        self.base_dir = base_dir
        self.vault = vault
        self.anchor_map = anchor_map
        self.toc = toc
        self.charts = charts
        self.assets = assets
        self.warnings = warnings
        self.asset_href_resolver = asset_href_resolver
        self._heading_cursor = 0
        self._heading_anchors: list[tuple[int, str, str]] = []

    def set_precomputed_headings(self, items: list[tuple[int, str, str]]) -> None:
        self._heading_cursor = 0
        self._heading_anchors = items

    def sanitize_url(self, url: str) -> str:
        stripped = url.strip()
        if _UNSAFE_SCHEME_RE.match(stripped):
            return "#harmful-link"
        if _DRIVE_PATH_RE.match(unquote(stripped)):
            return stripped
        return super().sanitize_url(url)

    def heading(self, text: str, level: int, **attrs: Any) -> str:
        anchor_id = attrs.get("id")
        if not anchor_id and self._heading_cursor < len(self._heading_anchors):
            expected_level, _raw_title, assigned = self._heading_anchors[self._heading_cursor]
            if expected_level == level:
                anchor_id = assigned
                self._heading_cursor += 1
        rendered_attrs = self.render_attrs({"id": anchor_id}) if anchor_id else ""
        return f"<h{level}{rendered_attrs}>{text}</h{level}>\n"

    def link(self, text: str, url: str, title: str | None = None) -> str:
        clean_url = unquote(url.strip())
        href = self.sanitize_url(url)
        if not _is_remote_or_anchor(clean_url):
            resolved = _resolve_local_path(clean_url, self.base_dir)
            exists = resolved.exists()
            self.assets.append(AssetRef(kind="link", path=resolved, exists=exists))
            if self.asset_href_resolver is not None and exists:
                href = self.escape_attribute(self.asset_href_resolver(resolved))
        attrs: dict[str, Any] = {"href": href}
        if title:
            attrs["title"] = title
        return "<a" + self.render_attrs(attrs) + ">" + text + "</a>"

    def image(self, text: str, url: str, title: str | None = None) -> str:
        alt = mistune.util.striptags(self.vault.restore_inline_text(text)).strip()
        clean_url = unquote(url.strip())
        if clean_url.startswith(("http://", "https://", "data:")):
            attrs: dict[str, Any] = {"src": self.sanitize_url(url), "alt": alt}
            if title:
                attrs["title"] = title
            cap = f"<figcaption>{html.escape(alt)}</figcaption>" if alt else ""
            return f'<figure class="static-figure"><img{self.render_attrs(attrs)} />{cap}</figure>'

        resolved = _resolve_local_path(clean_url, self.base_dir)
        # 情况 1：Markdown 直接引用交互图 JSON
        direct_engine = _detect_interactive_engine(resolved)
        if direct_engine is not None:
            return self._render_chart_card(
                json_path=resolved,
                engine=direct_engine,
                static_path=None,
                alt=alt,
            )

        # 情况 2：静态图路径，优先探测同名 Sidecar 交互图 JSON
        exists = resolved.exists()
        self.assets.append(AssetRef(kind="image", path=resolved, exists=exists))
        if resolved.suffix.lower() in _STATIC_IMAGE_EXTS:
            sidecar = _discover_sidecar(resolved)
            if sidecar is not None:
                json_path, engine = sidecar
                return self._render_chart_card(
                    json_path=json_path,
                    engine=engine,
                    static_path=resolved if exists else None,
                    alt=alt,
                )

        if not exists:
            self.warnings.append(f"图片不存在：{resolved}")
        src = (
            self.asset_href_resolver(resolved)
            if (self.asset_href_resolver is not None and exists)
            else self.sanitize_url(url)
        )
        attrs = {"src": src, "alt": alt}
        if title:
            attrs["title"] = title
        cap = f"<figcaption>{html.escape(alt)}</figcaption>" if alt else ""
        return f'<figure class="static-figure"><img{self.render_attrs(attrs)} />{cap}</figure>'

    def _render_chart_card(
        self,
        *,
        json_path: Path,
        engine: Literal["plotly", "echarts"],
        static_path: Path | None,
        alt: str,
    ) -> str:
        if not json_path.exists():
            self.warnings.append(f"交互图 JSON 不存在：{json_path}")
            return (
                '<figure class="static-figure missing-figure">'
                f"<figcaption>{html.escape(alt or json_path.name)}（缺失交互图：{html.escape(str(json_path))}）</figcaption>"
                "</figure>"
            )

        try:
            raw_text = json_path.read_text(encoding="utf-8")
            payload = json.loads(raw_text)
        except Exception as exc:
            self.warnings.append(f"交互图 JSON 解析失败（{json_path}）：{exc}")
            if static_path is not None and static_path.exists():
                src = (
                    self.asset_href_resolver(static_path)
                    if self.asset_href_resolver is not None
                    else static_path.as_posix()
                )
                cap = f"<figcaption>{html.escape(alt)}</figcaption>" if alt else ""
                return f'<figure class="static-figure"><img{self.render_attrs({"src": src, "alt": alt})} />{cap}</figure>'
            return f'<figure class="static-figure"><figcaption>{html.escape(alt)}</figcaption></figure>'

        detected_engine: Literal["plotly", "echarts"] = engine
        if isinstance(payload, dict) and payload.get("engine") in ("plotly", "echarts"):
            detected_engine = payload["engine"]

        chart_index = len(self.charts) + 1
        chart_id = f"chart-{chart_index:03d}"
        chart_title = (
            str(payload.get("title") or alt or json_path.stem)
            if isinstance(payload, dict)
            else (alt or json_path.stem)
        )
        header_title = str(payload.get("title") or "").strip() if isinstance(payload, dict) else ""
        header_subtitle = str(payload.get("subtitle") or "").strip() if isinstance(payload, dict) else ""
        header_parts: list[str] = []
        if header_title:
            header_parts.append(f'<div class="chart-title">{html.escape(header_title)}</div>')
        if header_subtitle:
            header_parts.append(f'<p class="chart-subtitle">{html.escape(header_subtitle)}</p>')
        header_html = f'<div class="chart-header">{"".join(header_parts)}</div>' if header_parts else ""
        self.charts.append(
            ChartRef(
                chart_id=chart_id,
                engine=detected_engine,
                json_path=json_path,
                static_path=static_path,
                title=chart_title,
            )
        )

        has_static = static_path is not None and static_path.exists()
        if has_static and static_path is not None:
            static_src = (
                self.asset_href_resolver(static_path)
                if self.asset_href_resolver is not None
                else static_path.as_posix()
            )
            static_html = (
                '<div class="chart-static-view" hidden>'
                f'<img{self.render_attrs({"src": static_src, "alt": alt or chart_title})} />'
                "</div>"
            )
        else:
            static_html = ""

        safe_json = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).replace("</", "<\\/")
        caption_html = f"<figcaption>{html.escape(alt)}</figcaption>" if alt else "<figcaption></figcaption>"
        return (
            f'<figure class="chart-card" data-chart-id="{chart_id}" '
            f'data-chart-engine="{detected_engine}" '
            f'data-has-static="{"true" if has_static else "false"}">'
            f"{header_html}"
            f'<div class="chart-stage" id="{chart_id}"></div>'
            f"{static_html}"
            f'<script type="application/json" class="chart-payload" data-for="{chart_id}">{safe_json}</script>'
            f"{caption_html}"
            "</figure>"
        )


def _is_remote_or_anchor(url: str) -> bool:
    return url.startswith(("#", "http://", "https://", "mailto:", "data:"))


def _resolve_local_path(raw: str, base_dir: Path) -> Path:
    path = Path(raw)
    if path.is_absolute() or _DRIVE_PATH_RE.match(raw):
        return path
    return (base_dir / path).resolve()


def _detect_interactive_engine(path: Path) -> Literal["plotly", "echarts"] | None:
    lower = path.name.lower()
    for suffix, engine in _INTERACTIVE_SUFFIXES:
        if lower.endswith(suffix):
            return engine
    return None


def _discover_sidecar(static_path: Path) -> tuple[Path, Literal["plotly", "echarts"]] | None:
    for suffix, engine in _INTERACTIVE_SUFFIXES:
        candidate = static_path.with_suffix(suffix)
        if candidate.is_file():
            return candidate, engine
    return None


def _build_inline_plugins(
    anchor_map: dict[str, str],
    warnings: list[str],
) -> list[Any]:
    """构建 Obsidian wiki 锚点、主蓝 `==...==` 与暗红 `!!...!!` 内联插件。"""

    def plugin_wiki_link(md: mistune.Markdown) -> None:
        def parse_wiki(inline: Any, m: re.Match[str], state: Any) -> int:
            matched = _WIKI_LINK_RE.fullmatch(m.group(0))
            if matched is None:
                return m.end()
            target = matched.group(1).strip()
            alias = (matched.group(2) or target).strip()
            key = _normalize_heading_key(target)
            anchor = anchor_map.get(key)
            if anchor is None:
                warnings.append(f"未找到内部锚点：[[#{target}]]")
                anchor = _make_anchor_slug(target, {})
            state.append_token(
                {
                    "type": "wiki_link",
                    "attrs": {"href": f"#{anchor}", "label": alias},
                }
            )
            return m.end()

        def render_wiki(_renderer: Any, href: str, label: str) -> str:
            return f'<a class="wiki-link" href="{html.escape(href, quote=True)}">{html.escape(label)}</a>'

        md.inline.register("wiki_link", _WIKI_LINK_RE.pattern, parse_wiki, before="link")
        if md.renderer and md.renderer.NAME == "html":
            md.renderer.register("wiki_link", render_wiki)

    def plugin_semantic_marks(md: mistune.Markdown) -> None:
        def _parse_mark(
            inline: Any,
            m: re.Match[str],
            state: Any,
            pattern: re.Pattern[str],
            tok_type: str,
        ) -> int:
            matched = pattern.fullmatch(m.group(0))
            if matched is None:
                return m.end()
            new_state = state.copy()
            new_state.src = matched.group(1)
            children = inline.render(new_state)
            state.append_token({"type": tok_type, "children": children})
            return m.end()

        def parse_hi(inline: Any, m: re.Match[str], state: Any) -> int:
            return _parse_mark(inline, m, state, _HI_RE, "hi_mark")

        def render_hi(_renderer: Any, text: str) -> str:
            return f'<span class="hi">{text}</span>'

        def parse_key(inline: Any, m: re.Match[str], state: Any) -> int:
            return _parse_mark(inline, m, state, _KEY_RE, "key_mark")

        def render_key(_renderer: Any, text: str) -> str:
            return f'<span class="key">{text}</span>'

        md.inline.register("hi_mark", _HI_RE.pattern, parse_hi, before="emphasis")
        md.inline.register("key_mark", _KEY_RE.pattern, parse_key, before="emphasis")
        if md.renderer and md.renderer.NAME == "html":
            md.renderer.register("hi_mark", render_hi)
            md.renderer.register("key_mark", render_key)

    return ["table", "strikethrough", "task_lists", plugin_wiki_link, plugin_semantic_marks]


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


def _extract_callouts(
    text: str,
    vault: _ProtectionVault,
    render_body: Callable[[str], str],
) -> str:
    """将 Obsidian Callout（`> [!note]- 标题`）转换为 `<details class="callout">` 占位块。"""
    lines = text.splitlines(keepends=True)
    out: list[str] = []
    i = 0
    while i < len(lines):
        stripped = lines[i].rstrip("\r\n")
        m = _CALLOUT_HEADER_RE.match(stripped)
        if not m:
            out.append(lines[i])
            i += 1
            continue
        kind = m.group(1).lower()
        fold_flag = m.group(2) or ""
        raw_title = (m.group(3) or kind.upper()).strip()
        is_open = fold_flag != "-"
        body_lines: list[str] = []
        i += 1
        while i < len(lines):
            cur = lines[i].rstrip("\r\n")
            if cur.startswith(">"):
                body_lines.append(re.sub(r"^>\s?", "", cur) + "\n")
                i += 1
            else:
                break
        body_md = "".join(body_lines).strip()
        body_html = render_body(body_md) if body_md else ""
        title_html = render_body(raw_title).strip()
        if title_html.startswith("<p>") and title_html.endswith("</p>"):
            title_html = title_html[3:-4]
        open_attr = " open" if is_open else ""
        escaped_kind = html.escape(kind, quote=True)
        callout_html = (
            f'<details class="callout callout-{escaped_kind}" data-callout="{escaped_kind}"{open_attr}>'
            f"<summary>{title_html}</summary>"
            f'<div class="callout-body">{body_html}</div>'
            "</details>"
        )
        token = vault.store("callout", callout_html)
        out.append(f"\n{token}\n")
    return "".join(out)


def _postprocess_figures(html_text: str) -> str:
    """解除 `<p><figure>...</figure></p>` 非法嵌套，并将紧随的 `图 N：...` 收编进 `<figcaption>`。"""
    unwrapped = _STANDALONE_FIGURE_P_RE.sub(r"\1", html_text)

    def _merge_caption(match: re.Match[str]) -> str:
        fig_prefix = match.group(1)
        caption_inner = match.group(2).strip()
        if re.search(r"<figcaption>[\s\S]*?</figcaption>", fig_prefix):
            return re.sub(
                r"<figcaption>[\s\S]*?</figcaption>",
                lambda _: f"<figcaption>{caption_inner}</figcaption>",
                fig_prefix,
                count=1,
            ) + "</figure>"
        return f"{fig_prefix}<figcaption>{caption_inner}</figcaption></figure>"

    return _CAPTION_FOLLOWUP_RE.sub(_merge_caption, unwrapped)


def _create_markdown_engine(
    *,
    base_dir: Path,
    vault: _ProtectionVault,
    anchor_map: dict[str, str],
    toc: list[TocItem],
    charts: list[ChartRef],
    assets: list[AssetRef],
    warnings: list[str],
    asset_href_resolver: AssetHrefResolver | None,
) -> tuple[mistune.Markdown, _ObsidianHTMLRenderer]:
    renderer = _ObsidianHTMLRenderer(
        base_dir=base_dir,
        vault=vault,
        anchor_map=anchor_map,
        toc=toc,
        charts=charts,
        assets=assets,
        warnings=warnings,
        asset_href_resolver=asset_href_resolver,
    )
    plugins = _build_inline_plugins(anchor_map, warnings)
    md = mistune.create_markdown(renderer=renderer, plugins=plugins)
    return md, renderer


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
    prepared = _extract_callouts(protected, vault, lambda s: callout_md(s).strip())
    raw_html = md_engine(prepared)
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
        prepared = _extract_callouts(protected, vault, lambda s: callout_md(s).strip())
        raw_html = md_engine(prepared)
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


def _split_slide_pages(body: str) -> list[str]:
    """在围栏代码块之外按独立 `---` 行切分幻灯片页面。"""
    return [raw for _s, _e, raw in _split_slide_pages_with_lines(body)]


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
            frag_callout = _extract_callouts(frag, vault, lambda s: md_engine(s).strip())
            return _postprocess_figures(vault.restore_html(md_engine(frag_callout)))

        page_body = _transform_slide_containers(page_body, vault, _render_frag)
        page_body = _extract_callouts(page_body, vault, lambda s: md_engine(s).strip())
        body_html = _postprocess_figures(vault.restore_html(md_engine(page_body))) if page_body else ""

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
            notes_html = notes_vault.restore_html(n_engine(n_prot))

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


def draft_slides_from_report(md_path: Path) -> str:
    """从周报 `main.md` 自动抽取精简的 `slides.md` 演示骨架（保留插图引用）。"""
    text = md_path.read_text(encoding="utf-8")
    meta, body = parse_frontmatter(text)

    title = str(meta.get("title") or "").strip()
    if not title:
        for line in body.splitlines():
            m = _HEADING_LINE_RE.match(line.strip())
            if m and len(m.group(1)) == 1:
                title = _strip_md_syntax(m.group(2))
                break
    title = title or md_path.parent.name

    author = str(meta.get("author") or "刘洪辰")
    date_str = str(meta.get("date") or md_path.parent.name)

    sections: list[tuple[str, list[str]]] = []
    cur_heading: str | None = None
    cur_lines: list[str] = []
    for line in body.splitlines():
        hm = _HEADING_LINE_RE.match(line.strip())
        if hm and len(hm.group(1)) == 2:
            if cur_heading is not None:
                sections.append((cur_heading, cur_lines))
            cur_heading = _strip_md_syntax(hm.group(2))
            cur_lines = []
        elif cur_heading is not None:
            cur_lines.append(line)
    if cur_heading is not None:
        sections.append((cur_heading, cur_lines))

    frontmatter = (
        "---\n"
        f"title: {title}\n"
        f"author: {author}\n"
        f"date: {date_str}\n"
        "institute: 中国科学技术大学\n"
        "---\n"
    )
    pages: list[str] = []

    # 跳过「目录」节，把正文专题节转为单页骨架
    content_sections = [(h, ls) for h, ls in sections if h != "目录"]
    if content_sections:
        overview_bullets = [f"- =={h}==" for h, _ in content_sections[:6]]
        pages.append("## 本期内容\n\n" + "\n".join(overview_bullets))

    img_re = re.compile(r"!\[([^\]]*)\]\(([^)]+)\)")
    for heading, lines in content_sections:
        paragraphs: list[str] = []
        images: list[str] = []
        buf: list[str] = []
        for raw in lines:
            s = raw.strip()
            if not s:
                if buf:
                    paragraphs.append(" ".join(buf))
                    buf = []
                continue
            if s.startswith(">") or s.startswith("**溯源**") or s.startswith("|") or s.startswith("图 "):
                continue
            im = img_re.search(s)
            if im:
                images.append(s)
                continue
            if s.startswith("- "):
                paragraphs.append(s[2:].strip())
                continue
            if not s.startswith("#") and not s.startswith("$$"):
                buf.append(s)
        if buf:
            paragraphs.append(" ".join(buf))

        bullets: list[str] = []
        for p in paragraphs[:3]:
            first_sent = re.split(r"[。！？]", p, maxsplit=1)[0].strip()
            if first_sent:
                bullets.append(f"- {first_sent}。")
        if not bullets:
            bullets.append("- （请补充 1–3 条核心结论，数值修约至 2–3 位有效数字）")

        bullet_block = "\n".join(bullets)
        if images:
            img_block = "\n\n".join(images[:2])
            page_text = (
                f"## {heading}\n\n"
                "::: cols 42 58\n"
                "::: left\n"
                f"{bullet_block}\n"
                "::: right\n"
                f"{img_block}\n"
                ":::\n"
            )
        else:
            page_text = f"## {heading}\n\n{bullet_block}"
        pages.append(page_text)

    return frontmatter + "\n" + "\n---\n\n".join(pages) + "\n"
