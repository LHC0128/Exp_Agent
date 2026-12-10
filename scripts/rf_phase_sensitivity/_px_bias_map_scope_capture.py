"""px_bias_map_scope 的阶段子模块：二维扫描主流程编排与摘要打印。"""
from __future__ import annotations
import argparse
import time
import traceback
from typing import Any
import numpy as np
from hardware_gate import require_hardware_access, runtime_root
from oscilloscope import create_oscilloscope, create_scope_acquisition
from lab_workflows.common import load_safety_limits, validate_safety_limit
from lab_workflows.experiment_modules.rf_phase_sensitivity import preparation
from lab_workflows.steps import DisconnectTarget, run_safety_shutdown
from lab_workflows.steps.coil_drive_chain import SafetyAbort
from _px_bias_map_scope_common import DHO_DEPTHS, MAX_MEMORY_POINTS, PUMP_CHANNEL, PUMP_DEVICE_ID
from _px_bias_map_scope_common import PUMP_RESOURCE, PX_CHANNEL, StudyContext, TRIGGER_CHANNEL
from _px_bias_map_scope_common import X_KEY, Y_KEY, _create_study_directory, _grid, _load_params
from _px_bias_map_scope_devices import _connect_or_reuse_pump, _set_bias, _set_pump_output
from _px_bias_map_scope_scope import _acquisition_config, _capture_point, _prepare_scope_channels
from _px_bias_map_scope_scope import _restore_scope, _scope_definition, _scope_snapshot
from _px_bias_map_scope_analysis import analyze_study


def run_capture(args: argparse.Namespace) -> int:
    require_hardware_access("Px X/Y 偏置二维扫描")
    root = runtime_root()
    params = _load_params(root)
    if args.drift_control:
        x_grid = np.asarray([float(args.drift_x)])
        y_grid = np.asarray([float(args.drift_y)])
        repeats = int(args.drift_points)
        if not 2 <= repeats <= 200:
            raise ValueError(f"漂移对照点数 {repeats} 不合法（需 2--200）")
    else:
        x_grid = _grid(*args.x_range, args.x_step)
        y_grid = _grid(*args.y_range, args.y_step)
        repeats = 1
    limits = load_safety_limits(root)
    for value in (float(x_grid.min()), float(x_grid.max())):
        validate_safety_limit(X_KEY, value, limits)
    for value in (float(y_grid.min()), float(y_grid.max())):
        validate_safety_limit(Y_KEY, value, limits)
    study_dir = _create_study_directory(root, args.tag)
    ctx = StudyContext(params, root, study_dir)
    ctx.state["grid"] = dict(x_values=[float(v) for v in x_grid], y_values=[float(v) for v in y_grid], unit="V")
    ctx.state["drift_control"] = dict(enabled=bool(args.drift_control), points=repeats,
                                      x_v=float(x_grid[0]), y_v=float(y_grid[0]))
    ctx.state["scope"] = {}
    ctx.save()

    pump_dev: Any = None
    scope: Any = None
    scope_before: dict[str, Any] | None = None
    pump_initial_on: bool | None = None
    capture_failed: BaseException | None = None
    points: list[dict[str, Any]] = []
    try:
        preparation.connect_and_synchronize(ctx)
        print("[阶段] 设备连接与时钟同步完成", flush=True)
        pump_dev = _connect_or_reuse_pump(ctx)
        pump_initial_on = bool(pump_dev.get_output(channel=PUMP_CHANNEL))
        ctx.state["pump_control"] = dict(resource=PUMP_RESOURCE, device_id=PUMP_DEVICE_ID,
                                         channel=PUMP_CHANNEL, initial_output_on=pump_initial_on, restored=False)
        ctx.save()
        if not pump_initial_on:
            raise SafetyAbort(
                f"王湾pump ({PUMP_RESOURCE}) CH{PUMP_CHANNEL} 当前为 OFF；请先开启泵浦光再启动偏置扫描"
            )

        scope_cfg = _scope_definition(ctx, args.scope_device)
        scope = create_oscilloscope(scope_cfg)
        scope.connect()
        scope_before = _scope_snapshot(scope)
        monitor_ch = int(getattr(args, "monitor_channel", 0) or 0)
        if monitor_ch in (PX_CHANNEL, TRIGGER_CHANNEL):
            raise ValueError(f"监视通道 CH{monitor_ch} 与 Px/触发通道冲突")
        channels = _prepare_scope_channels(scope, scope_before, monitor_channel=monitor_ch,
                                           monitor_scale=float(args.monitor_scale),
                                           monitor_offset=float(args.monitor_offset))
        enabled = {PX_CHANNEL, TRIGGER_CHANNEL} | ({monitor_ch} if monitor_ch else set())
        acq = create_scope_acquisition(scope, maximum_points=MAX_MEMORY_POINTS)
        if args.use_scope_config:
            # 尊重面板：时基与存储深度由操作者在示波器上设定，采样率由仪器自己推出来；不改任何设置，直接冻结读帧。
            args.trigger_tdiv = float(scope.get_timebase_scale())
            depth_text = scope.get_memory_depth().strip()
            actual_rate = float(scope.get_sampling_rate())
            if depth_text.upper() == "AUTO":
                raise ValueError("示波器存储深度仍为 AUTO；请先在面板设定固定深度（如 10k）后重跑")
            print(f"[阶段] 使用示波器现有配置：{args.trigger_tdiv*1e6:g} us/div、深度 {depth_text}、"
                  f"采样率 {actual_rate/1e6:g} MSa/s（不改设置）", flush=True)
            config = None
        else:
            config = _acquisition_config(float(args.window), float(args.rate), channels,
                                         float(args.trigger_level), enabled=enabled)
            depth_cap = int(round(float(args.window) * float(args.rate)))
            if depth_cap in DHO_DEPTHS:
                # 窗口 × 采样率落在合法深度档时走严格深度：直接写 MDEPth/SRATe，不经过 AUTO 上限协商，
                # 避免回退到 62.5 万点（线圈驱动链路实验用的就是这条 1 万点的路径）。
                print(f"[阶段] 严格深度 {depth_cap} 点（{float(args.rate)/1e6:g} MSa/s）", flush=True)
            else:
                acq.use_auto_depth(depth_cap)
            acq.apply_config(config)
        print("[阶段] 示波器采集配置完成", flush=True)
        ctx.state["scope"] = dict(
            device_id=args.scope_device, before=scope_before, channels=channels,
            window_s=(float(args.trigger_tdiv) * 10.0 if args.use_scope_config else float(args.window)),
            rate_sa_s=(float(scope.get_sampling_rate()) if args.use_scope_config else float(args.rate)),
            frames=int(args.frames),
            trigger=dict(mode="AUTO", source=f"C{TRIGGER_CHANNEL}", slope="RISing", level=float(args.trigger_level)),
            pulse_period_s=1.0 / float(params.y_rf_freq_hz),
            px_channel=PX_CHANNEL, trigger_channel=TRIGGER_CHANNEL,
            monitor=dict(channel=monitor_ch, scale=float(args.monitor_scale), offset=float(args.monitor_offset)),
            actual=(dict(points=int(scope.get_actual_points()),
                         sample_rate_sa_s=float(scope.get_sampling_rate()),
                         timebase_s_div=float(scope.get_timebase_scale()))
                    if args.use_scope_config else
                    dict(points=int(acq._snapshot["actual_points"]),  # noqa: SLF001
                         sample_rate_sa_s=float(acq._snapshot["actual_sample_rate_sa_s"]),
                         timebase_s_div=float(acq._snapshot["actual_timebase_s_div"]))),
        )
        ctx.save()

        print("[阶段] 准备输出（脉冲链布防、RF 关闭）", flush=True)
        preparation.prepare_measurement(ctx)
        dev = ctx.devices["hf2"].device_id
        if int(ctx.devices["hf2"].get_int(f"/{dev}/sigouts/0/on")) != 0:
            ctx.devices["hf2"].set_int(f"/{dev}/sigouts/0/on", 0)
            ctx.devices["hf2"].sync()
        rf_off = int(ctx.devices["hf2"].get_int(f"/{dev}/sigouts/0/on"))
        if rf_off != 0:
            raise SafetyAbort(f"MFLI Out1 未回读为 OFF：{rf_off}")
        ctx.state["rf_control"] = dict(output_on=False)
        ctx.save()
        print("[阶段] 输出准备完成（脉冲开、RF 关），开始扫描", flush=True)

        interleave = bool(getattr(args, "interleave", False)) and not bool(args.drift_control)
        ref_every = max(1, int(getattr(args, "ref_every", 2)))
        seq: list[tuple[str, int, int, int, float, float]] = []
        if interleave:
            counter = 0
            for ix, x_v in enumerate(x_grid):
                for iy, y_v in enumerate(y_grid):
                    for rep in range(repeats):
                        if counter % ref_every == 0:
                            seq.append(("ref", -1, -1, 0, 0.0, 0.0))
                        seq.append(("point", ix, iy, rep, float(x_v), float(y_v)))
                        counter += 1
            seq.append(("ref", -1, -1, 0, 0.0, 0.0))
            ctx.state["interleave"] = dict(enabled=True, ref_every=ref_every, ref_point=[0.0, 0.0],
                                           repeats=repeats)
            ctx.save()
            print(f"[阶段] 交错参考点模式：每 {ref_every} 个偏置点插一次 (0,0)，共 {len(seq)} 次采集", flush=True)
        else:
            for ix, x_v in enumerate(x_grid):
                for iy, y_v in enumerate(y_grid):
                    for rep in range(repeats):
                        seq.append(("point", ix, iy, rep, float(x_v), float(y_v)))
        total = len(seq)
        done = 0
        ref_counter = 0
        t_first: float | None = None
        for kind, ix, iy, rep, x_v, y_v in seq:
            done += 1
            if kind == "ref":
                label = f"ref{ref_counter:02d}"
                ref_counter += 1
                shown = "参考点 X=+0.000 V, Y=+0.000 V"
            else:
                label = f"d{rep:02d}" if repeats > 1 else f"x{ix:02d}_y{iy:02d}"
                shown = (f"X={x_v:+.3f} V, Y={y_v:+.3f} V"
                         f"{'' if repeats == 1 else f'（第 {rep + 1}/{repeats} 次）'}")
            t_start = time.time()
            if t_first is None:
                t_first = t_start
            record = dict(label=label, x_v=float(x_v), y_v=float(y_v), rep=rep, kind=kind,
                          t_start=t_start, elapsed_s=t_start - t_first,
                          frames=[], readbacks={})
            points.append(record)
            print(f"[{done}/{total}] {shown}", flush=True)
            _capture_point(ctx, acq, config, float(x_v), float(y_v), args, record)
            record["done"] = True
            record["t_end"] = time.time()
            ctx.state["points"] = points
            ctx.save()
        ctx.state["completion_status"] = "completed"
        ctx.save()
    except BaseException as exc:
        capture_failed = exc
        ctx.state["completion_status"] = "failed"
        ctx.state["failure_reason"] = f"{type(exc).__name__}: {exc}"
        traceback.print_exc()
    finally:
        cleanup_interrupt: KeyboardInterrupt | None = None
        pump_errors: list[str] = []
        bias_errors: list[str] = []
        scope_errors: list[str] = []
        if pump_dev is not None and pump_initial_on is not None:
            try:
                restored = _set_pump_output(pump_dev, pump_initial_on)
                ctx.state["pump_control"]["restored"] = True
                ctx.state["pump_control"]["restored_output_on"] = restored
            except (Exception, KeyboardInterrupt) as exc:
                if isinstance(exc, KeyboardInterrupt):
                    cleanup_interrupt = cleanup_interrupt or exc
                pump_errors.append(f"恢复 王湾pump CH{PUMP_CHANNEL} 失败：{exc}")
        if ctx.devices.get("signals") is not None and ctx.active:
            for role in ("x", "y"):
                try:
                    _set_bias(ctx, role, 0.0)
                    ctx.state[f"{role}_bias_restored"] = True
                except (Exception, KeyboardInterrupt) as exc:
                    if isinstance(exc, KeyboardInterrupt):
                        cleanup_interrupt = cleanup_interrupt or exc
                    bias_errors.append(f"X/Y 偏置归零失败（{role}）：{exc}")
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
            disconnect_targets=(DisconnectTarget(str(i), dev) for i, dev in enumerate(devices))
        )
        if scope is not None:
            try:
                scope.disconnect()
            except Exception as exc:
                scope_errors.append(f"断开示波器: {exc}")
        prior = ctx.state.get("safety_shutdown") or disconnect_report.to_dict()
        all_errors = [*pump_errors, *bias_errors, *scope_errors, *park_errors, *disconnect_report.errors]
        ctx.state["safety_shutdown"] = {
            **prior,
            "completed": not all_errors,
            "errors": all_errors,
            "pump_errors": pump_errors,
            "bias_errors": bias_errors,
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
    print(f"完成采集与出图：{study_dir.root}")
    _print_summary(summary)
    return 0


# ---------------------------------------------------------------- 命令行


def _print_summary(summary: dict[str, Any]) -> None:
    mode = summary.get("mode")
    if mode == "drift_control":
        print(f" 漂移对照：首点 {summary['sync_p2p_first_mv']:.1f} mV → 末点 "
              f"{summary['sync_p2p_last_mv']:.1f} mV，τ = {summary['decay_tau_min']:.1f} min"
              f"（R²={summary['decay_r2']:.3f}）")
    elif mode == "interleave":
        print(f" 时间背景：τ = {summary['decay_tau_min']:.1f} min（R²={summary['decay_r2']:.3f}），"
              f"参考点 {summary['ref_points']} 个")
        print(f" 归一化响应最小 {summary['ratio_min']:.2f} 于 X={summary['ratio_min_x_v'] * 1e3:+.0f} mV、"
              f"Y={summary['ratio_min_y_v'] * 1e3:+.0f} mV；最大 {summary['ratio_max']:.2f} 于 "
              f"X={summary['ratio_max_x_v'] * 1e3:+.0f} mV、Y={summary['ratio_max_y_v'] * 1e3:+.0f} mV")
    else:
        print(f" 5 kHz 同步 p2p 范围：{summary['sync_p2p_min_v']:.3e} … {summary['sync_p2p_max_v']:.3e} V")
        print(f" 去同步残差 std 范围：{summary['residual_std_min_v']:.3e} … {summary['residual_std_max_v']:.3e} V")
