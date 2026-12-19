"""假仪器测试用的映射改写：把 Y 接到读出锁相的信号输出或 X 所在 DG 的 CH2，并给假信号源标上映射里的 resource。

开发目录 ``params/mapping.yaml`` 跟随实验室接线（2026-12-18 起 Y 由 MFLI Signal Output 1 驱动）。测试按被测拓扑
显式固定 Y：验证 DG 专有能力（Burst、任意波、AM）或 DG 路径的用例调 ``y_on_dg_file``，Y 在锁相上的用例调
``y_on_lockin_file``，真实映射再变也不影响用例语义。

``resolve_drive`` 按 ``resource_string``（DG）或型号 + ``device_id``（锁相）复用已连设备，假对象
需要这两个属性才能被找到；本模块只在测试里使用，不连接任何设备。
"""
from __future__ import annotations

from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import Any

import yaml

from .keys import LOCKIN_KEY, RF_KEY, X_KEY


def y_on_lockin(mapping: dict[str, Any], lockin: Any, *, output_index: int = 0) -> dict[str, Any]:
    """把 ``mapping`` 中的 Y 改为读出锁相的 Signal Output（2026-12-18 起的现场接线）；返回新条目。"""
    readout = mapping[LOCKIN_KEY]
    entry = {
        "instrument": "lockin_amplifier", "model": str(lockin.model), "device_id": lockin.device_id,
        "device_library_id": readout.get("device_library_id"), "signal_output_idx": int(output_index),
        "endpoint": {"kind": "signal_output", "index": int(output_index)}, "label": "Y方向磁场",
        "capabilities": dict(getattr(lockin, "capabilities", None) or readout.get("capabilities") or {}),
    }
    mapping[RF_KEY] = entry
    return entry


def tag_resources(mapping: Mapping[str, Mapping[str, Any]], pairs: Iterable[tuple[str, Any]]) -> None:
    """按 ``(映射键, 假信号源)`` 把映射里的 resource 写到假对象的 ``resource_string``。"""
    for key, device in pairs:
        device.resource_string = str(mapping[key]["resource"])


def y_on_lockin_file(params_dir: Path, *, output_index: int = 0) -> None:
    """改写 ``params_dir/mapping.yaml``：Y 接读出锁相的 Signal Output，删 rf_coil 别名及其共享组，Y 移出 XY 同机组。"""
    path = Path(params_dir) / "mapping.yaml"
    config = yaml.safe_load(path.read_text(encoding="utf-8"))
    mapping, constraints = config["mapping"], config.get("constraints") or {}
    mapping.pop("rf_coil", None)
    y = mapping[RF_KEY]
    y.update(instrument="lockin_amplifier", device_id=mapping[LOCKIN_KEY]["device_id"],
             endpoint={"kind": "signal_output", "index": int(output_index)})
    y.pop("loop", None)
    (constraints.get("shared_channel_groups") or {}).pop("y_field_rf", None)
    colocation = constraints.get("colocation_groups") or {}
    if "xy_field" in colocation:
        members = [key for key in colocation.pop("xy_field") if key not in (RF_KEY, "rf_coil")]
        if len(members) >= 2:
            colocation["xy_field"] = members
    path.write_text(yaml.safe_dump(config, allow_unicode=True, sort_keys=False), encoding="utf-8")


def y_on_dg(config: dict[str, Any], *, channel: int = 2) -> dict[str, Any]:
    """改写映射文件内容 ``config``：Y 接 X 所在 DG 的 ``channel``（2026-12-18 前的接线），恢复 XY 同机组；返回新条目。"""
    mapping, constraints = config["mapping"], config.setdefault("constraints", {})
    mapping.pop("rf_coil", None)
    x = mapping[X_KEY]
    entry = {
        "instrument": "signal_generator", "device_id": x["device_id"],
        "endpoint": {"kind": "channel", "index": int(channel)}, "label": "Y方向磁场",
        "coil": ["hh-y", "cos-y"], "loop": "y-dg-20261218",
    }
    mapping[RF_KEY] = entry
    colocation = constraints.get("colocation_groups") or {}
    colocation["xy_field"] = [X_KEY, RF_KEY]
    constraints["colocation_groups"] = colocation
    return entry


def y_on_dg_file(params_dir: Path, *, channel: int = 2) -> None:
    """改写 ``params_dir/mapping.yaml``：Y 接 X 所在 DG 的 ``channel``（见 ``y_on_dg``）。"""
    path = Path(params_dir) / "mapping.yaml"
    config = yaml.safe_load(path.read_text(encoding="utf-8"))
    y_on_dg(config, channel=channel)
    path.write_text(yaml.safe_dump(config, allow_unicode=True, sort_keys=False), encoding="utf-8")
