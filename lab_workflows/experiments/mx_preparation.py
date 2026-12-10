"""Mx 连续泵浦系列实验共用的设备准备骨架：连接、初态回读、时钟同步与标准收尾。

各实验保留参数模型、预检、初始输出与收尾差异；本模块只统一逐字重复的器件准备顺序。
设备工厂与链路函数由调用模块传入，保持既有 monkeypatch 注入点与假仪器测试有效。
"""

from __future__ import annotations

from typing import Any

from ..steps import (connect_signal_generator_routes, initialize_lockin_inputs,
    synchronize_connected_clocks, DGChannelShutdown, ShutdownAction, TemperatureSwitchRestore,
    DisconnectTarget, STANDARD_PRESERVED_OUTPUTS, run_safety_shutdown)

OUTPUT_CHANNELS = (
    ("z_field", "z_field"),
    ("xy_field", "x_field"),
    ("xy_field", "y_rf"),
    ("laser", "pump_laser"),
    ("laser", "probe_laser"),
    ("pump_rf", "pump_carrier"),
    ("pump_rf", "pump_gate"),
    ("temp_switch", "temp_switch"),
)
CLOCK_BINDINGS = {
    "z_field": "Z_magnetic_field",
    "xy_field": "rf_coil",
    "laser": "Pump_laser_power",
    "pump_rf": "Pump_modulation",
    "temp_switch": "Temp_Switch",
    "hf2": "lockin_demod0",
}


def identity(device: Any) -> str | None:
    try:
        value = device.idn() if callable(getattr(device, "idn", None)) else device.idn
        return str(value)
    except Exception:
        return None


def initial_state_snapshot(devices: dict[str, Any], channels: dict[str, int], *,
                           extra: dict[str, Any] | None = None) -> dict[str, Any]:
    """回读设备身份与已连接通道的输出状态；extra 追加实验特有初态。"""
    snapshot: dict[str, Any] = {
        "identity_readback": {
            name: value
            for name, device in devices.items()
            if (value := identity(device)) is not None
        },
    }
    if extra:
        snapshot.update(extra)
    outputs: dict[str, Any] = {}
    for semantic, channel_name in OUTPUT_CHANNELS:
        device = devices.get(semantic)
        channel = channels.get(channel_name)
        if device is None or channel is None:
            continue
        try:
            outputs[channel_name] = {"output_on": bool(device.get_output(channel=channel))}
        except Exception as exc:
            outputs[channel_name] = {"read_error": str(exc)}
    snapshot["output_state_before_configuration"] = outputs
    return snapshot


def configure_reference_clocks(devices: dict[str, Any], mapping: dict[str, dict[str, Any]], *,
                               profile: dict[str, str] | None = None,
                               settle_wait) -> dict[str, dict[str, str]]:
    """同步本工作流使用的全部信号源和 HF2，并强制回读验证。"""
    records = synchronize_connected_clocks(devices, mapping, dict(CLOCK_BINDINGS),
                                           **({} if profile is None else {"profile": profile}),
                                           settle_wait=settle_wait)
    return {
        name: {"target": str(record["target"]), "actual": str(record["actual"])}
        for name, record in records.items()
    }


def connect_devices(mapping: dict[str, dict[str, Any]], session, *, factories: dict[str, Any],
                    include_main_field: bool = True, include_y_rf: bool = True,
                    connect_tec: bool = True, include_scope: bool = False):
    """按固定顺序连接主场电源、磁场/光路/门控信号源、锁相、TEC 与可选示波器。"""
    devices: dict[str, Any] = {}
    channels: dict[str, int] = {}

    if include_main_field:
        gs_cfg = mapping["main_magnetic_field"]
        devices["gs200"] = session.connect(
            "gs200", gs_cfg["resource"], lambda: factories["gs200"](gs_cfg["resource"]))

    z_cfg = mapping["Z_magnetic_field"]
    devices["z_field"] = session.connect(
        "z_field", z_cfg["resource"], lambda: factories["signal_generator"](z_cfg))
    channels["z_field"] = int(z_cfg["channel"])

    x_cfg = mapping["X_magnetic_field"]
    rf_cfg = mapping["rf_coil"]
    xy_bindings: dict[str, tuple[str, dict[str, Any]]] = {"x_field": ("X_magnetic_field", x_cfg)}
    if include_y_rf:
        xy_bindings["y_rf"] = ("rf_coil", rf_cfg)
    devices["xy_field"], routed_channels = connect_signal_generator_routes(
        session, "xy_field", xy_bindings)
    channels.update(routed_channels)

    pump_cfg = mapping["Pump_laser_power"]
    probe_cfg = mapping["Probe_laser_power"]
    devices["laser"], routed_channels = connect_signal_generator_routes(
        session,
        "laser",
        {
            "pump_laser": ("Pump_laser_power", pump_cfg),
            "probe_laser": ("Probe_laser_power", probe_cfg),
        },
    )
    channels.update(routed_channels)

    carrier_cfg = mapping["Pump_modulation"]
    gate_cfg = mapping["Time_sequence"]
    devices["pump_rf"], routed_channels = connect_signal_generator_routes(
        session,
        "pump_rf",
        {
            "pump_carrier": ("Pump_modulation", carrier_cfg),
            "pump_gate": ("Time_sequence", gate_cfg),
        },
    )
    channels.update(routed_channels)

    temp_cfg = mapping["Temp_Switch"]
    devices["temp_switch"] = session.connect(
        "temp_switch", temp_cfg["resource"], lambda: factories["signal_generator"](temp_cfg))
    channels["temp_switch"] = int(temp_cfg["channel"])

    hf_cfg = mapping["lockin_demod0"]
    devices["hf2"] = session.connect(
        "hf2",
        f"hf2://{hf_cfg.get('host', '127.0.0.1')}/{hf_cfg['device_id']}",
        lambda: factories["lockin"](hf_cfg),
    )
    initialize_lockin_inputs(devices["hf2"])

    if connect_tec:
        tec_cfg = mapping["temperature"]
        devices["tec"] = session.connect_optional(
            "tec",
            tec_cfg["resource"],
            lambda: factories["tec"](port=tec_cfg["resource"]),
            device_label="TEC103",
        )
    if include_scope:
        scope_cfg = mapping["scope_waveform"]
        scope = session.connect(
            "scope",
            str(scope_cfg["resource"]),
            lambda: factories["scope"](str(scope_cfg["resource"])),
        )
        devices["scope"] = scope
        devices["acquirer"] = session.bind("acquirer", factories["acquirer"](scope))
    return devices, channels


def safe_shutdown(devices: dict[str, Any], channels: dict[str, int], params, *,
                  z_label: str, pump_gate_on, disconnect_tec: bool = True,
                  extra_actions: tuple = (), preserved_outputs: tuple | None = None):
    """关闭 Z/XY 磁场，恢复温控开关并按调用方要求保持 Pump 连续输出。

    各实验的交接收尾动作（如 MFLI 输出）由 extra_actions 传入，避免反向依赖实验模块。
    """
    dg_channels: list[DGChannelShutdown] = []
    z_field = devices.get("z_field")
    if z_field is not None and "z_field" in channels:
        dg_channels.append(DGChannelShutdown(z_field, channels["z_field"], "Z_magnetic_field", z_label))
    xy_field = devices.get("xy_field")
    if xy_field is not None:
        if "x_field" in channels:
            dg_channels.append(DGChannelShutdown(xy_field, channels["x_field"], "X_magnetic_field", "X 磁场"))
        if "y_rf" in channels:
            dg_channels.append(DGChannelShutdown(xy_field, channels["y_rf"], "rf_coil", "Y RF 场"))

    actions: list[ShutdownAction] = list(extra_actions)
    pump_rf = devices.get("pump_rf")
    if pump_rf is not None and "pump_gate" in channels:
        actions.append(ShutdownAction("保持 Pump RF 开关 5V 常开失败",
            lambda: pump_gate_on(pump_rf, channels["pump_gate"])))
    if pump_rf is not None and "pump_carrier" in channels:

        def keep_pump_carrier_on() -> None:
            from ..common import validate_safety_limit
            validate_safety_limit("Pump_modulation", params.pump_carrier_amplitude_vpp)
            pump_rf.setup_sine(
                params.pump_carrier_frequency_hz,
                params.pump_carrier_amplitude_vpp,
                offset=0.0,
                phase=0.0,
                channel=channels["pump_carrier"],
            )
            pump_rf.set_output(True, channel=channels["pump_carrier"])

        actions.append(ShutdownAction("保持 Pump 100MHz 载波开启失败", keep_pump_carrier_on))

    temperature_restore = None
    if devices.get("temp_switch") is not None and "temp_switch" in channels:
        temperature_restore = TemperatureSwitchRestore(devices["temp_switch"], channels["temp_switch"])
    return run_safety_shutdown(
        dg_channels=dg_channels,
        temperature_switch=temperature_restore,
        extra_actions=actions,
        disconnect_targets=(DisconnectTarget("TEC", devices.get("tec")),) if disconnect_tec else (),
        preserved_outputs=preserved_outputs if preserved_outputs is not None
        else (*STANDARD_PRESERVED_OUTPUTS, "Time_sequence"),
    )
