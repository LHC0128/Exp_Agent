"""线圈台账 params/coils.yaml：物理线圈的身份与设计参数，以及驱动回路的串联电阻配置。

映射条目用 ``coil`` 标当前接的线圈：确认的写单个 ID，未确认的写候选列表。信号源驱动的通道
另用 ``loop`` 标回路（串联电阻配置）。运行目录快照这两项和所引用的台账条目；事实卡参数用同名
字段挂到台账 ID，查询时按当前映射判定是否仍适用。台账是运行记录的附加信息，读取失败不阻塞
运行，错误写进快照的 ``error``。
"""

from __future__ import annotations

import datetime as dt
import math
import re
from pathlib import Path
from typing import Any, Mapping

import yaml

from .common import find_project_root

SCHEMA_VERSION = 1
AXES = ("x", "y", "z")
# 装置拓扑图上的画法：套在桶外的多组线圈、贴桶内壁的小线圈、亥姆霍兹对、余弦绕组。
SHAPES = ("stack", "solenoid", "helmholtz", "cosine")
STATUSES = ("confirmed", "recorded", "recalled")
_ID_RE = re.compile(r"[a-z0-9][a-z0-9-]*")


def coil_registry_path(root: Path | None = None) -> Path:
    return (root or find_project_root()) / "params" / "coils.yaml"


def _text(value: Any) -> bool:
    return isinstance(value, str) and bool(value.strip())


def _optional_text(value: Any) -> bool:
    return value is None or isinstance(value, str)


def _number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def _check_id(value: Any, where: str) -> str:
    if not isinstance(value, str) or not _ID_RE.fullmatch(value):
        raise ValueError(f"{where} 的 ID 只能用小写字母、数字和连字符：{value!r}")
    return value


def coil_ids(value: Any, where: str) -> tuple[str, ...]:
    """把 ``coil`` 字段规整为 ID 元组：单个 ID 表示已确认，列表表示候选。"""
    items = [value] if isinstance(value, str) else value
    if not isinstance(items, list) or not items:
        raise ValueError(f"{where} 的 coil 须是线圈 ID 或非空的候选 ID 列表")
    ids = tuple(_check_id(item, f"{where} 的 coil") for item in items)
    if len(set(ids)) != len(ids):
        raise ValueError(f"{where} 的 coil 候选重复")
    return ids


def entry_coil_fields(config: Mapping[str, Any], where: str) -> tuple[tuple[str, ...], str | None] | None:
    """读取映射条目或事实卡条目的 coil/loop；没写 coil 返回 None，loop 必须随 coil 出现。"""
    loop = config.get("loop")
    if "coil" not in config:
        if loop is not None:
            raise ValueError(f"{where} 写了 loop 但没写 coil")
        return None
    ids = coil_ids(config["coil"], where)
    if loop is not None:
        _check_id(loop, f"{where} 的 loop")
    return ids, loop


def _validate_coil(coil_id: str, entry: Any) -> dict[str, Any]:
    where = f"线圈 {coil_id}"
    if not isinstance(entry, Mapping):
        raise ValueError(f"{where} 必须是映射")
    if not all(_text(entry.get(key)) for key in ("label", "description")):
        raise ValueError(f"{where} 必须写 label 与 description")
    if entry.get("axis") not in AXES:
        raise ValueError(f"{where} 的 axis 只能是 {'/'.join(AXES)}")
    if entry.get("shape") is not None and entry["shape"] not in SHAPES:
        raise ValueError(f"{where} 的 shape 只能是 {'/'.join(SHAPES)}")
    aliases = entry.get("aliases", [])
    if not isinstance(aliases, list) or not all(_text(item) for item in aliases):
        raise ValueError(f"{where} 的 aliases 必须是文本列表")
    turns = entry.get("turns")
    if turns is not None and not (
        (isinstance(turns, int) and not isinstance(turns, bool) and turns > 0)
        or (isinstance(turns, list) and turns
            and all(isinstance(item, int) and not isinstance(item, bool) and item > 0 for item in turns))
    ):
        raise ValueError(f"{where} 的 turns 必须是正整数或正整数列表")
    resistance = entry.get("resistance_ohm")
    if resistance is not None and not (_number(resistance) and resistance > 0):
        raise ValueError(f"{where} 的 resistance_ohm 必须是正数")
    design = entry.get("design_K")
    if design is not None and not (
        isinstance(design, Mapping) and _number(design.get("value")) and _text(design.get("unit"))
    ):
        raise ValueError(f"{where} 的 design_K 必须写数值 value 与单位 unit")
    if design is not None and not _optional_text(design.get("note")):
        raise ValueError(f"{where} 的 design_K.note 必须是文本；像日期或数字的内容请加引号")
    geometry = entry.get("geometry")
    if geometry is not None:
        if not isinstance(geometry, Mapping):
            raise ValueError(f"{where} 的 geometry 必须是映射")
        angles = geometry.get("wire_angles_deg")
        if angles is not None and not (isinstance(angles, list) and angles and all(_number(item) for item in angles)):
            raise ValueError(f"{where} 的 geometry.wire_angles_deg 必须是非空的角度列表")
    return dict(entry)


def _validate_loop(loop_id: str, entry: Any) -> dict[str, Any]:
    where = f"回路 {loop_id}"
    if not isinstance(entry, Mapping) or not _text(entry.get("label")):
        raise ValueError(f"{where} 必须是映射并写 label")
    series = entry.get("series")
    if not isinstance(series, list):
        raise ValueError(f"{where} 的 series 必须是串联元件列表（可为空）")
    for item in series:
        if not (isinstance(item, Mapping) and _text(item.get("name"))
                and (item.get("ohm") is None or (_number(item["ohm"]) and item["ohm"] >= 0))):
            raise ValueError(f"{where} 的串联元件须写 name 与非负 ohm（未知写 null）")
    if entry.get("status") not in STATUSES:
        raise ValueError(f"{where} 的 status 只能是 {'/'.join(STATUSES)}")
    if entry["status"] == "recalled" and not _text(entry.get("note")):
        raise ValueError(f"{where} 为 recalled，必须写 note 说明来源")
    if not _optional_text(entry.get("note")):
        raise ValueError(f"{where} 的 note 必须是文本；像日期或数字的内容请加引号")
    since = entry.get("since")
    try:
        since = since if isinstance(since, dt.date) else dt.date.fromisoformat(str(since))
    except ValueError:
        raise ValueError(f"{where} 的 since 必须是 YYYY-MM-DD 日期") from None
    return {**entry, "since": since.isoformat()}


def load_coil_registry(root: Path | None = None) -> dict[str, dict[str, Any]] | None:
    """读取并校验线圈台账；文件不存在返回 None。"""
    path = coil_registry_path(root)
    if not path.is_file():
        return None
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
    except yaml.YAMLError as exc:
        raise ValueError(f"params/coils.yaml 不是合法 YAML：{exc}") from exc
    if not isinstance(data, Mapping) or data.get("schema_version") != SCHEMA_VERSION:
        raise ValueError(f"params/coils.yaml 必须是映射且 schema_version 为 {SCHEMA_VERSION}")
    coils, loops = data.get("coils") or {}, data.get("loops") or {}
    if not isinstance(coils, Mapping) or not isinstance(loops, Mapping):
        raise ValueError("params/coils.yaml 的 coils、loops 必须是映射")
    return {
        "coils": {_check_id(key, "线圈"): _validate_coil(key, value) for key, value in coils.items()},
        "loops": {_check_id(key, "回路"): _validate_loop(key, value) for key, value in loops.items()},
    }


def mapping_connections(mappings: Mapping[str, Mapping[str, Any]]) -> dict[str, dict[str, Any]]:
    """映射里标了线圈的条目：``{映射键: {coil, loop, confirmed}}``，coil 保留原写法。"""
    result: dict[str, dict[str, Any]] = {}
    for key, config in mappings.items():
        fields = entry_coil_fields(config, f"映射 {key}")
        if fields is None:
            continue
        ids, loop = fields
        result[str(key)] = {"coil": ids[0] if len(ids) == 1 else list(ids), "loop": loop,
                            "confirmed": len(ids) == 1}
    return result


def unknown_references(
    connections: Mapping[str, Mapping[str, Any]], registry: Mapping[str, Any] | None,
) -> list[str]:
    """连接里引用了台账没有的线圈或回路时，返回逐条说明。"""
    if not connections:
        return []
    if registry is None:
        return ["映射标了线圈，但缺少 params/coils.yaml"]
    problems = []
    for key, connection in connections.items():
        ids = coil_ids(connection["coil"], f"映射 {key}")
        missing = [coil for coil in ids if coil not in registry["coils"]]
        if missing:
            problems.append(f"映射 {key} 引用了台账里没有的线圈 {missing}")
        if connection.get("loop") is not None and connection["loop"] not in registry["loops"]:
            problems.append(f"映射 {key} 引用了台账里没有的回路 {connection['loop']}")
    return problems


def validate_mapping_references(mappings: Mapping[str, Mapping[str, Any]], root: Path | None = None) -> None:
    """保存映射时拒绝引用台账里没有的线圈或回路。"""
    problems = unknown_references(mapping_connections(mappings), load_coil_registry(root))
    if problems:
        raise ValueError("；".join(problems))


def coil_snapshot(mappings: Mapping[str, Mapping[str, Any]], root: Path | None = None) -> dict[str, Any]:
    """运行目录用的线圈快照：当前连接与所引用的台账条目。台账读取失败写进 error，不抛出。"""
    connections = mapping_connections(mappings)
    try:
        registry = load_coil_registry(root)
    except (OSError, ValueError) as exc:
        return {"connections": connections, "coils": {}, "loops": {}, "error": str(exc)}
    problems = unknown_references(connections, registry)
    coils: dict[str, Any] = {}
    loops: dict[str, Any] = {}
    if registry is not None:
        for key, connection in connections.items():
            for coil in coil_ids(connection["coil"], f"映射 {key}"):
                if coil in registry["coils"]:
                    coils[coil] = registry["coils"][coil]
            if connection.get("loop") in registry["loops"]:
                loops[connection["loop"]] = registry["loops"][connection["loop"]]
    return {"connections": connections, "coils": coils, "loops": loops,
            "error": "；".join(problems) if problems else None}


def current_connections(root: Path | None = None) -> dict[str, dict[str, Any]]:
    """生效装置映射里标了线圈的条目。"""
    from .setups import effective_mapping_path

    path = effective_mapping_path(root or find_project_root())
    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    mappings = data.get("mapping") or {}
    if not isinstance(mappings, Mapping):
        raise ValueError(f"{path.name} 的 mapping 必须是映射")
    return mapping_connections(mappings)


def applicability(
    coil: Any, loop: str | None, connections: Mapping[str, Mapping[str, Any]],
) -> tuple[bool, str | None]:
    """挂在 coil/loop 上的参数对当前映射是否仍适用；不适用时给出原因。

    线圈候选与当前任一连接的候选有交集即视为线圈仍接着；参数写了 loop 时还要求该连接的回路相同。
    """
    ids = set(coil_ids(coil, "参数"))
    matched = [connection for connection in connections.values()
               if ids & set(coil_ids(connection["coil"], "映射"))]
    if not matched:
        return False, f"线圈 {sorted(ids)} 当前未接"
    if loop is not None and all(connection.get("loop") != loop for connection in matched):
        current = sorted({str(connection.get("loop")) for connection in matched})
        return False, f"回路已改：参数属于 {loop}，当前为 {current}"
    return True, None
