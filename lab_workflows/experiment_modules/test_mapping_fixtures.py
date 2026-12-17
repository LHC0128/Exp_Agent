"""实验测试夹具共用的映射辅助函数；仅测试使用，不连接硬件。"""
from __future__ import annotations

from typing import Any

LOCKIN_DEMOD_KEYS = ("lockin_demod0", "lockin_demod1")


def set_existing_lockin_demod_device_id(config: dict[str, Any], device_id: str) -> None:
    """把映射中实际存在的锁相解调键指向指定设备，缺失的旧键跳过。"""
    mapping = config["mapping"]
    for key in LOCKIN_DEMOD_KEYS:
        if key in mapping:
            mapping[key]["device_id"] = device_id


def ensure_lockin_demod1(config: dict[str, Any]) -> None:
    """为仍需 lockin_demod1 的迁移夹具补齐缺失的第二路解调映射。"""
    mapping = config["mapping"]
    if "lockin_demod1" not in mapping:
        mapping["lockin_demod1"] = dict(
            mapping["lockin_demod0"],
            endpoint={"kind": "demod", "index": 1},
            label="模拟解调器 1",
            description="双解调迁移测试",
        )


def declare_lockin(
    devices: dict[str, Any], device_id: str, model: str, options: list[str],
) -> None:
    """显式声明测试用锁相设备型号与选件，不依赖真实设备库能力配置。"""
    device = devices["devices"][device_id]
    capabilities = dict(device.get("capabilities") or {})
    capabilities["options"] = list(options)
    device.update(model=model, capabilities=capabilities)
