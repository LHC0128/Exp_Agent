"""线圈驱动链实验共用的无硬件预检、连接、时钟与安全收尾，导入不连接设备。

三个链实验（线圈驱动标定、π 脉冲标定、Z 链稳定性）的设备顺序、映射校验、安全限值边界
与收尾清单逐字相同；本模块只统一这些骨架，实验特有的计划电平和帧配置留在各准备模块。
工厂与链路函数由调用模块传入，保持既有 monkeypatch 注入点与假仪器测试有效。
Z 线圈由信号源高阻档直驱（Aigtek 1200B 已永久拆除），收尾时把 Z 通道归零即切断线圈电流。
Z 的设备与通道经 ``resolve_drive`` 按当前映射解析；各实验在 ``drive_requirements`` 声明所用能力
（任意波等只有 DG 通道具备），映射端点不满足时预检拒绝。
"""
from __future__ import annotations

from typing import TYPE_CHECKING, TypedDict

from ..common import load_mapping, load_safety_limits, validate_safety_limit
from ..instrument_config import validate_mapping_usage
from ..steps import DGChannelShutdown, DisconnectTarget, ShutdownAction, run_safety_shutdown, synchronize_connected_clocks
from ..steps.coil_drive_chain import current_limit
from ..steps.field_drive import DgChannelDrive, drive_requirement_errors, mapping_entry, resolve_drive

if TYPE_CHECKING:
    from dho900 import DHO900Acquisition, DHO900Instrument

    from ..device_types import SignalGenerator
    from ..steps.field_drive import FieldDrive


class CoilDriveDevices(TypedDict):
    """``connect`` 写入 ``ctx.devices`` 的设备表；预检把示波器限定为 DHO900 系列。"""

    sg: SignalGenerator
    scope: DHO900Instrument
    acquirer: DHO900Acquisition
    drives: dict[str, FieldDrive]


def coil_devices(ctx) -> CoilDriveDevices:
    """``ctx.devices`` 的类型化视图，返回同一个字典。"""
    return ctx.devices


SCOPE_MODELS = {"DHO900", "DHO914", "DHO914S", "DHO924", "DHO924S"}


def preflight_common(params, root, *, required_keys, source_key, scope_key, drive_requirements):
    """执行三实验共用的参数、映射、驱动能力、限值与电流能力校验；返回 (mapping, limits)。"""
    if errors := params.validate(root):
        raise ValueError("；".join(errors))
    mapping = load_mapping(root)
    validate_mapping_usage(required_keys, root)
    for key in required_keys:
        if key not in mapping:
            raise ValueError(f"缺少设备映射：{key}")
    if errors := drive_requirement_errors(drive_requirements, mapping):
        raise ValueError("；".join(errors))
    config = mapping[scope_key]
    if config.get("instrument") != "oscilloscope" or str(config.get("model", "")).upper() not in SCOPE_MODELS:
        raise ValueError(f"{scope_key} 必须映射到 oscilloscope（{'/'.join(sorted(SCOPE_MODELS))}）")
    limits = load_safety_limits(root)
    current_limit(limits)
    rule = limits.get(source_key) or {}
    if rule.get("min") is None or rule.get("max") is None:
        raise ValueError(f"{source_key} 缺少明确安全上下限")
    validate_safety_limit(source_key, 0.0, limits)
    return mapping, limits


def connect(ctx, *, source_key, scope_key, drive_requirements, create_signal_generator, create_oscilloscope,
            create_scope_acquisition, check_cancelled, configure_drive):
    """按信号源、示波器的固定顺序连接并注册采集器，随后把 Z 通道配成高阻档直驱。

    Z 驱动经 ``resolve_drive`` 解析：调用模块的工厂按 resource 先连，解析层经会话按 resource 去重复用
    同一实例；``d["sg"]`` 是绑定到驱动实际通道的信号源，任意波、同步等命令沿用原写法。
    """
    m, d, session = ctx.mapping, ctx.devices, ctx.device_session
    entry = mapping_entry(m, source_key)
    # 先登记原始实例：解析失败时收尾仍按映射通道归零并断开。
    d["sg"] = session.connect("sg", str(entry["resource"]), lambda: create_signal_generator(entry))
    drive = resolve_drive(source_key, mapping=m, needs=drive_requirements[source_key], session=session,
                          root=ctx.root)
    d["drives"] = {source_key: drive}
    d["sg"] = bound_source(drive)
    ctx.state["drives"] = {key: value.snapshot() for key, value in d["drives"].items()}
    d["scope"] = session.connect("scope", str(m[scope_key]["resource"]), lambda: create_oscilloscope(m[scope_key]))
    acquirer = create_scope_acquisition(d["scope"], check_cancelled=check_cancelled)
    acquirer.use_auto_depth(ctx.params.max_memory_depth)
    d["acquirer"] = session.bind("acquirer", acquirer)
    configure_drive(ctx)


def bound_source(drive):
    """返回绑定到 DG 驱动实际通道的信号源实例；端点不是 DG 通道或实例通道不一致即拒绝。

    任意波、脉冲、同步等 DG 专有命令沿用原写法直接调用该实例；其能力由各实验预检
    （``drive_requirements`` 与型号要求）保证。
    """
    if not isinstance(drive, DgChannelDrive):
        raise ValueError(f"{drive.mapping_key} 当前映射到 {drive.backend}，本实验需要 DG 信号源通道")
    channel = int(getattr(drive.device, "channel", drive.channel))
    if channel != drive.channel:
        raise ValueError(f"{drive.mapping_key} 信号源实例绑定通道 {channel}，与映射通道 {drive.channel} 不一致")
    return drive.device


def clocks(ctx, *, source_key, sleep):
    return synchronize_connected_clocks({source_key: ctx.devices["sg"]}, ctx.mapping, {source_key: source_key},
                                        settle_wait=sleep)


def shutdown(ctx, *, source_key):
    """先把 Z 通道归零并关闭同步/输出（切断线圈电流），再停止示波器，最后断开全部设备。"""
    d = ctx.devices
    actions = (ShutdownAction("停止 DHO900", d["scope"].trigger_stop),) if d.get("scope") else ()
    report = run_safety_shutdown(
        dg_channels=[DGChannelShutdown(d["sg"], int(d["sg"].channel), source_key, "Z 线圈驱动", disable_sync=True)]
        if d.get("sg") else [],
        extra_actions=actions,
        disconnect_targets=[DisconnectTarget(name, device) for name, device in
                            (("DHO900", d.get("scope")), ("Z 信号源", d.get("sg"))) if device],
        preserved_outputs=())
    return report.action_errors, report.disconnect_errors
