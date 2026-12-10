"""rf_phase_sensitivity 各 _studies 脚本共用的 DHO 通道设置、快照恢复、冻结读帧与采集配置原语。"""
from __future__ import annotations
import time
from typing import Any
from sds_acquisition.config import AcquisitionConfig, ChannelConfig, TriggerConfig
from lab_workflows.instrument_config import load_device_definitions
from _rf_scope_shared import PX_CHANNEL, TRIGGER_CHANNEL


def scope_definition(ctx: Any, device_id: str) -> dict[str, Any]:
    library = load_device_definitions(ctx.root)
    defn = library.get(device_id)
    if defn is None:
        raise ValueError(f"设备库缺少示波器 {device_id}")
    if defn.instrument != "oscilloscope":
        raise ValueError(f"{device_id} 不是示波器：{defn.instrument}")
    return defn.to_config()


def _channel_snapshot(scope: Any) -> dict[int, dict[str, Any]]:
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
    return channels


def scope_snapshot(scope: Any, *, extra_fields: dict[str, Any] | None = None) -> dict[str, Any]:
    """读回示波器当前设置；extra_fields 供需要额外字段（存储深度等）的脚本追加。"""
    payload = dict(
        idn=scope.idn().strip(),
        timebase_scale=float(scope.get_timebase_scale()),
        timebase_delay=float(scope.get_timebase_delay()),
        trigger_mode=scope.get_trigger_mode().strip(),
        trigger_source=scope.get_trigger_source().strip(),
        trigger_slope=scope.get_trigger_slope().strip(),
        trigger_level=float(scope.get_trigger_level()),
        sampling_rate=float(scope.get_sampling_rate()),
    )
    if extra_fields:
        payload.update(extra_fields)
    payload["channels"] = _channel_snapshot(scope)
    return payload


def prepare_scope_channels(scope: Any, before: dict[str, Any], *, monitor_channel: int = 0,
                           monitor_scale: float = 0.5, monitor_offset: float = 0.0) -> dict[str, Any]:
    chosen = {}
    wanted = [PX_CHANNEL, TRIGGER_CHANNEL]
    if monitor_channel:
        wanted.append(int(monitor_channel))
    for ch in wanted:
        info = before["channels"].get(ch) or {}
        if not info.get("enabled"):
            default_scale = (0.2 if ch == PX_CHANNEL else float(monitor_scale) if ch == monitor_channel else 1.0)
            scope.set_channel_state(ch, True)
            scope.set_channel_scale(ch, default_scale)
            scope.set_channel_offset(ch, float(monitor_offset) if ch == monitor_channel else 0.0)
            scope.set_channel_coupling(ch, "DC")
            info = dict(enabled=True, scale=default_scale,
                        offset=float(monitor_offset) if ch == monitor_channel else 0.0, coupling="DC",
                        probe=1.0, impedance="ONEMeg", defaulted=True)
        if monitor_channel and ch == int(monitor_channel) and not info.get("defaulted"):
            scope.set_channel_scale(ch, float(monitor_scale))
            scope.set_channel_offset(ch, float(monitor_offset))
            info = dict(info, scale=float(monitor_scale), offset=float(monitor_offset))
        chosen[ch] = info
    return chosen


def acquisition_config(window_s: float, rate: float, channels: dict[int, dict[str, Any]],
                        trigger_level: float, enabled: set[int] | None = None) -> AcquisitionConfig:
    enabled_channels = set(enabled or {PX_CHANNEL, TRIGGER_CHANNEL})
    return AcquisitionConfig(
        sampling_rate=rate,
        sampling_time=window_s,
        channels=[
            ChannelConfig(number=ch,
                          enabled=ch in enabled_channels,
                          scale=float(channels[ch]["scale"]) if ch in channels else 1.0,
                          offset=float(channels[ch]["offset"]) if ch in channels else 0.0,
                          coupling=str(channels[ch].get("coupling", "DC")) if ch in channels else "DC",
                          probe=float(channels[ch].get("probe", 1.0)) if ch in channels else 1.0,
                          impedance=str(channels[ch].get("impedance", "ONEMeg")) if ch in channels else "ONEMeg")
            for ch in (1, 2, 3, 4)
        ],
        trigger=TriggerConfig(mode="AUTO", source=f"C{TRIGGER_CHANNEL}", slope="RISing", level=trigger_level),
        acquire_delay=0.1,
    )


def restore_scope(scope: Any, before: dict[str, Any]) -> list[str]:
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
        scope.set_trigger_level(before["trigger_level"])
        scope.set_timebase_scale(before["timebase_scale"])
        scope.set_timebase_delay(before["timebase_delay"])
    except Exception as exc:
        errors.append(f"恢复时基/触发: {exc}")
    return errors


def freeze_frame(scope: Any) -> None:
    """按示波器当前时基/深度冻结一帧（只布防-触发-停止，不读回）。"""
    scope.set_trigger_mode("SINGle")
    scope.trigger_run()
    if not scope.wait_for_trigger(0.02, 2.0):
        scope.set_trigger_mode("AUTO")
        scope.write(":TFORce")
        deadline = time.monotonic() + 5.0
        while scope.trigger_status() != "Stop":
            if time.monotonic() > deadline:
                raise TimeoutError("冻结帧等待 STOP 超时")
            time.sleep(0.05)
    scope.trigger_stop()
