"""capture 的阶段子模块：示波器设置/冻结/恢复的采集原语（拆分自 capture.py）。"""
from __future__ import annotations
import math
import time
from typing import Any
from lab_workflows.instrument_config import load_device_definitions
from capture_common import CHANNELS, CH_CONTROL, CH_DETECTOR, CH_TRIGGER, StudyContext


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
