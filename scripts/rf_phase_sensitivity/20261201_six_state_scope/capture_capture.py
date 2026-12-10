"""capture 的阶段子模块：干跑计划、六态逐帧采集与主流程编排（拆分自 capture.py）。"""
from __future__ import annotations
import argparse
import math
import time
from pathlib import Path
from typing import Any
import numpy as np
from hardware_gate import require_hardware_access, runtime_root
from oscilloscope import create_oscilloscope, create_scope_acquisition
from lab_workflows.common import load_safety_limits, validate_safety_limit
from lab_workflows.experiment_modules.rf_phase_sensitivity import acquisition, preparation
from lab_workflows.experiment_modules.z_chain_common.keys import MAIN_FIELD_KEY
from lab_workflows.steps import DisconnectTarget, run_safety_shutdown
from lab_workflows.steps.coil_drive_chain import SafetyAbort, sleep
import noise_breakdown_6states as nb
from capture_common import CHANNELS, CH_CONTROL, CH_DETECTOR, CH_TRIGGER, DEFAULT_TRIGGER_LEVEL_V
from capture_common import StudyContext
from capture_scope import _configure_scope, _freeze_frame, _prepare_scope_channels, _restore_scope
from capture_scope import _scope_definition, _scope_snapshot
from capture_analysis import analyze_study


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
