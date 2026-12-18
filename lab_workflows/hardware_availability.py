"""按当前设备映射与已保存默认参数离线评估实验的硬件可用性：线圈驱动能力与锁相预检。"""

from __future__ import annotations

import os
from collections.abc import Mapping
from pathlib import Path
from threading import RLock
from typing import Any

from .common import find_project_root, load_mapping
from . import lockin_compatibility


_CACHE: dict[tuple[Any, ...], dict[str, Any] | None] = {}
_MAPPING_PATH_CACHE: dict[tuple[str, int | None], Path] = {}
_CACHE_LOCK = RLock()


def _mtime(path: Path) -> int | None:
    try:
        return path.stat().st_mtime_ns
    except OSError:
        return None


def _effective_mapping_file(root: Path) -> Path:
    params = root / "params"
    key = (os.path.normcase(str(root)), _mtime(params / "setups.yaml"))
    with _CACHE_LOCK:
        cached = _MAPPING_PATH_CACHE.get(key)
    if cached is not None:
        return cached
    try:
        from .setups import effective_mapping_path

        path = effective_mapping_path(root)
    except Exception:  # noqa: BLE001 - 装置配置损坏时仍回落到默认映射文件
        path = params / "mapping.yaml"
    with _CACHE_LOCK:
        _MAPPING_PATH_CACHE[key] = path
    return path


def _cache_key(root: Path, experiment_id: str) -> tuple[Any, ...]:
    params = root / "params"
    defaults = params / "experiments" / f"{experiment_id}.yaml"
    override = params / "experiments" / f"{experiment_id}.local.yaml"
    return (
        os.path.normcase(str(root)),
        experiment_id,
        _mtime(params / "devices.yaml"),
        _mtime(params / "mapping.yaml"),
        _mtime(_effective_mapping_file(root)),
        _mtime(params / "setups.yaml"),
        _mtime(defaults),
        _mtime(override),
    )


def _default_values(experiment_id: str, definition: Any, root: Path) -> dict[str, Any]:
    from .experiments.param_layers import ParamLayers

    schema = definition.schema()
    values: dict[str, Any] = {}
    fields = schema.get("fields") if isinstance(schema, Mapping) else None
    if isinstance(fields, list):
        for field in fields:
            if (
                isinstance(field, Mapping)
                and isinstance(field.get("name"), str)
                and "default" in field
            ):
                values[field["name"]] = field["default"]
    layers = ParamLayers(root / "params" / "experiments" / f"{experiment_id}.yaml")
    values.update(layers.merged())
    return values


def _drive_errors(definition: Any, root: Path) -> list[str]:
    """已映射的线圈驱动端点不具备实验声明能力时的报错；缺映射键由预检另行报告。"""
    from .steps.field_drive import drive_requirement_errors, mapping_entry

    requirements = definition.effective_drive_requirements()
    if not requirements:
        return []
    mapping = load_mapping(root)
    present = {}
    for key, needs in requirements.items():
        try:
            mapping_entry(mapping, key)
        except KeyError:
            continue
        present[key] = needs
    return drive_requirement_errors(present, mapping)


def _evaluate(experiment_id: str, root: Path) -> dict[str, Any] | None:
    from .experiments import get_experiment
    from .experiments.archived import ARCHIVED_EXPERIMENTS

    if experiment_id in ARCHIVED_EXPERIMENTS:
        return None
    try:
        definition = get_experiment(experiment_id)
    except KeyError:
        return None
    if definition.execution_mode == "legacy_script":
        return None
    try:
        values = _default_values(experiment_id, definition, root)
        errors = _drive_errors(definition, root)
        errors += lockin_compatibility.lockin_preflight(experiment_id, values, root)
    except Exception as exc:  # noqa: BLE001 - 单个实验预检异常降级为 unknown，不让整个列表失败
        return {"available": None, "reasons": [f"硬件预检异常: {type(exc).__name__}: {exc}"]}
    return {"available": not errors, "reasons": list(errors)}


def _copy(result: dict[str, Any] | None) -> dict[str, Any] | None:
    if result is None:
        return None
    return {"available": result["available"], "reasons": list(result["reasons"])}


def hardware_availability(
    experiment_id: str, root: Path | None = None
) -> dict[str, Any] | None:
    """离线评估实验在当前映射与默认参数下能否通过线圈驱动能力与锁相预检。

    返回 ``{"available": bool | None, "reasons": [...]}``；归档实验、
    legacy_script 与未知实验返回 ``None``。预检抛异常时返回
    ``available=None`` 与异常原因，不阻断目录请求。
    结果按设备库、映射与实验默认参数文件的 mtime 缓存。
    """
    try:
        base = Path(root) if root is not None else find_project_root()
        resolved = base.resolve()
    except OSError:
        return None
    key = _cache_key(resolved, experiment_id)
    with _CACHE_LOCK:
        if key in _CACHE:
            return _copy(_CACHE[key])
    result = _evaluate(experiment_id, resolved)
    with _CACHE_LOCK:
        _CACHE[key] = result
    return _copy(result)
