"""把离线分析 summary 读成 agent 可直接用的物理量：声明指标求值、记录表取列、整体紧凑化。

三个入口都只读已校验的 summary 映射，不碰运行目录与仪器：

- ``evaluate_metrics``：按实验 ``AgentReadout`` 声明给出带单位的头条物理量；
- ``extract_table``：从 summary 的记录列表（声明表名或点路径）按列分页取回；
- ``compact_summary``：未声明的 summary 也能一眼看全结构，长列表折成表提示。
"""

from __future__ import annotations

import math
import re
from collections.abc import Mapping, Sequence
from typing import Any

from .experiments.contracts import AgentReadout, ReadoutMetric, ReadoutTable

TABLE_LIMIT_DEFAULT = 50
TABLE_LIMIT_MAX = 500
_COLUMN_RE = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9_.-]{0,79}$")
_TABLE_RE = re.compile(r"^[A-Za-z0-9_]+(?:\.[A-Za-z0-9_]+)*$")
_MISSING = object()
_TEXT_LIMIT = 240
_SCALAR_LIST_LIMIT = 20
_MAPPING_KEY_LIMIT = 40
_COMPACT_DEPTH = 3


def _lookup(summary: Any, path: str) -> Any:
    current = summary
    for part in path.split("."):
        if not isinstance(current, Mapping) or part not in current:
            return _MISSING
        current = current[part]
    return current


def _number(value: Any) -> float | int | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    try:
        return value if math.isfinite(value) else None
    except (TypeError, OverflowError):
        return None


def _cell(value: Any) -> Any:
    """表格单元：有限数、布尔、短文本与 None 原样；其余折成 None。"""
    if value is None or isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return _number(value)
    if isinstance(value, str):
        return value if len(value) <= _TEXT_LIMIT else value[:_TEXT_LIMIT] + "…"
    return None


def _rows(summary: Mapping[str, Any], path: str) -> list[Mapping[str, Any]] | None:
    value = _lookup(summary, path)
    if not isinstance(value, list) or any(not isinstance(row, Mapping) for row in value):
        return None
    return value


def _declared_table(readout: AgentReadout | None, name: str) -> ReadoutTable | None:
    if readout is None:
        return None
    return next((item for item in readout.tables if name in (item.name, item.path)), None)


def _metric_source(metric: ReadoutMetric) -> str:
    if metric.path is not None:
        return metric.path
    where = "".join(f" {key}={value}" for key, value in metric.where)
    return f"{metric.reduce}({metric.table}.{metric.column}){where}"


def _evaluate(metric: ReadoutMetric, readout: AgentReadout, summary: Mapping[str, Any]):
    """返回 (值, 所选行上的 at 列, 不可用原因)。"""
    if metric.path is not None:
        raw = _lookup(summary, metric.path)
        if raw is _MISSING:
            return None, None, "summary 缺少该路径"
        value = _cell(raw)
        if value is None:
            return None, None, f"值不是有限标量（{type(raw).__name__}）"
        return value, None, None
    table = _declared_table(readout, metric.table)
    rows = _rows(summary, table.path)
    if rows is None:
        return None, None, f"summary.{table.path} 不是记录列表"
    selected = [row for row in rows
                if all(row.get(key) == expected for key, expected in metric.where)
                and _number(row.get(metric.column)) is not None]
    if not selected:
        return None, None, "没有满足条件且该列为有限数值的行"
    if metric.reduce == "first":
        row = selected[0]
    elif metric.reduce == "last":
        row = selected[-1]
    else:
        pick = min if metric.reduce == "min" else max
        row = pick(selected, key=lambda item: item[metric.column])
    at = {key: _cell(row.get(key)) for key in metric.at} if metric.at else None
    return row[metric.column], at, None


def evaluate_metrics(readout: AgentReadout | None, summary: Mapping[str, Any]) -> list[dict[str, Any]]:
    """按声明逐项求值；缺数据的项标 ``unavailable`` 并给原因，不抛异常。"""
    if readout is None:
        return []
    items = []
    for metric in readout.metrics:
        value, at, reason = _evaluate(metric, readout, summary)
        item: dict[str, Any] = {
            "name": metric.name, "value": value, "unit": metric.unit,
            "meaning": metric.meaning, "source": _metric_source(metric),
            "status": "ok" if reason is None else "unavailable",
        }
        if at is not None:
            item["at"] = at
        if reason is not None:
            item["reason"] = reason
        items.append(item)
    return items


def describe_readout(readout: AgentReadout | None) -> dict[str, Any] | None:
    """声明本身的紧凑描述，供实验详情告诉 agent 能读到什么。"""
    if readout is None:
        return None
    return {
        "metrics": [{"name": m.name, "unit": m.unit, "meaning": m.meaning,
                     "source": _metric_source(m)} for m in readout.metrics],
        "tables": [{"name": t.name, "path": t.path, "columns": list(t.columns),
                    "units": dict(t.units), "meaning": t.meaning} for t in readout.tables],
    }


def validate_table_query(table: Any, columns: Any, limit: Any, offset: Any) -> None:
    """边界校验：表名或点路径、列名、分页；不合法抛 ValueError。"""
    if not isinstance(table, str) or not _TABLE_RE.fullmatch(table):
        raise ValueError(f"表名或点路径非法：{table!r}")
    if columns is not None:
        if not isinstance(columns, (list, tuple)) or not columns:
            raise ValueError("columns 必须是非空列名列表")
        if any(not isinstance(c, str) or not _COLUMN_RE.fullmatch(c) for c in columns):
            raise ValueError(f"columns 含非法列名：{columns!r}")
        if len(set(columns)) != len(columns):
            raise ValueError("columns 不能重复")
    if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= TABLE_LIMIT_MAX:
        raise ValueError(f"limit 必须是 1–{TABLE_LIMIT_MAX} 的整数")
    if isinstance(offset, bool) or not isinstance(offset, int) or offset < 0:
        raise ValueError("offset 必须是非负整数")


def extract_table(
    summary: Mapping[str, Any],
    table: str,
    *,
    readout: AgentReadout | None = None,
    columns: Sequence[str] | None = None,
    limit: int = TABLE_LIMIT_DEFAULT,
    offset: int = 0,
) -> dict[str, Any]:
    """取 summary 中一张记录表的若干列；``table`` 是声明表名或 summary 点路径。

    返回 ``{name, path, columns, units, total, offset, rows}``，``rows`` 为按列顺序的二维数组；
    表不存在或不是记录列表时抛 LookupError，查询参数非法抛 ValueError。
    """
    validate_table_query(table, None if columns is None else list(columns), limit, offset)
    declared = _declared_table(readout, table)
    path = declared.path if declared is not None else table
    rows = _rows(summary, path)
    if rows is None:
        raise LookupError(f"summary.{path} 不是记录列表")
    if columns is None:
        if declared is not None:
            columns = declared.columns
        else:
            columns = tuple(dict.fromkeys(key for row in rows[:20] for key in row))
    columns = list(columns)
    present = {key for row in rows for key in row}
    if missing := [c for c in columns if c not in present]:
        raise LookupError(f"表 {table} 没有列：{'、'.join(missing)}；现有列：{'、'.join(sorted(present))}")
    units = dict(declared.units) if declared is not None else {}
    window = rows[offset:offset + limit]
    return {
        "name": declared.name if declared is not None else table,
        "path": path,
        "columns": columns,
        "units": {c: units[c] for c in columns if c in units},
        "total": len(rows),
        "offset": offset,
        "rows": [[_cell(row.get(c)) for c in columns] for row in window],
    }


def compact_summary(summary: Mapping[str, Any], *, depth: int = 0) -> dict[str, Any]:
    """保留标量与小映射，记录列表折成 ``{"_table": 行数, "columns": [...]}``，便于再按表取回。"""
    result: dict[str, Any] = {}
    for key, value in summary.items():
        if isinstance(value, Mapping):
            if depth + 1 >= _COMPACT_DEPTH or len(value) > _MAPPING_KEY_LIMIT:
                result[key] = {"_keys": len(value)}
            else:
                result[key] = compact_summary(value, depth=depth + 1)
        elif isinstance(value, list):
            if value and all(isinstance(row, Mapping) for row in value):
                columns = list(dict.fromkeys(k for row in value[:20] for k in row))
                result[key] = {"_table": len(value), "columns": columns}
            elif len(value) <= _SCALAR_LIST_LIMIT and all(
                    item is None or isinstance(item, (str, int, float, bool)) for item in value):
                result[key] = [_cell(item) for item in value]
            else:
                result[key] = {"_list": len(value)}
        else:
            result[key] = _cell(value)
    return result
