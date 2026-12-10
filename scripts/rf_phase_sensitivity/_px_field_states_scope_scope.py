"""px_field_states_scope 的阶段子模块：DHO 通道设置、冻结读帧与单态采集。"""
from __future__ import annotations
import argparse
import time
from typing import Any
import numpy as np
from sds_acquisition.config import AcquisitionConfig, ChannelConfig, TriggerConfig
from lab_workflows.experiment_modules.rf_phase_sensitivity import preparation
from lab_workflows.instrument_config import load_device_definitions
from lab_workflows.steps.coil_drive_chain import sleep
from _px_field_states_scope_common import PX_CHANNEL, StateSpec, StudyContext, TRIGGER_CHANNEL
from _px_field_states_scope_devices import _apply_state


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


def _prepare_scope_channels(scope: Any, before: dict[str, Any]) -> dict[str, Any]:
    """启用 CH1/CH3，并用仪器当前档位；关闭时按 Px 常见幅度给保守默认值。"""
    chosen = {}
    for ch in (PX_CHANNEL, TRIGGER_CHANNEL):
        info = before["channels"].get(ch) or {}
        if not info.get("enabled"):
            default_scale = 0.2 if ch == PX_CHANNEL else 1.0
            scope.set_channel_state(ch, True)
            scope.set_channel_scale(ch, default_scale)
            scope.set_channel_offset(ch, 0.0)
            scope.set_channel_coupling(ch, "DC")
            info = dict(enabled=True, scale=default_scale, offset=0.0, coupling="DC",
                        probe=1.0, impedance="ONEMeg", defaulted=True)
        chosen[ch] = info
    return chosen


def _acquisition_config(window_s: float, rate: float, channels: dict[int, dict[str, Any]],
                        trigger_level: float) -> AcquisitionConfig:
    return AcquisitionConfig(
        sampling_rate=rate,
        sampling_time=window_s,
        channels=[
            ChannelConfig(number=ch,
                          enabled=ch in {PX_CHANNEL, TRIGGER_CHANNEL},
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


def _capture_state(ctx: StudyContext, acq: Any, config: AcquisitionConfig | None, pump_dev: Any, spec: StateSpec,
                   args: argparse.Namespace, state_record: dict[str, Any]) -> None:
    readbacks = _apply_state(ctx, pump_dev, spec, settle_s=float(args.settle))
    state_record["readbacks"] = readbacks
    ctx.save()
    frozen = config is None
    for frame in range(int(args.frames)):
        preparation.write_temperature(ctx, False)
        sleep(float(args.temp_off_settle))
        t_off = time.monotonic()
        try:
            if frozen:
                _freeze_frame(acq._inst)  # noqa: SLF001
            else:
                acq.start_acquisition(config)
                acq.stop_acquisition()
        finally:
            preparation.write_temperature(ctx, True)
        off_window = time.monotonic() - t_off
        state_record.setdefault("temp_off_windows_s", []).append(off_window)
        tdiv = float(args.trigger_tdiv) if frozen else config.timebase_scale
        px = acq.acquire_channel(PX_CHANNEL, tdiv)
        trig = acq.acquire_channel(TRIGGER_CHANNEL, tdiv)
        if frame == 0:
            print(f"  [{spec.state_id}] 实际采样 {1.0 / float(px.preamble_dict['xincrement']) / 1e6:g} MSa/s，"
                  f"{int(px.preamble_dict['points'])} 点/帧", flush=True)
        path = ctx.directory.raw / f"{spec.state_id}_frame{frame:02d}.npz"
        np.savez_compressed(
            path,
            t_px=px.time,
            v_px=px.voltage,
            t_trigger=trig.time,
            v_trigger=trig.voltage,
            state_id=spec.state_id,
            frame=frame,
            sampling_rate=1.0 / float(px.preamble_dict["xincrement"]),
            point_num=int(px.preamble_dict["points"]),
            px_scale=float(state_record["scope"]["channels"][PX_CHANNEL]["scale"]),
            trigger_level=(float(config.trigger.level) if config is not None else float(args.trigger_level)),
        )
        state_record["frames"].append(dict(path=path.relative_to(ctx.directory.root).as_posix(),
                                           point_num=int(px.preamble_dict["points"])))
        ctx.save()
        print(f"  [{spec.state_id}] 帧 {frame + 1}/{int(args.frames)} 已保存（{path.name}）", flush=True)
        recover = max(off_window * 1.2, float(args.temp_lag))
        sleep(recover)
        state_record.setdefault("temp_recover_windows_s", []).append(recover)
