"""px_bias_map_scope 的阶段子模块：DHO 通道设置、冻结读帧与单点采集。"""
from __future__ import annotations
import argparse
import time
from typing import Any
import numpy as np
from sds_acquisition.config import AcquisitionConfig, ChannelConfig, TriggerConfig
from lab_workflows.experiment_modules.rf_phase_sensitivity import preparation
from lab_workflows.instrument_config import load_device_definitions
from lab_workflows.steps.coil_drive_chain import sleep
from _px_bias_map_scope_common import PX_CHANNEL, StudyContext, TRIGGER_CHANNEL
from _px_bias_map_scope_devices import _set_bias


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
        except Exception as exc:
            channels[ch] = {"error": str(exc)}
    return dict(
        idn=scope.idn().strip(),
        timebase_scale=float(scope.get_timebase_scale()),
        timebase_delay=float(scope.get_timebase_delay()),
        trigger_mode=scope.get_trigger_mode().strip(),
        trigger_source=scope.get_trigger_source().strip(),
        trigger_slope=scope.get_trigger_slope().strip(),
        trigger_level=float(scope.get_trigger_level()),
        sampling_rate=float(scope.get_sampling_rate()),
        channels=channels,
    )


def _prepare_scope_channels(scope: Any, before: dict[str, Any], *, monitor_channel: int = 0,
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


def _acquisition_config(window_s: float, rate: float, channels: dict[int, dict[str, Any]],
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
        scope.set_trigger_level(before["trigger_level"])
        scope.set_timebase_scale(before["timebase_scale"])
        scope.set_timebase_delay(before["timebase_delay"])
    except Exception as exc:
        errors.append(f"恢复时基/触发: {exc}")
    return errors


# ---------------------------------------------------------------- 采集



def _freeze_frame(scope: Any) -> None:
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


def _read_frozen(acq: Any, tdiv: float) -> tuple[Any, Any]:
    """读取已经冻结的帧；此时温控已恢复，读回不占用关温控窗口。"""
    return acq.acquire_channel(PX_CHANNEL, tdiv), acq.acquire_channel(TRIGGER_CHANNEL, tdiv)


def _capture_point(ctx: StudyContext, acq: Any, config: AcquisitionConfig | None, x_v: float, y_v: float,
                   args: argparse.Namespace, record: dict[str, Any]) -> None:
    record["readbacks"] = dict(x=_set_bias(ctx, "x", x_v), y=_set_bias(ctx, "y", y_v))
    ctx.save()
    if float(args.settle) > 0:
        sleep(float(args.settle))
    per_frame = bool(config is None and getattr(args, "temp_per_frame", True))
    if not per_frame:
        preparation.write_temperature(ctx, False)
    try:
        if not per_frame:
            sleep(float(args.temp_off_settle))
        for frame in range(int(args.frames)):
            if config is None:
                if per_frame:
                    # 只为“冻结瞬间”关温控：稳定 → 冻结 → 立即恢复，读回在温控恢复后进行。
                    preparation.write_temperature(ctx, False)
                    sleep(float(args.temp_off_settle))
                    t_off = time.monotonic()
                    try:
                        _freeze_frame(acq._inst)  # noqa: SLF001
                    finally:
                        preparation.write_temperature(ctx, True)
                    off_window = time.monotonic() - t_off
                    record.setdefault("temp_off_windows_s", []).append(off_window)
                px, trig = _read_frozen(acq, float(args.trigger_tdiv))
                if per_frame:
                    # 恢复窗口固定为 --temp-lag（默认 1 s），关闭时长另行记录。
                    recover = float(args.temp_lag)
                    if recover > 0:
                        sleep(recover)
                    record.setdefault("temp_recover_windows_s", []).append(recover)
            else:
                acq.start_acquisition(config)
                acq.stop_acquisition()
                px = acq.acquire_channel(PX_CHANNEL, config.timebase_scale)
                trig = acq.acquire_channel(TRIGGER_CHANNEL, config.timebase_scale)
            payload = dict(t_px=px.time, v_px=px.voltage, t_trigger=trig.time, v_trigger=trig.voltage,
                           x_v=float(x_v), y_v=float(y_v), frame=frame,
                           sampling_rate=1.0 / float(px.preamble_dict["xincrement"]),
                           point_num=int(px.preamble_dict["points"]))
            monitor_ch = int(getattr(args, "monitor_channel", 0) or 0)
            if monitor_ch:
                mon = acq.acquire_channel(monitor_ch,
                                          config.timebase_scale if config is not None else float(args.trigger_tdiv))
                payload.update(t_mon=mon.time, v_mon=mon.voltage, monitor_channel=monitor_ch)
            path = ctx.directory.raw / f"{record['label']}_frame{frame:02d}.npz"
            np.savez_compressed(path, **payload)
            record["frames"].append(path.relative_to(ctx.directory.root).as_posix())
            ctx.save()
    finally:
        if not per_frame:
            preparation.write_temperature(ctx, True)
            sleep(float(args.temp_lag))
