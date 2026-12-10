"""引用块 Callout 与图注片段后处理。"""

from __future__ import annotations

import html
import re
from typing import Callable

from .protection import _ProtectionVault

_CALLOUT_HEADER_RE = re.compile(r"^>\s*\[!([A-Za-z0-9_-]+)\]([+-])?(?:\s+(.*))?$")
_STANDALONE_FIGURE_P_RE = re.compile(
    r"<p>\s*(<figure\b[\s\S]*?</figure>)\s*</p>",
    re.DOTALL,
)
_CAPTION_FOLLOWUP_RE = re.compile(
    r"(<figure\b[^>]*>[\s\S]*?)</figure>\s*<p>\s*(图\s*\d+[a-zA-Z]?\s*[：:][\s\S]*?)\s*</p>",
    re.DOTALL,
)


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
