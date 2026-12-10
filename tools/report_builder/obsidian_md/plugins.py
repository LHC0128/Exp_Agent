"""Obsidian 内链与双色强调等 mistune 内联插件。"""

from __future__ import annotations

import html
import re
from typing import Any

import mistune

from .document import _WIKI_LINK_RE, _make_anchor_slug, _normalize_heading_key

_HI_RE = re.compile(r"==([^\s=\n](?:[^\n]*?[^\s=\n])?)==(?!=)")
_KEY_RE = re.compile(r"!!([^\s!\n](?:[^\n]*?[^\s!\n])?)!!(?!!)")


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
