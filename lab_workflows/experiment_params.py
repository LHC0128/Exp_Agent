"""强类型实验参数、外部别名和 GUI schema 生成。"""

from __future__ import annotations

import math
import fnmatch
import types
from copy import deepcopy
from dataclasses import MISSING, Field, asdict, dataclass, field, fields
from pathlib import Path
from typing import TYPE_CHECKING, Any, ClassVar, Literal, Mapping, Union, get_args, get_origin, get_type_hints

import yaml

from .common import atomic_write, find_project_root, validate_safety_limit

if TYPE_CHECKING:
    from typing_extensions import Self  # typing.Self 自 3.11 起；仅类型检查用


def parameter(
    *,
    default: Any = MISSING,
    default_factory: Any = MISSING,
    external_name: str,
    label: str,
    unit: str = "",
    group: str = "advanced",
    minimum: float | None = None,
    maximum: float | None = None,
    description: str = "",
    visible: bool = True,
    safety_key: str | None = None,
    options: tuple[tuple[Any, str], ...] | None = None,
    options_from_directory: str | None = None,
    options_pattern: str = "*",
    options_include_directories: bool = False,
    options_require_relative_file: str | None = None,
    options_require_analysis: str | None = None,
    options_require_experiment_id: str | None = None,
    active_when: str | None = None,
    read_only: bool = False,
    legacy_default: Any = MISSING,
) -> Any:
    """声明模型字段及其稳定外部名称和 GUI 元数据。

    运行时返回 ``dataclasses.Field``；返回标注为 Any 与 ``dataclasses.field`` 的类型约定一致，
    使 ``x: float = parameter(...)`` 按字段类型检查，而不是报 Field 不可赋给 float。

    ``options_include_directories`` 为真时目录本身也可以成为选项，但必须通过
    ``options_require_relative_file`` 或 ``options_require_analysis`` 声明资格条件，
    避免把不完整的运行目录混入下拉框。

    ``active_when`` 是另一个布尔字段的外部名；该字段为假时本字段不参与校验，
    用于「只在一项功能启用时才有意义」的参数。
    ``legacy_default`` 声明旧快照缺键时的兼容值，避免 GUI 填回继承当前默认值。
    """
    metadata = {
        "external_name": external_name,
        "label": label,
        "unit": unit,
        "group": group,
        "minimum": minimum,
        "maximum": maximum,
        "description": description,
        "visible": visible,
        "safety_key": safety_key,
        "options": options,
        "options_from_directory": options_from_directory,
        "options_pattern": options_pattern,
        "options_include_directories": options_include_directories,
        "options_require_relative_file": options_require_relative_file,
        "options_require_analysis": options_require_analysis,
        "options_require_experiment_id": options_require_experiment_id,
        "active_when": active_when,
        "read_only": read_only,
    }
    if legacy_default is not MISSING:
        metadata["legacy_default"] = legacy_default
    kwargs: dict[str, Any] = {"metadata": metadata}
    if default is not MISSING:
        kwargs["default"] = default
    if default_factory is not MISSING:
        kwargs["default_factory"] = default_factory
    return field(**kwargs)


def _is_union(origin: Any) -> bool:
    return origin in (Union, types.UnionType)


def _convert_value(name: str, value: Any, annotation: Any) -> Any:
    origin = get_origin(annotation)
    args = get_args(annotation)
    if origin is Literal:
        if value not in args:
            raise ValueError(f"{name} 必须是 {', '.join(map(str, args))}")
        return value
    if _is_union(origin):
        if value is None and type(None) in args:
            return None
        errors = []
        for item in args:
            if item is type(None):
                continue
            try:
                return _convert_value(name, value, item)
            except (TypeError, ValueError) as exc:
                errors.append(str(exc))
        raise TypeError(f"{name} 类型错误: {'；'.join(errors)}")
    if origin is list:
        if not isinstance(value, (list, tuple)):
            raise TypeError(f"{name} 必须是数组")
        item_type = args[0] if args else Any
        return [_convert_value(f"{name}[{index}]", item, item_type) for index, item in enumerate(value)]
    if origin is dict:
        if not isinstance(value, dict):
            raise TypeError(f"{name} 必须是映射")
        key_type, value_type = args
        return {_convert_value(name, key, key_type): _convert_value(f"{name}[{key}]", item, value_type)
                for key, item in value.items()}
    if annotation is Any:
        return value
    if annotation is bool:
        if type(value) is not bool:
            raise TypeError(f"{name} 必须是布尔值")
        return value
    if annotation is int:
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not float(value).is_integer():
            raise TypeError(f"{name} 必须是整数")
        return int(value)
    if annotation is float:
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise TypeError(f"{name} 必须是数值")
        result = float(value)
        if not math.isfinite(result):
            raise ValueError(f"{name} 必须是有限数值")
        return result
    if annotation is str:
        if not isinstance(value, str):
            raise TypeError(f"{name} 必须是字符串")
        return value
    if not isinstance(value, annotation):
        raise TypeError(f"{name} 类型错误，应为 {annotation}")
    return value


def schema_field_type(annotation: Any) -> str:
    """将 Python 类型注解转换为 GUI 支持的 schema 类型。"""
    origin = get_origin(annotation)
    if origin is Literal:
        args = get_args(annotation)
        return schema_field_type(type(args[0])) if args else "string"
    if _is_union(origin):
        concrete = [item for item in get_args(annotation) if item is not type(None)]
        return schema_field_type(concrete[0]) if concrete else "string"
    if origin is list:
        return "array"
    if origin is dict:
        return "object"
    if annotation is bool:
        return "boolean"
    if annotation is int:
        return "integer"
    if annotation is float:
        return "number"
    return "string"


def _run_directory_qualifies(
    directory: Path,
    metadata: Mapping[str, Any],
) -> bool:
    """按声明的资格条件判断一个运行目录能否进入下拉选项。"""
    required_file = metadata.get("options_require_relative_file")
    if required_file and not (directory / str(required_file)).is_file():
        return False
    analysis = metadata.get("options_require_analysis")
    if not analysis:
        return True
    path = directory / str(analysis)
    if not path.is_file():
        return False
    try:
        payload = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    except (OSError, yaml.YAMLError):
        return False
    expected_id = metadata.get("options_require_experiment_id")
    if expected_id and payload.get("experiment_id") != expected_id:
        return False
    return payload.get("success") is True


@dataclass(frozen=True, slots=True)
class SettingBinding:
    """参数与一个物理量设置项的绑定，按用途键定位，不涉及仪器型号与通道号。

    ``direct`` 表示参数值即仪器设置值（Hz、Vpp、V、°、%），可比较回读并回存；
    ``derived`` 表示经换算得到，只展示关联关系，``note`` 写换算依据。
    ``field="burst_phase"`` 对应通道回读的 ``burst.phase``，写入走 ``burst`` 字段。
    """

    role: str
    field: str
    relation: Literal["direct", "derived"] = "direct"
    note: str = ""


class ExperimentParams:
    """所有新模式实验参数模型的共同协议。"""

    if TYPE_CHECKING:
        # 子类均为 @dataclass；声明后 fields()/asdict() 在基类方法里通过类型检查。
        __dataclass_fields__: ClassVar[dict[str, Field[Any]]]

    schema_version: ClassVar[int] = 1
    # 外部参数名 → 该参数配置的物理用途键（params/mapping.yaml）；仅供 GUI 按器件展示，不参与运行。
    parameter_roles: ClassVar[dict[str, tuple[str, ...]]] = {}
    # 外部参数名 → 该参数写入的各物理量设置项绑定；一个参数可写多个物理量。
    # 仅供 GUI 调试页比较回读与回存实验参数，不参与运行。
    parameter_settings: ClassVar[dict[str, tuple[SettingBinding, ...]]] = {}

    @classmethod
    def migrate_external(cls, values: dict[str, Any], schema_version: int) -> dict[str, Any]:
        """迁移旧外部参数；子类可覆盖。"""
        if schema_version > cls.schema_version:
            raise ValueError(
                f"配置 schema_version={schema_version} 高于程序支持版本 {cls.schema_version}"
            )
        return dict(values)

    @classmethod
    def migrate_history_external(cls, values: Mapping[str, Any], schema_version: int = 1) -> dict[str, Any]:
        """按字段元数据补齐历史快照：缺失的兼容默认值与旧系统稳定等待，不读取当前默认值。"""
        if not isinstance(values, Mapping):
            raise TypeError("历史参数快照必须为映射")
        migrated = dict(values)
        for item in fields(cls):
            metadata = item.metadata
            external = str(metadata["external_name"])
            if external not in migrated and "legacy_default" in metadata:
                migrated[external] = deepcopy(metadata["legacy_default"])
        aliases = dict(getattr(cls, "system_settle_legacy_defaults", {}))
        if "SYSTEM_SETTLE_S" not in migrated and aliases and any(name in migrated for name in aliases):
            durations = [migrated.get(name, fallback) for name, fallback in aliases.items()]
            if all(type(value) in (int, float) and math.isfinite(value) and value >= 0 for value in durations):
                migrated["SYSTEM_SETTLE_S"] = max(durations)
            else:
                migrated["SYSTEM_SETTLE_S"] = None
        return migrated

    @classmethod
    def external_names(cls) -> dict[str, str]:
        return {
            str(item.metadata["external_name"]): item.name
            for item in fields(cls)
        }

    @classmethod
    def derive_external(cls, values: dict[str, Any]) -> dict[str, Any]:
        """按当前表单值计算只读派生显示值；默认实验无派生字段。"""
        return {}

    @classmethod
    def from_external(
        cls,
        values: dict[str, Any],
        *,
        schema_version: int = 1,
        strict: bool = True,
    ) -> Self:
        migrated = cls.migrate_external(values, schema_version)
        if hasattr(cls, "system_settle_legacy_defaults"):
            from .acquisition_policy import migrate_system_settle
            migrated = migrate_system_settle(
                migrated, getattr(cls, "system_settle_legacy_defaults"),
                getattr(cls, "removed_temperature_keys", ()),
            )
        names = cls.external_names()
        unknown = sorted(set(migrated) - set(names))
        if strict and unknown:
            raise ValueError(f"未知参数: {unknown}")
        hints = get_type_hints(cls)
        kwargs = {
            internal: _convert_value(external, migrated[external], hints[internal])
            for external, internal in names.items()
            if external in migrated
        }
        return cls(**kwargs)

    @classmethod
    def from_yaml(cls, path: Path) -> Self:
        if not path.exists():
            return cls()
        with path.open(encoding="utf-8") as stream:
            payload = yaml.safe_load(stream) or {}
        schema_version = int(payload.get("schema_version", 1))
        values = payload.get("parameters", payload)
        if not isinstance(values, dict):
            raise TypeError(f"参数配置必须是映射: {path}")
        return cls.from_external(values, schema_version=schema_version)

    def to_external(self, *, include_hidden: bool = True) -> dict[str, Any]:
        raw = asdict(self)
        result: dict[str, Any] = {}
        for item in fields(self):
            if include_hidden or bool(item.metadata.get("visible", True)):
                result[str(item.metadata["external_name"])] = raw[item.name]
        return result

    def save_yaml(self, path: Path) -> Path:
        path.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "schema_version": self.schema_version,
            "parameters": self.to_external(),
        }
        return atomic_write(path, yaml.safe_dump(payload, allow_unicode=True, sort_keys=False))

    def validate_model(self) -> list[str]:
        """返回实验特有的交叉字段错误。"""
        return []

    def validate(self, project_root: Path | None = None) -> list[str]:
        root = project_root or find_project_root()
        errors: list[str] = []
        values = asdict(self)
        by_external = {
            str(item.metadata["external_name"]): values[item.name] for item in fields(self)
        }
        for item in fields(self):
            value = values[item.name]
            metadata = item.metadata
            external = str(metadata["external_name"])
            if external == "SYSTEM_SETTLE_S" and (
                isinstance(value, bool) or not isinstance(value, (int, float))
                or not math.isfinite(value) or value < 0
            ):
                errors.append("SYSTEM_SETTLE_S 必须是有限非负秒数")
            gate = metadata.get("active_when")
            if gate and not by_external.get(str(gate)):
                # 功能未启用时该字段不参与校验（对照关闭即属此类）。
                continue
            minimum = metadata.get("minimum")
            maximum = metadata.get("maximum")
            if isinstance(value, (int, float)) and not isinstance(value, bool):
                if minimum is not None and value < minimum:
                    errors.append(f"{external}={value} 低于下限 {minimum}")
                if maximum is not None and value > maximum:
                    errors.append(f"{external}={value} 高于上限 {maximum}")
            safety_key = metadata.get("safety_key")
            if safety_key and isinstance(value, (int, float)) and not isinstance(value, bool):
                try:
                    validate_safety_limit(str(safety_key), float(value))
                except ValueError as exc:
                    errors.append(str(exc))
            options = self._options(item, root)
            choices = [entry[0] for entry in options]
            selected = value if isinstance(value, list) else [value]
            if options and any(entry not in choices for entry in selected):
                errors.append(f"{external} 必须是 {', '.join(str(entry[0]) for entry in options)}")
        errors.extend(self.validate_model())
        return errors

    @staticmethod
    def _options(item: Field[Any], root: Path) -> list[tuple[Any, str]]:
        static = item.metadata.get("options")
        if static is not None:
            return list(static)
        source = item.metadata.get("options_from_directory")
        if not source:
            return []
        directory = (root / str(source)).resolve()
        if directory != root and root not in directory.parents:
            raise ValueError(f"选项目录必须位于项目内: {source}")
        if not directory.is_dir():
            return []
        pattern = str(item.metadata.get("options_pattern", "*"))
        include_directories = bool(
            item.metadata.get("options_include_directories", False)
        )
        candidates = (
            [path for path in directory.iterdir() if fnmatch.fnmatch(path.name, pattern)]
            if include_directories
            else list(directory.glob(pattern))
        )
        return [
            (path.name, path.name)
            for path in sorted(candidates, key=lambda value: value.name.lower())
            if path.is_file()
            or (
                include_directories
                and path.is_dir()
                and _run_directory_qualifies(path, item.metadata)
            )
        ]

    def schema(self, project_root: Path | None = None) -> dict[str, Any]:
        root = project_root or find_project_root()
        values = asdict(self)
        hints = get_type_hints(type(self))
        result = []
        for item in fields(self):
            if not bool(item.metadata.get("visible", True)):
                continue
            metadata = item.metadata
            entry = {
                "name": str(metadata["external_name"]),
                "label": str(metadata["label"]),
                "type": schema_field_type(hints[item.name]),
                "default": values[item.name],
                "unit": str(metadata.get("unit", "")),
                "group": str(metadata.get("group", "advanced")),
                "minimum": metadata.get("minimum"),
                "maximum": metadata.get("maximum"),
                "description": str(metadata.get("description", "")),
                "read_only": bool(metadata.get("read_only", False)),
            }
            if "legacy_default" in metadata:
                entry["legacy_default"] = metadata["legacy_default"]
            roles = self.parameter_roles.get(entry["name"])
            if roles:
                entry["roles"] = list(roles)
            bindings = self.parameter_settings.get(entry["name"])
            if bindings:
                entry["settings"] = [
                    {"role": item.role, "field": item.field, "relation": item.relation,
                     **({"note": item.note} if item.note else {})}
                    for item in bindings
                ]
                direct = next((item for item in bindings if item.relation == "direct"), None)
                if direct:
                    entry["setting"] = {"role": direct.role, "field": direct.field}
            if entry["name"] == "SYSTEM_SETTLE_S":
                entry["legacy_defaults"] = dict(getattr(self, "system_settle_legacy_defaults", {}))
            options = self._options(item, root)
            if options or metadata.get("options") is not None or metadata.get("options_from_directory"):
                entry["options"] = [
                    {"value": value, "label": label} for value, label in options
                ]
            result.append(entry)
        return {"schema_version": self.schema_version, "fields": result}
