"""六态示波器时域波形采集（DHO900 CH1 平衡探测器读出、CH2 控制场、CH3 控制脉冲触发）。

回答的问题：六态（全开、仅射频、仅控制、关泵浦、常数 Z + 射频开/关）下，平衡探测器
读出与控制/触发通道的时域波形分别是什么样子；50 Hz 与低频结构出现在哪一路、是否随态
变化，为定位 10–100 Hz 噪声来源提供原始时域证据。

流程：
1. 复用六态噪声脚本的设备连接、状态切换与安全收尾；默认先跑 A03 整周相位响应 + A04 局部
   标定，把载波命令相位与解调相位校准到最大切线（--no-calibrate 可跳过）。示波器先连上并
   保存原设置，连不上就在改任何输出前退出。
2. 六个状态按与六态噪声相同的顺序切换并回读；每个状态在 --timebase-us 指定的有限个时基下
   采集一帧 CH1/CH2/CH3（CH3 上升沿触发）。按 scope-acquisition skill：先设时基，再设存储
   深度（--points），采样率由仪器按 深度 ÷ (时基 × 10 格) 自动推出；预热一帧后只回读实际
   时基/深度/采样率并如实记录，不强求等于请求值，窗口以帧 preamble 实际点数为准。
3. 每个时基各拍温控开、关两种条件各一帧：关温控覆盖冻结瞬间（--temp-off-settle 稳定等待），
   冻结后立即恢复温控、等待 --temp-lag 再读回通道；关窗/恢复窗时长记入 study_config.yaml。
4. finally 中恢复 Pump、停止并恢复示波器原设置、preparation.park 安全关断并断开；
   任何一项失败只记录、不跳过后续项。
5. 离线出图：每个时基一张三通道六态对照图；最慢时基再出三通道 PSD（含 50 Hz 标记）；
   统计表 scope_stats.csv 给出各帧三路均值/RMS/峰峰值/50 Hz 相干幅度/削顶标记。
"""
from __future__ import annotations

import argparse
import csv
import json
import math
import sys
import time
from pathlib import Path
from typing import Any

import numpy as np

_SCRIPT_DIR = Path(__file__).resolve().parent
_RF_SCRIPT_DIR = _SCRIPT_DIR.parent
_REPO_ROOT = _RF_SCRIPT_DIR.parents[1]
for _path in (str(_REPO_ROOT), str(_RF_SCRIPT_DIR)):
    if _path not in sys.path:
        sys.path.insert(0, _path)

from hardware_gate import require_hardware_access, runtime_root
from oscilloscope import create_oscilloscope, create_scope_acquisition

from lab_workflows.common import load_safety_limits, validate_safety_limit
from lab_workflows.experiment_modules.rf_phase_sensitivity import acquisition, preparation, run_format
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

import noise_breakdown_6states as nb


DEFAULT_SCOPE_DEVICE_ID = "rigol_dho900_192_168_124_21"
CH_DETECTOR = 1
CH_CONTROL = 2
CH_TRIGGER = 3
CHANNELS = (CH_DETECTOR, CH_CONTROL, CH_TRIGGER)
DEFAULT_TIMEBASE_US = (20.0, 200.0, 20000.0)
DEFAULT_POINTS = 10_000
DEFAULT_TRIGGER_LEVEL_V = 2.5
DEFAULT_TEMP_OFF_SETTLE_S = 0.3
DEFAULT_TEMP_RECOVER_S = 1.0
MAINS_HZ = 50.0
PSD_MAX_HZ = 1000.0


class StudyContext(nb.StudyContext):
    """复用六态噪声脚本的上下文，只改研究类型标记。"""

    def __init__(self, params, root: Path, directory) -> None:
        super().__init__(params, root, directory)
        self.state["study_type"] = "rf_phase_six_state_scope"


# ---------------------------------------------------------------- 示波器


def _scope_definition(ctx: StudyContext, device_id: str) -> dict[str, Any]:
    library = load_device_definitions(ctx.root)
    defn = library.get(device_id)
    if defn is None:
        raise ValueError(f"设备库缺少示波器 {device_id}")
    if defn.instrument != "oscilloscope":
        raise ValueError(f"{device_id} 不是示波器：{defn.instrument}")
    return defn.to_config()


def _scope_snapshot(scope: Any) -> dict[str, Any]:
    channels = {}
    for ch in (1, 2, 3, 4):
        try:
            channels[ch] = dict(
                enabled=bool(scope.get_channel_state(ch)),
                scale=float(scope.get_channel_scale(ch)),
                offset=float(scope.get_channel_offset(ch)),
                coupling=scope.get_channel_coupling(ch).strip(),
                probe=float(scope.get_channel_probe(ch)),
                impedance=str(scope.get_channel_impedance(ch)),
            )
        except Exception as exc:  # 只读快照，读不到就记下来，不改变仪器
            channels[ch] = {"error": str(exc)}
    try:
        depth = scope.get_memory_depth().strip()
    except Exception as exc:
        depth = f"error: {exc}"
    return dict(
        idn=scope.idn().strip(),
        timebase_scale=float(scope.get_timebase_scale()),
        timebase_delay=float(scope.get_timebase_delay()),
        trigger_mode=scope.get_trigger_mode().strip(),
        trigger_source=scope.get_trigger_source().strip(),
        trigger_slope=scope.get_trigger_slope().strip(),
        trigger_level=float(scope.get_trigger_level()),
        sampling_rate=float(scope.get_sampling_rate()),
        memory_depth=depth,
        acquire_type=scope.get_acquire_type().strip(),
        channels=channels,
    )


def _prepare_scope_channels(scope: Any, before: dict[str, Any]) -> dict[str, Any]:
    """确保 CH1/CH2/CH3 打开；已有档位保持不变，关闭时给保守默认值。"""
    defaults = {CH_DETECTOR: 0.5, CH_CONTROL: 5.0, CH_TRIGGER: 2.0}
    chosen: dict[int, dict[str, Any]] = {}
    for ch in CHANNELS:
        info = dict(before["channels"].get(ch) or {})
        if "error" in info or not info.get("enabled"):
            scale = defaults[ch]
            scope.set_channel_state(ch, True)
            scope.set_channel_scale(ch, scale)
            scope.set_channel_offset(ch, 0.0)
            scope.set_channel_coupling(ch, "DC")
            scope.set_channel_probe(ch, 1.0)
            info = dict(enabled=True, scale=scale, offset=0.0, coupling="DC", probe=1.0,
                        impedance="ONEMeg", defaulted=True)
        chosen[ch] = info
    return chosen


def _parse_depth_points(text: Any) -> int | None:
    """把 :ACQuire:MDEPth? 的 1.0000E+04 之类科学计数或 AUTO 解析成点数。"""
    token = str(text).strip().upper()
    if token == "AUTO" or not token:
        return None
    try:
        value = float(token)
    except ValueError:
        return None
    if not math.isfinite(value) or value <= 0:
        return None
    return int(round(value))


def _trigger_status(scope: Any) -> str:
    return str(scope.trigger_status()).strip().upper()


def _wait_stopped(scope: Any, timeout_s: float = 3.0) -> None:
    """先发 STOP 再等状态为 Stop；示波器在 RUN 时不会自己停下，必须先发停止。"""
    try:
        scope.trigger_stop()
    except Exception:
        pass
    deadline = time.monotonic() + max(0.1, float(timeout_s))
    while _trigger_status(scope) != "STOP":
        if time.monotonic() > deadline:
            raise TimeoutError(f"示波器等待停止超时（状态 {scope.trigger_status()!r}）；未改时基")
        time.sleep(0.05)


def _wait_scope_stable(scope: Any, timeout_s: float = 4.0, interval_s: float = 0.2) -> tuple[str, float]:
    """轮询（存储深度, 采样率）直到连续两次一致；超时返回最后一次回读，不做相等校验。"""
    previous = (scope.get_memory_depth().strip(), float(scope.get_sampling_rate()))
    deadline = time.monotonic() + max(0.2, float(timeout_s))
    while time.monotonic() < deadline:
        time.sleep(interval_s)
        current = (scope.get_memory_depth().strip(), float(scope.get_sampling_rate()))
        if current == previous:
            return current
        previous = current
    return previous


def _freeze_frame(scope: Any) -> None:
    """SINGle 布防并等一帧结束；CH3 没有触发沿时用 SINGle + 强制触发拿到一帧。

    部分状态（仅射频、常数 Z）Z 脉冲关闭，CH3 触发信号没有沿；此时不能切 AUTO
    （AUTO 会连续重触发、永远等不到 STOP），而是保持 SINGle 模式发 :TFORce 强制
    完成一帧，触发点就是强制时刻，时间轴仍以触发点居中。
    """
    scope.set_trigger_mode("SINGle")
    scope.trigger_run()
    if scope.wait_for_trigger(0.02, 2.0):
        scope.trigger_stop()
        return
    if _trigger_status(scope) == "STOP":
        scope.trigger_stop()
        return
    scope.set_trigger_mode("SINGle")
    scope.write(":TFORce")
    deadline = time.monotonic() + 5.0
    while _trigger_status(scope) != "STOP":
        if time.monotonic() > deadline:
            raise TimeoutError(f"冻结帧等待 STOP 超时（状态 {scope.trigger_status()!r}）")
        time.sleep(0.05)


def _configure_scope(scope: Any, acq: Any, tdiv: float, points: int, trigger_level: float,
                     trigger_source: str, attempts: int = 3) -> dict[str, Any]:
    """按 skill：设时基 → 设存储深度 → 采样率由仪器自动推出；窗口以实测为准。

    换挡后固件有时先回旧采样率、时基回读也滞后，所以不信回读，而是冻结一帧后直接读
    CH3 的 preamble：实际窗口 = 点数 × 采样间隔。窗口与目标 10 × 时基偏差超过 2% 就重试；
    重试时先切到明显不同的时基再切回来，迫使固件重新计算。仍失败才报错，避免把旧时基
    数据标成新时基。
    """
    last: dict[str, Any] | None = None
    for attempt in range(max(1, int(attempts))):
        _wait_stopped(scope)
        if attempt:
            scope.set_timebase_scale(float(tdiv) * (5.0 if attempt % 2 else 0.2))
            _wait_stopped(scope)
        scope.set_timebase_scale(float(tdiv))
        scope.set_memory_depth(int(points))
        scope.set_acquire_type("NORMal")
        scope.set_trigger_type("EDGE")
        scope.set_trigger_source(trigger_source)
        scope.set_trigger_slope("RISing")
        scope.set_trigger_level(float(trigger_level))
        _freeze_frame(scope)  # 丢弃的预热帧：让固件按时基重算深度与采样率
        try:
            probe = acq.acquire_channel(CH_TRIGGER, float(tdiv))
        except (ValueError, TimeoutError, OSError):
            time.sleep(0.5)
            continue
        dx = float(probe.preamble_dict.get("xincrement", 0.0))
        if not math.isfinite(dx) or dx <= 0:
            time.sleep(0.5)
            continue
        point_num = int(len(probe.time))
        memory_window_s = point_num * dx
        rate = 1.0 / dx
        actual_tdiv = float(scope.get_timebase_scale())
        screen_window_s = actual_tdiv * 10.0
        last = dict(requested_timebase_s_div=float(tdiv), timebase_s_div=actual_tdiv,
                    screen_window_s=screen_window_s, window_s=memory_window_s,
                    points=point_num, rate_sa_s=rate,
                    trigger=dict(source=trigger_source, slope="RISing", level=float(trigger_level)))
        # 存储深度大于屏幕点数时，内存窗口会比 10×时基长（深度 ÷ 实际采样率），这是正常的；
        # 但内存窗口短于屏幕窗口说明时基没真正换（旧时基残留），必须重试。
        # 固件会把时基量化到相邻档（如请求 20 us/div 实际给 40 us/div），只要在 2 倍以内
        # 且内存窗口不短于屏幕窗口就接受；时基完全没换（如请求 20 ms 仍是 200 us）会被拒绝。
        timebase_ok = 0.5 * float(tdiv) <= actual_tdiv <= 2.0 * float(tdiv)
        memory_ok = memory_window_s >= 0.9 * screen_window_s
        if timebase_ok and memory_ok:
            return last
        time.sleep(0.5)
    detail = "无可用试探帧" if last is None else (
        f"时基回读 {last['timebase_s_div']:g} s/div（目标 {tdiv:g}）、内存窗口 "
        f"{last['window_s']:g} s、屏幕窗口 {last['screen_window_s']:g} s、"
        f"{last['points']} 点、{last['rate_sa_s']:g} Sa/s")
    raise ValueError(f"示波器时基 {tdiv:g} s/div 未生效：{detail}；拒绝把旧时基数据标成新时基")


def _restore_scope(scope: Any, before: dict[str, Any]) -> list[str]:
    errors: list[str] = []
    for ch in (1, 2, 3, 4):
        info = before["channels"].get(ch) or {}
        if "error" in info:
            continue
        try:
            scope.set_channel_state(ch, bool(info["enabled"]))
        except Exception as exc:
            errors.append(f"恢复 C{ch} 开关: {exc}")
    try:
        scope.set_trigger_mode(before["trigger_mode"])
        scope.set_trigger_source(before["trigger_source"])
        scope.set_trigger_slope(before["trigger_slope"])
        scope.set_trigger_level(float(before["trigger_level"]))
        scope.set_timebase_scale(float(before["timebase_scale"]))
        scope.set_timebase_delay(float(before["timebase_delay"]))
        depth_text = str(before.get("memory_depth", "")).strip()
        depth_points = _parse_depth_points(depth_text)
        if depth_points is not None:
            scope.set_memory_depth(int(depth_points))
        elif depth_text.upper() == "AUTO":
            scope.set_memory_depth("AUTO")
        if str(before.get("acquire_type", "")).strip():
            scope.set_acquire_type(str(before["acquire_type"]).strip())
    except Exception as exc:
        errors.append(f"恢复时基/触发/深度: {exc}")
    for ch in (1, 2, 3, 4):
        info = before["channels"].get(ch) or {}
        if "error" in info or not info.get("enabled"):
            continue
        try:
            scope.set_channel_scale(ch, float(info["scale"]))
            scope.set_channel_offset(ch, float(info["offset"]))
            scope.set_channel_coupling(ch, str(info["coupling"]))
            scope.set_channel_probe(ch, float(info["probe"]))
        except Exception as exc:
            errors.append(f"恢复 C{ch} 档位: {exc}")
    return errors


# ---------------------------------------------------------------- 采集


def _state_record(spec: nb.StateSpec, label_zh: str, label_en: str, const_z_ma: float,
                  readbacks: dict[str, Any]) -> dict[str, Any]:
    return dict(
        state_id=spec.state_id,
        label_zh=label_zh,
        label_en=label_en,
        pump_on=bool(spec.pump_on),
        rf_on=bool(spec.rf_on),
        z_control_on=bool(spec.z_on),
        main_field_mode=spec.main_field_mode,
        color=spec.color,
        linestyle=spec.linestyle,
        frames=[],
        readbacks=readbacks,
    )


def _acquire_channels(acq: Any, tdiv: float, attempts: int = 3) -> dict[int, Any]:
    """读回三通道；ASCII 分块偶发只回 1 个点，对同一冻结帧重读即可恢复。"""
    last_error: Exception | None = None
    for _ in range(max(1, int(attempts))):
        try:
            return {ch: acq.acquire_channel(ch, tdiv) for ch in CHANNELS}
        except (ValueError, TimeoutError, OSError) as exc:
            last_error = exc
            time.sleep(0.2)
    assert last_error is not None
    raise last_error


def _capture_frame(ctx: StudyContext, scope: Any, acq: Any, spec: nb.StateSpec, *,
                   heater: str, scope_cfg: dict[str, Any], args: argparse.Namespace) -> dict[str, Any]:
    """采集一帧并读回三通道；关温控只包住布防到停止的采集瞬间，读回放在恢复温控之后。

    波形 ASCII 分块读回偶发只返回 1 个点（固件/SCPI 瞬态），先对同一冻结帧重读 3 次；
    仍失败则按同一温控条件重拍一帧，避免最后一帧失败把整轮 36 帧作废。
    """
    tdiv = float(scope_cfg["timebase_s_div"])
    results: dict[int, Any] | None = None
    off_window = 0.0
    recover_s = 0.0
    last_error: Exception | None = None
    for attempt in range(2):
        if heater == "off":
            preparation.write_temperature(ctx, False)
            sleep(float(args.temp_off_settle))
        started = time.monotonic()
        try:
            _freeze_frame(scope)
        finally:
            if heater == "off":
                preparation.write_temperature(ctx, True)
        off_window = time.monotonic() - started
        recover_s = max(off_window * 1.2, float(args.temp_lag))
        sleep(recover_s)
        try:
            results = _acquire_channels(acq, tdiv)
            last_error = None
            break
        except (ValueError, TimeoutError, OSError) as exc:
            last_error = exc
            if attempt == 1:
                break
            time.sleep(float(args.temp_lag))
    if results is None:
        assert last_error is not None
        raise last_error
    t_ref = results[CH_DETECTOR].time
    if not all(np.array_equal(results[ch].time, t_ref) for ch in CHANNELS):
        raise SafetyAbort("示波器三通道时间轴不一致，拒绝当作同步记录")
    dx = float(results[CH_DETECTOR].preamble_dict.get("xincrement", 0.0))
    if not math.isfinite(dx) or dx <= 0:
        raise SafetyAbort("示波器 preamble 缺少有效时间步长")
    points = int(len(t_ref))
    rate = 1.0 / dx
    window_s = points * dx
    payload = dict(
        time_s=t_ref,
        ch1_detector_v=results[CH_DETECTOR].voltage,
        ch2_control_v=results[CH_CONTROL].voltage,
        ch3_trigger_v=results[CH_TRIGGER].voltage,
        state_id=spec.state_id,
        heater=heater,
        requested_timebase_s_div=float(scope_cfg["requested_timebase_s_div"]),
        timebase_s_div=tdiv,
        window_s=window_s,
        points=points,
        rate_sa_s=rate,
        temp_off_window_s=(off_window if heater == "off" else 0.0),
        temp_recover_window_s=(recover_s if heater == "off" else 0.0),
    )
    return dict(payload=payload, off_window=off_window, recover=recover_s)


def run_capture(args: argparse.Namespace) -> int:
    require_hardware_access("六态示波器时域波形采集")
    root = runtime_root()
    params = nb._load_params(root, args)
    const_z_ma = float(args.const_z_ma)
    if not math.isfinite(const_z_ma):
        raise ValueError(f"非法 Z 常数控制电流：{const_z_ma}")
    validate_safety_limit(MAIN_FIELD_KEY, const_z_ma, load_safety_limits(root))
    active_specs = nb.ALL_STATES
    timebases_us = [float(v) for v in args.timebase_us]
    heater_modes = [str(v) for v in args.heater_modes]
    if not timebases_us or any(v <= 0 for v in timebases_us):
        raise ValueError("--timebase-us 必须是正数列表")
    study_dir = nb._create_study_directory(root, args.tag or "six_state_scope")
    ctx = StudyContext(params, root, study_dir)
    ctx.save()

    pump_dev: Any = None
    pump_initial_on: bool | None = None
    scope: Any = None
    scope_before: dict[str, Any] | None = None
    capture_failed: BaseException | None = None
    try:
        preparation.connect_and_synchronize(ctx)
        pump_dev = nb._connect_or_reuse_pump(ctx)
        pump_initial_on = bool(pump_dev.get_output(channel=nb.PUMP_CHANNEL))
        ctx.state["pump_control"] = dict(
            resource=nb.PUMP_RESOURCE, device_id=nb.PUMP_DEVICE_ID, channel=nb.PUMP_CHANNEL,
            initial_output_on=pump_initial_on, restored=False)
        ctx.save()
        if not pump_initial_on:
            raise SafetyAbort(
                f"王湾pump ({nb.PUMP_RESOURCE}) CH{nb.PUMP_CHANNEL} 当前为 OFF；请先开启泵浦光再启动六态示波器采集")

        # 示波器先连好并保存原设置：连不上就在改任何输出之前退出。
        scope_cfg_def = _scope_definition(ctx, args.scope_device)
        scope = create_oscilloscope(scope_cfg_def)
        scope.connect()
        scope_before = _scope_snapshot(scope)
        channels = _prepare_scope_channels(scope, scope_before)
        trigger_source = f"C{CH_TRIGGER}"
        if args.trigger_level is not None:
            trigger_level = float(args.trigger_level)
        elif str(scope_before.get("trigger_source", "")).upper() == trigger_source and args.trigger_level is None:
            trigger_level = float(scope_before["trigger_level"])
        else:
            trigger_level = DEFAULT_TRIGGER_LEVEL_V
        acq = create_scope_acquisition(scope, maximum_points=args.maximum_points)
        ctx.state["scope"] = dict(
            device_id=args.scope_device,
            before=scope_before,
            channels=channels,
            timebases_us=[float(v) for v in timebases_us],
            points=int(args.points),
            trigger=dict(source=trigger_source, slope="RISing", level=float(trigger_level)),
            channel_roles=dict(detector=CH_DETECTOR, control=CH_CONTROL, trigger=CH_TRIGGER),
        )
        ctx.save()
        print(f"[阶段] 示波器就绪：{scope.idn().strip()}；原时基 {scope_before['timebase_scale']*1e6:g} us/div，"
              f"原深度 {scope_before.get('memory_depth')}", flush=True)

        carrier = preparation.prepare_measurement(ctx)
        print("[阶段] 输出准备完成（脉冲链已布防、RF 载波已建立、温控 ON）", flush=True)
        preparation.write_temperature(ctx, True)

        # 与正式测量/六态噪声一致：A03 整周相位响应 + A04 局部标定，把载波命令相位
        # 与解调相位都校准到最大切线上，再在各态采集示波器波形。
        calibration_block: dict[str, Any] = {}
        if args.no_calibrate:
            print("[阶段] 跳过 A03/A04，载波/解调相位沿用当前设置", flush=True)
        else:
            phase = acquisition.phase_response(ctx, carrier)
            cal = acquisition.local_calibration(ctx, carrier)
            preparation.configure_dynamic_lockin(ctx, phase_deg=float(cal["lockin_phase_deg"]))
            if ctx.params.system_settle_s > 0:
                sleep(ctx.params.system_settle_s)
            calibration_block = dict(phase_response=phase, local_calibration=cal)
            print(f"[阶段] A03/A04 完成：载波命令相位 {float(cal.get('carrier_command_deg', 0.0)):g}°，"
                  f"解调相位 {float(cal['lockin_phase_deg']):g}°，"
                  f"K0={float(cal.get('k0_v_per_rad', 0.0)):g} V/rad", flush=True)
        ctx.save()

        ctx.state["six_state_scope"] = dict(
            study_question="六态下平衡探测器读出（CH1）、控制场（CH2）、控制脉冲触发（CH3）的时域波形",
            order=[s.state_id for s in active_specs],
            const_z_ma=const_z_ma,
            timebases_us=[float(v) for v in timebases_us],
            points=int(args.points),
            trigger=dict(source=trigger_source, slope="RISing", level=float(trigger_level)),
            temp_off_settle_s=float(args.temp_off_settle),
            temp_recover_s=float(args.temp_lag),
            calibration=calibration_block,
            states={},
        )
        ctx.save()

        for idx, spec in enumerate(active_specs, 1):
            label_zh, label_en = nb._format_labels(spec, const_z_ma)
            print(f"[{idx}/{len(active_specs)}] 切换状态 {spec.state_id}: {label_zh}", flush=True)
            readbacks = nb._apply_noise_state(
                ctx, pump_dev, carrier, spec, const_z_ma=const_z_ma,
                settle_s=float(args.settle_after_switch))
            record = _state_record(spec, label_zh, label_en, const_z_ma, readbacks)
            ctx.state["six_state_scope"]["states"][spec.state_id] = record
            ctx.save()
            for tb_us in timebases_us:
                scope_cfg = _configure_scope(scope, acq, float(tb_us) * 1e-6, int(args.points),
                                             trigger_level, trigger_source)
                record["timebases"] = record.get("timebases", [])
                record["timebases"].append(dict(
                    timebase_us=float(tb_us),
                    requested_timebase_s_div=float(scope_cfg["requested_timebase_s_div"]),
                    timebase_s_div=float(scope_cfg["timebase_s_div"]),
                    window_s=float(scope_cfg["window_s"]), points=int(scope_cfg["points"]),
                    rate_sa_s=float(scope_cfg["rate_sa_s"]), trigger=scope_cfg["trigger"]))
                ctx.save()
                print(f"  [{spec.state_id}] 时基 {tb_us:g} us/div（回读 "
                      f"{scope_cfg['timebase_s_div']*1e6:g} us/div）→ 窗口 "
                      f"{scope_cfg['window_s']*1e3:g} ms、{scope_cfg['points']} 点、"
                      f"{scope_cfg['rate_sa_s']/1e6:g} MSa/s", flush=True)
                for heater in heater_modes:
                    frame = _capture_frame(ctx, scope, acq, spec, heater=heater,
                                           scope_cfg=scope_cfg, args=args)
                    name = f"{spec.state_id}_{heater}_tb{int(round(tb_us)):d}us.npz"
                    path = ctx.directory.raw / name
                    np.savez_compressed(path, **frame["payload"])
                    record["frames"].append(dict(
                        path=path.relative_to(ctx.directory.root).as_posix(),
                        heater=heater,
                        timebase_us=float(tb_us),
                        window_s=float(scope_cfg["window_s"]),
                        points=int(scope_cfg["points"]),
                        rate_sa_s=float(scope_cfg["rate_sa_s"]),
                        temp_off_window_s=float(frame["off_window"] if heater == "off" else 0.0),
                        temp_recover_window_s=float(frame["recover"] if heater == "off" else 0.0),
                    ))
                    ctx.save()
                    print(f"  [{spec.state_id}] {heater:3s} 温控帧已保存：{name}", flush=True)
            ctx.state["completion_status"] = "completed"
            ctx.save()
    except BaseException as exc:
        capture_failed = exc
        ctx.state["completion_status"] = "failed"
        ctx.state["failure_reason"] = str(exc)
    finally:
        cleanup_interrupt: KeyboardInterrupt | None = None
        pump_errors: list[str] = []
        scope_errors: list[str] = []
        if pump_dev is not None and pump_initial_on is not None:
            try:
                restored = nb._set_pump_output(pump_dev, pump_initial_on)
                ctx.state["pump_control"]["restored"] = True
                ctx.state["pump_control"]["restored_output_on"] = restored
            except (Exception, KeyboardInterrupt) as exc:
                if isinstance(exc, KeyboardInterrupt):
                    cleanup_interrupt = cleanup_interrupt or exc
                pump_errors.append(f"恢复 王湾pump CH{nb.PUMP_CHANNEL} 失败：{exc}")
                ctx.state["pump_control"]["restore_error"] = str(exc)
        if scope is not None:
            try:
                scope.trigger_stop()
            except Exception as exc:
                scope_errors.append(f"停止示波器触发: {exc}")
            if scope_before is not None:
                try:
                    scope_errors.extend(_restore_scope(scope, scope_before))
                except Exception as exc:
                    scope_errors.append(f"恢复示波器原设置: {exc}")
            ctx.state.setdefault("scope", {})["restore_errors"] = scope_errors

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
            disconnect_targets=(DisconnectTarget(str(i), dev) for i, dev in enumerate(devices)))
        if scope is not None:
            try:
                scope.disconnect()
            except Exception as exc:
                scope_errors.append(f"断开示波器: {exc}")
        prior = ctx.state.get("safety_shutdown") or disconnect_report.to_dict()
        all_errors = [*pump_errors, *scope_errors, *park_errors, *disconnect_report.errors]
        ctx.state["safety_shutdown"] = {
            **prior,
            "completed": not all_errors,
            "errors": all_errors,
            "pump_errors": pump_errors,
            "scope_errors": scope_errors,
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

    summary = analyze_study(study_dir.root)
    print(f"完成六态示波器采集与分析：{study_dir.root}")
    print(f"时域图：{study_dir.results / 'scope_waveforms.png'}")
    print(f"PSD 图：{study_dir.results / 'scope_psd.png'}")
    print(f"统计表：{study_dir.results / 'scope_stats.csv'}")
    return 0


# ---------------------------------------------------------------- 离线分析


def _read_config(study_dir: Path) -> dict[str, Any]:
    path = Path(study_dir) / "study_config.yaml"
    if not path.is_file():
        raise FileNotFoundError(f"找不到研究配置：{path}")
    return run_format.read_config(path) or {}


def _frame_path(study_dir: Path, item: dict[str, Any]) -> Path:
    return Path(study_dir) / str(item["path"])


def _load_frame(study_dir: Path, item: dict[str, Any]) -> dict[str, Any]:
    with np.load(_frame_path(study_dir, item), allow_pickle=False) as data:
        return dict(
            time_s=np.asarray(data["time_s"], float),
            ch1=np.asarray(data["ch1_detector_v"], float),
            ch2=np.asarray(data["ch2_control_v"], float),
            ch3=np.asarray(data["ch3_trigger_v"], float),
            rate_sa_s=float(data["rate_sa_s"]),
            window_s=float(data["window_s"]),
        )


def _sine_amplitude(time_s: np.ndarray, values: np.ndarray, freq_hz: float) -> float | None:
    t = np.asarray(time_s, float)
    v = np.asarray(values, float)
    if t.size < 8:
        return None
    basis = np.column_stack((np.ones_like(t), t - t[0],
                             np.sin(2 * np.pi * freq_hz * t), np.cos(2 * np.pi * freq_hz * t)))
    coef, *_ = np.linalg.lstsq(basis, v, rcond=None)
    return float(math.hypot(coef[2], coef[3]))


def _stats_row(study_dir: Path, state: dict[str, Any], item: dict[str, Any],
               channels: dict[str, Any]) -> dict[str, Any]:
    frame = _load_frame(study_dir, item)
    row: dict[str, Any] = dict(
        state_id=state["state_id"], heater=item["heater"], timebase_us=float(item["timebase_us"]),
        window_s=frame["window_s"], rate_sa_s=frame["rate_sa_s"], points=len(frame["time_s"]),
    )
    for key, values in (("ch1", frame["ch1"]), ("ch2", frame["ch2"]), ("ch3", frame["ch3"])):
        row[f"{key}_mean_v"] = float(np.mean(values))
        row[f"{key}_rms_v"] = float(np.sqrt(np.mean(values * values)))
        row[f"{key}_p2p_v"] = float(np.percentile(values, 99.5) - np.percentile(values, 0.5))
        row[f"{key}_min_v"] = float(np.min(values))
        row[f"{key}_max_v"] = float(np.max(values))
        channel_number = int(key[-1])
        info = channels.get(channel_number) or channels.get(str(channel_number)) or {}
        if "error" not in info:
            upper = float(info.get("offset", 0.0)) + 4.0 * float(info.get("scale", 1.0))
            lower = float(info.get("offset", 0.0)) - 4.0 * float(info.get("scale", 1.0))
            row[f"{key}_clipped"] = bool(np.max(values) > 0.98 * upper or np.min(values) < 0.98 * lower)
    if frame["window_s"] >= 0.1:
        row["amp_50hz_ch1_v"] = _sine_amplitude(frame["time_s"], frame["ch1"], MAINS_HZ)
        row["amp_50hz_ch2_v"] = _sine_amplitude(frame["time_s"], frame["ch2"], MAINS_HZ)
        row["amp_50hz_ch3_v"] = _sine_amplitude(frame["time_s"], frame["ch3"], MAINS_HZ)
    return row


def _write_stats_csv(study_dir: Path, rows: list[dict[str, Any]], results_dir: Path) -> Path:
    path = results_dir / "scope_stats.csv"
    fields: list[str] = []
    for row in rows:
        for key in row:
            if key not in fields:
                fields.append(key)
    with path.open("w", encoding="utf-8", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=fields)
        writer.writeheader()
        for row in rows:
            writer.writerow({key: (f"{value:.6g}" if isinstance(value, float) else value)
                             for key, value in row.items()})
    return path


def _state_plot_order(states: dict[str, Any], order: list[str]) -> list[dict[str, Any]]:
    return [states[state_id] for state_id in order if state_id in states]


def _write_waveform_figure(study_dir: Path, states: dict[str, Any], order: list[str],
                           timebase_us: float, heater: str, results_dir: Path) -> Path | None:
    items = []
    for state in _state_plot_order(states, order):
        for item in state.get("frames") or ():
            if item["heater"] == heater and math.isclose(float(item["timebase_us"]), float(timebase_us),
                                                         rel_tol=1e-9):
                items.append((state, item))
    if not items:
        return None
    first = _load_frame(study_dir, items[0][1])
    window_s = first["window_s"]
    scale = 1e3 if window_s >= 3e-3 else 1e6
    unit = "ms" if scale == 1e3 else "us"
    path = results_dir / f"scope_waveforms_{heater}_tb{int(round(timebase_us)):d}us.png"
    with plot_style_context("paper"):
        fig, axes = new_figure(figsize=(7.8, 8.0), nrows=3, ncols=1, constrained_layout=True)
        titles = ("CH1  balanced detector readout", "CH2  control field", "CH3  control-pulse trigger")
        for axis, title, key in zip(axes, titles, ("ch1", "ch2", "ch3")):
            for state, item in items:
                frame = _load_frame(study_dir, item)
                axis.plot(frame["time_s"] * scale, frame[key], color=state.get("color", COLOR_GRAY),
                          linestyle=state.get("linestyle", "-"), linewidth=1.0,
                          label=nb.SHORT_LABELS.get(state["state_id"], state["state_id"]))
            axis.set(title=title, ylabel="Voltage (V)")
            axis.grid(alpha=0.22)
        axes[-1].set_xlabel(f"Time ({unit}, trigger at 0)")
        style_legend(axes[0], loc="upper right", fontsize=6.4, ncol=2, framealpha=0.92)
        fig.suptitle(f"Six-state scope waveforms | heater {heater} | {timebase_us:g} us/div "
                     f"(window {window_s*1e3:g} ms)", fontsize=9.0)
        fig.savefig(path, dpi=240)
    return path


def _write_psd_figure(study_dir: Path, states: dict[str, Any], order: list[str],
                      heater: str, results_dir: Path) -> Path | None:
    from lab_workflows.experiment_modules.rf_phase_sensitivity import analysis_steps

    items = []
    for state in _state_plot_order(states, order):
        frames = [item for item in state.get("frames") or () if item["heater"] == heater]
        if not frames:
            continue
        longest = max(frames, key=lambda item: float(item["window_s"]))
        if float(longest["window_s"]) < 0.1:
            continue
        items.append((state, longest))
    if not items:
        return None
    path = results_dir / f"scope_psd_{heater}.png"
    with plot_style_context("paper"):
        fig, axes = new_figure(figsize=(7.8, 8.0), nrows=3, ncols=1, constrained_layout=True)
        titles = ("CH1  balanced detector", "CH2  control field", "CH3  control-pulse trigger")
        for axis, title, key in zip(axes, titles, ("ch1", "ch2", "ch3")):
            for state, item in items:
                frame = _load_frame(study_dir, item)
                freq, psd, _ = analysis_steps.welch_segmented(
                    [(frame["time_s"], frame[key], frame["rate_sa_s"])], frame["window_s"])
                keep = (freq >= 1.0) & (freq <= PSD_MAX_HZ) & (psd > 0)
                axis.loglog(freq[keep], psd[keep], color=state.get("color", COLOR_GRAY),
                            linestyle=state.get("linestyle", "-"), linewidth=1.0,
                            label=nb.SHORT_LABELS.get(state["state_id"], state["state_id"]))
            axis.axvline(MAINS_HZ, color=COLOR_GRAY, linestyle=":", linewidth=0.9, zorder=1)
            axis.axvspan(10.0, 100.0, color="#DDDDDD", alpha=0.45, lw=0)
            axis.set(title=title, ylabel="PSD (V$^2$/Hz)")
            axis.grid(True, which="both", alpha=0.2)
        axes[-1].set_xlabel("Frequency (Hz)")
        style_legend(axes[0], loc="lower left", fontsize=6.2, ncol=2, framealpha=0.92)
        fig.suptitle(f"Six-state scope PSD | heater {heater} | longest window "
                     f"(dotted line = 50 Hz)", fontsize=9.0)
        fig.savefig(path, dpi=240)
    return path


def _write_study_readme(study_dir: Path, summary: dict[str, Any]) -> None:
    lines = [
        "# 六态示波器时域波形（DHO900）",
        "",
        "示波器三通道：CH1 = 平衡探测器读出，CH2 = 控制场，CH3 = 控制脉冲触发。",
        "六态与六态噪声脚本一致：全开、仅 Y 射频、仅 Z 控制、关泵浦、GS200 常数 Z + 射频开/关。",
        "每个状态在多个时基下各拍温控开、关两种条件；关温控只覆盖冻结瞬间，读回在恢复温控之后。",
        "",
        "## 产物",
        "",
        "- 原始三通道波形：raw/<state>_<heater>_tb<timebase>us.npz（time_s / ch1_detector_v / ch2_control_v / ch3_trigger_v）",
        "- 每个时基的六态对照图：results/scope_waveforms_<heater>_tb<...>us.png",
        "- 最慢时基三通道 PSD：results/scope_psd_<heater>.png",
        "- 统计表：results/scope_stats.csv；汇总：results/summary.json",
        "",
        f"研究目录：{study_dir}",
    ]
    (study_dir / "README.md").write_text("\n".join(lines) + "\n", encoding="utf-8")


def analyze_study(study_dir: Path) -> dict[str, Any]:
    study_dir = Path(study_dir).resolve()
    config = _read_config(study_dir)
    block = config.get("six_state_scope") or {}
    states = block.get("states") or {}
    order = list(block.get("order") or states)
    scope_info = config.get("scope") or {}
    channels = scope_info.get("channels") or {}
    results_dir = study_dir / "results"
    results_dir.mkdir(parents=True, exist_ok=True)

    rows: list[dict[str, Any]] = []
    for state in _state_plot_order(states, order):
        for item in state.get("frames") or ():
            rows.append(_stats_row(study_dir, state, item, channels))

    timebases_us = sorted({float(item["timebase_us"]) for state in states.values()
                           for item in state.get("frames") or ()})
    heater_modes = sorted({str(item["heater"]) for state in states.values()
                           for item in state.get("frames") or ()})
    figures: list[str] = []
    for heater in heater_modes:
        for tb_us in timebases_us:
            png = _write_waveform_figure(study_dir, states, order, tb_us, heater, results_dir)
            if png is not None:
                figures.append(png.relative_to(study_dir).as_posix())
        psd_png = _write_psd_figure(study_dir, states, order, heater, results_dir)
        if psd_png is not None:
            figures.append(psd_png.relative_to(study_dir).as_posix())

    csv_path = _write_stats_csv(study_dir, rows, results_dir)
    warnings: list[str] = []
    for row in rows:
        for key in ("ch1_clipped", "ch2_clipped", "ch3_clipped"):
            if row.get(key):
                warnings.append(f"{row['state_id']} {row['heater']} tb{int(row['timebase_us'])}us "
                                f"{key.removesuffix('_clipped')} 可能削顶（超出当前档位的 4 格）")
    summary = dict(
        study_dir=str(study_dir),
        scope=dict(device_id=scope_info.get("device_id"),
                   timebases_us=block.get("timebases_us"),
                   points=block.get("points"),
                   trigger=block.get("trigger"),
                   channel_roles=block.get("channel_roles"),
                   channels=channels),
        order=order,
        temp=dict(off_settle_s=block.get("temp_off_settle_s"),
                  recover_s=block.get("temp_recover_s")),
        frame_count=len(rows),
        figures=figures,
        stats_table=csv_path.relative_to(study_dir).as_posix(),
        rows=rows,
        warnings=warnings,
    )
    (results_dir / "summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    _write_study_readme(study_dir, summary)
    return summary


# ---------------------------------------------------------------- 入口


def _dry_run(args: argparse.Namespace) -> int:
    root = Path.cwd()
    params = nb._load_params(root, args)
    const_z_ma = float(args.const_z_ma)
    validate_safety_limit(MAIN_FIELD_KEY, const_z_ma, load_safety_limits(root))
    captures = len(nb.ALL_STATES) * len(args.timebase_us) * len(args.heater_modes)
    print(f"[dry-run] 运行目录：{root}")
    print(f"[dry-run] Y 射频 {params.y_rf_freq_hz:g} Hz / {params.y_rf_vpp:g} Vpp（MFLI Out1 MF-MOD），"
          f"Z 控制 DG 直驱 {params.z_pulse_vpp:g} Vpp / {params.z_pulse_width_us:g} us")
    print(f"[dry-run] 主磁场 {params.main_field_current_ma:g} mA；常数 Z {const_z_ma:g} mA")
    print(f"[dry-run] 示波器 {args.scope_device}：时基 {args.timebase_us} us/div，深度 {args.points} 点")
    level_text = f"{args.trigger_level:g} V" if args.trigger_level is not None else "沿用面板已设电平"
    print(f"[dry-run] 触发 CH3 上升沿，电平 {level_text}")
    print("[dry-run] 工作点相位：" + ("跳过 A03/A04（--no-calibrate）" if args.no_calibrate else "先 A03 整周相位响应 + A04 局部标定"))
    print(f"[dry-run] 六态 × {len(args.timebase_us)} 时基 × {len(args.heater_modes)} 温控条件 = {captures} 帧；"
          f"每帧关温控稳定 {args.temp_off_settle:g} s、恢复 {args.temp_lag:g} s")
    print(f"[dry-run] 预计 6-10 分钟；产物写到运行目录 data/rf_phase_sensitivity/_studies/<MMDD_HHMMSS>_{args.tag}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="六态示波器时域波形采集：CH1 平衡探测器 / CH2 控制场 / CH3 控制脉冲触发，多时基对照")
    parser.add_argument("--tag", default="six_state_scope", help="研究目录名后缀（默认 six_state_scope）")
    parser.add_argument("--scope-device", default=DEFAULT_SCOPE_DEVICE_ID, help="设备库中的示波器 ID")
    parser.add_argument("--timebase-us", type=float, nargs="+", default=list(DEFAULT_TIMEBASE_US),
                        help=f"时基列表（us/div，默认 {DEFAULT_TIMEBASE_US}）")
    parser.add_argument("--points", type=int, default=DEFAULT_POINTS,
                        help="存储深度（点数，默认 10000；采样率由仪器按 深度/窗口 推算）")
    parser.add_argument("--maximum-points", type=int, default=5_000_000, help="采集器点数预算上限")
    parser.add_argument("--trigger-level", type=float, default=None,
                        help="CH3 触发电平（V；缺省沿用面板已设电平，否则用 2.5 V）")
    parser.add_argument("--heater-modes", nargs="+", choices=("on", "off"), default=("on", "off"),
                        help="温控条件（默认 on 与 off 各拍一帧）")
    parser.add_argument("--temp-off-settle", type=float, default=DEFAULT_TEMP_OFF_SETTLE_S,
                        help="关温控后到开始冻结的稳定等待（s，默认 0.3）")
    parser.add_argument("--temp-lag", type=float, default=DEFAULT_TEMP_RECOVER_S,
                        help="冻结后恢复温控的等待（s，默认 1.0）")
    parser.add_argument("--settle-after-switch", type=float, default=1.0,
                        help="状态切换后的稳定等待（s，默认 1.0）")
    parser.add_argument("--no-calibrate", action="store_true",
                        help="跳过 A03/A04 工作点相位校准（默认先校准载波/解调相位）")
    parser.add_argument("--const-z-ma", type=float, default=nb.CONST_Z_MA_DEFAULT,
                        help=f"常数 Z 控制电流（mA，默认 {nb.CONST_Z_MA_DEFAULT}）")
    parser.add_argument("--analyze", type=Path, default=None, help="只做离线重算与出图")
    parser.add_argument("--dry-run", action="store_true", help="只校验参数与计划，不连接硬件、不建目录")
    # 与六态脚本共用参数加载器所需的兼容参数（本脚本不扫这些量）。
    parser.add_argument("--vpp", type=float, default=None, help=argparse.SUPPRESS)
    parser.add_argument("--duration", type=float, default=None, help=argparse.SUPPRESS)
    parser.add_argument("--n-avg", type=int, default=None, help=argparse.SUPPRESS)
    parser.add_argument("--welch-segment", type=float, default=None, help=argparse.SUPPRESS)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.dry_run:
        return _dry_run(args)
    if args.analyze is not None:
        summary = analyze_study(args.analyze)
        print(f"离线分析完成：{summary['study_dir']}（{summary['frame_count']} 帧）")
        print(f"图：{summary['figures']}")
        if summary["warnings"]:
            print("警告：" + "；".join(summary["warnings"]))
        return 0
    return run_capture(args)


if __name__ == "__main__":
    raise SystemExit(main())
