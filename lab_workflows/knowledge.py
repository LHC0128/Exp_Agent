"""按需查询仓库公开研究笔记。实验与物理量来自笔记，运行关联仅取手工选入的记录。"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import yaml

from .capabilities import _active_experiments, _query_matches, _validate_limit, _validate_offset

# 只发布明确选入的笔记。调用方提供的主题、运行编号和检索词都不作为文件名。
_TOPICS = ("coil-calibration", "pulse-area", "mx-phase", "shot-noise")
_SECTIONS = {"theory": "物理图像", "evidence": "实验记录", "analysis": "分析口径", "questions": "下一步"}


def _sources(root: Path, note: Path, body: str) -> list[str]:
    links = []
    for target in re.findall(r"\]\(([^)]+)\)", body):
        path = (note.parent / target).resolve()
        if path.is_relative_to(root) and path.is_file():
            links.append(path.relative_to(root).as_posix())
    return links


def knowledge(
    root: Path, *, query: str | None = None, experiment_id: str | None = None,
    topic: str | None = None, category: str | None = None, detail: bool = False,
    limit: int = 10, offset: int = 0,
) -> dict[str, Any]:
    """检索公开笔记，标记归档实验，不从历史目录推断当前装置的参数。"""
    _validate_limit(limit)
    _validate_offset(offset)
    if category is not None and category not in _SECTIONS:
        raise ValueError("category 可选 theory、evidence、analysis、questions")
    for value in (query, experiment_id, topic):
        if value is not None and (not isinstance(value, str) or not value.strip()):
            raise ValueError("查询条件不能为空")
    root = root.resolve()
    active = {item.id for item in _active_experiments()[2]}
    items = []
    for slug in _TOPICS:
        if topic is not None and slug != topic:
            continue
        note = root / "research" / f"{slug}.md"
        if note.resolve() != note or not note.is_file():
            continue
        _, header, body = note.read_text(encoding="utf-8").split("---\n", 2)
        meta = yaml.safe_load(header)
        if not isinstance(meta, dict) or not all(
            isinstance(meta.get(key), list) and all(isinstance(value, str) for value in meta[key])
            for key in ("experiments", "quantities")
        ):
            raise ValueError(f"研究笔记 {slug} 的实验或物理量清单无效")
        experiments = meta["experiments"]
        if experiment_id and experiment_id not in experiments:
            continue
        intro, *parts = body.strip().split("\n## ")
        title, summary = intro.removeprefix("# ").split("\n", 1)
        sections = dict(part.split("\n", 1) for part in parts)
        categories = [key for key, name in _SECTIONS.items() if name in sections]
        if category and category not in categories:
            continue
        selected = sections[_SECTIONS[category]].strip() if category else body.strip()
        if query and not _query_matches(query, f"{slug} {intro} {header} {selected}"):
            continue
        item = dict(id=slug, title=title, summary=summary.strip(), categories=categories,
                    experiments=experiments, archived_experiments=[e for e in experiments if e not in active],
                    quantities=meta["quantities"], runs=meta.get("runs", {}), path=note.relative_to(root).as_posix())
        if detail:
            item.update(text=selected, sources=_sources(root, note, selected))
        items.append(item)
    return dict(total=len(items), limit=limit, offset=offset, items=items[offset:offset + limit])
