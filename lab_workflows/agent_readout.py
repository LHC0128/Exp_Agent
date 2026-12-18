"""把离线分析 summary 读成 agent 可直接用的物理量：声明指标求值、记录表取列、整体紧凑化。

入口都只读已校验的 summary 映射，不碰运行目录与仪器：

- ``evaluate_metrics``：按实验 ``AgentReadout`` 声明给出带单位的头条物理量；
- ``extract_table``：从 summary 的记录列表（声明表名或点路径）按列分页取回；
- ``compact_summary``：未声明的 summary 也能一眼看全结构，长列表折成表提示；
- ``compact_analysis`` / ``run_readout``：分析状态紧凑视图与结果摘要里的 readout。

查询参数校验与表分页常量在 ``agent_views``（客户端共用的纯函数），此处原样复用。
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from typing import Any

from .agent_views import (
    TABLE_LIMIT_DEFAULT,
    TABLE_LIMIT_MAX,
    analysis_block_reason,
    brief_readout,
    validate_table_query,
)
from .experiments.contracts import AgentReadout, ReadoutMetric, ReadoutTable

__all__ = [
    "TABLE_LIMIT_DEFAULT", "TABLE_LIMIT_MAX", "blocked_metrics", "compact_analysis",
    "compact_summary", "describe_readout", "evaluate_metrics", "extract_table", "run_readout",
    "validate_table_query",
]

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
    if metric.ratio is not None:
        return f"{metric.ratio[0]} / {metric.ratio[1]}"
    scale = "" if metric.scale == 1.0 else f" ×{metric.scale:g}"
    if metric.path is not None:
        return metric.path + scale
    where = "".join(f" {key}={value}" for key, value in metric.where)
    return f"{metric.reduce}({metric.table}.{metric.column}){scale}{where}"


def _grid_edges(metric: ReadoutMetric, rows: Sequence[Mapping[str, Any]], row: Mapping[str, Any]) -> list[str]:
    """所选行落在哪些扫描轴的网格端点；网格是同 ``where`` 的全部行，少于 3 个取值不判。"""
    matching = [item for item in rows if all(item.get(key) == expected for key, expected in metric.where)]
    edges = []
    for axis in metric.edge:
        grid = {value for item in matching if (value := _number(item.get(axis))) is not None}
        value = _number(row.get(axis))
        if len(grid) >= 3 and value is not None and value in (min(grid), max(grid)):
            edges.append(axis)
    return edges


def _evaluate(metric: ReadoutMetric, readout: AgentReadout, summary: Mapping[str, Any]):
    """返回 (值, 所选行上的 at 列, at 中落在网格端点的轴, 不可用原因)。"""
    if metric.path is not None:
        raw = _lookup(summary, metric.path)
        if raw is _MISSING:
            return None, None, None, "summary 缺少该路径"
        value = _cell(raw)
        if value is None:
            return None, None, None, f"值不是有限标量（{type(raw).__name__}）"
        if metric.scale != 1.0:
            if _number(value) is None:
                return None, None, None, "换算系数只用于数值"
            value = value * metric.scale
        return value, None, None, None
    table = _declared_table(readout, metric.table)
    if _lookup(summary, table.path) is _MISSING:
        return None, None, None, f"summary 没有 {table.path} 表"
    rows = _rows(summary, table.path)
    if rows is None:
        return None, None, None, f"summary.{table.path} 不是记录列表"
    selected = [row for row in rows
                if all(row.get(key) == expected for key, expected in metric.where)
                and _number(row.get(metric.column)) is not None]
    if not selected:
        return None, None, None, "没有满足条件且该列为有限数值的行"
    if metric.reduce == "first":
        row = selected[0]
    elif metric.reduce == "last":
        row = selected[-1]
    else:
        pick = min if metric.reduce == "min" else max
        row = pick(selected, key=lambda item: item[metric.column])
    at = {key: _cell(row.get(key)) for key in metric.at} if metric.at else None
    edges = _grid_edges(metric, rows, row) if metric.edge else None
    return row[metric.column] * metric.scale, at, edges or None, None


def _version_note(readout: AgentReadout, summary: Mapping[str, Any]) -> str | None:
    """summary 的分析版本与声明的当前版本不同时给出说明；未声明当前版本时不比对。"""
    current = readout.analysis_version
    if current is None:
        return None
    found = summary.get("analysis_version")
    if found == current:
        return None
    return f"分析版本 {found if isinstance(found, str) and found else '未记录'} 与当前 {current} 不同"


def _rerun_hint(readout: AgentReadout, run: Mapping[str, Any] | None) -> str:
    steps = ",".join(readout.rerun_steps)
    if not steps:
        return "按当前版本重跑离线分析后可读"
    run = run or {}
    experiment = run.get("experiment_id") or "EXP"
    run_id = run.get("run_id") or "RUN"
    revision = run.get("revision")
    revision = revision if isinstance(revision, int) and not isinstance(revision, bool) else "N"
    return (f"重跑 {steps} 后可读：`analyze {experiment} {run_id} --revision {revision} --steps {steps}`，"
            "或在 GUI 历史页重跑")


def evaluate_metrics(
    readout: AgentReadout | None, summary: Mapping[str, Any], *, run: Mapping[str, Any] | None = None,
) -> list[dict[str, Any]]:
    """按声明逐项求值；缺数据的项标 ``unavailable`` 并给原因，不抛异常。

    summary 的分析版本与声明的当前版本不同时，取不到的项改标 ``outdated``，原因附重跑办法；
    ``run`` 是分析状态投影（``experiment_id``/``run_id``/``revision``），用来写出可直接执行的重跑命令。
    """
    if readout is None:
        return []
    version_note = _version_note(readout, summary)
    items: list[dict[str, Any]] = []
    by_name: dict[str, dict[str, Any]] = {}
    for metric in readout.metrics:
        if metric.ratio is not None:
            value, at, edges, reason = _ratio(metric, by_name)
        else:
            value, at, edges, reason = _evaluate(metric, readout, summary)
        status = "ok" if reason is None else "unavailable"
        if reason is not None and metric.ratio is not None:
            if any(by_name[name]["status"] == "outdated" for name in metric.ratio):
                status = "outdated"
        elif reason is not None and version_note is not None:
            status = "outdated"
            reason = f"{version_note}，{reason}；{_rerun_hint(readout, run)}"
        item: dict[str, Any] = {
            "name": metric.name, "value": value, "unit": metric.unit,
            "meaning": metric.meaning, "source": _metric_source(metric), "status": status,
        }
        if at is not None:
            item["at"] = at
        if edges is not None:
            item["at_edge"] = edges
        if reason is not None:
            item["reason"] = reason
        items.append(item)
        by_name[metric.name] = item
    return items


def _ratio(metric: ReadoutMetric, by_name: Mapping[str, Mapping[str, Any]]):
    """比值指标：分子、分母都 ``ok`` 且为非零数值时求比；返回 (值, at, 端点, 原因)。"""
    numerator, denominator = (by_name[name] for name in metric.ratio)
    for part in (numerator, denominator):
        if part["status"] != "ok":
            return None, None, None, f"依赖 {part['name']} 为 {part['status']}"
    top, bottom = _number(numerator["value"]), _number(denominator["value"])
    if top is None or bottom is None or bottom == 0:
        return None, None, None, "分子或分母不是非零数值"
    return _number(top / bottom), None, None, None


def describe_readout(readout: AgentReadout | None) -> dict[str, Any] | None:
    """声明本身的紧凑描述，供实验详情告诉 agent 能读到什么；声明了当前分析版本时一并给出。"""
    if readout is None:
        return None
    described: dict[str, Any] = {
        "metrics": [{"name": m.name, "unit": m.unit, "meaning": m.meaning,
                     "source": _metric_source(m)} for m in readout.metrics],
        "tables": [{"name": t.name, "path": t.path, "columns": list(t.columns),
                    "units": dict(t.units), "meaning": t.meaning} for t in readout.tables],
    }
    if readout.analysis_version is not None:
        described["analysis_version"] = readout.analysis_version
        described["rerun_steps"] = list(readout.rerun_steps)
    return described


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
        known = list(dict.fromkeys([*(t.name for t in (readout.tables if readout else ())),
                                    *_table_paths(summary)]))
        raise LookupError(f"summary.{path} 不是记录列表；可取的表：{'、'.join(known) or '无'}")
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


def _table_paths(summary: Mapping[str, Any], prefix: str = "", depth: int = 0) -> list[str]:
    """与 ``compact_summary`` 同深度可见的记录列表点路径。"""
    paths: list[str] = []
    for key, value in summary.items():
        if not isinstance(key, str):
            continue
        if isinstance(value, list) and value and all(isinstance(row, Mapping) for row in value):
            paths.append(prefix + key)
        elif (isinstance(value, Mapping) and depth + 1 < _COMPACT_DEPTH
              and len(value) <= _MAPPING_KEY_LIMIT):
            paths.extend(_table_paths(value, f"{prefix}{key}.", depth + 1))
    return paths


def blocked_metrics(readout: AgentReadout, reason: str) -> list[dict[str, Any]]:
    """分析不可取值时的 readout：各项 ``status=blocked``、``value=None`` 并给原因。"""
    return [{"name": m.name, "value": None, "unit": m.unit, "meaning": m.meaning,
             "source": _metric_source(m), "status": "blocked", "reason": reason}
            for m in readout.metrics]


def run_readout(
    readout: AgentReadout,
    run_summary: Mapping[str, Any],
    raw_summary: Mapping[str, Any],
    *,
    analysis: Mapping[str, Any] | None,
    analysis_error: Mapping[str, Any] | None,
) -> list[dict[str, Any]]:
    """结果摘要里的 readout：沿用 ``--metric`` 的完整性检查，通过才从分析 summary 求值。

    ``run_summary`` 是六字段紧凑摘要，``analysis`` 为 ``{"state", "summary"}``，
    ``analysis_error`` 为分析状态接口 409/422 的 ``{status, detail, error_code}``。
    """
    reason = analysis_block_reason(
        run_summary, raw_summary=raw_summary, analysis=analysis, analysis_error=analysis_error,
    )
    if reason is not None:
        return blocked_metrics(readout, reason)
    return evaluate_metrics(readout, analysis["summary"], run=analysis["state"])


def compact_analysis(
    projected: Mapping[str, Any],
    summary: Mapping[str, Any],
    *,
    readout: AgentReadout | None = None,
    table: str | None = None,
    columns: Sequence[str] | None = None,
    limit: int = TABLE_LIMIT_DEFAULT,
    offset: int = 0,
) -> dict[str, Any]:
    """分析状态紧凑视图：``project_analysis_payload`` 的身份与步骤投影 + 紧凑 summary。

    实验有声明时附 ``readout``（直接按当前 summary 求值，不做完成度门控），给了 ``table`` 时附
    ``extract_table`` 结果、readout 用精简形；表或列不存在抛 LookupError，查询参数非法抛 ValueError。
    """
    content: dict[str, Any] = {**projected, "summary": compact_summary(summary)}
    if readout is not None:
        items = evaluate_metrics(readout, summary, run=projected)
        content["readout"] = items if table is None else brief_readout(items)
    if table is not None:
        content["table"] = extract_table(summary, table, readout=readout, columns=columns,
                                         limit=limit, offset=offset)
    return content
