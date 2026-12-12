"""基于仓库时钟配置同步已连接设备。"""

from __future__ import annotations

import time
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Callable, Mapping

from ..common import WorkflowCancelled, find_project_root, load_yaml


@dataclass(slots=True)
class ClockSyncRecord:
    """单台设备的参考时钟设置与回读结果。"""

    device_id: str
    device_type: str
    before: str
    target: str
    actual: str
    ok: bool
    error: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def normalize_clock_source(value: Any) -> str:
    """把驱动返回值统一为时钟配置使用的 ``EXT``/``INT``。"""
    return "EXT" if str(value).upper().startswith("EXT") else "INT"


def load_clock_profile(path: Path | None = None) -> dict[str, str]:
    """读取设备库时钟配置；显式路径和旧文件仅作为兼容入口。"""
    root = find_project_root()
    if path is not None:
        data = load_yaml(path)
        default = normalize_clock_source(data.get("defaults_to", "EXT"))
        profile = {
            str(key): normalize_clock_source(value)
            for key, value in data.get("devices", {}).items()
        }
        profile["__default__"] = default
        return profile

    from ..instrument_config import load_device_definitions

    profile: dict[str, str] = {"__default__": "EXT"}
    for device in load_device_definitions(root).values():
        if device.reference_clock is None:
            continue
        if device.instrument == "lockin_amplifier":
            device_id = str(device.connection.get("device_id", "")).strip()
        elif device.resource:
            device_id = clock_device_id(
                {"resource": device.resource, "device_library_id": device.device_id}
            )
        else:
            device_id = device.device_id
        if device_id:
            profile[device_id] = normalize_clock_source(device.reference_clock)
    if len(profile) > 1:
        return profile

    data = load_yaml(root / "params" / "clock_sources.yaml")
    default = normalize_clock_source(data.get("defaults_to", "EXT"))
    legacy_profile = {
        str(key): normalize_clock_source(value)
        for key, value in data.get("devices", {}).items()
    }
    legacy_profile["__default__"] = default
    return legacy_profile


def clock_device_id(config: Mapping[str, Any]) -> str:
    """USB 沿用序列号，其他信号源使用设备库 ID，锁相使用连接 ID。"""
    if config.get("instrument") == "lockin_amplifier":
        device_id = config.get("device_id")
        if not device_id:
            raise ValueError("锁相放大器 mapping 缺少 device_id")
        return str(device_id)

    resource = config.get("resource")
    if not resource:
        raise ValueError("信号源 mapping 缺少 resource")
    if str(resource).upper().startswith("USB"):
        fields = str(resource).split("::")
        if len(fields) > 3 and fields[3]:
            return fields[3]
        raise ValueError(f"无法从 USB resource 提取设备 ID: {resource}")
    device_id = config.get("device_library_id") or config.get("device_id")
    if not device_id:
        raise ValueError(f"信号源 mapping 缺少设备库 ID: {resource}")
    return str(device_id)


def synchronize_clock_device(
    instrument: Any,
    config: Mapping[str, Any],
    *,
    profile: Mapping[str, str],
    settle_s: float = 0.2,
    settle_wait: Callable[[float], None] | None = None,
) -> ClockSyncRecord:
    """设置一台已连接设备的时钟源，并立即回读验证。"""
    device_id = clock_device_id(config)
    target = normalize_clock_source(profile.get(device_id, profile["__default__"]))
    kind = str(config.get("instrument", ""))
    device_type = (
        str(config.get("model", "HF2"))
        if kind == "lockin_amplifier"
        else str(config.get("model", "signal_generator"))
    )
    before = actual = "?"
    try:
        if kind == "signal_generator":
            before = normalize_clock_source(instrument.get_ref_clock_source())
            instrument.set_ref_clock_source(
                "EXTernal" if target == "EXT" else "INTernal"
            )
            if settle_s > 0:
                (settle_wait or time.sleep)(settle_s)
            actual = normalize_clock_source(instrument.get_ref_clock_source())
        elif kind == "lockin_amplifier":
            before = "EXT" if instrument.get_extclk() else "INT"
            instrument.set_extclk(target == "EXT")
            if settle_s > 0:
                (settle_wait or time.sleep)(settle_s)
            actual = "EXT" if instrument.get_extclk() else "INT"
        else:
            raise ValueError(f"设备 {device_id} 不支持参考时钟同步: {kind or '未知类型'}")
        ok = actual == target
        error = "" if ok else f"期望 {target}，实际 {actual}"
    except WorkflowCancelled:
        raise
    except Exception as exc:
        ok = False
        error = str(exc)
    return ClockSyncRecord(
        device_id=device_id,
        device_type=device_type,
        before=before,
        target=target,
        actual=actual,
        ok=ok,
        error=error,
    )


def synchronize_connected_clocks(
    devices: Mapping[str, Any],
    mapping: Mapping[str, Mapping[str, Any]],
    assignments: Mapping[str, str],
    *,
    profile_path: Path | None = None,
    profile: Mapping[str, str] | None = None,
    settle_s: float = 0.2,
    strict: bool = True,
    settle_wait: Callable[[float], None] | None = None,
) -> dict[str, dict[str, Any]]:
    """统一同步工作流中已连接的时钟设备。

    ``assignments`` 将工作流设备名映射到 ``mapping.yaml`` 的物理量键。工作流
    默认采用严格模式，任何设置异常或回读不一致都会在配置输出前终止实验。
    """
    targets = dict(profile) if profile is not None else load_clock_profile(profile_path)
    results: dict[str, dict[str, Any]] = {}
    synchronized_devices: set[int] = set()
    for semantic_name, mapping_key in assignments.items():
        if semantic_name not in devices:
            raise KeyError(f"工作流缺少时钟设备: {semantic_name}")
        if mapping_key not in mapping:
            raise KeyError(f"mapping 缺少时钟设备配置: {mapping_key}")
        instrument = devices[semantic_name]
        route_getter: Callable[[], Any] | None = getattr(instrument, "iter_physical_routes", None)
        if callable(route_getter):
            candidates = [
                (route.device, route.mapping_key)
                for route in route_getter()
            ]
        else:
            candidates = [(instrument, mapping_key)]

        for index, (physical_device, physical_mapping_key) in enumerate(candidates):
            marker = id(physical_device)
            if marker in synchronized_devices:
                continue
            synchronized_devices.add(marker)
            if physical_mapping_key not in mapping:
                raise KeyError(
                    f"mapping 缺少时钟设备配置: {physical_mapping_key}"
                )
            record = synchronize_clock_device(
                physical_device,
                mapping[physical_mapping_key],
                profile=targets,
                settle_s=settle_s,
                settle_wait=settle_wait,
            )
            result_name = (
                semantic_name
                if index == 0
                else f"{semantic_name}:{physical_mapping_key}"
            )
            results[result_name] = record.to_dict()
            if mapping[physical_mapping_key].get("instrument") == "lockin_amplifier" and isinstance(getattr(physical_device, "capabilities", None), dict):
                results[result_name]["capabilities"] = physical_device.capabilities
            if record.ok:
                print(
                    f"  {result_name} ({record.device_id}) 时钟源: "
                    f"{record.before} → {record.actual}"
                )
            else:
                message = (
                    f"{result_name} 时钟源设置失败：设备 {record.device_id}，"
                    f"目标 {record.target}，实际 {record.actual}"
                )
                if record.error:
                    message += f"，错误: {record.error}"
                if strict:
                    raise RuntimeError(message)
                print(f"  ⚠ {message}")
    return results
