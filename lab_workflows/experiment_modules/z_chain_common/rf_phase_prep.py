"""射频相位实验族（rf_phase_sensitivity / rf_phase_response）共用的准备与收尾步骤。

连接与时钟同步、DG 路由与状态回读、DC 电平写入、X/Z 通道安全收尾、温控准备。
各实验 ``preparation`` 以原名（含私有名）导入这些函数，脚本与测试打桩沿用原入口。
"""
from __future__ import annotations

import math
from collections.abc import Callable, Iterable, Mapping
from dataclasses import asdict
from typing import TYPE_CHECKING, Any, TypedDict, cast

from gs200 import GS200Instrument
from hardware_gate import HardwareAccessDenied
from signal_generator.types import normalize_output_load
from tec_controller import TECInstrument

from ...common import load_safety_limits, validate_safety_limit
from ...devices import create_lockin, lockin_resource
from ...lockin_compatibility import require_lockin_compatibility
from ...steps import (configure_temperature_control, connect_signal_generator_routes, initialize_lockin_inputs,
                      synchronize_connected_clocks)
from ...steps.clock import normalize_clock_source
from ...steps.coil_drive_chain import SafetyAbort, sleep
from ...steps.temperature import require_programmable_tec, tec_channel
from .keys import LOCKIN_KEY, MAIN_FIELD_KEY, RF_KEY, SOURCE_KEY

if TYPE_CHECKING:
    from signal_generator import DG4000Instrument

    from ...device_types import Lockin
    from ...steps.routed_signal_generator import RoutedSignalGenerator


class RfPhaseDevices(TypedDict):
    """``connect_devices`` 写入 ``ctx.devices`` 的设备表；连接前为空字典。"""

    signals: RoutedSignalGenerator
    channels: dict[str, int]
    hf2: Lockin
    gs200: GS200Instrument
    tec: TECInstrument | None
    optional_connection_errors: dict[str, str]
    drives: dict[str, Any]


def rf_devices(ctx) -> RfPhaseDevices:
    """``ctx.devices`` 的类型化视图，返回同一个字典。

    ctx 可以是单点或主场扫描工作流、``PointContext``，三者共享这张设备表，所以按设备表
    而不是按上下文类型标注。连接前取键照常抛 KeyError。
    """
    return ctx.devices


def installed_lockin_options(capabilities: dict | None) -> set[str]:
    """规范化锁相选件名称集合（移除 MF- 前缀）。"""
    options = (capabilities or {}).get("options") or ()
    return {str(item).strip().upper().removeprefix("MF-") for item in options if str(item).strip()}


def require_finite_limit_bounds(limits: dict, key: str) -> None:
    rule = limits.get(key, {})
    if any(type(rule.get(bound)) not in (int, float) or not math.isfinite(rule[bound]) for bound in ("min", "max")):
        raise ValueError(f"{key} 缺少有限安全上下限")


def connect_devices(ctx, *, experiment_id: str, route_specs: Iterable[tuple[str, str]],
                    require_capabilities: Callable[[dict | None], None],
                    drive_requirements: Mapping[str, frozenset[str]], y_needs: frozenset[str]) -> None:
    """连接 DG 路由、MFLI、GS200 与可选 TEC，并解析线圈驱动；连接失败统一清理会话后上抛。

    ``require_capabilities`` 校验锁相实际选件，``experiment_id`` 用于锁相兼容性检查。路由里声明了
    驱动能力的物理量（Z、X）经 ``resolve_drive`` 核对端点；Y 在读出锁相连上后按 ``y_needs`` 解析
    （DG 复用已连信号源，MFLI 复用读出锁相）。
    """
    from .drives import bind_route_drives, resolve_y_drive

    mapping, devices, session = ctx.mapping, rf_devices(ctx), ctx.device_session
    try:
        signals, channels = connect_signal_generator_routes(
            session, "signals", {name: (key, mapping[key]) for name, key in route_specs}
        )
        devices["signals"], devices["channels"] = signals, channels
        devices["drives"] = bind_route_drives(
            ctx, signals, channels, {name: key for name, key in route_specs if key in drive_requirements},
            drive_requirements)
        lockin_cfg = mapping[LOCKIN_KEY]
        devices["hf2"] = session.connect("hf2", lockin_resource(lockin_cfg), lambda: create_lockin(lockin_cfg))
        mfli = devices["hf2"]
        if str(mfli.model).upper() != str(lockin_cfg.get("model", "MFLI")).upper():
            raise ValueError("已连接锁相型号与设备库不一致，禁止启动输出")
        require_capabilities(mfli.capabilities)
        resolve_y_drive(ctx, y_needs)
        actual_mapping = mapping | {LOCKIN_KEY: lockin_cfg | {"model": mfli.model, "capabilities": mfli.capabilities}}
        require_lockin_compatibility(experiment_id, ctx.params.to_external(), mapping=actual_mapping)
        initialize_lockin_inputs(mfli)
        main_field = mapping[MAIN_FIELD_KEY]
        devices["gs200"] = session.connect(
            "gs200", str(main_field["resource"]), lambda: GS200Instrument(main_field["resource"])
        )
        devices["tec"] = None
        if ctx.params.set_tec_target:
            tec_cfg = require_programmable_tec(mapping)
            devices["tec"] = session.connect_optional(
                "tec", tec_cfg["resource"], lambda: TECInstrument(tec_cfg["resource"]), device_label="TEC"
            )
        devices["optional_connection_errors"] = session.optional_connection_errors()
    except BaseException:
        session.cleanup_connection_failure()
        raise


def clocks(ctx):
    """DG4000/DG900 与 MFLI 的公共 10 MHz 参考时钟严格回读；Y 驱动所在设备一并同步（按实例去重）。"""
    devices = {"signals": rf_devices(ctx)["signals"], "hf2": rf_devices(ctx)["hf2"]}
    assignments = {"signals": SOURCE_KEY, "hf2": LOCKIN_KEY}
    y = (rf_devices(ctx).get("drives") or {}).get(RF_KEY)
    if y is not None:
        devices["y_drive"], assignments["y_drive"] = y.device, RF_KEY
    return synchronize_connected_clocks(devices, ctx.mapping, assignments, settle_wait=sleep)


def route(ctx, name) -> tuple[DG4000Instrument, int]:
    """逻辑通道 → (设备, 实际通道)。各实验预检把 Z/X/触发路由限定为 DG4000。"""
    devices = rf_devices(ctx)
    route = devices["signals"].routes[devices["channels"][name]]
    return cast("DG4000Instrument", route.device), route.actual_channel


def dg_state(device, command):
    """仅接受明确的 DG4000 开关回读，不把未知响应解释为 OFF。"""
    value = device.query(command).strip().upper()
    if value not in {"0", "1", "OFF", "ON"}:
        raise SafetyAbort(f"DG4000 {command} 状态不可判定：{value!r}")
    return value in {"1", "ON"}


def dg_output(device, channel):
    return dg_state(device, f":OUTPut{channel}:STATe?")


def verify_generators(ctx):
    """确认所用的 DG4000 通道电平单位、极性和同机通道独立性，再写激励。"""
    seen = set()
    for role in ("x", "z", "trigger"):
        source, channel = route(ctx, role)
        if id(source) not in seen:
            coupling = source.query(":COUPling:STATe?").split(",")
            if len(coupling) != 3 or any(part.rsplit(":", 1)[-1].strip().upper() not in {"OFF", "0"} for part in coupling):
                raise SafetyAbort(f"{role} 所在 DG4000 未确认关闭同机通道耦合")
            seen.add(id(source))
        if (normalize_clock_source(source.get_ref_clock_source()) != "EXT"
                or source.get_voltage_unit(channel=channel).upper() != "VPP"
                or source.query(f":OUTPut{channel}:POLarity?").upper() not in {"NORM", "NORMAL"}
                or (role == "z" and not math.isclose(source.get_burst_delay(channel=channel), 0., abs_tol=1e-9))
                or (role == "trigger" and normalize_output_load(source.get_output_load(channel=channel)) != "INF")):
            raise SafetyAbort(f"{role} 的时钟、负载、单位、极性或 Burst 延迟未通过回读")
        source.raise_for_errors()


def dc_level(device, channel, value):
    """写 DC 电平；DG4162 在 DC 波形下会忽略 OFFSET/APPLy 写入，先切正弦再写。

    真机实测（2026-11-24）：波形已是 DC 时 ``set_offset`` 与 ``:APPLy:USER`` 都不改变
    OFFSET 回读，X 偏置因此改不动、收尾也归不了零；先切到 SINusoid 写 OFFSET，
    再切回 DC，DC 会沿用刚写入的电平。
    """
    if device.get_shape(channel=channel).strip().upper() == "DC":
        device.set_shape("SINusoid", channel=channel)
    device.set_offset(float(value), channel=channel)
    device.set_shape("DC", channel=channel)
    shape = device.get_shape(channel=channel).strip().upper()
    actual = device.get_dc_voltage(channel=channel)
    if shape != "DC" or not math.isclose(actual, float(value), abs_tol=1e-4):
        raise SafetyAbort(f"DC 电平 {value:g} V 未生效：波形 {shape}、回读 {actual:g} V")


def off_and_zero(ctx, role, key):
    """仅在回读 OFF 时归零；命令失败也再次关输出并分别保存回读。"""
    device, channel = route(ctx, role)
    label = {"x": "X 偏置", "z": "Z 通道"}[role]
    record: dict[str, Any] = {"channel": channel}
    ctx.state.setdefault("shutdown_readbacks", {})[key] = record
    errors = []

    def shape():
        return device.get_shape(channel=channel).strip().upper()

    try:
        device.set_output(False, channel=channel)
        if dg_output(device, channel):
            raise SafetyAbort("未回读为 OFF，禁止改变波形")
        device.set_burst_state(False, channel=channel)
        device.set_mod_state(False, channel=channel)
        if role == "z":
            device.set_sync_state(False, channel=channel)
        validate_safety_limit(key, 0., load_safety_limits(ctx.root))
        # 即使 X 已处于 DC，也要先离开 DC 才能改写电平；否则 DG4162 忽略写入、旧偏置残留。
        dc_level(device, channel, 0.)
        record["dc_commanded_v"] = 0.
    except Exception as exc:
        errors.append(f"归零命令: {exc}")
    finally:
        try:
            device.set_output(False, channel=channel)
            device.wait_for_operation_complete()
        except Exception as exc:
            errors.append(f"最终关闭输出或等待完成: {exc}")

    checks = {
        "output": (lambda: dg_output(device, channel), lambda value: value is False),
        "shape": (shape, lambda value: value == "DC"),
        "dc_setting_v": (lambda: device.get_dc_voltage(channel=channel),
                         lambda value: math.isclose(value, 0., abs_tol=1e-4)),
        "burst": (lambda: dg_state(device, f":SOURce{channel}:BURSt:STATe?"), lambda value: value is False),
        "modulation": (lambda: dg_state(device, f":SOURce{channel}:MOD:STATe?"), lambda value: value is False),
    }
    if role == "z":
        checks["sync"] = (lambda: dg_state(device, f":OUTPut{channel}:SYNC:STATe?"), lambda value: value is False)
    for field, (query, expected) in checks.items():
        try:
            value = record[field] = query()
            if not expected(value):
                errors.append(f"{field} 回读不符: {value!r}")
        except Exception as exc:
            errors.append(f"{field} 回读异常: {exc}")
    try:
        device.raise_for_errors()
    except Exception as exc:
        errors.append(f"SCPI 错误队列: {exc}")
    if errors:
        record["errors"] = errors
        output = record.get("output")
        ctx.outputs[label] = ("OFF（已回读），其余收尾未确认" if output is False else
                              "回读为 ON，需现场检查" if output is True else "输出状态未知，需现场检查")
        raise SafetyAbort(f"{key} 收尾未通过: {'；'.join(errors)}")
    ctx.outputs[label] = "OFF，仪器报告 DC 0 V"


def prepare_temperature(ctx, write_temperature: Callable[[object, bool], dict]) -> None:
    """温控开关 ON 并回读；按参数下发 TEC 目标温度，设置失败记入 state 不中止。"""
    write_temperature(ctx, True)
    ctx.outputs["温控"] = "ON（5 V，已回读）"
    if not ctx.params.set_tec_target:
        return
    channel = tec_channel(ctx.mapping)
    try:
        status = configure_temperature_control(rf_devices(ctx)["tec"], ctx.params.target_temperature_c, channel=channel)
    except HardwareAccessDenied:
        raise
    except Exception as exc:
        ctx.state["temperature"]["setting_error"] = str(exc)
    else:
        ctx.state["temperature"] = asdict(status)
