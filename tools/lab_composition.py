"""跨实验组合的纯映射校验与紧凑计划生成（只读，不授权、不预检、不提交）。"""
from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from copy import deepcopy
from typing import Any

__all__ = ["parse_mapping_items", "validate_mapping_inputs", "build_plan", "validate_candidates", "scalar_equal"]

_TYPE_ALIASES = {
    "string": "string",
    "str": "string",
    "integer": "integer",
    "int": "integer",
    "number": "number",
    "float": "number",
    "double": "number",
    "boolean": "boolean",
    "bool": "boolean",
    "array": "array",
    "list": "array",
    "object": "object",
    "dict": "object",
}

_EXPLICIT_FAILURE_STATUSES = frozenset(
    {
        "failed",
        "error",
        "quality_failed",
        "cancelled",
        "canceled",
        "stale",
        "partial",
        "blocked",
        "invalid",
        "unavailable",
        "aborted",
        "timeout",
        "incomplete",
    }
)
_FAILURE_NATIVE_QUALITY = frozenset(
    {
        "failed",
        "fail",
        "failure",
        "quality_failed",
        "rejected",
        "invalid",
        "bad",
        "false",
        "error",
        "unusable",
    }
)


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


def _finite_number(value: Any) -> bool:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return False
    try:
        return math.isfinite(float(value))
    except (OverflowError, ValueError):
        return False


def _field_type(field: Mapping[str, Any], label: str) -> str:
    raw = field.get("type")
    if not isinstance(raw, str) or not raw.strip():
        raise ValueError(f"{label} schema 缺少有效 type")
    normalized = _TYPE_ALIASES.get(raw.strip().lower())
    if normalized is None:
        raise ValueError(f"{label} schema type 不受支持：{raw!r}")
    return normalized


def _field_unit(field: Mapping[str, Any], label: str, *, allow_empty: bool) -> str:
    if "unit" not in field:
        raise ValueError(f"{label} schema 缺少 unit")
    unit = field.get("unit")
    if not isinstance(unit, str):
        raise ValueError(f"{label} schema unit 必须为字符串：{unit!r}")
    if not allow_empty and not unit.strip():
        raise ValueError(f"{label} 单位不明确：{unit!r}")
    return unit


def _check_read_only(field: Mapping[str, Any], label: str) -> None:
    read_only = field.get("read_only", False)
    if not isinstance(read_only, bool):
        raise ValueError(f"{label} schema read_only 必须为布尔值：{read_only!r}")
    if read_only:
        raise ValueError(f"目标字段 {label} 为只读（read_only=true），不能覆盖")


def _validate_type(value: Any, field_type: str, label: str) -> None:
    if field_type == "string":
        if not isinstance(value, str):
            raise ValueError(f"{label} 类型不符：需要字符串，收到 {value!r}")
        return
    if field_type == "boolean":
        if type(value) is not bool:
            raise ValueError(f"{label} 类型不符：需要布尔值，收到 {value!r}")
        return
    if field_type == "integer":
        if isinstance(value, bool):
            raise ValueError(f"{label} 类型不符：需要整数，收到 {value!r}")
        if isinstance(value, int):
            if not _finite_number(value):
                raise ValueError(f"{label} 不是有限整数：{value!r}")
            return
        if isinstance(value, float) and math.isfinite(value) and value.is_integer():
            return
        raise ValueError(f"{label} 类型不符：需要整数，收到 {value!r}")
    if field_type == "number":
        if not _finite_number(value):
            raise ValueError(f"{label} 类型不符：需要有限数值，收到 {value!r}")
        return
    if field_type == "array":
        if not isinstance(value, list):
            raise ValueError(f"{label} 类型不符：需要数组，收到 {value!r}")
        return
    if field_type == "object":
        if not isinstance(value, dict):
            raise ValueError(f"{label} 类型不符：需要对象，收到 {value!r}")
        return
    raise ValueError(f"{label} schema type 不受支持：{field_type!r}")


def scalar_equal(left: Any, right: Any) -> bool:
    if isinstance(left, bool) or isinstance(right, bool):
        return type(left) is bool and type(right) is bool and left == right
    if isinstance(left, (int, float)) and isinstance(right, (int, float)):
        return _finite_number(left) and _finite_number(right) and left == right
    if type(left) is not type(right):
        return False
    return left == right


def _validate_target_constraints(
    field: Mapping[str, Any],
    field_type: str,
    value: Any,
    label: str,
) -> None:
    minimum = field.get("minimum", field.get("min"))
    maximum = field.get("maximum", field.get("max"))
    for name, bound in (("minimum", minimum), ("maximum", maximum)):
        if bound is not None and not _finite_number(bound):
            raise ValueError(f"{label} schema {name} 必须为有限数值或 null：{bound!r}")
    if minimum is not None and maximum is not None and minimum > maximum:
        raise ValueError(f"{label} schema minimum 大于 maximum")
    if field_type in ("integer", "number") and _finite_number(value):
        if minimum is not None and value < minimum:
            raise ValueError(f"{label} 值 {value!r} 低于 schema minimum={minimum!r}")
        if maximum is not None and value > maximum:
            raise ValueError(f"{label} 值 {value!r} 高于 schema maximum={maximum!r}")
    if "options" in field:
        options = field.get("options")
        if not isinstance(options, list):
            raise ValueError(f"{label} schema options 必须为数组")
        if options:
            allowed: list[Any] = []
            for index, option in enumerate(options, start=1):
                if not isinstance(option, Mapping) or "value" not in option:
                    raise ValueError(
                        f"{label} schema options 第 {index} 项缺少 value"
                    )
                allowed.append(option["value"])
            selected = value if isinstance(value, list) else [value]
            for entry in selected:
                if not any(scalar_equal(entry, item) for item in allowed):
                    raise ValueError(f"{label} 值 {entry!r} 不在 schema 枚举 options 内")


def _schema_fields(schema: Any, label: str) -> dict[str, Mapping[str, Any]]:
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


def validate_candidates(schema: Mapping[str, Any], parameter: str, candidates: Sequence[float]) -> None:
    """按组合计划使用的同一目标字段契约校验所有数值候选。"""
    field = _schema_fields(schema, "目标").get(parameter)
    if field is None:
        raise ValueError(f"参数 {parameter!r} 不在目标 schema 中")
    _check_read_only(field, parameter)
    kind = _field_type(field, parameter)
    if kind not in ("number", "integer"):
        raise ValueError(f"参数 {parameter} 不是可写数值类型")
    for candidate in candidates:
        _validate_type(candidate, kind, parameter)
        _validate_target_constraints(field, kind, candidate, parameter)


def _source_items(summary, field, key, label):
    raw = summary.get(field)
    if not isinstance(raw, list):
        raise ValueError(f"源运行结果缺少 {field} 数组")
    result = {}
    for index, item in enumerate(raw, start=1):
        if not isinstance(item, Mapping):
            raise ValueError(f"源运行 {field} 第 {index} 项必须是对象")
        name = item.get(key)
        if not isinstance(name, str) or not name.strip():
            raise ValueError(f"源运行 {field} 第 {index} 项缺少有效 {key}")
        if name in result:
            raise ValueError(f"源运行 {field} {label}重复：{name}")
        result[name] = item
    return result


def _build_quality(
    source_summary: Mapping[str, Any], *, metrics_requested: bool
) -> dict[str, Any]:
    completion_status = source_summary.get("completion_status")
    if not isinstance(completion_status, str) or completion_status.strip().lower() != "completed":
        raise ValueError(
            f"拒绝不完整或未成功的源运行采集：completion_status={completion_status!r}"
        )
    if metrics_requested and source_summary.get("metrics_status") != "ok":
        reason = source_summary.get("metrics_reason")
        suffix = f"：{reason}" if reason else ""
        raise ValueError(
            "指标不可用（metrics_status="
            f"{source_summary.get('metrics_status')!r}{suffix}）；拒绝生成计划"
        )
    analysis_status = source_summary.get("analysis_status")
    if analysis_status is None:
        analysis_status = "unknown"
    elif not isinstance(analysis_status, str):
        raise ValueError("源运行结果 analysis_status 必须为字符串")
    criteria_pass = source_summary.get("criteria_pass")
    if criteria_pass is not None and not isinstance(criteria_pass, bool):
        raise ValueError("源运行结果 criteria_pass 必须为布尔值或 null")
    native_quality = source_summary.get("native_quality")
    if native_quality is not None and not isinstance(native_quality, Mapping):
        raise ValueError("源运行结果 native_quality 必须为对象")
    if criteria_pass is False:
        raise ValueError("源运行质量明确失败：criteria_pass=false")
    if analysis_status.strip().lower() in _EXPLICIT_FAILURE_STATUSES:
        raise ValueError(f"源运行质量明确失败：analysis_status={analysis_status!r}")
    if native_quality:
        for key, value in native_quality.items():
            if value is False:
                raise ValueError(f"源运行质量明确失败：native_quality.{key}=false")
            if (
                key == "phase_referral.quality"
                and isinstance(value, str)
                and value.strip().lower() in _FAILURE_NATIVE_QUALITY
            ):
                raise ValueError(
                    f"源运行质量明确失败：native_quality.{key}={value!r}"
                )
    quality: dict[str, Any] = {
        "status": (
            "passed"
            if criteria_pass is True
            and analysis_status.strip().lower() == "completed"
            else "unknown"
        ),
        "completion_status": completion_status,
        "analysis_status": analysis_status,
        "criteria_pass": criteria_pass,
    }
    if native_quality is not None:
        quality["native_quality"] = deepcopy(dict(native_quality))
    if metrics_requested:
        quality["metrics_status"] = "ok"
    return quality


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
    """按真实 schema 严格校验全部映射，生成可直接交给 run/submit 的紧凑 overrides 计划。"""
    metrics_norm, parameters_norm = validate_mapping_inputs(metrics, parameters)
    if not isinstance(source_summary, Mapping):
        raise ValueError("源运行结果必须是对象")
    quality = _build_quality(source_summary, metrics_requested=metrics_norm is not None)

    target_fields = _schema_fields(target_schema, f"目标实验 {target_experiment_id}")
    source_fields = (
        _schema_fields(source_schema, f"源实验 {source_experiment_id}")
        if parameters_norm is not None
        else None
    )
    overrides: dict[str, Any] = {}
    metric_entries: list[dict[str, Any]] = []
    parameter_entries: list[dict[str, Any]] = []

    if metrics_norm is not None:
        projected_metrics = _source_items(source_summary, "metrics", "path", "指标路径")
        for target_name, source_path in metrics_norm.items():
            item = projected_metrics.get(source_path)
            if item is None:
                raise ValueError(f"源运行结果缺少指标：{source_path}")
            status = item.get("status")
            if status != "ok":
                reason = item.get("reason")
                suffix = f"：{reason}" if reason else ""
                raise ValueError(
                    f"源指标 {source_path} 不可用（status={status!r}{suffix}）；拒绝生成计划"
                )
            value = item.get("value")
            if not _finite_number(value):
                raise ValueError(
                    f"源指标 {source_path} 值不是有限数值：{value!r}；拒绝生成计划"
                )
            target_label = f"目标字段 {target_name}"
            target_field = target_fields.get(target_name)
            if target_field is None:
                raise ValueError(
                    f"目标字段 {target_name} 不在目标实验 {target_experiment_id} schema 中"
                )
            target_type = _field_type(target_field, target_label)
            _check_read_only(target_field, target_name)
            target_unit = _field_unit(target_field, target_label, allow_empty=False)
            source_unit = item.get("unit")
            if not isinstance(source_unit, str) or not source_unit.strip():
                raise ValueError(
                    f"源指标 {source_path} 单位不明确：{source_unit!r}（不猜测、不换算）"
                )
            if source_unit != target_unit:
                raise ValueError(
                    f"指标单位不一致（不猜测、不换算）：{source_path}->{target_name} "
                    f"源 {source_unit!r} / 目标 {target_unit!r}"
                )
            unit_source = item.get("unit_source")
            if unit_source is not None and not isinstance(unit_source, str):
                raise ValueError(f"源指标 {source_path} unit_source 格式不符合预期")
            _validate_type(value, target_type, target_label)
            _validate_target_constraints(target_field, target_type, value, target_label)
            metric_entries.append(
                {
                    "target": target_name,
                    "source": source_path,
                    "value": deepcopy(value),
                    "unit": source_unit,
                    "unit_source": unit_source,
                }
            )
            overrides[target_name] = deepcopy(value)

    if parameters_norm is not None:
        if source_fields is None:
            raise ValueError("缺少源实验 schema，无法校验历史参数")
        projected_parameters = _source_items(source_summary, "parameters", "name", "历史参数")
        for target_name, source_name in parameters_norm.items():
            item = projected_parameters.get(source_name)
            if item is None:
                raise ValueError(f"源运行结果缺少历史参数：{source_name}")
            status = item.get("status")
            if status != "ok":
                reason = item.get("reason")
                suffix = f"：{reason}" if reason else ""
                raise ValueError(
                    f"历史参数 {source_name} 不可用（status={status!r}{suffix}）；"
                    "拒绝回退 schema 默认值"
                )
            if "value" not in item:
                raise ValueError(f"历史参数 {source_name} 缺少快照值")
            value = item.get("value")
            source_label = f"源字段 {source_name}"
            source_field = source_fields.get(source_name)
            if source_field is None:
                raise ValueError(
                    f"历史参数 {source_name} 不在源实验 {source_experiment_id} schema 中"
                )
            source_type = _field_type(source_field, source_label)
            source_unit = _field_unit(source_field, source_label, allow_empty=True)
            _validate_type(value, source_type, f"历史参数 {source_name}")

            target_label = f"目标字段 {target_name}"
            target_field = target_fields.get(target_name)
            if target_field is None:
                raise ValueError(
                    f"目标字段 {target_name} 不在目标实验 {target_experiment_id} schema 中"
                )
            target_type = _field_type(target_field, target_label)
            _check_read_only(target_field, target_name)
            target_unit = _field_unit(target_field, target_label, allow_empty=True)
            if source_unit != target_unit:
                raise ValueError(
                    f"参数单位不一致（不猜测、不换算）：{source_name}->{target_name} "
                    f"源 {source_unit!r} / 目标 {target_unit!r}"
                )
            if source_type != target_type and not (
                source_type in ("integer", "number")
                and target_type in ("integer", "number")
            ):
                raise ValueError(
                    f"参数类型不一致：{source_name}->{target_name} "
                    f"源 {source_type!r} / 目标 {target_type!r}"
                )
            _validate_type(value, target_type, target_label)
            _validate_target_constraints(target_field, target_type, value, target_label)
            parameter_entries.append(
                {
                    "target": target_name,
                    "source": source_name,
                    "value": deepcopy(value),
                    "unit": target_unit,
                }
            )
            overrides[target_name] = deepcopy(value)

    return {
        "source_experiment_id": source_experiment_id,
        "run_id": run_id,
        "target_experiment_id": target_experiment_id,
        "quality": quality,
        "metrics": metric_entries,
        "parameters": parameter_entries,
        "overrides": overrides,
    }
