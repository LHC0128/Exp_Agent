"""按需查询仓库公开研究知识：判读方法、当前装置事实卡加研究笔记。

判读方法取 research/README.md「先估量级」一节原文，只用 MCP/HTTP 的宿主也能拿到同一条规则。
事实卡 research/current.yaml 只收带来源或明确标注状态的条目；笔记按 frontmatter 自动发现，
不带 frontmatter 的文件视为草稿。运行关联只取笔记里手工选入的记录，不从历史目录推断当前装置参数。
"""

from __future__ import annotations

import datetime as dt
import json
import math
import re
from pathlib import Path
from typing import Any

import yaml

from .capabilities import _active_experiments, _query_matches, _validate_limit, _validate_offset
from .coil_registry import (
    applicability,
    current_connections,
    entry_coil_fields,
    load_coil_registry,
    unknown_references,
)

_SECTIONS = {"theory": "物理图像", "evidence": "实验记录", "analysis": "分析口径", "questions": "下一步"}
_STATUSES = ("confirmed", "recorded", "recalled")
# 锚点数值依据：理论或换算参考 / 历史装置 / 本装置实测。
_BASES = ("theory", "historical", "measured")
_SLUG_RE = re.compile(r"[a-z0-9][a-z0-9-]*")
_METHOD_TITLE = "先估量级"
# 事实卡里可按 query 收窄的分区与各自的条目键。
_CARD_SECTIONS = {"focus": "id", "parameters": "id", "anchors": "name"}


def _method(root: Path) -> dict[str, str] | None:
    """README「先估量级」一节原文（判读物理问题的三步法）；没有该节时返回 None。"""
    readme = root / "research" / "README.md"
    if not readme.is_file():
        return None
    _, found, rest = readme.read_text(encoding="utf-8").partition(f"\n## {_METHOD_TITLE}\n")
    if not found:
        return None
    return dict(title=_METHOD_TITLE, text=rest.split("\n## ", 1)[0].strip(), path="research/README.md")


def _sources(root: Path, note: Path, body: str) -> list[str]:
    links = []
    for target in re.findall(r"\]\(([^)]+)\)", body):
        path = (note.parent / target).resolve()
        if path.is_relative_to(root) and path.is_file():
            links.append(path.relative_to(root).as_posix())
    return links


def _text(value: Any) -> bool:
    return isinstance(value, str) and bool(value.strip())


def _date_text(value: Any, where: str, *, required: bool) -> str | None:
    """日期只接受 YAML 日期或 YYYY-MM-DD 字符串；可选字段允许 null。"""
    if value is None and not required:
        return None
    if isinstance(value, dt.date) and not isinstance(value, dt.datetime):
        return value.isoformat()
    if isinstance(value, str):
        try:
            return dt.date.fromisoformat(value.strip()).isoformat()
        except ValueError:
            pass
    raise ValueError(f"{where} 必须是 YYYY-MM-DD 日期")


def _require(entry: Any, keys: tuple[str, ...], where: str) -> dict[str, Any]:
    """必填文本字段须为非空字符串；value 等非文本字段另行校验。"""
    if not isinstance(entry, dict):
        raise ValueError(f"{where} 必须是映射")
    bad = [key for key in keys if not _text(entry.get(key))]
    if bad:
        raise ValueError(f"{where} 的 {', '.join(bad)} 必须是非空文本")
    return entry


def _number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def _text_list(value: Any) -> bool:
    return isinstance(value, list) and all(_text(item) for item in value)


def _source_runs(value: Any) -> bool:
    """source_run 是一个运行，或多批复现的非空运行列表。"""
    return _text(value) or (_text_list(value) and bool(value))


def _read_yaml(path: Path, where: str) -> Any:
    try:
        return yaml.safe_load(path.read_text(encoding="utf-8"))
    except yaml.YAMLError as exc:
        raise ValueError(f"{where} 不是合法 YAML：{exc}") from exc


def _load_card(root: Path, active: set[str]) -> dict[str, Any] | None:
    """读取并校验事实卡；文件不存在返回 None。"""
    path = root / "research" / "current.yaml"
    if not path.is_file():
        return None
    if path.resolve() != path:
        raise ValueError("research/current.yaml 不能是链接")
    data = _read_yaml(path, "research/current.yaml")
    if not isinstance(data, dict):
        raise ValueError("research/current.yaml 必须是映射")
    card = data
    focus, parameters, anchors = (card.get(key) or [] for key in ("focus", "parameters", "anchors"))
    if not all(isinstance(items, list) for items in (focus, parameters, anchors)):
        raise ValueError("research/current.yaml 的 focus、parameters、anchors 必须是列表")
    updated = _date_text(card.get("updated"), "research/current.yaml 的 updated", required=True)
    for item in focus:
        _require(item, ("id", "question"), "focus 条目")
        if not _text_list(item.get("experiments")):
            raise ValueError(f"focus {item['id']} 的 experiments 必须是文本列表（可为空）")
        item["since"] = _date_text(item.get("since"), f"focus {item['id']} 的 since", required=True)
        item["archived_experiments"] = [e for e in item["experiments"] if e not in active]
    for item in parameters:
        _require(item, ("id", "quantity", "unit", "status"), "parameters 条目")
        if item["status"] not in _STATUSES:
            raise ValueError(f"参数 {item['id']} 的 status 只能是 {'/'.join(_STATUSES)}")
        if not _number(item.get("value")):
            raise ValueError(f"参数 {item['id']} 的 value 必须是有限数值")
        if item.get("uncertainty") is not None and not _number(item["uncertainty"]):
            raise ValueError(f"参数 {item['id']} 的 uncertainty 必须是有限数值")
        item["date"] = _date_text(item.get("date"), f"参数 {item['id']} 的 date", required=False)
        if item["status"] == "recalled":
            if not _text(item.get("note")):
                raise ValueError(f"参数 {item['id']} 为 recalled，必须写 note 说明来源")
        elif not (_source_runs(item.get("source_run")) and item["date"]):
            raise ValueError(f"参数 {item['id']} 为 {item['status']}，必须写 source_run（运行或运行列表）与 date")
    coils = _coil_view(root, parameters)
    for item in anchors:
        _require(item, ("name", "unit", "use"), "anchors 条目")
        if not _number(item.get("value")):
            raise ValueError(f"锚点 {item['name']} 的 value 必须是有限数值")
        if item.get("basis") not in _BASES:
            raise ValueError(f"锚点 {item['name']} 的 basis 只能是 {'/'.join(_BASES)}")
    card = dict(updated=updated, focus=focus, parameters=parameters, anchors=anchors,
                path="research/current.yaml")
    if coils is not None:
        card["coils"] = coils
    return card


def _coil_view(root: Path, parameters: list[dict[str, Any]]) -> dict[str, Any] | None:
    """核对参数的 coil/loop 引用，按当前映射标出 applicable；返回台账与当前连接的精简视图。

    没有线圈台账时返回 None；此时参数不得挂 coil。
    """
    fields = {item["id"]: entry_coil_fields(item, f"参数 {item['id']}") for item in parameters}
    registry = load_coil_registry(root)
    if registry is None:
        if any(fields.values()):
            raise ValueError("事实卡参数挂了线圈，但缺少 params/coils.yaml")
        return None
    connections = current_connections(root)
    problems = unknown_references(connections, registry)
    for item in parameters:
        if fields[item["id"]] is None:
            continue
        coil_ids_, loop = fields[item["id"]]
        missing = [coil for coil in coil_ids_ if coil not in registry["coils"]]
        if missing:
            problems.append(f"参数 {item['id']} 引用了台账里没有的线圈 {missing}")
        if loop is not None and loop not in registry["loops"]:
            problems.append(f"参数 {item['id']} 引用了台账里没有的回路 {loop}")
        item["applicable"], reason = applicability(item["coil"], loop, connections)
        if reason is not None:
            item["inapplicable_reason"] = reason
    if problems:
        raise ValueError("；".join(problems))
    used_loops = {connection["loop"] for connection in connections.values()} | {
        value[1] for value in fields.values() if value is not None}
    return dict(
        path="params/coils.yaml",
        connections=connections,
        coils={key: {name: entry[name] for name in ("label", "axis", "turns") if name in entry}
               | ({"design_K": {k: entry["design_K"][k] for k in ("value", "unit")}} if "design_K" in entry else {})
               for key, entry in registry["coils"].items()},
        loops={key: {name: entry[name] for name in ("label", "series", "status", "since")}
               for key, entry in registry["loops"].items() if key in used_loops},
    )


def _mentions(name: str, text: str) -> bool:
    return re.search(rf"(?<![\w-]){re.escape(name)}(?![\w-])", text) is not None


def _narrow_card(card: dict[str, Any], query: str) -> dict[str, Any]:
    """带 query 时事实卡只留匹配条目，再补一跳 id 关联，略去的条数记在 ``omitted``。

    一跳关联指：说明里提到命中条目 id 的条目，以及命中条目说明里提到的条目。主要矛盾常记在
    相邻参数的说明里（如回路电阻条目记着 β 不闭合），只按字面匹配会把它漏掉。
    线圈台账只在留下的参数挂了线圈或回路、或 query 命中台账时附上。
    """
    text = {(section, entry[key]): json.dumps(entry, ensure_ascii=False, default=str)
            for section, key in _CARD_SECTIONS.items() for entry in card[section]}
    hits = {key for key, body in text.items() if _query_matches(query, body)}
    kept = hits | {key for key, body in text.items() for hit in hits
                   if _mentions(hit[1], body) or _mentions(key[1], text[hit])}
    narrowed = dict(card)
    omitted = {}
    for section, key in _CARD_SECTIONS.items():
        narrowed[section] = [entry for entry in card[section] if (section, entry[key]) in kept]
        if dropped := len(card[section]) - len(narrowed[section]):
            omitted[section] = dropped
    if "coils" in card and not (
        any("coil" in entry or "loop" in entry for entry in narrowed["parameters"])
        or _query_matches(query, json.dumps(card["coils"], ensure_ascii=False))
    ):
        del narrowed["coils"]
        omitted["coils"] = 1
    if omitted:
        narrowed["omitted"] = omitted
    return narrowed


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
    with_card: bool = False, limit: int = 10, offset: int = 0,
) -> dict[str, Any]:
    """返回事实卡与匹配的笔记，标记归档实验，不从历史目录推断当前装置的参数。

    未指定 ``topic`` 时顶层另附 ``method``：判读物理问题的「先估量级」三步法原文。
    指定 ``topic`` 时默认不附事实卡 ``current``（索引查询已给过），``with_card`` 为真才附。
    带 ``query`` 时事实卡按 :func:`_narrow_card` 收窄，不带 query 返回全卡。
    """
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
        parts = text.split("---\n", 2)
        if len(parts) != 3:
            raise ValueError(f"研究笔记 {slug} 的 frontmatter 未闭合")
        _, header, body = parts
        try:
            meta = yaml.safe_load(header)
        except yaml.YAMLError as exc:
            raise ValueError(f"研究笔记 {slug} 的 frontmatter 不是合法 YAML：{exc}") from exc
        if not isinstance(meta, dict) or not all(_text_list(meta.get(key)) for key in ("experiments", "quantities")):
            raise ValueError(f"研究笔记 {slug} 的实验或物理量清单无效")
        experiments = meta["experiments"]
        if experiment_id and experiment_id not in experiments:
            continue
        intro, *chunks = body.strip().split("\n## ")
        if not intro.startswith("# ") or "\n" not in intro or any("\n" not in chunk for chunk in chunks):
            raise ValueError(f"研究笔记 {slug} 须以「# 标题」与摘要开头，每个小节标题下须有正文")
        title, summary = intro.removeprefix("# ").split("\n", 1)
        sections = dict(chunk.split("\n", 1) for chunk in chunks)
        categories = [key for key, name in _SECTIONS.items() if name in sections]
        if category and category not in categories:
            continue
        selected = sections[_SECTIONS[category]].strip() if category else body.strip()
        if query and not _query_matches(query, f"{slug} {intro} {header} {selected}"):
            continue
        item = dict(id=slug, title=title, summary=summary.strip(), categories=categories,
                    experiments=experiments, archived_experiments=[e for e in experiments if e not in active],
                    quantities=meta["quantities"], runs=meta.get("runs", {}),
                    updated=_date_text(meta.get("updated"), f"研究笔记 {slug} 的 updated", required=False),
                    path=note.relative_to(root).as_posix())
        if detail:
            item.update(text=selected, sources=_sources(root, note, selected))
        items.append(item)
    result: dict[str, Any] = {}
    if topic is None and (method := _method(root)) is not None:
        result["method"] = method
    if topic is None or with_card:
        card = _load_card(root, active)
        result["current"] = _narrow_card(card, query) if query and card is not None else card
    result.update(total=len(items), limit=limit, offset=offset, items=items[offset:offset + limit])
    return result
