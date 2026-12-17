"""跨实验值事实聚合（只读，不判断质量/单位/约束策略，不授权、不预检、不提交）。"""
from __future__ import annotations

from collections.abc import Mapping, Sequence
from copy import deepcopy
from typing import Any

__all__ = ["parse_mapping_items", "validate_mapping_inputs", "build_plan"]

_FIELD_KEYS = ("name", "type", "unit", "read_only", "minimum", "maximum", "options")


def parse_mapping_items(items: Sequence[str] | None, option: str) -> dict[str, str] | None:
    """解析可重复的 --metric/--parameter TARGET=SOURCE；未给出返回 None，重复目标拒绝。"""
    if not items:
        return None
    result: dict[str, str] = {}
    for item in items:
        if not isinstance(item, str):
            raise ValueError(f"{option} 必须是 TARGET=SOURCE 字符串：{item!r}")
        target, sep, source = item.partition("=")
        if not sep or not target.strip() or not source.strip():
            raise ValueError(f"{option} 必须为 TARGET=SOURCE 的非空映射：{item!r}")
        if target in result:
            raise ValueError(f"{option} 目标字段重复：{target}")
        result[target] = source
    return result


def _normalize_mapping(value: Any, name: str) -> dict[str, str] | None:
    if value is None:
        return None
    if not isinstance(value, Mapping):
        raise ValueError(f"{name} 必须是 TARGET->SOURCE 映射")
    if not value:
        raise ValueError(f"{name} 映射不能为空")
    normalized: dict[str, str] = {}
    for target, source in value.items():
        if not isinstance(target, str) or not target.strip():
            raise ValueError(f"{name} 目标字段名必须为非空字符串：{target!r}")
        if not isinstance(source, str) or not source.strip():
            raise ValueError(f"{name} 源字段或指标路径必须为非空字符串：{source!r}")
        normalized[target] = source
    return normalized


def validate_mapping_inputs(
    metrics: Mapping[str, str] | None,
    parameters: Mapping[str, str] | None,
) -> tuple[dict[str, str] | None, dict[str, str] | None]:
    """校验映射明确非空、源/目标为字符串且所有目标唯一（跨指标/参数也不得重复）。"""
    normalized_metrics = _normalize_mapping(metrics, "metrics")
    normalized_parameters = _normalize_mapping(parameters, "parameters")
    if normalized_metrics is None and normalized_parameters is None:
        raise ValueError("至少需要一个非空的 metrics 或 parameters 映射")
    if normalized_metrics is not None and normalized_parameters is not None:
        duplicates = [
            target for target in normalized_metrics if target in normalized_parameters
        ]
        if duplicates:
            raise ValueError(
                "目标字段重复，每个目标只能映射一次：" + "、".join(duplicates)
            )
    return normalized_metrics, normalized_parameters


def _schema_fields(schema: Mapping[str, Any] | None, label: str) -> dict[str, Mapping[str, Any]]:
    if schema is None:
        return {}
    if not isinstance(schema, Mapping):
        raise ValueError(f"{label} schema 响应必须是对象")
    raw_fields = schema.get("fields")
    if not isinstance(raw_fields, list):
        raise ValueError(f"{label} schema 缺少 fields 数组")
    fields: dict[str, Mapping[str, Any]] = {}
    for index, field in enumerate(raw_fields, start=1):
        if not isinstance(field, Mapping):
            raise ValueError(f"{label} schema 第 {index} 个字段必须是对象")
        name = field.get("name")
        if not isinstance(name, str) or not name.strip():
            raise ValueError(f"{label} schema 第 {index} 个字段缺少有效 name")
        if name in fields:
            raise ValueError(f"{label} schema 字段重复：{name}")
        fields[name] = field
    return fields


def _field_facts(field: Mapping[str, Any] | None) -> dict[str, Any] | None:
    """只复制 schema 中已存在的事实字段，不做类型/范围/只读判断。"""
    if field is None:
        return None
    return {key: deepcopy(field[key]) for key in _FIELD_KEYS if key in field}


def _item_index(
    source_summary: Mapping[str, Any], field: str, key: str
) -> dict[str, Mapping[str, Any]] | None:
    raw = source_summary.get(field)
    if not isinstance(raw, list):
        return None
    index: dict[str, Mapping[str, Any]] = {}
    for item in raw:
        if isinstance(item, Mapping):
            name = item.get(key)
            if isinstance(name, str) and name and name not in index:
                index[name] = item
    return index


def _quality_facts(source_summary: Mapping[str, Any]) -> dict[str, Any]:
    """原样列出源运行的质量事实，不计算通过/失败结论。"""
    facts: dict[str, Any] = {
        "completion_status": source_summary.get("completion_status"),
        "analysis_status": source_summary.get("analysis_status"),
        "criteria_pass": source_summary.get("criteria_pass"),
    }
    for key in ("native_quality", "metrics_status", "metrics_reason"):
        if key in source_summary:
            facts[key] = deepcopy(source_summary[key])
    return facts


def _source_fact(
    item: Mapping[str, Any] | None,
    index: dict[str, Any] | None,
    *,
    field: str,
    source: str,
    label: str,
) -> tuple[Any, Any, Any, Any]:
    if index is None:
        return None, None, "unavailable", f"源运行结果缺少有效 {field} 数组"
    if item is None:
        return None, None, "missing", f"源运行结果缺少{label}：{source}"
    value = deepcopy(item.get("value"))
    unit = deepcopy(item.get("unit"))
    status = item.get("status")
    if not isinstance(status, str) or not status:
        status = "unknown"
    reason = item.get("reason")
    return value, unit, status, reason if isinstance(reason, str) else None


def build_plan(
    source_experiment_id: str,
    run_id: str,
    source_summary: Mapping[str, Any],
    source_schema: Mapping[str, Any] | None,
    target_experiment_id: str,
    target_schema: Mapping[str, Any],
    *,
    metrics: Mapping[str, str] | None = None,
    parameters: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """聚合源运行值与 schema 事实；单位/类型/范围/质量等判断留给调用方。"""
    metrics_norm, parameters_norm = validate_mapping_inputs(metrics, parameters)
    if not isinstance(source_summary, Mapping):
        raise ValueError("源运行结果必须是对象")
    target_fields = _schema_fields(target_schema, f"目标实验 {target_experiment_id}")
    source_fields = (
        _schema_fields(source_schema, f"源实验 {source_experiment_id}")
        if parameters_norm is not None
        else {}
    )
    overrides: dict[str, Any] = {}
    metric_entries: list[dict[str, Any]] = []
    parameter_entries: list[dict[str, Any]] = []

    if metrics_norm is not None:
        metric_index = _item_index(source_summary, "metrics", "path")
        for target_name, source_path in metrics_norm.items():
            item = metric_index.get(source_path) if metric_index is not None else None
            value, unit, status, reason = _source_fact(
                item,
                metric_index,
                field="metrics",
                source=source_path,
                label="指标",
            )
            entry: dict[str, Any] = {
                "target": target_name,
                "source": source_path,
                "value": value,
                "unit": unit,
                "status": status,
                "target_field": _field_facts(target_fields.get(target_name)),
            }
            if reason is not None:
                entry["reason"] = reason
            metric_entries.append(entry)
            if status == "ok":
                overrides[target_name] = deepcopy(value)

    if parameters_norm is not None:
        parameter_index = _item_index(source_summary, "parameters", "name")
        for target_name, source_name in parameters_norm.items():
            item = (
                parameter_index.get(source_name) if parameter_index is not None else None
            )
            value, unit, status, reason = _source_fact(
                item,
                parameter_index,
                field="parameters",
                source=source_name,
                label="历史参数",
            )
            source_field = source_fields.get(source_name)
            if unit is None and source_field is not None:
                unit = deepcopy(source_field.get("unit"))
            entry = {
                "target": target_name,
                "source": source_name,
                "value": value,
                "unit": unit,
                "status": status,
                "source_field": _field_facts(source_field),
                "target_field": _field_facts(target_fields.get(target_name)),
            }
            if reason is not None:
                entry["reason"] = reason
            parameter_entries.append(entry)
            if status == "ok":
                overrides[target_name] = deepcopy(value)

    return {
        "source_experiment_id": source_experiment_id,
        "run_id": run_id,
        "target_experiment_id": target_experiment_id,
        "quality": _quality_facts(source_summary),
        "metrics": metric_entries,
        "parameters": parameter_entries,
        "overrides": overrides,
    }
