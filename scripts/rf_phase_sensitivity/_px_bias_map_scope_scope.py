"""px_bias_map_scope 的阶段子模块：DHO 通道设置、冻结读帧与单点采集。"""
from __future__ import annotations
import argparse
import time
from typing import Any
import numpy as np
from sds_acquisition.config import AcquisitionConfig
from lab_workflows.experiment_modules.rf_phase_sensitivity import preparation
from lab_workflows.steps.coil_drive_chain import sleep
from _px_bias_map_scope_common import PX_CHANNEL, StudyContext, TRIGGER_CHANNEL
from _px_bias_map_scope_devices import _set_bias
from _rf_scope_scope import acquisition_config as _acquisition_config
from _rf_scope_scope import freeze_frame as _freeze_frame
from _rf_scope_scope import prepare_scope_channels as _prepare_scope_channels
from _rf_scope_scope import restore_scope as _restore_scope
from _rf_scope_scope import scope_definition as _scope_definition
from _rf_scope_scope import scope_snapshot as _scope_snapshot


# ---------------------------------------------------------------- 采集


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
