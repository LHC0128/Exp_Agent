"""px_field_states_scope 的阶段子模块：DHO 通道设置、冻结读帧与单态采集。"""
from __future__ import annotations
import argparse
import time
from typing import Any
import numpy as np
from sds_acquisition.config import AcquisitionConfig
from lab_workflows.experiment_modules.rf_phase_sensitivity import preparation
from lab_workflows.steps.coil_drive_chain import sleep
from _px_field_states_scope_common import PX_CHANNEL, StateSpec, StudyContext, TRIGGER_CHANNEL
from _px_field_states_scope_devices import _apply_state
from _rf_scope_scope import acquisition_config as _acquisition_config
from _rf_scope_scope import freeze_frame as _freeze_frame
from _rf_scope_scope import prepare_scope_channels as _prepare_scope_channels
from _rf_scope_scope import restore_scope as _restore_scope
from _rf_scope_scope import scope_definition as _scope_definition
from _rf_scope_scope import scope_snapshot as _scope_snapshot


# ---------------------------------------------------------------- 采集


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
