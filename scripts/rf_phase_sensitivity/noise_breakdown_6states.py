"""新链路六态解调 Y 噪声功率谱对照与噪声构成分析（Y 射频由 MFLI Out1 产生，Z 控制场由 DG4000 直驱）。

回答的问题：在 A03/A04 把 Demod 4 解调相位对齐到最大切线、并切到 A05/A06 宽带档之后，
解调 Y 的基带噪声由哪些源主导——泵浦光、Y 方向 5 kHz 射频载波、Z 方向脉冲控制场
（DG4000 直驱 Z 线圈，1200B 已物理旁路），以及 GS200 常数 Z 控制。本脚本只测探测器
Y 的原始 PSD 并做态间差分，不把非工作点的谱折算成相位灵敏度。

流程概要：
1. 读取并校验 `rf-phase-sensitivity` 运行参数（`--vpp` / `--duration` / `--n-avg` /
   `--duration` / `--n-avg` / `--temp-lag` / `--welch-segment` 可覆盖，默认每段 `2 s × 4 段`、
   关温控期间连续采集、恢复温控后等 `2 s`）
   以及 Z 常数控制目标电流 `--const-z-ma`（默认 `0.3893` mA，可用 `--skip-const-z` 只测前四态）。
2. 在运行目录门控（`.lab_runtime`）通过后连接设备与 `王湾pump`（`TCPIP0::192.168.124.32::5025::SOCKET` CH1），
   记录并要求 Pump 初始为 ON；经时钟同步与激励准备后依次执行 `A03 phase_response`、
   `A04 local_calibration` 与宽带解调配置（`1e-6 s / 50000 Sa/s`）。
   射频链与正式实验一致：MFLI Signal Output 1 的 MF-MOD 连续 5 kHz 载波，Demod 4 读出；
   Z 控制链与正式实验一致：DG4000 直驱 Z 线圈（20 Vpp 高阻档、外触发无限 burst），不连接也不开关 1200B。
3. 保持 `Demod 4` 在对齐工作点与宽带参数下，依次切换并按独立温控窗口分段采集各态无调制噪声
   （每段均严格受 `Temp_Switch` 门控保护：关温控期间连续采集，恢复后等 `--temp-lag`
   才写盘及进下一段；
   状态间按安全顺序切换并回读确认——先断 Z 脉冲再改 GS200 电流，回读通过后才开射频/泵浦）：
   各态定义见 `FOUR_STATES` / `CONST_Z_STATES`：全开、仅射频、仅控制、关泵浦、GS200 常数 Z 射频开/关。
4. `finally` 中先恢复 `王湾pump` CH1 到原始状态并回读确认，随后执行 `preparation.park(ctx)`
   安全关断与设备断开（GS200 恢复至运行前状态；DG 直驱下 Z 通道归零并关输出）。
5. 对各态独立温控分段逐帧计算 Welch 单边 PSD 后按频率点取中位（中位统计，单帧大瞬态不会
   把整段 PSD 抬起来；`V^2/Hz`，不跨恢复温控间隔拼接波形，不做 √Lorentzian 频响回补）；
   信号相量取「先去 5 kHz 解调镜像、再取中位」的稳健估计，同时保留均值对照。并复用
   `analysis_steps.coarse_figure` / `local_figure` 补画 A03 整周相位响应与 A04 局部标定图；
   另按态间差分输出噪声构成（控制场 / 射频载波 / 泵浦光 / 常数 Z 的扣除量），
   只有 `all_on` 态按本轮 K0 折算成相位噪声。
   输出至 `data/rf_phase_sensitivity/_studies/<MMDD_HHMMSS>_<tag>/results/`，
   同时支持 `--analyze <study_dir>` 对历史单段（4/6 态）与新版分段目录纯离线重算与重绘。
"""
from __future__ import annotations

import argparse
import csv
from dataclasses import dataclass
from datetime import datetime
import json
import math
from pathlib import Path
import sys
import time
from typing import Any

import numpy as np
import yaml

try:
    import hardware_gate as _hg  # noqa: F401
except ImportError:
    _REPO_ROOT = Path(__file__).resolve().parents[2]
    if str(_REPO_ROOT) not in sys.path:
        sys.path.insert(0, str(_REPO_ROOT))

from hardware_gate import require_hardware_access, runtime_root
from signal_generator import DG900Instrument

from lab_workflows.common import data_root, load_safety_limits, validate_safety_limit
from lab_workflows.devices import create_signal_generator
from lab_workflows.experiment_modules.rf_phase_sensitivity import (
    acquisition,
    analysis_steps,
    preparation,
    run_format,
)
from lab_workflows.experiment_modules.rf_phase_sensitivity.models import RfPhaseSensitivityParams
from lab_workflows.experiment_modules.z_chain_common.keys import MAIN_FIELD_KEY
from lab_workflows.instrument_config import load_device_definitions
from lab_workflows.plotting import (
    COLOR_BROWN,
    COLOR_GRAY,
    COLOR_GREEN,
    COLOR_OPTIMAL,
    COLOR_ORANGE,
    COLOR_PURPLE,
    new_figure,
    plot_style_context,
    style_legend,
)
from lab_workflows.steps import DeviceSession, DisconnectTarget, run_safety_shutdown
from lab_workflows.steps.coil_drive_chain import SafetyAbort, sleep
from lab_workflows.steps.run_directory import write_run_config


PUMP_RESOURCE = "TCPIP0::192.168.124.32::5025::SOCKET"
PUMP_DEVICE_ID = "dg9q275000733"
PUMP_CHANNEL = 1
CONST_Z_MA_DEFAULT = 0.3893
MAINS_HARMONICS_HZ = analysis_steps.MAINS_HARMONICS_HZ
SHORT_LABELS = {
    "all_on": "All ON",
    "rf_only": "Y RF only",
    "ctrl_only": "Z ctrl only",
    "pump_off": "Pump OFF",
    "const_z_rf_on": "Const-Z + RF",
    "const_z_rf_off": "Const-Z, RF OFF",
}


@dataclass(frozen=True, slots=True)
class StateSpec:
    state_id: str
    label_zh: str
    label_en: str
    xy_label: str
    pump_on: bool
    rf_on: bool
    z_on: bool
    main_field_mode: str  # "pulse_default" | "const_z"
    color: str
    linestyle: str
    linewidth: float
    alpha: float
    zorder: int


FOUR_STATES: tuple[StateSpec, ...] = (
    StateSpec(
        state_id="all_on",
        label_zh="全开（Pump + Y 射频 + Z 脉冲控制）",
        label_en="All ON (Pump + Y RF + Z ctrl)",
        xy_label="noise_all_on_xy",
        pump_on=True,
        rf_on=True,
        z_on=True,
        main_field_mode="pulse_default",
        color=COLOR_OPTIMAL,
        linestyle="-",
        linewidth=1.35,
        alpha=0.92,
        zorder=5,
    ),
    StateSpec(
        state_id="rf_only",
        label_zh="仅开 Y 射频场（Z 脉冲控制关闭）",
        label_en="Y RF ON, Z ctrl OFF",
        xy_label="noise_rf_only_xy",
        pump_on=True,
        rf_on=True,
        z_on=False,
        main_field_mode="pulse_default",
        color=COLOR_ORANGE,
        linestyle="-",
        linewidth=1.20,
        alpha=0.88,
        zorder=3,
    ),
    StateSpec(
        state_id="ctrl_only",
        label_zh="仅开 Z 脉冲控制（Y 射频关闭）",
        label_en="Z ctrl ON, Y RF OFF",
        xy_label="noise_ctrl_only_xy",
        pump_on=True,
        rf_on=False,
        z_on=True,
        main_field_mode="pulse_default",
        color=COLOR_GREEN,
        linestyle="-",
        linewidth=1.15,
        alpha=0.88,
        zorder=4,
    ),
    StateSpec(
        state_id="pump_off",
        label_zh="关闭泵浦光（192.168.124.32 CH1 OFF）",
        label_en="Pump OFF (Y RF + Z ctrl ON)",
        xy_label="noise_pump_off_xy",
        pump_on=False,
        rf_on=True,
        z_on=True,
        main_field_mode="pulse_default",
        color=COLOR_GRAY,
        linestyle="--",
        linewidth=1.05,
        alpha=0.88,
        zorder=2,
    ),
)

CONST_Z_STATES: tuple[StateSpec, ...] = (
    StateSpec(
        state_id="const_z_rf_on",
        label_zh="GS200 常数 Z（{ma:g} mA，Z 脉冲关）+ Y 射频 ON",
        label_en="Const Z (GS200 {ma:g} mA, Z pulses OFF) + Y RF ON",
        xy_label="noise_const_z_rf_on_xy",
        pump_on=True,
        rf_on=True,
        z_on=False,
        main_field_mode="const_z",
        color=COLOR_PURPLE,
        linestyle="-.",
        linewidth=1.30,
        alpha=0.92,
        zorder=4,
    ),
    StateSpec(
        state_id="const_z_rf_off",
        label_zh="GS200 常数 Z（{ma:g} mA，Z 脉冲关）+ Y 射频 OFF",
        label_en="Const Z (GS200 {ma:g} mA, Z pulses OFF) + Y RF OFF",
        xy_label="noise_const_z_rf_off_xy",
        pump_on=True,
        rf_on=False,
        z_on=False,
        main_field_mode="const_z",
        color=COLOR_BROWN,
        linestyle="--",
        linewidth=1.20,
        alpha=0.90,
        zorder=3,
    ),
)

ALL_STATES: tuple[StateSpec, ...] = (*FOUR_STATES, *CONST_Z_STATES)


def _format_labels(spec: StateSpec, const_z_ma: float | None) -> tuple[str, str]:
    ma = CONST_Z_MA_DEFAULT if const_z_ma is None else float(const_z_ma)
    return spec.label_zh.format(ma=ma), spec.label_en.format(ma=ma)


@dataclass(slots=True)
class StudyDirectory:
    root: Path
    raw: Path
    results: Path
    config_path: Path

    def update_config(self, **updates: Any) -> dict[str, Any]:
        payload = dict(updates)
        write_run_config(self.config_path, payload)
        return payload


class StudyContext:
    """复用 rf_phase_sensitivity 采集原语的轻量研究会话上下文。"""

    def __init__(self, params: RfPhaseSensitivityParams, root: Path, directory: StudyDirectory) -> None:
        self.root = Path(root).resolve()
        self.params, self.mapping = preparation.preflight(params, self.root)
        self.directory = directory
        self.device_session = DeviceSession()
        self.devices: dict[str, Any] = {}
        self.outputs: dict[str, str] = {}
        self.active = False
        self.main_field_state = None
        self.state = run_format.initial_metadata(self.params)
        self.state["study_type"] = "rf_phase_noise_breakdown_6states"
        self.state["study_root"] = str(directory.root)

    def save(self) -> None:
        self.directory.update_config(**self.state)


def _create_study_directory(root: Path, tag: str) -> StudyDirectory:
    if any(ch in tag for ch in '/\\:*?"<>|\x00') or not tag.strip():
        raise ValueError(f"非法研究目录标签：{tag!r}")
    studies_root = data_root(root) / run_format.DATA_TYPE / "_studies"
    studies_root.mkdir(parents=True, exist_ok=True)
    parent_readme = studies_root / "README.md"
    if not parent_readme.exists():
        parent_readme.write_text(
            "# rf_phase_sensitivity 探索研究目录\n\n"
            "本目录存放射频相位灵敏度探索脚本生成的原始 .npz 帧、配置快照与结果图表（不进 git）。\n",
            encoding="utf-8",
        )
    timestamp = datetime.now().strftime("%m%d_%H%M%S")
    stem = f"{timestamp}_{tag}"
    counter = 1
    while True:
        study_root = studies_root / (stem if counter == 1 else f"{stem}_{counter}")
        try:
            study_root.mkdir()
            break
        except FileExistsError:
            counter += 1
    raw = study_root / "raw"
    results = study_root / "results"
    raw.mkdir()
    results.mkdir(exist_ok=True)
    return StudyDirectory(root=study_root, raw=raw, results=results, config_path=study_root / "study_config.yaml")


def _load_params(root: Path, args: argparse.Namespace) -> RfPhaseSensitivityParams:
    defaults_path = root / "params" / "experiments" / f"{run_format.EXPERIMENT_ID}.yaml"
    base = RfPhaseSensitivityParams.from_yaml(defaults_path)
    merged = base.to_external()
    schema_ver = RfPhaseSensitivityParams.schema_version
    local_path = defaults_path.with_name(f"{run_format.EXPERIMENT_ID}.local.yaml")
    if local_path.is_file():
        loaded = yaml.safe_load(local_path.read_text(encoding="utf-8")) or {}
        if isinstance(loaded, dict):
            overlay = loaded.get("parameters", loaded)
            if isinstance(overlay, dict):
                merged.update(overlay)
            if isinstance(loaded.get("schema_version"), int):
                schema_ver = int(loaded["schema_version"])
    if args.vpp is not None:
        merged["Y_RF_VPP"] = float(args.vpp)
    if args.duration is not None:
        merged["NOISE_DURATION_S"] = float(args.duration)
    if args.n_avg is not None:
        merged["NOISE_N_AVG"] = int(args.n_avg)
    if args.temp_lag is not None:
        merged["DYNAMIC_TEMP_SWITCH_ON_LAG_S"] = float(args.temp_lag)
    if args.welch_segment is not None:
        merged["WELCH_SEGMENT_S"] = float(args.welch_segment)
    elif args.duration is not None and float(args.duration) < float(merged.get("WELCH_SEGMENT_S", 4.0)):
        # 段长小于原 Welch 分段时自动把 Welch 窗缩到段长，保证每段仍有 1 个 PSD 窗。
        merged["WELCH_SEGMENT_S"] = float(args.duration)
    params = RfPhaseSensitivityParams.from_external(merged, schema_version=schema_ver)
    errors = params.validate(root)
    if errors:
        raise ValueError("参数校验失败：" + "；".join(errors))
    return params


def _resolve_pump_config(ctx: StudyContext) -> dict[str, Any]:
    mapped = ctx.mapping.get("Pump_modulation")
    if isinstance(mapped, dict) and mapped.get("resource") == PUMP_RESOURCE:
        ch = int(mapped.get("channel", PUMP_CHANNEL))
        if ch != PUMP_CHANNEL:
            raise SafetyAbort(f"Pump_modulation 当前映射在 CH{ch}，与目标 CH{PUMP_CHANNEL} 不一致")
        return {**mapped, "channel": PUMP_CHANNEL, "mapping_key": "Pump_modulation"}

    library = load_device_definitions(ctx.root)
    defn = library.get(PUMP_DEVICE_ID)
    if defn is None:
        raise SafetyAbort(f"设备库缺少 {PUMP_DEVICE_ID}（王湾pump {PUMP_RESOURCE}）")
    if defn.instrument != "signal_generator" or defn.resource != PUMP_RESOURCE:
        raise SafetyAbort(f"{PUMP_DEVICE_ID} 资源或类型与 {PUMP_RESOURCE} 不符：{defn}")
    return {**defn.to_config(), "channel": PUMP_CHANNEL, "mapping_key": "Pump_modulation"}


def _connect_or_reuse_pump(ctx: StudyContext) -> DG900Instrument | Any:
    pump_cfg = _resolve_pump_config(ctx)
    signals = ctx.devices.get("signals")
    if signals is not None:
        for route in signals.routes.values():
            if getattr(route.device, "resource_string", None) == PUMP_RESOURCE:
                if route.actual_channel == PUMP_CHANNEL:
                    raise SafetyAbort(
                        f"{PUMP_RESOURCE} CH{PUMP_CHANNEL} 已在本实验信号路径中占用，拒绝重复控制"
                    )
                return route.device
    device = ctx.device_session.connect(
        "pump",
        f"pump://{PUMP_RESOURCE}",
        lambda: create_signal_generator(pump_cfg, channel=PUMP_CHANNEL, apply_load_policy=False),
    )
    if not isinstance(device, DG900Instrument):
        raise SafetyAbort(f"王湾pump 驱动类型异常：{type(device).__name__}")
    return device


def _set_pump_output(pump_dev: Any, enabled: bool) -> bool:
    last_exc: Exception | None = None
    can_reconnect = callable(getattr(pump_dev, "disconnect", None)) and callable(getattr(pump_dev, "connect", None))
    for attempt in range(3):
        if attempt > 0:
            print(f"[警告] 王湾pump CH{PUMP_CHANNEL} VISA 超时/异常，断开重连重试（{attempt}/2）：{last_exc}", flush=True)
            try:
                pump_dev.disconnect()
            except Exception:
                pass
            time.sleep(0.3)
        try:
            if attempt > 0:
                pump_dev.connect()
            pump_dev.set_output(bool(enabled), channel=PUMP_CHANNEL)
            pump_dev.wait_for_operation_complete()
            pump_dev.raise_for_errors()
            actual = bool(pump_dev.get_output(channel=PUMP_CHANNEL))
            if actual is not bool(enabled):
                raise SafetyAbort(
                    f"王湾pump ({PUMP_RESOURCE}) CH{PUMP_CHANNEL} 回读为 {'ON' if actual else 'OFF'}，"
                    f"与目标 {'ON' if enabled else 'OFF'} 不符"
                )
            return actual
        except Exception as exc:
            last_exc = exc
            if attempt == 2 or not can_reconnect:
                raise
    raise AssertionError("unreachable")


def _set_main_field_ma(ctx: StudyContext, target_ma: float) -> dict[str, Any]:
    """只改 GS200 输出电流并回读；不改写 ctx.main_field_state，收尾仍恢复运行前原状态。"""
    limits = load_safety_limits(ctx.root)
    target_ma = float(target_ma)
    validate_safety_limit(MAIN_FIELD_KEY, target_ma, limits)
    gs200 = ctx.devices["gs200"]
    target_a = target_ma / 1000.0
    cur_a = float(gs200.get_current())
    on_now = bool(gs200.get_output())
    if target_ma == 0.0:
        if on_now:
            gs200.set_output(False)
        if gs200.get_output():
            raise SafetyAbort("GS200 主磁场未回读为 OFF")
        return dict(output_on=False, current_ma=0.0)
    if not (on_now and abs(cur_a - target_a) <= 1e-6):
        limit_a = float(limits[MAIN_FIELD_KEY]["max"]) / 1000.0
        gs200.set_output(False)
        gs200.set_source_function("CURRent")
        if float(gs200.get_current_limit()) < abs(target_a):
            gs200.set_current_limit(limit_a)
        if float(gs200.get_current_range()) < abs(target_a):
            gs200.set_current_range(max(0.01, abs(target_a)))
        gs200.set_current(target_a)
        gs200.set_output(True)
    actual_a = float(gs200.get_current())
    actual_on = bool(gs200.get_output())
    if not actual_on or abs(actual_a - target_a) > max(1e-6, abs(target_a) * 0.01):
        raise SafetyAbort(
            f"GS200 主磁场回读不符：设定 {target_ma:g} mA，回读 {actual_a * 1000.0:g} mA（output={actual_on}）"
        )
    return dict(output_on=actual_on, current_ma=float(actual_a * 1000.0))


def _set_z_control(ctx: StudyContext, enabled: bool) -> dict[str, Any]:
    """按需开/关 DG4000 直驱的 Z 脉冲控制场，并回读输出与波形配置。

    1200B 已物理旁路，没有功放可开关：DG 输出 OFF 即切断 Z 线圈电流。开输出前复核
    Z 通道仍停在外触发无限 burst 的任意波上，避免把误配置的 DC/正弦送上线圈。
    """
    source, channel = preparation._route(ctx, "z")
    actual = bool(preparation.dg_output(source, channel))
    if actual is not enabled:
        source.set_output(bool(enabled), channel=channel)
        source.wait_for_operation_complete()
        source.raise_for_errors()
        actual = bool(preparation.dg_output(source, channel))
    if actual is not enabled:
        raise SafetyAbort(f"Z 控制场输出未回读为 {'ON' if enabled else 'OFF'}（DG 直驱）")
    record = dict(
        output_on=actual,
        channel=int(channel),
        drive_mode="dg_direct",
        pulse_vpp=float(ctx.params.z_pulse_vpp),
        pulse_width_us=float(ctx.params.z_pulse_width_us),
        estimated_peak_current_ma=float(ctx.params.estimated_peak_current_ma),
        source_impedance_ohm=float(ctx.params.z_drive_source_impedance_ohm),
    )
    if enabled:
        shape = source.get_shape(channel=channel).strip().upper()
        burst = bool(source.get_burst_state(channel=channel))
        trigger = source.get_burst_trigger_source(channel=channel).strip().upper()
        if (shape not in {"USER", "ARB", "ARBITRARY", "CUSTOM"} or not burst
                or trigger not in {"EXT", "EXTERNAL"}):
            raise SafetyAbort(f"Z 通道未停在任意波 + 外触发 burst：shape={shape}, burst={burst}, trigger={trigger}")
        record.update(shape=shape, burst=burst, trigger=trigger)
    return record


def _set_rf_output(carrier: Any, enabled: bool) -> dict[str, Any]:
    """只切 MFLI Signal Output 1 的 on，保留 MF-MOD 载波相位/幅值与 Demod 4 相位。"""
    mfli = carrier.device
    dev = mfli.device_id
    now = bool(int(mfli.get_int(f"/{dev}/sigouts/0/on")))
    if now is not enabled:
        mfli.set_int(f"/{dev}/sigouts/0/on", 1 if enabled else 0)
        mfli.sync()
    got = carrier._verify(output=bool(enabled), sidebands=False)
    return dict(
        output_on=bool(got["output"]),
        command_deg=float(got["command_deg"]),
        carrier_osc=int(got["carrier_osc"]),
        carrier_hz=float(got["carrier_hz"]),
        carrier_vpk=float(got["carrier_vpk"]),
        output_range_v=float(got["range_v"]),
    )


def _apply_noise_state(
    ctx: StudyContext,
    pump_dev: Any,
    carrier: Any,
    spec: StateSpec,
    *,
    const_z_ma: float,
    settle_s: float,
) -> dict[str, Any]:
    # 1) 目标态关闭控制场时先断 Z 脉冲：DG 直驱无放大器，关输出即断线圈电流。
    if not spec.z_on:
        _set_z_control(ctx, False)

    # 2) 按状态设定 GS200 主磁场电流（不改写 ctx.main_field_state，收尾仍恢复运行前原状态）。
    target_ma = float(const_z_ma) if spec.main_field_mode == "const_z" else float(ctx.params.main_field_current_ma)
    gs200_readback = _set_main_field_ma(ctx, target_ma)

    # 3) 目标态开启控制场时，确认波形/触发配置仍在后再开 DG 输出并回读。
    z_readback = _set_z_control(ctx, True) if spec.z_on else _set_z_control(ctx, False)

    # 4) MFLI Y 射频：只切 Out1 开关，完整保留 carrier/phaseshift 与 Demod 4 相位。
    rf_readback = _set_rf_output(carrier, spec.rf_on)

    # 5) 王湾pump (192.168.124.32 CH1)
    pump_now = bool(pump_dev.get_output(channel=PUMP_CHANNEL))
    if pump_now != spec.pump_on:
        _set_pump_output(pump_dev, spec.pump_on)
    pump_verified = bool(pump_dev.get_output(channel=PUMP_CHANNEL))
    if pump_verified is not spec.pump_on:
        raise SafetyAbort(f"{spec.state_id} Pump 状态回读不符：expected={spec.pump_on}, actual={pump_verified}")

    if settle_s > 0:
        sleep(settle_s)

    # 再核对所有通道都处于目标稳态后才进 Temp_Switch 采集窗口。
    z_verified = _set_z_control(ctx, spec.z_on)
    gs200_verified = _set_main_field_ma(ctx, target_ma)
    rf_verified = _set_rf_output(carrier, spec.rf_on)
    pump_verified = bool(pump_dev.get_output(channel=PUMP_CHANNEL))
    if z_verified["output_on"] is not spec.z_on:
        raise SafetyAbort(f"{spec.state_id} 采集前 Z 控制状态回读不符：expected={spec.z_on}")
    if rf_verified["output_on"] is not spec.rf_on:
        raise SafetyAbort(f"{spec.state_id} 采集前 Y 射频状态回读不符：expected={spec.rf_on}")
    if pump_verified is not spec.pump_on:
        raise SafetyAbort(f"{spec.state_id} 采集前 Pump 状态回读不符：expected={spec.pump_on}")
    return dict(
        z_control_on=bool(z_verified["output_on"]),
        z_drive_mode="dg_direct",
        z_pulse_vpp=float(ctx.params.z_pulse_vpp),
        z_estimated_peak_current_ma=float(ctx.params.estimated_peak_current_ma),
        rf_output_on=bool(rf_verified["output_on"]),
        carrier_command_deg=float(rf_verified["command_deg"]),
        carrier_vpk=float(rf_verified["carrier_vpk"]),
        pump_output_on=pump_verified,
        gs200_output_on=bool(gs200_verified["output_on"]),
        gs200_current_ma=float(gs200_verified["current_ma"]),
        gs200_target_ma=float(target_ma),
        readbacks=dict(z=z_readback, rf=rf_readback, gs200=gs200_readback),
    )

def _trapz(values: np.ndarray, grid: np.ndarray) -> float:
    trapz = getattr(np, "trapezoid", None) or np.trapz
    return float(trapz(values, grid)) if grid.size >= 2 else 0.0


def _band_metrics(freq: np.ndarray, psd: np.ndarray, f_lo: float, f_hi: float) -> dict[str, Any]:
    mask = (freq >= f_lo) & (freq <= f_hi)
    if not mask.any():
        return dict(bins=0, median_v2_per_hz=None, mean_v2_per_hz=None, rms_v=None)
    f_sub = freq[mask]
    p_sub = psd[mask]
    integrated = _trapz(p_sub, f_sub) if f_sub.size >= 2 else float(p_sub[0] * (f_sub[0] if f_sub.size == 1 else 0.0))
    return dict(
        bins=int(f_sub.size),
        median_v2_per_hz=float(np.median(p_sub)),
        mean_v2_per_hz=float(np.mean(p_sub)),
        rms_v=float(math.sqrt(max(0.0, integrated))),
    )


def _phase_band_metrics(freq: np.ndarray, psd: np.ndarray, k0_v_per_rad: float | None,
                        f_lo: float, f_hi: float) -> dict[str, Any]:
    """把工作点的探测器 PSD 折算成相位 ASD；K0 无效时如实返回空项。"""
    mask = (freq >= f_lo) & (freq <= f_hi)
    if (not mask.any() or not isinstance(k0_v_per_rad, (int, float))
            or not math.isfinite(k0_v_per_rad) or abs(k0_v_per_rad) <= 0):
        return dict(bins=0, median_urad_per_sqrt_hz=None, rms_mrad=None)
    f_sub = freq[mask]
    p_sub = np.clip(psd[mask], 0.0, None)
    asd = np.sqrt(p_sub) / abs(float(k0_v_per_rad))
    variance = _trapz(p_sub, f_sub) / float(k0_v_per_rad) ** 2
    return dict(
        bins=int(f_sub.size),
        median_urad_per_sqrt_hz=float(np.median(asd) * 1e6),
        rms_mrad=float(math.sqrt(max(0.0, variance)) * 1e3),
    )


def _smooth(values, window_samples: int):
    """居中移动平均；窗长取 5 kHz 解调镜像周期的整数倍时会把该镜像压掉。"""
    v = np.asarray(values, float)
    n = int(window_samples)
    if n <= 1 or n >= v.size:
        return v
    cumulative = np.cumsum(np.concatenate(([0.0], v)))
    return (cumulative[n:] - cumulative[:-n]) / n


def _spur_window(rate_sa_s: float, carrier_hz: float = 5000.0, cycles: int = 7) -> int:
    """去 5 kHz 解调镜像的移动平均窗：正好覆盖整数个镜像周期（53571.4 Sa/s 时为 75 点）。"""
    return max(1, int(round(cycles * float(rate_sa_s) / float(carrier_hz))))


def _frame_signal_estimates(frames):
    """每帧的中位信号相量与均值相量。

    宽带 Demod 4 输出含约 0.8 V、5 kHz 的解调镜像（输入直流偏置经解调混频）。
    原始样本分布是反正弦形，直接取中位数会被镜像的相位覆盖偏差带偏（实测 +13.7 mV，
    而真值约 +0.2 mV）；先用覆盖整数个镜像周期的移动平均把镜像压掉，再取中位才是
    稳健信号估计。均值相量保留作对照。
    """
    median_phasors, mean_phasors = [], []
    for _time_s, x, y, rate in frames:
        window = _spur_window(rate)
        med_phasors_x = _smooth(x, window)
        med_phasors_y = _smooth(y, window)
        median_phasors.append(complex(float(np.median(med_phasors_x)), float(np.median(med_phasors_y))))
        mean_phasors.append(complex(float(np.mean(x)), float(np.mean(y))))
    return np.asarray(median_phasors, dtype=complex), np.asarray(mean_phasors, dtype=complex)


def _median_phasor(phasors) -> complex:
    return complex(float(np.median(phasors.real)), float(np.median(phasors.imag)))


def _median_spectrum(frames, segment_s: float):
    """逐帧算 Welch PSD 后按频率点取中位；单帧大瞬态不会把整段 PSD 抬起来。"""
    frequency = None
    stacked = []
    first_details: dict[str, Any] = {}
    for frame in frames:
        freq, psd, details = analysis_steps.welch_segmented([frame], segment_s)
        if frequency is None:
            frequency, first_details = freq, details
        elif freq.shape != frequency.shape or not np.allclose(freq, frequency, rtol=1e-9, atol=1e-9):
            raise ValueError("各噪声帧的 Welch 频率网格不一致")
        stacked.append(np.asarray(psd, float))
    combined = dict(first_details, aggregation="median_across_frames", frames=len(stacked))
    return frequency, np.median(np.vstack(stacked), axis=0), combined


def _resolve_state_frame_labels(
    study_dir: Path,
    spec: StateSpec,
    state_rec: dict[str, Any],
) -> list[str]:
    """解析某状态的全部噪声原始帧（兼容新版分段 xy_labels 与历史单帧 xy_label）。"""
    recorded_labels = state_rec.get("xy_labels")
    if isinstance(recorded_labels, list) and recorded_labels:
        existing = [str(lbl) for lbl in recorded_labels if run_format.frame_path(study_dir, str(lbl)).is_file()]
        if existing:
            return existing
    single = state_rec.get("xy_label")
    if isinstance(single, str) and single.strip() and run_format.frame_path(study_dir, single.strip()).is_file():
        return [single.strip()]
    prefix = spec.xy_label.removesuffix("_xy")
    seg_files = sorted((study_dir / "raw").glob(f"{prefix}_seg_*_xy.npz"))
    if seg_files:
        return [path.stem for path in seg_files]
    if run_format.frame_path(study_dir, spec.xy_label).is_file():
        return [spec.xy_label]
    return []


def _noise_config(config: dict[str, Any]) -> dict[str, Any]:
    """读取本轮噪声分段配置；兼容历史 four_state_noise 键与更新后的 noise_breakdown 键。"""
    for key in ("noise_breakdown", "six_state_noise", "four_state_noise"):
        block = config.get(key)
        if isinstance(block, dict):
            return block
    return {}


def _selected_specs_from_config(study_dir: Path, config: dict[str, Any]) -> tuple[StateSpec, ...]:
    by_id = {spec.state_id: spec for spec in ALL_STATES}
    noise_cfg = _noise_config(config)
    state_records = noise_cfg.get("states") or {}
    order = noise_cfg.get("order") or [spec.state_id for spec in ALL_STATES]
    selected: list[StateSpec] = []
    for state_id in order:
        spec = by_id.get(state_id)
        if spec is not None and _resolve_state_frame_labels(study_dir, spec, state_records.get(state_id) or {}):
            selected.append(spec)
    if not selected:
        selected = [spec for spec in ALL_STATES
                    if _resolve_state_frame_labels(study_dir, spec, state_records.get(spec.state_id) or {})]
    if not selected:
        raise FileNotFoundError(f"{study_dir / 'raw'} 下未找到任何可分析的噪声帧")
    return tuple(selected)


def _noise_budget(spectra: dict[str, dict[str, Any]], ref_id: str) -> dict[str, Any]:
    """按态间差分拆噪声构成：参考态减对照态即该源在参考态 PSD 中的扣除量。"""
    ref = spectra[ref_id]
    freq = ref["freq"]
    band_defs = {"1_250_hz": (1.0, 250.0), "3_203_hz": (3.0, 203.0), "3_50_hz": (3.0, 50.0)}
    bands: dict[str, Any] = {}
    for name, (f_lo, f_hi) in band_defs.items():
        mask = (freq >= f_lo) & (freq <= f_hi)
        if not mask.any():
            continue
        base = float(np.median(ref["psd"][mask]))
        states: dict[str, Any] = {}
        for state_id, item in spectra.items():
            if state_id == ref_id:
                continue
            med = float(np.median(item["psd"][mask]))
            states[state_id] = dict(
                median_v2_per_hz=med,
                ratio_vs_reference=(med / base) if base > 0 else None,
                reference_minus_state_v2_per_hz=base - med,
                removed_fraction_of_reference=((base - med) / base) if base > 0 else None,
            )
        bands[name] = dict(bins=int(mask.sum()), reference_state=ref_id,
                           reference_median_v2_per_hz=base, states=states)

    contributions: dict[str, Any] = {}
    for name, (high_id, low_id) in (
        ("control_field", (ref_id, "rf_only")),
        ("rf_carrier", (ref_id, "ctrl_only")),
        ("pump_light", (ref_id, "pump_off")),
        ("const_z_rf", ("const_z_rf_on", "const_z_rf_off")),
    ):
        if high_id not in spectra or low_id not in spectra:
            continue
        high = spectra[high_id]
        diff = high["psd"] - spectra[low_id]["psd"]
        item: dict[str, Any] = dict(high_state=high_id, low_state=low_id)
        for name_band, (f_lo, f_hi) in band_defs.items():
            mask = (freq >= f_lo) & (freq <= f_hi)
            if not mask.any():
                continue
            h = high["psd"][mask]
            d = diff[mask]
            frac = np.divide(d, h, out=np.full(d.shape, np.nan), where=h > 0)
            item[name_band] = dict(
                bins=int(mask.sum()),
                median_difference_v2_per_hz=float(np.median(d)),
                median_fraction=(None if np.all(np.isnan(frac)) else float(np.nanmedian(frac))),
                positive_bin_fraction=float(np.mean(d > 0)),
                integrated_difference_rms_v=float(math.sqrt(max(0.0, _trapz(np.clip(d, 0.0, None), freq[mask])))),
            )
        contributions[name] = item
    return dict(reference_state=ref_id, bands=bands, contributions=contributions)


def analyze_study(study_dir: Path, *, welch_segment_s: float | None = None) -> dict[str, Any]:
    study_dir = Path(study_dir).resolve()
    cfg_path = study_dir / "study_config.yaml"
    if not cfg_path.is_file():
        raise FileNotFoundError(f"找不到研究配置：{cfg_path}")
    config = run_format.read_config(cfg_path)
    params_dict = config.get("parameters") or {}
    segment_s = float(welch_segment_s if welch_segment_s is not None else params_dict.get("WELCH_SEGMENT_S", 4.0))

    cal = config.get("calibration") or {}
    dyn = config.get("dynamic_lockin") or {}
    phase_resp = config.get("phase_response") or {}
    noise_cfg = _noise_config(config)
    state_records = noise_cfg.get("states") or {}
    const_z_ma = noise_cfg.get("const_z_ma", CONST_Z_MA_DEFAULT)
    pulse_z_ma = float(params_dict.get("MAIN_FIELD_CURRENT_MA", -0.028))
    active_specs = _selected_specs_from_config(study_dir, config)
    k0_raw = cal.get("k0_v_per_rad")
    k0_valid = isinstance(k0_raw, (int, float)) and math.isfinite(float(k0_raw)) and abs(float(k0_raw)) > 0
    k0 = float(k0_raw) if k0_valid else None

    spectra: dict[str, dict[str, Any]] = {}
    ref_freq: np.ndarray | None = None
    for spec in active_specs:
        state_rec = state_records.get(spec.state_id) or {}
        frame_labels = _resolve_state_frame_labels(study_dir, spec, state_rec)
        y_frames = []
        complex_frames = []
        first_meta: dict[str, Any] = {}
        x_means, y_means = [], []
        for idx, label in enumerate(frame_labels):
            meta, arr = run_format.read_frame(study_dir, label, "xy")
            if idx == 0:
                first_meta = meta
            time_s = np.asarray(arr["time_s"], float)
            x_v = np.asarray(arr["x_v"], float)
            y_v = np.asarray(arr["y_v"], float)
            rate = float(meta["rate_sa_s"])
            y_frames.append((time_s, y_v, rate))
            complex_frames.append((time_s, x_v, y_v, rate))
            x_means.append(float(np.mean(x_v)))
            y_means.append(float(np.mean(y_v)))
        median_phasors, mean_phasors = _frame_signal_estimates(complex_frames)
        median_signal = _median_phasor(median_phasors)
        mean_signal = _median_phasor(mean_phasors)
        freq, psd, details = _median_spectrum(y_frames, segment_s)
        details["unit"] = "V^2/Hz"
        if ref_freq is None:
            ref_freq = freq
        elif freq.shape != ref_freq.shape or not np.allclose(freq, ref_freq, rtol=1e-9, atol=1e-9):
            raise ValueError(f"{spec.state_id} 频点网格与 {active_specs[0].state_id} 不一致")
        label_zh, label_en = _format_labels(spec, const_z_ma)
        label_zh = str(state_rec.get("label_zh") or label_zh)
        label_en = str(state_rec.get("label_en") or label_en)
        default_ma = float(const_z_ma) if spec.main_field_mode == "const_z" else pulse_z_ma
        main_field_ma = state_rec.get("main_field_ma", first_meta.get("main_field_ma", default_ma))
        mains = {}
        for hz in MAINS_HARMONICS_HZ:
            if hz <= freq[-1]:
                idx = int(np.argmin(np.abs(freq - hz)))
                mains[f"{int(hz)}Hz"] = dict(bin_hz=float(freq[idx]), psd_v2_per_hz=float(psd[idx]))
        phase_noise = None
        if spec.state_id == "all_on" and k0 is not None:
            phase_noise = dict(
                k0_v_per_rad=k0,
                reference_note="仅 all_on 态用本轮局部 K0 折算；其余态没有同一工作点的原子斜率，故作原始 PSD 对照。",
                band_1_250=_phase_band_metrics(freq, psd, k0, 1.0, 250.0),
                band_3_203=_phase_band_metrics(freq, psd, k0, 3.0, 203.0),
                band_3_50=_phase_band_metrics(freq, psd, k0, 3.0, 50.0),
                # 全频段积分含 5 kHz 载波泄漏及其谐波（已知寄生项，不属于原子相位噪声），
                # 因此只在 100–203 Hz 这个纯底噪带上再给一个对照，不给全频段相位 RMS。
                band_100_203=_phase_band_metrics(freq, psd, k0, 100.0, 203.0),
            )
        spectra[spec.state_id] = dict(
            spec=spec,
            label_zh=label_zh,
            label_en=label_en,
            xy_labels=frame_labels,
            main_field_ma=float(main_field_ma),
            freq=freq,
            psd=psd,
            welch=details,
            mean_x_v=float(state_rec.get("mean_x_v", float(np.mean(x_means)))),
            mean_y_v=float(state_rec.get("mean_y_v", float(np.mean(y_means)))),
            median_signal_mv=float(abs(median_signal) * 1e3),
            median_signal_angle_deg=float(math.degrees(math.atan2(median_signal.imag, median_signal.real))),
            mean_signal_mv=float(abs(mean_signal) * 1e3),
            mean_signal_angle_deg=float(math.degrees(math.atan2(mean_signal.imag, mean_signal.real))),
            band_1_250=_band_metrics(freq, psd, 1.0, 250.0),
            band_3_203=_band_metrics(freq, psd, 3.0, 203.0),
            band_3_50=_band_metrics(freq, psd, 3.0, 50.0),
            band_250_5k=_band_metrics(freq, psd, 250.0, 5000.0),
            band_full=_band_metrics(freq, psd, float(freq[0]), float(freq[-1])),
            mains_peaks=mains,
            phase_noise=phase_noise,
        )

    assert ref_freq is not None
    results_dir = study_dir / "results"
    results_dir.mkdir(parents=True, exist_ok=True)
    is_legacy_four = len(active_specs) == 4 and {s.state_id for s in active_specs} == {s.state_id for s in FOUR_STATES}
    prefix = "noise_4states" if is_legacy_four else "noise_breakdown"
    csv_path = results_dir / f"{prefix}_psd.csv"
    phase_column = "phase_asd_all_on_urad_per_sqrt_hz" if k0 is not None and "all_on" in spectra else None
    header = ["frequency_hz", *[f"psd_{spec.state_id}_v2_per_hz" for spec in active_specs]]
    if phase_column:
        header.append(phase_column)
    with csv_path.open("w", encoding="utf-8", newline="") as fh:
        writer = csv.writer(fh)
        writer.writerow(header)
        for i, f_val in enumerate(ref_freq):
            row = [f"{float(f_val):.10g}", *[f"{float(spectra[s.state_id]['psd'][i]):.10e}" for s in active_specs]]
            if phase_column:
                row.append(f"{float(np.sqrt(max(spectra['all_on']['psd'][i], 0.0)) / abs(k0) * 1e6):.10e}")
            writer.writerow(row)

    ref_id = "all_on" if "all_on" in spectra else active_specs[0].state_id
    base_med_1_250 = spectra[ref_id]["band_1_250"]["median_v2_per_hz"]
    base_med_3_203 = spectra[ref_id]["band_3_203"]["median_v2_per_hz"]
    base_med_3_50 = spectra[ref_id]["band_3_50"]["median_v2_per_hz"]
    budget = _noise_budget(spectra, ref_id)
    z_drive_cfg = noise_cfg.get("z_drive") if isinstance(noise_cfg.get("z_drive"), dict) else {}
    legacy_z_chain = not bool(z_drive_cfg)
    z_drive_mode = str(z_drive_cfg.get("mode") or ("legacy_1200b" if legacy_z_chain else "dg_direct"))
    z_drive_note = ("DG4000 direct drive, 1200B bypassed" if z_drive_mode == "dg_direct"
                    else "历史 1200B 功放链（按旧配置快照读取，不是本轮新链路）")

    summary: dict[str, Any] = dict(
        study_dir=str(study_dir),
        state_count=len(active_specs),
        reference_state=ref_id,
        psd_unit="V^2/Hz",
        lorentzian_backfill=False,
        psd_aggregation="median_across_frames",
        signal_aggregation="median_after_5kHz_image_removal",
        welch_segment_s=segment_s,
        z_drive=dict(
            mode=z_drive_mode,
            legacy_config=legacy_z_chain,
            pulse_vpp=(z_drive_cfg.get("pulse_vpp") if z_drive_cfg else params_dict.get("Z_PULSE_VPP")),
            pulse_width_us=(z_drive_cfg.get("pulse_width_us") if z_drive_cfg
                            else params_dict.get("Z_PULSE_WIDTH_US")),
            estimated_peak_current_ma=(z_drive_cfg.get("estimated_peak_current_ma") if z_drive_cfg
                                       else params_dict.get("Z_PEAK_CURRENT_MA")),
            driver=z_drive_note,
        ),
        calibration=dict(
            coarse_work_point_deg=phase_resp.get("burst_command_deg"),
            lockin_phase_deg=cal.get("lockin_phase_deg"),
            refined_carrier_center_deg=cal.get("carrier_center_deg"),
            k0_v_per_rad=k0,
            slope_x_v_per_rad=cal.get("slope_x_v_per_rad"),
        ),
        dynamic_lockin=dict(
            rate_sa_s=dyn.get("actual_rate_Sa_s"),
            time_constant_s=dyn.get("time_constant_s"),
            order=dyn.get("order"),
            signal_range_v=dyn.get("signal_range_v"),
        ),
        noise_budget=budget,
        states={},
    )
    for spec in active_specs:
        item = spectra[spec.state_id]
        med1 = item["band_1_250"]["median_v2_per_hz"]
        med3 = item["band_3_203"]["median_v2_per_hz"]
        med3_50 = item["band_3_50"]["median_v2_per_hz"]
        summary["states"][spec.state_id] = dict(
            label_zh=item["label_zh"],
            label_en=item["label_en"],
            xy_label=spec.xy_label,
            pump_on=spec.pump_on,
            rf_on=spec.rf_on,
            z_control_on=spec.z_on,
            z_drive_mode="dg_direct",
            main_field_mode=spec.main_field_mode,
            main_field_ma=item["main_field_ma"],
            mean_x_v=item["mean_x_v"],
            mean_y_v=item["mean_y_v"],
            median_signal_mv=item["median_signal_mv"],
            median_signal_angle_deg=item["median_signal_angle_deg"],
            mean_signal_mv=item["mean_signal_mv"],
            mean_signal_angle_deg=item["mean_signal_angle_deg"],
            welch=item["welch"],
            band_1_250hz=item["band_1_250"],
            band_3_203hz=item["band_3_203"],
            band_3_50hz=item["band_3_50"],
            band_250_5000hz=item["band_250_5k"],
            band_full=item["band_full"],
            mains_peaks=item["mains_peaks"],
            phase_noise=item["phase_noise"],
            ratio_vs_all_on_median_1_250hz=(med1 / base_med_1_250) if (med1 is not None and base_med_1_250) else None,
            ratio_vs_all_on_median_3_203hz=(med3 / base_med_3_203) if (med3 is not None and base_med_3_203) else None,
            ratio_vs_all_on_median_3_50hz=(med3_50 / base_med_3_50) if (med3_50 is not None and base_med_3_50) else None,
        )

    summary_path = results_dir / f"{prefix}_summary.json"
    summary_path.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")

    # 复用相位灵敏度实验的 A03/A04 绘图逻辑，补出工作点对齐的两张图。
    coarse_data = analysis_steps.coarse_plot_data(study_dir, config)
    local_data = analysis_steps.local_plot_data(study_dir, config, cal)
    a03_png = results_dir / "a03_phase_response.png"
    a04_png = results_dir / "a04_local_calibration.png"
    with plot_style_context("paper"):
        analysis_steps.coarse_figure(coarse_data).savefig(a03_png, dpi=240)
        analysis_steps.local_figure(local_data).savefig(a04_png, dpi=240)

    png_path = results_dir / f"{prefix}_psd.png"
    with plot_style_context("paper"):
        fig, (ax_bb, ax_wide) = new_figure(figsize=(7.8, 6.2), nrows=2, ncols=1, constrained_layout=True)
        for ax, f_max in ((ax_bb, 300.0), (ax_wide, float(ref_freq[-1]))):
            mask = ref_freq <= f_max
            f_plot = ref_freq[mask]
            for spec in active_specs:
                item = spectra[spec.state_id]
                p_plot = item["psd"][mask]
                pos = p_plot > 0
                if not pos.any():
                    continue
                med3 = item["band_3_203"]["median_v2_per_hz"]
                lbl = (f"{SHORT_LABELS.get(spec.state_id, spec.state_id)} "
                       f"(3-203 Hz med: {med3:.2e} V^2/Hz)" if med3 is not None else SHORT_LABELS.get(spec.state_id, spec.state_id))
                ax.loglog(
                    f_plot[pos], p_plot[pos], color=spec.color, ls=spec.linestyle, lw=spec.linewidth,
                    alpha=spec.alpha, zorder=spec.zorder, label=lbl if ax is ax_bb else None,
                )
            ax.grid(True, which="both", alpha=0.22)
            ax.set_ylabel("Demod 4 Y PSD (V$^2$/Hz)")

        ax_bb.set(
            xlim=(1.0, 300.0),
            xlabel="Frequency (Hz)",
            title="Baseband noise by source state (1-300 Hz, detector PSD)",
        )
        for mains in (50.0, 100.0, 150.0, 200.0, 250.0):
            ax_bb.axvline(mains, color="#BBBBBB", ls=":", lw=0.7, zorder=1)
        style_legend(ax_bb, loc="upper right", fontsize=6.4, framealpha=0.92)

        ax_wide.set(
            xlim=(1.0, float(ref_freq[-1])),
            xlabel="Frequency (Hz)",
            title="Full Demod 4 bandwidth PSD (1 Hz to Nyquist)",
        )
        k0_val = summary["calibration"]["k0_v_per_rad"]
        wp_deg = summary["calibration"]["refined_carrier_center_deg"]
        df_hz = spectra[ref_id]["welch"]["resolution_hz"]
        rate_hz = summary["dynamic_lockin"]["rate_sa_s"]
        tc_s = summary["dynamic_lockin"]["time_constant_s"]
        k0_txt = f"K0={k0_val:.4g} V/rad" if isinstance(k0_val, (int, float)) else "K0=N/A"
        wp_txt = f"phi={wp_deg:.2f} deg" if isinstance(wp_deg, (int, float)) else "phi=N/A"
        rate_txt = f"{rate_hz:g}" if isinstance(rate_hz, (int, float)) else "N/A"
        tc_txt = f"{tc_s:g}" if isinstance(tc_s, (int, float)) else "N/A"
        acq_segs = spectra[ref_id]["welch"].get("acquisition_segments", 1)
        seg_dur = spectra[ref_id]["welch"].get("segment_duration_s", spectra[ref_id]["welch"].get("duration_s"))
        seg_txt = f", {acq_segs}x{seg_dur:.2g}s" if isinstance(seg_dur, (int, float)) and acq_segs > 1 else ""
        all_on_phase = summary["states"].get("all_on", {}).get("phase_noise") or {}
        phi3 = (all_on_phase.get("band_3_203") or {}).get("median_urad_per_sqrt_hz")
        phi_txt = f" | all-ON phase ASD 3-203 Hz {phi3:.3g} urad/rtHz" if isinstance(phi3, (int, float)) else ""
        fig.suptitle(
            f"{study_dir.name}: {len(active_specs)}-State Demod 4 Y Noise PSD (V^2/Hz)\n"
            f"{k0_txt}, {wp_txt} | Demod4 tc={tc_txt} s, fs={rate_txt} Sa/s, df={df_hz:.2g} Hz{seg_txt}{phi_txt}",
            fontsize=8.8,
        )
        fig.savefig(png_path, dpi=240)

    budget_png = results_dir / f"{prefix}_budget.png"
    with plot_style_context("paper"):
        fig, (ax_med, ax_rms, ax_frac) = new_figure(figsize=(7.8, 7.4), nrows=3, ncols=1, constrained_layout=True)
        ids = [spec.state_id for spec in active_specs]
        labels = [SHORT_LABELS.get(state_id, state_id) for state_id in ids]
        color_by_id = {spec.state_id: spec.color for spec in active_specs}
        colors = [color_by_id[state_id] for state_id in ids]
        positions = np.arange(len(ids))
        med = [spectra[state_id]["band_3_203"]["median_v2_per_hz"] or np.nan for state_id in ids]
        rms_mv = [(spectra[state_id]["band_3_203"]["rms_v"] or np.nan) * 1e3 for state_id in ids]
        ax_med.bar(positions, med, color=colors, alpha=0.85)
        ax_med.set_yscale("log")
        ax_med.set(xticks=positions, xticklabels=labels, ylabel="Median PSD 3-203 Hz (V$^2$/Hz)",
                   title="Detector Y noise by state")
        ax_med.grid(True, axis="y", which="both", alpha=0.22)
        ax_rms.bar(positions, rms_mv, color=colors, alpha=0.85)
        ax_rms.set(xticks=positions, xticklabels=labels, ylabel="Integrated RMS 3-203 Hz (mV)",
                   title="Band-integrated detector noise")
        ax_rms.grid(True, axis="y", alpha=0.22)
        contributions = budget["contributions"]
        names = [("control_field", "Z control field"), ("rf_carrier", "Y RF carrier"),
                 ("pump_light", "Pump light"), ("const_z_rf", "Y RF at const Z")]
        frac_vals, frac_labels, frac_colors = [], [], []
        palette = [COLOR_OPTIMAL, COLOR_ORANGE, COLOR_GRAY, COLOR_PURPLE]
        for index, (key, label) in enumerate(names):
            entry = (contributions.get(key) or {}).get("3_203_hz")
            if not entry:
                continue
            frac_vals.append(entry["median_fraction"])
            frac_labels.append(label)
            frac_colors.append(palette[index % len(palette)])
        frac_positions = np.arange(len(frac_vals))
        ax_frac.bar(frac_positions, frac_vals, color=frac_colors, alpha=0.85)
        ax_frac.axhline(0.0, color="#666666", lw=0.8)
        ax_frac.set(xticks=frac_positions, xticklabels=frac_labels,
                    ylabel="Median (all-ON - comparison) / all-ON",
                    title="Fractional PSD reduction when each source is removed (3-203 Hz, not additive)")
        ax_frac.grid(True, axis="y", alpha=0.22)
        fig.suptitle(
            f"{study_dir.name}: 6-state noise budget | reference = {ref_id} | "
            f"all-ON 3-203 Hz med {spectra[ref_id]['band_3_203']['median_v2_per_hz']:.3e} V^2/Hz",
            fontsize=8.8,
        )
        fig.savefig(budget_png, dpi=240)

    _write_study_readme(study_dir, summary, csv_path=csv_path, summary_path=summary_path,
                        png_path=png_path, budget_png=budget_png, extra_plots=(a03_png, a04_png))
    return summary


def _write_study_readme(
    study_dir: Path,
    summary: dict[str, Any],
    *,
    csv_path: Path,
    summary_path: Path,
    png_path: Path,
    budget_png: Path,
    extra_plots: tuple[Path, ...] = (),
) -> None:
    n_states = summary.get("state_count", len(summary["states"]))
    ref_state = next(iter(summary["states"].values())) if summary["states"] else {}
    welch_ref = ref_state.get("welch") or {}
    z_drive = summary.get("z_drive") or {}
    all_on_phase = (summary["states"].get("all_on") or {}).get("phase_noise") or {}
    phi_band = all_on_phase.get("band_3_203") or {}
    contributions = (summary.get("noise_budget") or {}).get("contributions") or {}
    z_numbers = tuple(z_drive.get(key) for key in ("pulse_vpp", "pulse_width_us", "estimated_peak_current_ma"))
    if all(isinstance(value, (int, float)) for value in z_numbers):
        z_chain_txt = (f"（{z_numbers[0]:g} Vpp、脉宽 {z_numbers[1]:g} µs、估算峰值 {z_numbers[2]:g} mA；"
                       f"1200B 已物理旁路）")
    else:
        z_chain_txt = f"（{z_drive.get('driver')}）"
    lines = [
        f"# {study_dir.name}: {n_states} 态解调 Y 噪声谱对照与噪声构成（V^2/Hz）",
        "",
        "- 脚本：`scripts/rf_phase_sensitivity/noise_breakdown_6states.py`",
        "- 链路：Y 射频 = MFLI Out1 MF-MOD 连续 5 kHz 载波；Z 控制场 = DG4000 直驱 Z 线圈" + z_chain_txt,
        f"- 工作点：`refined_carrier_center_deg = {summary['calibration']['refined_carrier_center_deg']}`°，"
        f"`K0 = {summary['calibration']['k0_v_per_rad']}` V/rad，"
        f"`slope_X = {summary['calibration']['slope_x_v_per_rad']}` V/rad",
        f"- 宽带 Demod 4：`tc = {summary['dynamic_lockin']['time_constant_s']}` s，"
        f"`fs = {summary['dynamic_lockin']['rate_sa_s']}` Sa/s，"
        f"`order = {summary['dynamic_lockin']['order']}`",
        f"- 分段 Welch：`acquisition_segments = {welch_ref.get('acquisition_segments', 1)}`，"
        f"`segment_duration_s = {welch_ref.get('segment_duration_s', welch_ref.get('duration_s'))}` s，"
        f"`welch_segments = {welch_ref.get('segments')}`，`df = {welch_ref.get('resolution_hz')}` Hz",
        f"- all_on 相位噪声（3–203 Hz）：中位 `{phi_band.get('median_urad_per_sqrt_hz')}` µrad/√Hz，"
        f"积分 RMS `{phi_band.get('rms_mrad')}` mrad（只有 all_on 有同一工作点的原子斜率）",
        "- 产物：",
        f"  - 噪声谱图：`{png_path.relative_to(study_dir).as_posix()}`",
        f"  - 噪声构成图：`{budget_png.relative_to(study_dir).as_posix()}`",
        *[f"  - 对齐图：`{path.relative_to(study_dir).as_posix()}`" for path in extra_plots],
        f"  - 数据：`{csv_path.relative_to(study_dir).as_posix()}`",
        f"  - 摘要：`{summary_path.relative_to(study_dir).as_posix()}`",
        "",
        "| 状态 | Pump | Y 射频 | Z 脉冲控制 | GS200 (mA) | 1–250 Hz 中位 PSD (V^2/Hz) | 3–203 Hz 中位 PSD (V^2/Hz) | vs all_on (3–203 Hz) |",
        "| --- | --- | --- | --- | --- | --- | --- | --- |",
    ]
    for state_id, item in summary["states"].items():
        med1 = item["band_1_250hz"]["median_v2_per_hz"]
        med3 = item["band_3_203hz"]["median_v2_per_hz"]
        ratio = item["ratio_vs_all_on_median_3_203hz"]
        ma_val = item.get("main_field_ma")
        ma_s = f"{ma_val:g}" if isinstance(ma_val, (int, float)) else "N/A"
        med1_s = f"{med1:.3e}" if med1 is not None else "N/A"
        med3_s = f"{med3:.3e}" if med3 is not None else "N/A"
        ratio_s = f"{ratio:.3f}" if ratio is not None else "N/A"
        lines.append(
            f"| `{state_id}` | {'ON' if item['pump_on'] else 'OFF'} | {'ON' if item['rf_on'] else 'OFF'} | "
            f"{'ON' if item['z_control_on'] else 'OFF'} | {ma_s} | {med1_s} | {med3_s} | {ratio_s} |"
        )
    if contributions:
        lines.extend(("", "构成拆分（3–203 Hz，`all_on` 减对照态的中位 PSD 差 / `all_on` PSD；"
                          "各项不可相加——去掉任一驱动都会同时消掉同一份被驱动原子信号）：", ""))
        for key, label in (("control_field", "Z 脉冲控制场"), ("rf_carrier", "Y 射频载波"),
                           ("pump_light", "泵浦光"), ("const_z_rf", "常数 Z 下的 Y 射频")):
            parent = contributions.get(key) or {}
            entry = parent.get("3_203_hz")
            if not entry:
                continue
            frac = entry.get("median_fraction")
            frac_s = f"{frac:.3f}" if isinstance(frac, (int, float)) else "N/A"
            lines.append(f"- {label}：`{parent.get('high_state')} − {parent.get('low_state')}`，"
                         f"中位扣除比例 {frac_s}，正差频点占比 {entry['positive_bin_fraction']:.2f}")
    (study_dir / "README.md").write_text("\n".join(lines) + "\n", encoding="utf-8")


def _dry_run(args: argparse.Namespace) -> int:
    """只校验参数与激励计划，不连接任何仪器、不创建目录。"""
    root = runtime_root()
    params = _load_params(root, args)
    const_z_ma = float(args.const_z_ma)
    if not math.isfinite(const_z_ma):
        raise ValueError(f"非法 Z 常数控制电流：{const_z_ma}")
    if not args.skip_const_z:
        validate_safety_limit(MAIN_FIELD_KEY, const_z_ma, load_safety_limits(root))
    active_specs = FOUR_STATES if args.skip_const_z else ALL_STATES
    print(f"[dry-run] 运行目录：{root}")
    print(f"[dry-run] Y 射频 {params.y_rf_freq_hz:g} Hz / {params.y_rf_vpp:g} Vpp（MFLI Out1 MF-MOD）")
    print(f"[dry-run] Z 控制 DG 直驱 {params.z_pulse_vpp:g} Vpp / {params.z_pulse_width_us:g} us，"
          f"估算峰值 {params.estimated_peak_current_ma:.1f} mA；主磁场 {params.main_field_current_ma:g} mA")
    print(f"[dry-run] 分段 {params.noise_n_avg} × {params.noise_duration_s:g} s，"
          f"温控恢复等待 {params.dynamic_temp_switch_on_lag_s:g} s，Welch {params.welch_segment_s:g} s")
    print(f"[dry-run] 状态数 {len(active_specs)}：{', '.join(spec.state_id for spec in active_specs)}")
    return 0


def run_capture(args: argparse.Namespace) -> int:
    require_hardware_access("六态射频相位噪声分解脚本")
    root = runtime_root()
    params = _load_params(root, args)
    const_z_ma = float(args.const_z_ma)
    if not math.isfinite(const_z_ma):
        raise ValueError(f"非法 Z 常数控制电流：{const_z_ma}")
    if not args.skip_const_z:
        validate_safety_limit(MAIN_FIELD_KEY, const_z_ma, load_safety_limits(root))
    active_specs = FOUR_STATES if args.skip_const_z else ALL_STATES
    tag = args.tag or ("noise_4states" if args.skip_const_z else "noise_6states")
    study_dir = _create_study_directory(root, tag)
    ctx = StudyContext(params, root, study_dir)
    ctx.save()

    pump_dev: Any = None
    pump_initial_on: bool | None = None
    capture_failed: BaseException | None = None
    try:
        preparation.connect_and_synchronize(ctx)
        pump_dev = _connect_or_reuse_pump(ctx)
        pump_initial_on = bool(pump_dev.get_output(channel=PUMP_CHANNEL))
        ctx.state["pump_control"] = dict(
            resource=PUMP_RESOURCE,
            device_id=PUMP_DEVICE_ID,
            channel=PUMP_CHANNEL,
            initial_output_on=pump_initial_on,
            restored=False,
        )
        ctx.save()
        if not pump_initial_on:
            raise SafetyAbort(
                f"王湾pump ({PUMP_RESOURCE}) CH{PUMP_CHANNEL} 当前为 OFF；"
                "请先开启泵浦光再启动六态噪声分解测量"
            )

        carrier = preparation.prepare_measurement(ctx)
        ctx.save()

        # A03 整周粗扫 + A04 局部 Eq.(2.2.2) 细化并更新工作点与解调相位。
        acquisition.phase_response(ctx, carrier)
        cal = acquisition.local_calibration(ctx, carrier)

        # 切换到 A05/A06 宽带 Demod 4 设置并回读核验。
        preparation.configure_dynamic_lockin(ctx, phase_deg=float(cal["lockin_phase_deg"]))
        dyn_lockin = acquisition.lockin_readback(ctx, dynamic=True)
        ctx.save()
        if ctx.params.system_settle_s > 0:
            sleep(ctx.params.system_settle_s)

        n_avg = int(ctx.params.noise_n_avg)
        seg_duration_s = float(ctx.params.noise_duration_s)
        temp_lag_s = float(ctx.params.dynamic_temp_switch_on_lag_s)
        ctx.state["noise_breakdown"] = dict(
            study_question="新链路（MFLI Y 射频 + DG 直驱 Z 控制场）下解调 Y 基带噪声的构成",
            order=[s.state_id for s in active_specs],
            const_z_ma=None if args.skip_const_z else const_z_ma,
            segment_duration_s=seg_duration_s,
            segments_per_state=n_avg,
            duration_s=seg_duration_s * n_avg,
            temp_switch_off_settle_s=float(ctx.params.system_settle_s),
            temp_switch_on_lag_s=temp_lag_s,
            settle_after_switch_s=float(args.settle_after_switch),
            z_drive=dict(
                mode="dg_direct",
                pulse_vpp=float(ctx.params.z_pulse_vpp),
                pulse_width_us=float(ctx.params.z_pulse_width_us),
                estimated_peak_current_ma=float(ctx.params.estimated_peak_current_ma),
                source_impedance_ohm=float(ctx.params.z_drive_source_impedance_ohm),
                amplifier_bypassed=True,
            ),
            states={},
        )
        for idx, spec in enumerate(active_specs, 1):
            label_zh, label_en = _format_labels(spec, const_z_ma)
            target_ma = const_z_ma if spec.main_field_mode == "const_z" else float(ctx.params.main_field_current_ma)
            print(
                f"[{idx}/{len(active_specs)}] 切换状态 {spec.state_id}: {label_zh} "
                f"({n_avg} 段 × {seg_duration_s:g} s（关温控期间采集），恢复温控后等 {temp_lag_s:g} s)",
                flush=True,
            )
            readbacks = _apply_noise_state(
                ctx,
                pump_dev,
                carrier,
                spec,
                const_z_ma=const_z_ma,
                settle_s=float(args.settle_after_switch),
            )
            state_record = dict(
                label_zh=label_zh,
                label_en=label_en,
                xy_label=spec.xy_label if n_avg == 1 else None,
                xy_labels=[],
                segments_requested=n_avg,
                segments_completed=0,
                pump_on=spec.pump_on,
                rf_on=spec.rf_on,
                z_control_on=spec.z_on,
                z_drive_mode="dg_direct",
                main_field_mode=spec.main_field_mode,
                main_field_target_ma=target_ma,
                main_field_ma=float(readbacks["gs200_current_ma"]),
                mean_x_v=None,
                mean_y_v=None,
                verified_readbacks=readbacks,
            )
            ctx.state["noise_breakdown"]["states"][spec.state_id] = state_record
            ctx.save()

            def _on_seg(done: int, total: int, _label: str, _mean_z: complex, labels: list[str], means: list[complex],
                        _state_id: str = spec.state_id, _rec: dict[str, Any] = state_record) -> None:
                mean_all = sum(means) / len(means)
                _rec["xy_labels"] = labels
                _rec["xy_label"] = labels[0] if total == 1 else None
                _rec["segments_completed"] = done
                _rec["mean_x_v"] = float(mean_all.real)
                _rec["mean_y_v"] = float(mean_all.imag)
                ctx.save()
                print(f"  [{_state_id}] 分段 {done}/{total} 完成（温控已恢复并等待 {temp_lag_s:g} s）", flush=True)

            acquisition.acquire_noise_segments(
                ctx,
                label_prefix=spec.xy_label.removesuffix("_xy"),
                count=n_avg,
                duration_s=seg_duration_s,
                lockin=dyn_lockin,
                recovery_wait_s=temp_lag_s,
                single_label=spec.xy_label,
                on_segment=_on_seg,
                source_mode=f"noise_breakdown_{spec.state_id}",
                state_id=spec.state_id,
                pump_on=spec.pump_on,
                rf_on=spec.rf_on,
                z_control_on=spec.z_on,
                z_drive_mode="dg_direct",
                main_field_mode=spec.main_field_mode,
                main_field_ma=float(readbacks["gs200_current_ma"]),
                carrier_command_deg=readbacks["carrier_command_deg"],
            )
        ctx.state["completion_status"] = "completed"
        ctx.save()
    except BaseException as exc:
        capture_failed = exc
        ctx.state["completion_status"] = "failed"
        ctx.state["failure_reason"] = str(exc)
    finally:
        # 收尾各项兜住中断（Ctrl+C 或代跑取消落在收尾里），记录后继续执行后续项，全部完成再重抛。
        cleanup_interrupt: KeyboardInterrupt | None = None
        pump_errors: list[str] = []
        if pump_dev is not None and pump_initial_on is not None:
            try:
                restored = _set_pump_output(pump_dev, pump_initial_on)
                ctx.state["pump_control"]["restored"] = True
                ctx.state["pump_control"]["restored_output_on"] = restored
            except (Exception, KeyboardInterrupt) as exc:
                if isinstance(exc, KeyboardInterrupt):
                    cleanup_interrupt = cleanup_interrupt or exc
                pump_errors.append(f"恢复 王湾pump CH{PUMP_CHANNEL} 失败：{exc}")
                ctx.state["pump_control"]["restore_error"] = str(exc)

        park_errors: list[str] = []
        if ctx.active:
            try:
                park_errors = preparation.park(ctx)
            except (Exception, KeyboardInterrupt) as exc:
                if isinstance(exc, KeyboardInterrupt):
                    cleanup_interrupt = cleanup_interrupt or exc
                park_errors = [f"安全收尾异常：{exc}"]

        devices = reversed(ctx.device_session.unique_devices())
        disconnect_report = run_safety_shutdown(
            disconnect_targets=(DisconnectTarget(str(i), dev) for i, dev in enumerate(devices))
        )
        prior_sd = ctx.state.get("safety_shutdown") or disconnect_report.to_dict()
        all_errors = [*pump_errors, *park_errors, *disconnect_report.errors]
        ctx.state["safety_shutdown"] = {
            **prior_sd,
            "completed": not all_errors,
            "errors": all_errors,
            "pump_errors": pump_errors,
            "action_errors": park_errors,
            "disconnect_errors": list(disconnect_report.disconnect_errors),
        }
        ctx.save()
        if capture_failed is None and cleanup_interrupt is not None:
            raise cleanup_interrupt
        if capture_failed is None and all_errors:
            raise SafetyAbort("安全收尾存在未完成项：" + "；".join(all_errors))

    if capture_failed is not None:
        raise capture_failed

    summary = analyze_study(study_dir.root, welch_segment_s=ctx.params.welch_segment_s)
    prefix = "noise_4states" if args.skip_const_z else "noise_breakdown"
    print(f"完成采集与 PSD 分析：{study_dir.root}")
    print(f"对照图：{study_dir.results / f'{prefix}_psd.png'}")
    print(f"构成图：{study_dir.results / f'{prefix}_budget.png'}")
    print(f"汇总：{json.dumps(summary['states'], ensure_ascii=False, indent=2)}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="新链路六态解调 Y 噪声谱对照与噪声构成：MFLI Out1 Y 射频 + DG4000 直驱 Z 控制场"
                    "（1200B 旁路），含 GS200 常数 Z 对照"
    )
    parser.add_argument("--analyze", type=Path, default=None, help="离线重算并重绘已有 _studies 目录，不连接硬件")
    parser.add_argument("--dry-run", action="store_true", help="只校验参数与激励计划，不连接硬件、不建目录")
    parser.add_argument("--tag", default=None, help="研究目录名后缀（默认 noise_6states；--skip-const-z 时 noise_4states）")
    parser.add_argument("--vpp", type=float, default=None, help="覆盖 Y_RF_VPP（Vpp）")
    parser.add_argument("--duration", type=float, default=2.0, help="覆盖单段噪声采样时长（s，默认 2 s）")
    parser.add_argument("--n-avg", type=int, default=4, help="覆盖每态噪声分段次数（默认 4）")
    parser.add_argument("--temp-lag", type=float, default=2.0,
                        help="覆盖每段恢复温控后的等待时长（s，默认 2 s）")
    parser.add_argument("--welch-segment", type=float, default=None, help="覆盖 Welch 分段时长（s，默认 4 s）")
    parser.add_argument("--const-z-ma", type=float, default=CONST_Z_MA_DEFAULT, help="Z 常数控制 GS200 电流（mA，默认 0.3893）")
    parser.add_argument("--skip-const-z", action="store_true", help="跳过 GS200 常数控制对照，仅测原四态（快速调试）")
    parser.add_argument("--settle-after-switch", type=float, default=0.5, help="每次切态后进温控窗前的稳定等待（s）")
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.analyze is not None:
        summary = analyze_study(args.analyze, welch_segment_s=args.welch_segment)
        print(f"离线 PSD 分析完成：{Path(args.analyze).resolve() / 'results'}")
        for state_id, item in summary["states"].items():
            med3 = item["band_3_203hz"]["median_v2_per_hz"]
            med1 = item["band_1_250hz"]["median_v2_per_hz"]
            phi3 = ((item.get("phase_noise") or {}).get("band_3_203") or {}).get("median_urad_per_sqrt_hz")
            phi_txt = f" | phi(3-203 Hz)={phi3:.3e} urad/rtHz" if isinstance(phi3, (int, float)) else ""
            print(f"  {state_id:16s} | med(1-250 Hz)={med1:.3e} V^2/Hz | med(3-203 Hz)={med3:.3e} V^2/Hz{phi_txt}")
        return 0
    if args.dry_run:
        return _dry_run(args)
    return run_capture(args)


if __name__ == "__main__":
    raise SystemExit(main())
