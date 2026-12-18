"""线圈驱动链实验共用的无硬件预检、连接、时钟与安全收尾，导入不连接设备。

三个链实验（线圈驱动标定、π 脉冲标定、Z 链稳定性）的设备顺序、映射校验、安全限值边界
与收尾清单逐字相同；本模块只统一这些骨架，实验特有的计划电平和帧配置留在各准备模块。
工厂与链路函数由调用模块传入，保持既有 monkeypatch 注入点与假仪器测试有效。
Z 线圈由信号源高阻档直驱（Aigtek 1200B 已永久拆除），收尾时把 Z 通道归零即切断线圈电流。
"""
from __future__ import annotations

from typing import TYPE_CHECKING, TypedDict

from ..common import load_mapping, load_safety_limits, validate_safety_limit
from ..instrument_config import validate_mapping_usage
from ..steps import DGChannelShutdown, DisconnectTarget, ShutdownAction, run_safety_shutdown, synchronize_connected_clocks
from ..steps.coil_drive_chain import current_limit

if TYPE_CHECKING:
    from dho900 import DHO900Acquisition, DHO900Instrument

    from ..device_types import SignalGenerator


class CoilDriveDevices(TypedDict):
    """``connect`` 写入 ``ctx.devices`` 的设备表；预检把示波器限定为 DHO900 系列。"""

    sg: SignalGenerator
    scope: DHO900Instrument
    acquirer: DHO900Acquisition


def coil_devices(ctx) -> CoilDriveDevices:
    """``ctx.devices`` 的类型化视图，返回同一个字典。"""
    return ctx.devices


SCOPE_MODELS = {"DHO900", "DHO914", "DHO914S", "DHO924", "DHO924S"}


def preflight_common(params, root, *, required_keys, source_key, scope_key):
    """执行三实验共用的参数、映射、限值与电流能力校验；返回 (mapping, limits)。"""
    if errors := params.validate(root):
        raise ValueError("；".join(errors))
    mapping = load_mapping(root)
    validate_mapping_usage(required_keys, root)
    for key in required_keys:
        if key not in mapping:
            raise ValueError(f"缺少设备映射：{key}")
    expected = {source_key: ("signal_generator", None), scope_key: ("oscilloscope", SCOPE_MODELS)}
    for key, (kind, models) in expected.items():
        config = mapping[key]
        if config.get("instrument") != kind or (models and str(config.get("model", "")).upper() not in models):
            raise ValueError(f"{key} 必须映射到 {kind}{'（' + '/'.join(sorted(models)) + '）' if models else ''}")
    limits = load_safety_limits(root)
    current_limit(limits)
    rule = limits.get(source_key) or {}
    if rule.get("min") is None or rule.get("max") is None:
        raise ValueError(f"{source_key} 缺少明确安全上下限")
    validate_safety_limit(source_key, 0.0, limits)
    return mapping, limits


def connect(ctx, *, source_key, scope_key, create_signal_generator, create_oscilloscope,
            create_scope_acquisition, check_cancelled, configure_drive):
    """按信号源、示波器的固定顺序连接并注册采集器，随后把 Z 通道配成高阻档直驱。"""
    m, d, session = ctx.mapping, ctx.devices, ctx.device_session
    d["sg"] = session.connect("sg", f"{m[source_key]['resource']}#{m[source_key]['channel']}",
                              lambda: create_signal_generator(m[source_key]))
    d["scope"] = session.connect("scope", str(m[scope_key]["resource"]), lambda: create_oscilloscope(m[scope_key]))
    acquirer = create_scope_acquisition(d["scope"], check_cancelled=check_cancelled)
    acquirer.use_auto_depth(ctx.params.max_memory_depth)
    d["acquirer"] = session.bind("acquirer", acquirer)
    configure_drive(ctx)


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
