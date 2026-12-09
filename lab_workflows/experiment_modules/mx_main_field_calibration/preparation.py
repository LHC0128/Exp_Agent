"""Mx 主磁场标定的预检、设备连接、状态回读与安全恢复。"""
from __future__ import annotations
from dataclasses import asdict
from typing import Any
from gs200 import GS200Instrument
from tec_controller import TECInstrument
from ...common import load_mapping, load_safety_limits, validate_safety_limit
from ...devices import create_signal_generator, create_lockin
from ...instrument_config import validate_mapping_usage
from ...lockin_compatibility import require_lockin_compatibility
from ...steps import (DeviceSession, initialize_lockin_inputs, connect_signal_generator_routes,
    synchronize_connected_clocks, MainFieldState, DGChannelShutdown, ShutdownAction,
    TemperatureSwitchRestore, DisconnectTarget, STANDARD_PRESERVED_OUTPUTS,
    SafetyShutdownReport, run_safety_shutdown, set_temperature_switch, configure_temperature_control)
from ...steps.state import StateGuard
from .models import (
    MFLI_READOUT_DEMOD_IDX,
    MFLI_READOUT_OSC_IDX,
    MxMainFieldCalibrationParams,
    RF_SOURCE_DG4000,
    RF_SOURCE_MFLI,
)
from .rf_source import (
    create_rf_source,
    mfli_signal_output_key,
    require_mfli_connected_capabilities,
    require_mfli_declared_capabilities,
    select_mfli_output_range,
)
from .run_format import EXPERIMENT_ID, REQUIRED_MAPPING_KEYS
from .excitation import _set_pump_gate_on, configure_pump, configure_response
from ._helpers import _sleep


def _validate_rf_source(params, mapping, root) -> None:
    """射频源相关的映射、能力与安全限值检查；MFLI 的 MF-MOD 连接后按实机核对。"""
    limits = load_safety_limits(root)
    if params.rf_source == RF_SOURCE_MFLI:
        lockin_cfg = mapping.get("lockin_demod0") or {}
        if str(lockin_cfg.get("model", "")).upper() != "MFLI":
            raise ValueError("RF_SOURCE=MFLI 时 lockin_demod0 必须映射 MFLI")
        require_mfli_declared_capabilities(lockin_cfg.get("capabilities"))
        if params.demod_idx != MFLI_READOUT_DEMOD_IDX or params.demod_osc_idx != MFLI_READOUT_OSC_IDX:
            raise ValueError("MFLI 射频源下原子读出固定 Demod 4 / Osc 4（DEMOD_IDX=DEMOD_OSC_IDX=3）")
        key = mfli_signal_output_key(mapping)
        rule = limits.get(key) or {}
        if any(rule.get(bound) is None for bound in ("min", "max")):
            raise ValueError(f"尚未确认 {key} 的安全电压范围，禁止写入 MFLI 射频输出")
        vpk = params.y_rf_amplitude_vpk
        select_mfli_output_range(vpk)
        for value in (0.0, vpk, -vpk):
            validate_safety_limit(key, value, limits)
        return
    validate_safety_limit("rf_coil", params.y_rf_amplitude_vpp, limits)


def preflight(params, root):
    validate_mapping_usage(REQUIRED_MAPPING_KEYS, root)
    if errors := params.validate(root):
        raise ValueError("；".join(errors))
    mapping = load_mapping(root)
    require_lockin_compatibility(EXPERIMENT_ID, params.to_external(), mapping=mapping)
    _validate_rf_source(params, mapping, root)
    return params, mapping


def _identity(device: Any) -> str | None:
    try:
        value = device.idn() if callable(getattr(device, "idn", None)) else device.idn
        return str(value)
    except Exception:
        return None


def _connect_devices(
    mapping: dict[str, dict[str, Any]],
    session: DeviceSession,
    rf_source: str = RF_SOURCE_DG4000,
) -> tuple[dict[str, Any], dict[str, int]]:
    devices: dict[str, Any] = {}
    channels: dict[str, int] = {}

    gs_cfg = mapping["main_magnetic_field"]
    devices["gs200"] = session.connect(
        "gs200", gs_cfg["resource"], lambda: GS200Instrument(gs_cfg["resource"])
    )

    z_cfg = mapping["Z_magnetic_field"]
    devices["z_field"] = session.connect(
        "z_field", z_cfg["resource"], lambda: create_signal_generator(z_cfg)
    )
    channels["z_field"] = int(z_cfg["channel"])

    x_cfg = mapping["X_magnetic_field"]
    rf_cfg = mapping["rf_coil"]
    bindings: dict[str, tuple[str, dict[str, Any]]] = {
        "x_field": ("X_magnetic_field", x_cfg),
    }
    if rf_source == RF_SOURCE_DG4000:
        bindings["y_rf"] = ("rf_coil", rf_cfg)
    devices["xy_field"], routed_channels = connect_signal_generator_routes(
        session, "xy_field", bindings
    )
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
        "temp_switch", temp_cfg["resource"], lambda: create_signal_generator(temp_cfg)
    )
    channels["temp_switch"] = int(temp_cfg["channel"])

    hf_cfg = mapping["lockin_demod0"]
    devices["hf2"] = session.connect(
        "hf2",
        f"hf2://{hf_cfg.get('host', '127.0.0.1')}/{hf_cfg['device_id']}",
        lambda: create_lockin(hf_cfg),
    )
    initialize_lockin_inputs(devices["hf2"])
    if rf_source == RF_SOURCE_MFLI:
        lockin = devices["hf2"]
        if str(getattr(lockin, "model", "")).upper() != "MFLI":
            raise ValueError("RF_SOURCE=MFLI 时 lockin_demod0 必须映射 MFLI")
        require_mfli_connected_capabilities(lockin.capabilities)

    tec_cfg = mapping["temperature"]
    devices["tec"] = session.connect_optional(
        "tec",
        tec_cfg["resource"],
        lambda: TECInstrument(port=tec_cfg["resource"]),
        device_label="TEC103",
    )
    return devices, channels


def _initial_state_snapshot(
    devices: dict[str, Any],
    channels: dict[str, int],
    main_field_state: MainFieldState,
) -> dict[str, Any]:
    snapshot: dict[str, Any] = {
        "identity_readback": {
            name: identity
            for name, device in devices.items()
            if (identity := _identity(device)) is not None
        },
        "main_field_before_configuration": asdict(main_field_state),
    }
    outputs: dict[str, Any] = {}
    for semantic, channel_name in (
        ("z_field", "z_field"),
        ("xy_field", "x_field"),
        ("xy_field", "y_rf"),
        ("laser", "pump_laser"),
        ("laser", "probe_laser"),
        ("pump_rf", "pump_carrier"),
        ("pump_rf", "pump_gate"),
        ("temp_switch", "temp_switch"),
    ):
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


def _configure_reference_clocks(
    devices: dict[str, Any], mapping: dict[str, dict[str, Any]]
) -> dict[str, dict[str, str]]:
    records = synchronize_connected_clocks(
        devices,
        mapping,
        {
            "z_field": "Z_magnetic_field",
            "xy_field": "rf_coil",
            "laser": "Pump_laser_power",
            "pump_rf": "Pump_modulation",
            "temp_switch": "Temp_Switch",
            "hf2": "lockin_demod0",
        },
        settle_wait=_sleep,
    )
    return {
        name: {"target": str(record["target"]), "actual": str(record["actual"])}
        for name, record in records.items()
    }


def safe_shutdown(
    devices: dict[str, Any],
    channels: dict[str, int],
    params: MxMainFieldCalibrationParams,
    main_field_guard: StateGuard | None = None,
    *,
    rf_source: Any | None = None,
    disconnect_tec: bool = True,
) -> SafetyShutdownReport:
    dg_channels: list[DGChannelShutdown] = []
    if devices.get("z_field") is not None and "z_field" in channels:
        dg_channels.append(
            DGChannelShutdown(
                devices["z_field"], channels["z_field"], "Z_magnetic_field", "Z 辅助场"
            )
        )
    if devices.get("xy_field") is not None:
        if "x_field" in channels:
            dg_channels.append(
                DGChannelShutdown(
                    devices["xy_field"], channels["x_field"], "X_magnetic_field", "X 磁场"
                )
            )
        if "y_rf" in channels:
            dg_channels.append(
                DGChannelShutdown(
                    devices["xy_field"], channels["y_rf"], "rf_coil", "Y RF 场"
                )
            )

    extra_actions: list[ShutdownAction] = []
    if rf_source is not None and params.rf_source == RF_SOURCE_MFLI:
        extra_actions.append(ShutdownAction("关闭 MFLI Y 射频输出", rf_source.shutdown))
    pump_rf = devices.get("pump_rf")
    if pump_rf is not None and "pump_gate" in channels:
        extra_actions.append(
            ShutdownAction(
                "保持 Pump RF 开关 5V 常开失败",
                lambda: _set_pump_gate_on(
                    pump_rf, channels["pump_gate"], params.pump_gate_voltage_v
                ),
            )
        )
    if pump_rf is not None and "pump_carrier" in channels:

        def keep_pump_carrier_on() -> None:
            validate_safety_limit("Pump_modulation", params.pump_carrier_amplitude_vpp)
            pump_rf.setup_sine(
                params.pump_carrier_frequency_hz,
                params.pump_carrier_amplitude_vpp,
                offset=0.0,
                phase=0.0,
                channel=channels["pump_carrier"],
            )
            pump_rf.set_output(True, channel=channels["pump_carrier"])

        extra_actions.append(
            ShutdownAction("保持 Pump 100MHz 载波开启失败", keep_pump_carrier_on)
        )

    temperature_restore = None
    if devices.get("temp_switch") is not None and "temp_switch" in channels:
        temperature_restore = TemperatureSwitchRestore(
            devices["temp_switch"], channels["temp_switch"]
        )
    report = run_safety_shutdown(
        dg_channels=dg_channels,
        temperature_switch=temperature_restore,
        extra_actions=extra_actions,
        disconnect_targets=(DisconnectTarget("TEC", devices.get("tec")),) if disconnect_tec else (),
        preserved_outputs=(*STANDARD_PRESERVED_OUTPUTS, "Time_sequence"),
    )
    guard_errors = tuple(main_field_guard.restore()) if main_field_guard else ()
    return SafetyShutdownReport(
        action_errors=(*report.action_errors, *guard_errors),
        disconnect_errors=report.disconnect_errors,
        preserved_outputs=report.preserved_outputs,
    )


def configure_initial_outputs(params, devices, channels, mapping, rf_source=None):
    z_field = devices["z_field"]
    validate_safety_limit("Z_magnetic_field", 0.0)
    z_field.set_burst_state(False, channel=channels["z_field"])
    z_field.set_mod_state(False, channel=channels["z_field"])
    z_field.setup_dc(0.0, channel=channels["z_field"])
    z_field.set_output(False, channel=channels["z_field"])

    xy_field = devices["xy_field"]
    validate_safety_limit("X_magnetic_field", 0.0)
    xy_field.set_burst_state(False, channel=channels["x_field"])
    xy_field.set_mod_state(False, channel=channels["x_field"])
    xy_field.setup_dc(0.0, channel=channels["x_field"])
    xy_field.set_output(False, channel=channels["x_field"])
    if rf_source is not None:
        rf_source.initialize_safe_state()
    laser = devices["laser"]
    validate_safety_limit("Pump_laser_power", params.pump_laser_power_v)
    laser.setup_dc(params.pump_laser_power_v, channel=channels["pump_laser"])
    laser.set_output(True, channel=channels["pump_laser"])
    validate_safety_limit("Probe_laser_power", params.probe_laser_power_v)
    laser.setup_dc(params.probe_laser_power_v, channel=channels["probe_laser"])
    laser.set_output(True, channel=channels["probe_laser"])

    gs200 = devices["gs200"]
    gs_cfg = mapping["main_magnetic_field"]
    if gs_cfg.get("source_function"):
        gs200.set_source_function(gs_cfg["source_function"])
    validate_safety_limit("main_magnetic_field", 10.0)
    gs200.set_current_limit(0.01)

    set_temperature_switch(devices["temp_switch"], True, channel=channels["temp_switch"])


def _configure_outputs(params, devices, channels, mapping, rf_source=None):
    clocks = _configure_reference_clocks(devices, mapping)
    configure_initial_outputs(params, devices, channels, mapping, rf_source)
    temperature = configure_temperature_control(devices.get("tec"), params.temperature_c, channel=1)
    configure_pump(params, devices, channels)
    rate, _ = configure_response(params, devices, channels, rf_source)
    return rate, temperature.actual_temperature_c, clocks
