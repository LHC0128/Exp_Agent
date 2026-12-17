"""按需查询仓库公开研究知识：当前装置事实卡加研究笔记。

事实卡 research/current.yaml 只收带来源或明确标注状态的条目；笔记按 frontmatter 自动发现，
不带 frontmatter 的文件视为草稿。运行关联只取笔记里手工选入的记录，不从历史目录推断当前装置参数。
"""

from __future__ import annotations

import datetime as dt
import re
from pathlib import Path
from typing import Any

import yaml

from .capabilities import _active_experiments, _query_matches, _validate_limit, _validate_offset

_SECTIONS = {"theory": "物理图像", "evidence": "实验记录", "analysis": "分析口径", "questions": "下一步"}
_STATUSES = ("confirmed", "recorded", "recalled")
_SLUG_RE = re.compile(r"[a-z0-9][a-z0-9-]*")


def _sources(root: Path, note: Path, body: str) -> list[str]:
    links = []
    for target in re.findall(r"\]\(([^)]+)\)", body):
        path = (note.parent / target).resolve()
        if path.is_relative_to(root) and path.is_file():
            links.append(path.relative_to(root).as_posix())
    return links


def _text(value: Any) -> bool:
    return isinstance(value, str) and bool(value.strip())


def _date_text(value: Any) -> str | None:
    if isinstance(value, dt.date):
        return value.isoformat()
    return value if _text(value) else None


def _require(entry: Any, keys: tuple[str, ...], where: str) -> dict[str, Any]:
    if not isinstance(entry, dict):
        raise ValueError(f"{where} 必须是映射")
    missing = [key for key in keys if entry.get(key) in (None, "")]
    if missing:
        raise ValueError(f"{where} 缺少 {', '.join(missing)}")
    return entry


def _number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _load_card(root: Path, active: set[str]) -> dict[str, Any] | None:
    """读取并校验事实卡；文件不存在返回 None。"""
    path = root / "research" / "current.yaml"
    if not path.is_file():
        return None
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    card = _require(data, ("updated",), "research/current.yaml")
    focus, parameters, anchors = (card.get(key) or [] for key in ("focus", "parameters", "anchors"))
    if not all(isinstance(items, list) for items in (focus, parameters, anchors)):
        raise ValueError("research/current.yaml 的 focus、parameters、anchors 必须是列表")
    for item in focus:
        _require(item, ("id", "question", "experiments", "since"), "focus 条目")
        if not isinstance(item["experiments"], list):
            raise ValueError(f"focus {item['id']} 的 experiments 必须是列表")
        item["since"] = _date_text(item["since"])
        item["archived_experiments"] = [e for e in item["experiments"] if e not in active]
    for item in parameters:
        _require(item, ("id", "quantity", "value", "unit", "status"), "parameters 条目")
        if item["status"] not in _STATUSES:
            raise ValueError(f"参数 {item['id']} 的 status 只能是 {'/'.join(_STATUSES)}")
        if not _number(item["value"]):
            raise ValueError(f"参数 {item['id']} 的 value 必须是数值")
        item["date"] = _date_text(item.get("date"))
        if item["status"] == "recalled":
            if not _text(item.get("note")):
                raise ValueError(f"参数 {item['id']} 为 recalled，必须写 note 说明来源")
        elif not (_text(item.get("source_run")) and item["date"]):
            raise ValueError(f"参数 {item['id']} 为 {item['status']}，必须写 source_run 与 date")
    for item in anchors:
        _require(item, ("name", "value", "unit", "use"), "anchors 条目")
        if not _number(item["value"]):
            raise ValueError(f"锚点 {item['name']} 的 value 必须是数值")
    return dict(updated=_date_text(card["updated"]), focus=focus, parameters=parameters, anchors=anchors,
                path="research/current.yaml")


def _notes(root: Path) -> list[tuple[str, Path, str]]:
    """发现带 frontmatter 的笔记，按文件名排序；无 frontmatter 的文件视为草稿。"""
    directory = root / "research"
    if not directory.is_dir():
        return []
    found = []
    for note in sorted(directory.glob("*.md")):
        if note.name == "README.md" or not _SLUG_RE.fullmatch(note.stem):
            continue
        if note.resolve() != note or not note.is_file():
            continue
        text = note.read_text(encoding="utf-8")
        if text.startswith("---\n"):
            found.append((note.stem, note, text))
    return found


def knowledge(
    root: Path, *, query: str | None = None, experiment_id: str | None = None,
    topic: str | None = None, category: str | None = None, detail: bool = False,
    limit: int = 10, offset: int = 0,
) -> dict[str, Any]:
    """返回事实卡与匹配的笔记，标记归档实验，不从历史目录推断当前装置的参数。"""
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
    for slug, note, text in _notes(root):
        if topic is not None and slug != topic:
            continue
        _, header, body = text.split("---\n", 2)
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
                    quantities=meta["quantities"], runs=meta.get("runs", {}), updated=_date_text(meta.get("updated")),
                    path=note.relative_to(root).as_posix())
        if detail:
            item.update(text=selected, sources=_sources(root, note, selected))
        items.append(item)
    return dict(current=_load_card(root, active), total=len(items), limit=limit, offset=offset,
                items=items[offset:offset + limit])
