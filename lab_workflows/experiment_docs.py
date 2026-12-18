"""按章节读实验说明文档：不给章节时返回大纲，给章节时只返回匹配的节。

说明文档给人读，整篇常有 20 KB 以上；agent 多半只要其中一两节（参数含义、主场模式、安全收尾），
先看大纲再取节，上下文只花在要用的部分。章节按二级标题切分：开头的 YAML 元数据记为
``frontmatter``，一级标题与引言记为 ``开头``，其余每个 ``## 标题`` 一节，三级标题归入所属的节。
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from .experiments import get_experiment

FRONTMATTER = "frontmatter"
INTRO = "开头"


def _sections(text: str) -> list[tuple[str, str]]:
    text = text.replace("\r\n", "\n")
    sections: list[tuple[str, str]] = []
    if text.startswith("---\n") and "\n---\n" in text[4:]:
        header, text = text[4:].split("\n---\n", 1)
        sections.append((FRONTMATTER, header.strip()))
    intro, *chunks = re.split(r"(?m)^## ", text)
    if intro.strip():
        sections.append((INTRO, intro.strip()))
    for chunk in chunks:
        title, _, body = chunk.partition("\n")
        sections.append((title.strip(), body.strip()))
    return sections


def experiment_doc(root: Path, experiment_id: str, sections: list[str] | None = None) -> dict[str, Any]:
    """返回实验说明文档的大纲或选中章节。

    不给 ``sections`` 时返回各节标题与字节数；给了时按标题子串（不分大小写）选节，返回正文。
    某个请求的章节一节也匹配不上时抛 ValueError 并列出可选标题；实验不存在抛 KeyError。
    """
    definition = get_experiment(experiment_id)
    relative = definition.documentation
    path = (root / relative).resolve() if relative else None
    if path is None or not path.is_file() or root.resolve() not in path.parents:
        raise ValueError(f"实验 {experiment_id} 没有说明文档")
    parsed = _sections(path.read_text(encoding="utf-8"))
    result: dict[str, Any] = {"experiment_id": experiment_id, "path": relative}
    if not sections:
        result["bytes"] = sum(len(body.encode("utf-8")) for _, body in parsed)
        result["sections"] = [{"title": title, "bytes": len(body.encode("utf-8"))} for title, body in parsed]
        return result
    wanted = [name.strip().casefold() for name in sections]
    if not all(wanted):
        raise ValueError("章节名不能为空")
    if unmatched := [name for name, key in zip(sections, wanted) if not any(key in title.casefold() for title, _ in parsed)]:
        titles = "、".join(title for title, _ in parsed)
        raise ValueError(f"说明文档里没有章节 {unmatched}；可选：{titles}")
    result["sections"] = [
        {"title": title, "text": body} for title, body in parsed if any(key in title.casefold() for key in wanted)
    ]
    return result
