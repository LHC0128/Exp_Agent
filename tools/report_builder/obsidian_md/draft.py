"""从周报 main.md 生成 slides.md 演示骨架。"""

from __future__ import annotations

import re
from pathlib import Path

from .document import _HEADING_LINE_RE, _strip_md_syntax, parse_frontmatter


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
