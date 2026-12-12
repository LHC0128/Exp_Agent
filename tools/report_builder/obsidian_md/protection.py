"""代码块、数学公式与行内代码的占位保护。"""

from __future__ import annotations

import html
import re
from typing import Any, cast

import mistune


def _render_html(md: mistune.Markdown, text: str) -> str:
    """HTML 渲染器的 Markdown 返回字符串。"""
    return cast(str, md(text))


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
        rendered_block = _render_html(code_md, raw_block).strip()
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
