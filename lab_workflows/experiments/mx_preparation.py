"""Mx 连续泵浦系列实验共用的设备准备骨架：连接、初态回读、时钟同步与标准收尾。

各实验保留参数模型、预检、初始输出与收尾差异；本模块只统一逐字重复的器件准备顺序。
设备工厂与链路函数由调用模块传入，保持既有 monkeypatch 注入点与假仪器测试有效。

X/Y/Z 线圈输出有两条路径：

- 驱动路径（``connect_devices(drives=...)``）：按 ``{映射键: 能力}`` 经 ``resolve_drive`` 取驱动，
  存进 ``devices["drives"]``，写输出与收尾都只经驱动，Y 可在 DG 通道或 MFLI 信号输出上。
  驱动的物理设备同时以 ``z_field``/``xy_field``/``y_field`` 放进 ``devices``，只供时钟同步、
  身份回读与连接失败断开使用，不配 ``channels``，不得经它写输出。
- 旧路径（不传 ``drives``）：Z 与 X/Y 经 DG 通道路由，供尚未迁移的借用方（如 Z 最优控制族）。
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import Any

from ..common import load_safety_limits, validate_safety_limits
from ..devices import lockin_resource
from ..steps.field_drive import (BACKEND_DG, BACKEND_MFLI, FieldDrive, canonical_key, check_sine_limits,
    drive_limit_keys, drive_requirement_errors, endpoint_backend, mapping_entry, normalize_requirements,
    resolve_drive)
from ..steps.temperature import tec_mapping
from ..steps import (connect_signal_generator_routes, initialize_lockin_inputs,
    synchronize_connected_clocks, DGChannelShutdown, ShutdownAction, TemperatureSwitchRestore,
    DisconnectTarget, STANDARD_PRESERVED_OUTPUTS, run_safety_shutdown)

Z_FIELD_KEY = "Z_magnetic_field"
X_FIELD_KEY = "X_magnetic_field"
Y_FIELD_KEY = "Y_magnetic_field"
# 线圈驱动沿用的旧名：(devices 中物理设备名, 初态输出记录名, 收尾标签)；历史快照的键不变。
DRIVE_SLOTS = {
    Z_FIELD_KEY: ("z_field", "z_field", "Z 场"),
    X_FIELD_KEY: ("xy_field", "x_field", "X 磁场"),
    Y_FIELD_KEY: ("y_field", "y_rf", "Y RF 场"),
}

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
# y_field 只在驱动路径出现（Y 与 X 不同机时）；排在 hf2 之后，Y 在读出锁相上时按设备去重不重复同步。
CLOCK_BINDINGS = {
    "z_field": "Z_magnetic_field",
    "xy_field": "X_magnetic_field",
    "laser": "Pump_laser_power",
    "pump_rf": "Pump_modulation",
    "temp_switch": "Temp_Switch",
    "hf2": "lockin_demod0",
    "y_field": "Y_magnetic_field",
}


def field_drives(devices: Mapping[str, Any]) -> dict[str, FieldDrive]:
    """驱动路径下的线圈驱动 ``{映射键: 驱动}``；旧路径返回空字典。"""
    return dict(devices.get("drives") or {})


def field_drive(devices: Mapping[str, Any], key: str) -> FieldDrive:
    return devices["drives"][canonical_key(key)]


def drive_snapshots(devices: Mapping[str, Any]) -> dict[str, dict[str, Any]]:
    """写入 ``state["drives"]`` 的驱动快照（后端、端点、线圈/回路、限值键、指令与回读）。"""
    return {key: drive.snapshot() for key, drive in field_drives(devices).items()}


def check_field_drives(
    requirements: Mapping[str, Iterable[str]],
    mapping: Mapping[str, Mapping[str, Any]],
    root: Path | None,
    *,
    sine: Iterable[tuple[str, float, float]] = (),
    dc: Iterable[tuple[str, Iterable[float]]] = (),
) -> None:
    """连接前预检：映射端点能力满足声明，并按当前端点核对将写入的全部电压点。

    - ``sine``：``(映射键, 最大 |Vpp|, 偏置 V)``，按 0、offset、offset±Vpk 核对（DG 另核 Vpp）；
    - ``dc``：``(映射键, 电平序列)``；MFLI 端点另查端口限值键。
    """
    if errors := drive_requirement_errors(requirements, mapping):
        raise ValueError("；".join(errors))
    limits = load_safety_limits(root)
    for key, amplitude_vpp, offset_v in sine:
        check_sine_limits(key, mapping_entry(mapping, key), amplitude_vpp, offset_v=offset_v, limits=limits)
    for key, levels in dc:
        keys = drive_limit_keys(key, mapping_entry(mapping, key))
        for value in (0.0, *levels):
            validate_safety_limits(keys, float(value), limits)


def check_y_output_mixer(mapping: Mapping[str, Mapping[str, Any]], demod_idx: int, mixer: int) -> None:
    """Y 与读出同在一台 MFLI 时，输出混频解调器会改自身相位，不能兼作读出解调器。"""
    y_entry = mapping_entry(mapping, Y_FIELD_KEY)
    if (endpoint_backend(y_entry) == BACKEND_MFLI and int(demod_idx) == int(mixer)
            and y_entry.get("device_id") == mapping["lockin_demod0"].get("device_id")):
        raise ValueError(f"Y RF 由同一台 MFLI 的信号输出驱动，Demod {mixer + 1} 用作输出混频；"
                         f"DEMOD_IDX 不能为 {mixer}")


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
    # 旧路径按 DG 通道回读；驱动路径按端点回读，记在同名输出下（z_field/x_field/y_rf）。
    readers: list[tuple[str, Any]] = [
        (channel_name, lambda device=devices.get(semantic), channel=channels.get(channel_name):
            device.get_output(channel=channel))
        for semantic, channel_name in OUTPUT_CHANNELS
        if devices.get(semantic) is not None and channels.get(channel_name) is not None
    ]
    readers.extend((DRIVE_SLOTS[key][1], lambda drive=drive: _drive_output_on(drive))
                   for key, drive in field_drives(devices).items())
    outputs: dict[str, Any] = {}
    for name, read in readers:
        try:
            outputs[name] = {"output_on": bool(read())}
        except Exception as exc:
            outputs[name] = {"read_error": str(exc)}
    snapshot["output_state_before_configuration"] = outputs
    return snapshot


def _drive_output_on(drive: Any) -> bool:
    """只读回读驱动端点的输出开关：DG 查通道输出，MFLI 查信号输出 ``on`` 节点。"""
    if drive.backend == BACKEND_MFLI:
        return bool(drive.device.get_int(f"/{drive.device_id}/sigouts/{drive.output_index}/on"))
    return bool(drive.device.get_output(channel=drive.channel))


def configure_reference_clocks(devices: dict[str, Any], mapping: dict[str, dict[str, Any]], *,
                               profile: dict[str, str] | None = None,
                               settle_wait) -> dict[str, dict[str, str]]:
    """同步本工作流使用的全部信号源和 HF2，并强制回读验证。

    驱动路径下线圈驱动的物理设备按 ``DRIVE_SLOTS`` 名参与，与其他设备同机时按设备去重。
    """
    bindings = {name: key for name, key in CLOCK_BINDINGS.items() if name in devices}
    records = synchronize_connected_clocks(devices, mapping, bindings,
                                           profile=profile, settle_wait=settle_wait)
    return {
        name: {"target": str(record["target"]), "actual": str(record["actual"])}
        for name, record in records.items()
    }


def _connect_field_drive(key: str, needs: frozenset[str], mapping, session, factories) -> FieldDrive:
    """按映射解析线圈驱动；物理设备先经调用模块传入的工厂连接（保持注入点），驱动按连接键复用同一实例。"""
    entry = mapping_entry(mapping, key)
    backend = endpoint_backend(entry)
    if backend == BACKEND_DG:
        session.connect(f"drive:{key}", str(entry["resource"]), lambda: factories["signal_generator"](entry))
    elif backend == BACKEND_MFLI:
        session.connect(f"drive:{key}", lockin_resource(entry), lambda: factories["lockin"](entry))
    return resolve_drive(key, mapping=mapping, needs=needs, session=session)


def connect_devices(mapping: dict[str, dict[str, Any]], session, *, factories: dict[str, Any],
                    include_main_field: bool = True, include_y_rf: bool = True,
                    connect_tec: bool = True, include_scope: bool = False,
                    drives: Mapping[str, Iterable[str]] | None = None):
    """按固定顺序连接主场电源、磁场/光路/门控信号源、锁相、TEC 与可选示波器。

    ``drives`` 给出 ``{映射键: 能力}`` 时，其中的 X/Y/Z 经驱动路径解析（见模块说明），
    ``include_y_rf`` 只对旧路径有效。
    """
    devices: dict[str, Any] = {}
    channels: dict[str, int] = {}
    needs = normalize_requirements(drives or {})
    resolved: dict[str, FieldDrive] = {}

    def attach(key: str) -> None:
        drive = resolved[key] = _connect_field_drive(key, needs[key], mapping, session, factories)
        devices.setdefault(DRIVE_SLOTS[key][0], drive.device)

    if include_main_field:
        gs_cfg = mapping["main_magnetic_field"]
        devices["gs200"] = session.connect(
            "gs200", gs_cfg["resource"], lambda: factories["gs200"](gs_cfg["resource"]))

    if Z_FIELD_KEY in needs:
        attach(Z_FIELD_KEY)
    else:
        z_cfg = mapping["Z_magnetic_field"]
        devices["z_field"] = session.connect(
            "z_field", z_cfg["resource"], lambda: factories["signal_generator"](z_cfg))
        channels["z_field"] = int(z_cfg["channel"])

    xy_bindings: dict[str, tuple[str, dict[str, Any]]] = {}
    if X_FIELD_KEY not in needs:
        xy_bindings["x_field"] = ("X_magnetic_field", mapping["X_magnetic_field"])
    if include_y_rf and Y_FIELD_KEY not in needs:
        xy_bindings["y_rf"] = ("rf_coil", mapping["rf_coil"])
    if xy_bindings:
        devices["xy_field"], routed_channels = connect_signal_generator_routes(
            session, "xy_field", xy_bindings)
        channels.update(routed_channels)
    for key in (X_FIELD_KEY, Y_FIELD_KEY):
        if key in needs:
            attach(key)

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
    # 与驱动层同一连接键：Y 在读出锁相的信号输出上时两边共用一个连接。
    devices["hf2"] = session.connect("hf2", lockin_resource(hf_cfg), lambda: factories["lockin"](hf_cfg))
    initialize_lockin_inputs(devices["hf2"])

    if connect_tec:
        tec_cfg = tec_mapping(mapping)
        devices["tec"] = None if tec_cfg is None else session.connect_optional(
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
    if drives is not None:
        devices["drives"] = resolved
    return devices, channels


def safe_shutdown(devices: dict[str, Any], channels: dict[str, int], params, *,
                  z_label: str, pump_gate_on, disconnect_tec: bool = True,
                  extra_actions: tuple = (), preserved_outputs: tuple | None = None):
    """关闭 Z/XY 磁场，恢复温控开关并按调用方要求保持 Pump 连续输出。

    驱动路径下 Z、X、Y 依次经 ``drive.safe_off()``（关输出 → 归零 → 回读）收尾，排在其他动作之前；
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

    drives = field_drives(devices)
    actions: list[ShutdownAction] = [
        ShutdownAction(f"{z_label if key == Z_FIELD_KEY else DRIVE_SLOTS[key][2]} 归零关闭失败",
                       drives[key].safe_off)
        for key in DRIVE_SLOTS if key in drives
    ]
    actions.extend(extra_actions)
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
