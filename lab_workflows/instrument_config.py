"""设备库、物理量绑定及其持久化校验。"""

from __future__ import annotations

from contextlib import contextmanager
from dataclasses import asdict, dataclass, field
from hashlib import sha256
from pathlib import Path
import sys
from threading import RLock
from typing import TYPE_CHECKING, Any, Callable, Literal, Mapping, cast

import yaml

from hardware_gate import require_hardware_access

from .coil_registry import coil_snapshot, entry_coil_fields, validate_mapping_references
from .common import WorkflowCancelled, atomic_write, find_project_root

if TYPE_CHECKING:
    from pyvisa.resources import MessageBasedResource


class RevisionConflict(ValueError):
    """保存时客户端基于的配置修订已经过期。"""


@dataclass(frozen=True, slots=True)
class SignalGeneratorCapabilities:
    channels: tuple[int, ...] = (1, 2)
    min_arb_points: int = 2
    max_arb_points: int = 16384
    supports_arbitrary: bool = True
    supports_infinite_burst: bool = True
    max_frequency_hz: float | None = None


@dataclass(frozen=True, slots=True)
class Endpoint:
    kind: str
    index: int

    @classmethod
    def from_dict(cls, payload: Mapping[str, Any] | None) -> Endpoint | None:
        if not payload:
            return None
        return cls(str(payload["kind"]), int(payload["index"]))


@dataclass(frozen=True, slots=True)
class DeviceDefinition:
    device_id: str
    instrument: str
    model: str
    label: str
    resource: str | None
    reference_clock: str | None = None
    connection: dict[str, Any] = field(default_factory=dict)
    capabilities: dict[str, Any] = field(default_factory=dict)
    acquisition_mode: str = "auto"

    @classmethod
    def from_item(cls, device_id: str, payload: Mapping[str, Any]) -> DeviceDefinition:
        return cls(
            device_id=str(device_id),
            instrument=str(payload.get("instrument", "")).strip(),
            model=str(payload.get("model", "")).strip(),
            label=str(payload.get("label", device_id)).strip(),
            resource=(
                str(payload["resource"]).strip()
                if payload.get("resource") is not None
                else None
            ),
            reference_clock=(
                str(payload["reference_clock"]).strip().upper()
                if payload.get("reference_clock") is not None
                else None
            ),
            connection=dict(payload.get("connection") or {}),
            capabilities=dict(payload.get("capabilities") or {}),
            acquisition_mode=str(payload.get("acquisition_mode", "auto")),
        )

    def to_config(self) -> dict[str, Any]:
        result = asdict(self)
        result.pop("device_id")
        if self.instrument != "lockin_amplifier":
            result.pop("acquisition_mode")
        return result


@dataclass(frozen=True, slots=True)
class PhysicalBinding:
    mapping_key: str
    device_id: str
    instrument: str
    label: str
    endpoint: Endpoint | None = None
    options: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class MappingConstraint:
    name: str
    members: tuple[str, ...]


_CONFIG_LOCK = RLock()
_DEVICE_SCHEMA_VERSION = 1
_MAPPING_SCHEMA_VERSION = 2

# 端点类型 → 解析后映射条目里的索引字段名。
ENDPOINT_FIELDS = {
    "channel": "channel",
    "demod": "demod_idx",
    "laser_channel": "laser_channel",
    "signal_output": "signal_output_idx",
}
# 锁相各型号的主信号输出个数（MFLI Signal Output 1；HF2 Output 1/2），signal_output 端点按它校验索引。
_LOCKIN_SIGNAL_OUTPUTS = {"MFLI": 1, "HF2": 2}
# 别名 → 本名：rf_coil 与 Y_magnetic_field 是同一组线圈的同一路驱动。
MAPPING_KEY_ALIASES = {"rf_coil": "Y_magnetic_field"}


def _root(root: Path | None = None) -> Path:
    return root or find_project_root()


def device_library_path(root: Path | None = None) -> Path:
    return _root(root) / "params" / "devices.yaml"


def physical_mapping_path(root: Path | None = None) -> Path:
    """生效装置的映射文件；无 setups.yaml 时即 params/mapping.yaml。"""
    from .setups import effective_mapping_path

    return effective_mapping_path(_root(root))


def _validate_other_setups(devices_document: Mapping[str, Any], root: Path | None) -> None:
    """设备库变更须对全部已登记装置（含归档）的映射保持有效，避免删改设备破坏其他装置。"""
    from .setups import all_setup_mapping_paths, load_setup_registry

    if not load_setup_registry(_root(root)).stored:
        return
    current = physical_mapping_path(root).resolve()
    for setup_id, path in all_setup_mapping_paths(_root(root)).items():
        if path.resolve() == current or not path.exists():
            continue
        try:
            _validate_configuration(devices_document, _normalize_mapping_document(_load_yaml(path)))
        except ValueError as exc:
            raise ValueError(f"装置 {setup_id} 的映射与设备库变更冲突：{exc}") from exc


def _load_yaml(path: Path) -> dict[str, Any]:
    with path.open(encoding="utf-8") as stream:
        return yaml.safe_load(stream) or {}


def _revision(payload: Mapping[str, Any]) -> str:
    content = yaml.safe_dump(
        dict(payload), allow_unicode=True, sort_keys=True
    ).encode("utf-8")
    return sha256(content).hexdigest()


def _atomic_write(path: Path, payload: Mapping[str, Any] | bytes) -> None:
    content = payload if isinstance(payload, bytes) else yaml.safe_dump(
        dict(payload), allow_unicode=True, sort_keys=False
    ).encode("utf-8")
    atomic_write(path, content)


@contextmanager
def _process_config_lock(root: Path | None = None):
    """用同一锁文件串行化跨进程的设备库和映射保存。"""
    lock_path = _root(root) / "params" / ".instrument_config.lock"
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    with lock_path.open("a+b") as stream:
        stream.seek(0, 2)
        if stream.tell() == 0:
            stream.write(b"0")
            stream.flush()
        stream.seek(0)
        if sys.platform == "win32":
            import msvcrt

            msvcrt.locking(stream.fileno(), msvcrt.LK_LOCK, 1)
            unlock = lambda: msvcrt.locking(stream.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl

            fcntl.flock(stream.fileno(), fcntl.LOCK_EX)
            unlock = lambda: fcntl.flock(stream.fileno(), fcntl.LOCK_UN)
        try:
            yield
        finally:
            stream.seek(0)
            unlock()


def _normalize_network_resources(resources: Any) -> list[str]:
    """校验扫描候选并合并 VISA 别名，保留首个地址的写法。"""
    import pyvisa.rname

    if not isinstance(resources, list) or len(resources) > 64:
        raise ValueError("网络扫描目标必须是最多 64 个 TCPIP VISA 资源")
    result: list[str] = []
    seen: set[str] = set()
    for resource in resources:
        if not isinstance(resource, str):
            raise ValueError("网络扫描目标必须是 TCPIP VISA 资源字符串")
        resource = resource.strip()
        if not resource.upper().startswith("TCPIP") or not resource.upper().endswith(("::INSTR", "::SOCKET")):
            raise ValueError(f"无效的网络扫描目标: {resource}")
        try:
            canonical = str(pyvisa.rname.ResourceName.from_string(resource)).upper()
        except ValueError as exc:
            raise ValueError(f"无效的网络扫描目标: {resource}") from exc
        if canonical not in seen:
            seen.add(canonical)
            result.append(resource)
    return result


def _normalize_device_document(payload: Mapping[str, Any]) -> dict[str, Any]:
    if not isinstance(payload, Mapping):
        raise ValueError("devices.yaml 必须是映射")
    devices = payload.get("devices") or {}
    if not isinstance(devices, Mapping):
        raise ValueError("devices.yaml 的 devices 必须是映射")
    normalized: dict[str, Any] = {
        "schema_version": _DEVICE_SCHEMA_VERSION,
        "network_resources": _normalize_network_resources(payload.get("network_resources", [])),
        "devices": {},
    }
    resources: dict[str, str] = {}
    for raw_id, raw_device in devices.items():
        device_id = str(raw_id).strip()
        if not device_id or not isinstance(raw_device, Mapping):
            raise ValueError("设备 ID 和设备定义不能为空")
        device = DeviceDefinition.from_item(device_id, raw_device)
        if not device.instrument or not device.model or not device.label:
            raise ValueError(f"设备 {device_id} 缺少 instrument/model/label")
        if device.reference_clock not in {None, "INT", "EXT"}:
            raise ValueError(f"设备 {device_id} 的 reference_clock 只能为 INT/EXT")
        if device.instrument == "signal_generator" and device.model.upper() in {"DG4000", "DG900"}:
            device.capabilities.setdefault("supports_arbitrary", True)
            device.capabilities.setdefault("supports_infinite_burst", True)
        if device.instrument == "lockin_amplifier":
            if device.acquisition_mode not in {"auto", "daq", "scope"}:
                raise ValueError(f"设备 {device_id} 的 acquisition_mode 必须为 auto/daq/scope")
            if device.model.upper() not in {"HF2", "MFLI"}:
                raise ValueError("锁相放大器型号只支持 HF2/MFLI")
            if not str(device.connection.get("device_id", "")).lower().startswith("dev"):
                raise ValueError("锁相放大器必须填写真实 dev 设备 ID")
        if device.resource:
            previous = resources.get(device.resource)
            if previous and previous != device_id:
                raise ValueError(
                    f"设备资源 {device.resource} 被 {previous} 与 {device_id} 重复定义"
                )
            resources[device.resource] = device_id
        normalized["devices"][device_id] = device.to_config()
    return normalized


def load_device_document(root: Path | None = None) -> dict[str, Any]:
    path = device_library_path(root)
    payload = _load_yaml(path) if path.exists() else {}
    if not isinstance(payload, Mapping):
        raise ValueError("devices.yaml 必须是映射")
    if "network_resources" not in payload:
        legacy_path = _root(root) / "params" / "instrument_discovery.yaml"
        legacy = _load_yaml(legacy_path) if legacy_path.exists() else {}
        if not isinstance(legacy, Mapping):
            raise ValueError("旧网络扫描配置必须是映射")
        payload = {**payload, "network_resources": legacy.get("network_resources", [])}
    return _normalize_device_document(payload)


def load_device_definitions(root: Path | None = None) -> dict[str, DeviceDefinition]:
    document = load_device_document(root)
    return {
        device_id: DeviceDefinition.from_item(device_id, config)
        for device_id, config in document["devices"].items()
    }


def _normalize_endpoint(config: Mapping[str, Any]) -> dict[str, Any] | None:
    endpoint = config.get("endpoint")
    if endpoint is not None:
        parsed = Endpoint.from_dict(endpoint)
        return {"kind": parsed.kind, "index": parsed.index} if parsed else None
    for kind, field_name in ENDPOINT_FIELDS.items():
        if config.get(field_name) is not None:
            return {"kind": kind, "index": int(config[field_name])}
    return None


def _normalize_mapping_document(payload: Mapping[str, Any]) -> dict[str, Any]:
    mappings = payload.get("mapping") or {}
    if not isinstance(mappings, Mapping):
        raise ValueError("mapping.yaml 的 mapping 必须是映射")
    normalized_mappings: dict[str, Any] = {}
    for raw_key, raw_config in mappings.items():
        key = str(raw_key)
        if not isinstance(raw_config, Mapping):
            raise ValueError(f"映射 {key} 定义无效")
        config = dict(raw_config)
        endpoint = _normalize_endpoint(config)
        for legacy_key in ENDPOINT_FIELDS.values():
            config.pop(legacy_key, None)
        if endpoint is not None:
            config["endpoint"] = endpoint
        normalized_mappings[key] = config
    constraints = payload.get("constraints") or {}
    normalized_constraints = {
        "shared_channel_groups": {
            str(name): [str(item) for item in members]
            for name, members in (constraints.get("shared_channel_groups") or {}).items()
        },
        "colocation_groups": {
            str(name): [str(item) for item in members]
            for name, members in (constraints.get("colocation_groups") or {}).items()
        },
    }
    return {
        "schema_version": _MAPPING_SCHEMA_VERSION,
        "mapping": normalized_mappings,
        "constraints": normalized_constraints,
    }


def load_mapping_document(root: Path | None = None) -> dict[str, Any]:
    return _normalize_mapping_document(_load_yaml(physical_mapping_path(root)))


def _endpoint_fields(endpoint: Endpoint | None) -> dict[str, Any]:
    if endpoint is None:
        return {}
    field_name = ENDPOINT_FIELDS.get(endpoint.kind)
    if field_name is None:
        raise ValueError(f"未知端点类型: {endpoint.kind}")
    return {field_name: endpoint.index}


def _binding_marker(config: Mapping[str, Any]) -> tuple[str, str | None, int | None]:
    """映射条目绑定的物理端点；旧内联配置没有 device_id 时按 resource 区分设备。"""
    endpoint = Endpoint.from_dict(config.get("endpoint"))
    return (
        str(config.get("device_id") or config.get("resource") or ""),
        endpoint.kind if endpoint else None,
        endpoint.index if endpoint else None,
    )


def _device_channels(device: DeviceDefinition) -> set[int] | None:
    raw = device.capabilities.get("channels")
    return {int(value) for value in raw} if raw is not None else None


def _validate_configuration(
    devices_document: Mapping[str, Any],
    mappings_document: Mapping[str, Any],
    *,
    active_mapping_keys: set[str] | None = None,
) -> None:
    devices = {
        key: DeviceDefinition.from_item(key, value)
        for key, value in devices_document["devices"].items()
    }
    mappings = mappings_document["mapping"]
    # 读出锁相全系统只用一台；signal_output 端点是线圈驱动的实际接线，可以留在另一台锁相上。
    lockin_ids = {config.get("device_id") for config in mappings.values()
                  if config.get("device_id") in devices
                  and devices[config["device_id"]].instrument == "lockin_amplifier"
                  and (config.get("endpoint") or {}).get("kind") != "signal_output"}
    if len(lockin_ids) > 1:
        raise ValueError("全系统读出锁相放大器映射必须使用同一台设备")
    constraints = mappings_document["constraints"]
    shared_membership: dict[str, str] = {}

    for group_name, members in constraints["shared_channel_groups"].items():
        if len(members) < 2 or len(set(members)) != len(members):
            raise ValueError(f"共享通道组 {group_name} 至少需要两个不重复物理量")
        for key in members:
            if key not in mappings:
                raise ValueError(f"共享通道组 {group_name} 引用了未知映射 {key}")
            if key in shared_membership:
                raise ValueError(f"映射 {key} 不能属于多个共享通道组")
            shared_membership[key] = group_name

    # 线圈标注在这里只校验写法；引用是否在台账里由保存入口核对，运行快照记下核对结果。
    coil_fields = {key: entry_coil_fields(config, f"映射 {key}") for key, config in mappings.items()}
    for group_name, members in constraints["shared_channel_groups"].items():
        if len({coil_fields[key] for key in members}) != 1:
            raise ValueError(f"共享通道组 {group_name} 的成员必须标同一线圈与回路")

    endpoints: dict[tuple[str, str, int], str] = {}
    for key, config in mappings.items():
        device_id = str(config.get("device_id", "")).strip()
        if not device_id:
            # 旧内联配置由兼容解析器处理，不允许通过新 API 再保存。
            if config.get("instrument") and (
                config.get("resource") is not None
                or config.get("instrument") == "lockin_amplifier"
            ):
                continue
            raise ValueError(f"映射 {key} 缺少 device_id")
        if device_id not in devices:
            raise ValueError(f"映射 {key} 引用了未知设备 {device_id}")
        device = devices[device_id]
        expected = str(config.get("instrument", "")).strip()
        if expected and expected != device.instrument:
            raise ValueError(
                f"映射 {key} 需要 {expected}，设备 {device_id} 是 {device.instrument}"
            )
        endpoint = Endpoint.from_dict(config.get("endpoint"))
        if endpoint is None:
            continue
        if endpoint.kind == "signal_output":
            # 设备库 channels 记的是解调器索引；信号输出按型号的主输出个数校验。
            if device.instrument != "lockin_amplifier":
                raise ValueError(f"映射 {key} 的 signal_output 端点只能绑定锁相放大器，{device_id} 是 {device.instrument}")
            outputs = _LOCKIN_SIGNAL_OUTPUTS.get(device.model.upper())
            if outputs is None:
                raise ValueError(
                    f"映射 {key} 的 signal_output 端点绑定 {device_id}，锁相型号 {device.model} 未登记信号输出数；"
                    f"可用型号 {sorted(_LOCKIN_SIGNAL_OUTPUTS)}")
            if not 0 <= endpoint.index < outputs:
                raise ValueError(f"映射 {key} 的信号输出 {endpoint.index} 超出 {device.model} 的 {outputs} 路输出")
        else:
            allowed_channels = _device_channels(device)
            if allowed_channels is not None and endpoint.index not in allowed_channels:
                raise ValueError(
                    f"映射 {key} 的端点 {endpoint.index} 超出设备 {device_id} 能力"
                )
        # 信号源允许跨实验复用；运行预检只比较本次实际需要的物理量。
        if device.instrument == "signal_generator" and (
            active_mapping_keys is None or key not in active_mapping_keys
        ):
            continue
        marker = (device_id, endpoint.kind, endpoint.index)
        previous = endpoints.get(marker)
        if previous:
            first_group = shared_membership.get(previous)
            current_group = shared_membership.get(key)
            if not first_group or first_group != current_group:
                raise ValueError(
                    f"{previous} 与 {key} 冲突占用 {device_id} {endpoint.kind}{endpoint.index}"
                )
        endpoints[marker] = previous or key

    for group_name, members in constraints["shared_channel_groups"].items():
        markers = set()
        for key in members:
            config = mappings[key]
            endpoint = Endpoint.from_dict(config.get("endpoint"))
            markers.add(
                (
                    str(config.get("device_id", "")),
                    endpoint.kind if endpoint else None,
                    endpoint.index if endpoint else None,
                )
            )
        if len(markers) != 1:
            raise ValueError(f"共享通道组 {group_name} 的成员必须绑定同一设备端点")

    for alias, canonical in MAPPING_KEY_ALIASES.items():
        if alias in mappings and canonical in mappings and (
            _binding_marker(mappings[alias]) != _binding_marker(mappings[canonical])
        ):
            raise ValueError(f"{alias} 是 {canonical} 的别名，两者必须绑定同一设备端点")

    for group_name, members in constraints["colocation_groups"].items():
        if len(members) < 2 or len(set(members)) != len(members):
            raise ValueError(f"同机组 {group_name} 至少需要两个不重复物理量")
        unknown = [key for key in members if key not in mappings]
        if unknown:
            raise ValueError(f"同机组 {group_name} 引用了未知映射 {unknown}")
        device_ids = {str(mappings[key].get("device_id", "")) for key in members}
        if len(device_ids) != 1:
            raise ValueError(f"同机组 {group_name} 的成员必须绑定同一设备")


def resolve_mapping(root: Path | None = None) -> dict[str, dict[str, Any]]:
    return _resolve_mapping_documents(load_device_document(root), load_mapping_document(root))


def _resolve_mapping_documents(
    devices_document: Mapping[str, Any], mappings_document: Mapping[str, Any],
) -> dict[str, dict[str, Any]]:
    """由同一份设备库与映射文档生成解析结果，供运行快照复用。"""
    _validate_configuration(devices_document, mappings_document)
    devices = {
        device_id: DeviceDefinition.from_item(device_id, config)
        for device_id, config in devices_document["devices"].items()
    }
    result: dict[str, dict[str, Any]] = {}
    for key, raw_config in mappings_document["mapping"].items():
        config = dict(raw_config)
        device_library_id = str(config.pop("device_id", "")).strip()
        if not device_library_id:
            # 兼容旧 mapping.yaml。
            endpoint = Endpoint.from_dict(config.pop("endpoint", None))
            result[key] = {**config, **_endpoint_fields(endpoint)}
            continue
        device = devices[device_library_id]
        endpoint = Endpoint.from_dict(config.pop("endpoint", None))
        connection = dict(device.connection)
        connection_device_id = str(
            connection.get("device_id") or device_library_id
        ).strip()
        result[key] = {
            "instrument": device.instrument,
            "model": device.model,
            "label": config.pop("label", device.label),
            "resource": device.resource,
            **connection,
            **config,
            "device_library_id": device_library_id,
            "mapping_key": key,
            "device_id": connection_device_id,
            "reference_clock": device.reference_clock,
            "capabilities": dict(device.capabilities),
            **({"acquisition_mode": device.acquisition_mode} if device.instrument == "lockin_amplifier" else {}),
            **_endpoint_fields(endpoint),
        }
    for alias, canonical in MAPPING_KEY_ALIASES.items():
        # 映射只登记本名时按别名取值仍得到本名条目，未迁移的实验照旧按别名读取。
        if alias not in result and canonical in result:
            result[alias] = {**result[canonical], "mapping_key": alias, "alias_of": canonical}
    return result


def public_device_library(root: Path | None = None) -> dict[str, Any]:
    document = load_device_document(root)
    return {**document, "revision": _revision(document)}


def public_physical_mappings(root: Path | None = None) -> dict[str, Any]:
    from .setups import effective_setup, mapping_path_for

    root = _root(root)
    setup = effective_setup(root)
    document = _normalize_mapping_document(_load_yaml(mapping_path_for(setup, root)))
    return {**document, "revision": _revision(document), "setup_id": setup.id, "setup_label": setup.label}


def save_device_library(
    devices: Mapping[str, Any],
    *,
    base_revision: str,
    network_resources: list[str] | None = None,
    mapping: Mapping[str, Any] | None = None,
    physical_mapping_revision: str | None = None,
    root: Path | None = None,
) -> dict[str, Any]:
    with _CONFIG_LOCK, _process_config_lock(root):
        current = load_device_document(root)
        if base_revision != _revision(current):
            raise RevisionConflict("设备库已被其他操作修改，请刷新后重试")
        proposed = _normalize_device_document(
            {"schema_version": _DEVICE_SCHEMA_VERSION, "devices": devices,
             "network_resources": current["network_resources"] if network_resources is None else network_resources}
        )
        mappings = load_mapping_document(root)
        if mapping is not None:
            if physical_mapping_revision is None:
                raise ValueError("保存设备选择必须提供物理量映射修订号")
            if physical_mapping_revision != _revision(mappings):
                raise RevisionConflict("物理量映射已被其他操作修改，请刷新后重试")
            mappings = _normalize_mapping_document({**mappings, "mapping": mapping})
            validate_mapping_references(mappings["mapping"], root)
        _validate_configuration(proposed, mappings)
        _validate_other_setups(proposed, root)
        library_path = device_library_path(root)
        original = library_path.read_bytes() if library_path.exists() else None
        _atomic_write(library_path, proposed)
        if mapping is not None:
            try:
                _atomic_write(physical_mapping_path(root), mappings)
            except Exception:
                # 映射写入失败时恢复原始字节，避免设备库部分保存及格式丢失。
                if original is None:
                    library_path.unlink(missing_ok=True)
                else:
                    _atomic_write(library_path, original)
                raise
        result = public_device_library(root)
        if mapping is not None:
            result["physical_mappings"] = public_physical_mappings(root)
        return result


def validate_mapping_usage(mapping_keys: tuple[str, ...], root: Path | None = None) -> None:
    """连接前拒绝本次实验独立物理量之间的信号源通道冲突。"""
    _validate_configuration(load_device_document(root), load_mapping_document(root),
                            active_mapping_keys=set(mapping_keys))


def save_physical_mappings(
    mapping: Mapping[str, Any],
    constraints: Mapping[str, Any],
    *,
    base_revision: str,
    root: Path | None = None,
) -> dict[str, Any]:
    with _CONFIG_LOCK, _process_config_lock(root):
        current = load_mapping_document(root)
        if base_revision != _revision(current):
            raise RevisionConflict("物理量映射已被其他操作修改，请刷新后重试")
        proposed = _normalize_mapping_document(
            {
                "schema_version": _MAPPING_SCHEMA_VERSION,
                "mapping": mapping,
                "constraints": constraints,
            }
        )
        _validate_configuration(load_device_document(root), proposed)
        validate_mapping_references(proposed["mapping"], root)
        _atomic_write(physical_mapping_path(root), proposed)
        return public_physical_mappings(root)


def instrument_config_snapshot(root: Path | None = None) -> dict[str, Any]:
    from .setups import effective_setup, mapping_path_for

    root = _root(root)
    setup = effective_setup(root)
    devices = load_device_document(root)
    mappings = _normalize_mapping_document(_load_yaml(mapping_path_for(setup, root)))
    return {
        "device_library_revision": _revision(devices),
        "physical_mapping_revision": _revision(mappings),
        "device_library": devices,
        "physical_mappings": mappings,
        "resolved_mapping": _resolve_mapping_documents(devices, mappings),
        "setup_id": setup.id,
        "setup_label": setup.label,
        "beam_geometry": setup.beam_geometry,
        "coils": coil_snapshot(mappings["mapping"], root),
    }


def select_lockin_device(device_id: str, *, device_library_revision: str,
                         physical_mapping_revision: str, root: Path | None = None) -> dict[str, Any]:
    """一次原子更新全部锁相解调器映射，保留每个物理量的解调器索引。

    signal_output 端点是接到线圈的实际接线，切换读出锁相不改变它，保留原设备。
    """
    with _CONFIG_LOCK, _process_config_lock(root):
        devices = load_device_document(root)
        mappings = load_mapping_document(root)
        if device_library_revision != _revision(devices) or physical_mapping_revision != _revision(mappings):
            raise RevisionConflict("设备库或映射已改变，请刷新后再选择锁相放大器")
        device = devices["devices"].get(device_id)
        if not device or device["instrument"] != "lockin_amplifier":
            raise ValueError("请选择设备库中的锁相放大器")
        for config in mappings["mapping"].values():
            existing = devices["devices"].get(config.get("device_id"), {})
            endpoint = Endpoint.from_dict(config.get("endpoint"))
            if existing.get("instrument") == "lockin_amplifier" and not (
                endpoint is not None and endpoint.kind == "signal_output"
            ):
                config["device_id"] = device_id
        _validate_configuration(devices, mappings)
        _atomic_write(physical_mapping_path(root), mappings)
        return public_physical_mappings(root)


def _discovery_candidates(
    library: Mapping[str, DeviceDefinition],
    configured: list[str],
) -> list[str]:
    """汇总设备库资源与已保存网络目标，作为扫描候选。"""
    return [
        device.resource for device in library.values()
        if device.resource and device.resource.upper().startswith(("USB", "TCPIP", "GPIB"))
    ] + configured


def _parse_visa_idn(idn: str) -> tuple[str, str, str]:
    """由 *IDN? 文本解析序列号与仪器类别、型号。"""
    fields = idn.split(",")
    serial_number = fields[2].strip() if len(fields) > 2 else ""
    if serial_number.upper() in {"0", "N/A", "NA", "UNKNOWN", "NONE"}:
        serial_number = ""
    upper = idn.upper()
    manufacturer = fields[0].strip().upper()
    identity_model = fields[1].strip().upper() if len(fields) > 1 else ""
    kind = model = "unknown"
    if manufacturer in {"RIGOL", "RIGOL TECHNOLOGIES"} and identity_model in {"DHO914", "DHO914S", "DHO924", "DHO924S"}:
        kind, model = "oscilloscope", "DHO900"
    elif "RIGOL" in upper and ("DG8" in upper or "DG9" in upper):
        kind, model = "signal_generator", "DG900"
    elif "RIGOL" in upper and "DG4" in upper:
        kind, model = "signal_generator", "DG4000"
    elif "YOKOGAWA" in upper and "GS" in upper:
        kind, model = "gs200", "GS200"
    elif "KEITHLEY" in upper and "6221" in upper:
        kind, model = "keithley_6221", "6221"
    elif "SIGLENT" in upper and "SDS" in upper:
        kind, model = "sds_acquisition", "SDS"
    return serial_number, kind, model


def _query_visa_identity(
    instrument: MessageBasedResource,
    resource: str,
) -> dict[str, Any]:
    """查询单台 VISA 设备身份并组装发现记录。"""
    instrument.timeout = 2000
    if resource.upper().endswith("::SOCKET"):
        instrument.read_termination = "\n"
        instrument.write_termination = "\n"
    idn = str(instrument.query("*IDN?")).strip()
    if not idn:
        raise ValueError("设备未返回身份信息")
    serial_number, kind, model = _parse_visa_idn(idn)
    return {
        "resource": str(resource),
        "idn": idn,
        "instrument": kind,
        "model": model,
        "serial_number": serial_number,
    }


def _scan_visa_resources(
    resources: list[str],
    check_cancelled: Callable[[], None],
) -> tuple[list[dict[str, Any]], list[dict[str, str]]]:
    """扫描 VISA 资源，逐台查询身份并清理连接；单台失败不影响其他设备。"""
    discovered: list[dict[str, Any]] = []
    errors: list[dict[str, str]] = []
    manager = None
    try:
        import pyvisa
        import pyvisa.rname

        manager = pyvisa.ResourceManager()
        try:
            resources += list(manager.list_resources("?*"))
        except Exception as exc:
            errors.append({"resource": "VISA", "message": str(exc)})
        seen_resources: set[str] = set()
        for resource in dict.fromkeys(resources):
            check_cancelled()
            if not resource.upper().startswith(("USB", "TCPIP", "GPIB")) or not resource.upper().endswith(("::INSTR", "::SOCKET")):
                continue
            instrument = None
            try:
                # VISA 会补齐 USB 接口号和 TCPIP 的 inst0，别名只查询一次。
                canonical = str(pyvisa.rname.ResourceName.from_string(resource)).upper()
                if canonical in seen_resources:
                    continue
                seen_resources.add(canonical)
                # 上面已限定为 INSTR/SOCKET 资源，均为基于消息的 VISA 会话。
                instrument = cast("MessageBasedResource", manager.open_resource(resource, open_timeout=2000))
                discovered.append(_query_visa_identity(instrument, resource))
            except Exception as exc:
                errors.append({"resource": str(resource), "message": str(exc)})
            finally:
                if instrument is not None:
                    try:
                        instrument.close()
                    except Exception as exc:
                        errors.append({"resource": str(resource), "message": f"关闭扫描连接失败: {exc}"})
    except WorkflowCancelled:
        raise
    except Exception as exc:
        errors.append({"resource": "VISA", "message": str(exc)})
    finally:
        if manager is not None:
            try:
                manager.close()
            except Exception as exc:
                errors.append({"resource": "VISA", "message": f"关闭资源管理器失败: {exc}"})
    return discovered, errors


def _labone_server_targets(
    library: Mapping[str, DeviceDefinition],
) -> set[tuple[str, int, int]]:
    """收集设备库中的锁相数据服务器地址，无锁相设备时退回本机 HF2 端口。"""
    servers = {
        (str(device.connection.get("host") or "127.0.0.1"),
         int(device.connection.get("port") or (8004 if device.model.upper() == "MFLI" else 8005)),
         6 if device.model.upper() == "MFLI" else 1)
        for device in library.values() if device.instrument == "lockin_amplifier"
    }
    return servers or {("127.0.0.1", 8005, 1)}


def _labone_device_record(
    server: Any,
    device_id: str,
    device_info: dict[str, Any],
    host: str,
    port: int,
) -> dict[str, Any] | None:
    """读取单台 LabOne 设备身份；非 HF2/MFLI 返回 None。"""
    model = str(server.getString(f"/{device_id}/features/devtype"))
    if not model.upper().startswith(("HF2", "MFLI")):
        return None
    interface = str(device_info.get(device_id, {}).get("INTERFACE") or "").strip()
    if not interface:
        raise ValueError("数据服务器未报告设备连接接口")
    return {
        "resource": None,
        "idn": f"Zurich Instruments,{model},{device_id}",
        "instrument": "lockin_amplifier",
        "model": "HF2" if model.upper().startswith("HF2") else "MFLI",
        "serial_number": device_id,
        "connection": {"device_id": device_id, "host": host, "port": port,
                       "interface": interface},
    }


def _scan_labone_servers(
    library: Mapping[str, DeviceDefinition],
    check_cancelled: Callable[[], None],
) -> tuple[list[dict[str, Any]], list[dict[str, str]]]:
    """扫描锁相数据服务器，逐台读取设备身份并断开连接。"""
    discovered: list[dict[str, Any]] = []
    errors: list[dict[str, str]] = []
    for host, port, api_level in sorted(_labone_server_targets(library)):
        check_cancelled()
        server = None
        address = f"LabOne {host}:{port}"
        try:
            import json
            from zhinst.core import ziDAQServer

            # API Level 来自设备库，取值由 LabOne 在构造时校验。
            server = ziDAQServer(host, port, cast("Literal[0, 1, 4, 5, 6]", api_level))
            device_info = {
                str(key).lower(): value
                for key, value in json.loads(server.getString("/zi/devices")).items()
            }
            for node in server.listNodes("/"):
                device_id = str(node).strip("/").lower()
                if not device_id.startswith("dev"):
                    continue
                check_cancelled()
                try:
                    record = _labone_device_record(server, device_id, device_info, host, port)
                    if record is not None:
                        discovered.append(record)
                except Exception as exc:
                    errors.append({"resource": f"{address}/{device_id}", "message": str(exc)})
        except WorkflowCancelled:
            raise
        except Exception as exc:
            errors.append({"resource": address, "message": str(exc)})
        finally:
            if server is not None:
                try:
                    server.disconnect()
                except Exception as exc:
                    errors.append({"resource": address, "message": f"关闭扫描连接失败: {exc}"})
    return discovered, errors


def discover_visa_devices(root: Path | None = None) -> dict[str, Any]:
    """枚举 VISA、网络资源与锁相设备身份和实际接口，不改变设置或设备库。"""
    from .experiment_runtime import check_cancelled

    require_hardware_access("设备发现（VISA 与 LabOne）")

    library = load_device_definitions(root)
    configured = load_device_document(root)["network_resources"]
    resources = _discovery_candidates(library, configured)
    devices, errors = _scan_visa_resources(resources, check_cancelled)
    labone_devices, labone_errors = _scan_labone_servers(library, check_cancelled)
    devices.extend(labone_devices)
    errors.extend(labone_errors)
    return {"devices": devices, "errors": errors}
