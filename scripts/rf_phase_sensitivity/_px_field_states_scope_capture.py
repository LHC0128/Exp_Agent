"""px_field_states_scope 的阶段子模块：五态采集主流程编排与安全收尾。"""
from __future__ import annotations
import argparse
import traceback
from typing import Any
from hardware_gate import require_hardware_access, runtime_root
from oscilloscope import create_oscilloscope, create_scope_acquisition
from lab_workflows.common import load_safety_limits, validate_safety_limit
from lab_workflows.experiment_modules.rf_phase_sensitivity import preparation
from lab_workflows.experiment_modules.z_chain_common.keys import MAIN_FIELD_KEY
from lab_workflows.steps import DisconnectTarget, run_safety_shutdown
from lab_workflows.steps.coil_drive_chain import SafetyAbort
from _px_field_states_scope_common import MAX_MEMORY_POINTS, PUMP_CHANNEL, PUMP_DEVICE_ID
from _px_field_states_scope_common import PUMP_RESOURCE, PX_CHANNEL, STATES, STRONG_CONST_MA
from _px_field_states_scope_common import StudyContext, TRIGGER_CHANNEL, WEAK_CONST_MA
from _px_field_states_scope_common import _create_study_directory, _load_params
from _px_field_states_scope_devices import _connect_or_reuse_pump, _disable_rf, _set_pump_output
from _px_field_states_scope_scope import _acquisition_config, _capture_state
from _px_field_states_scope_scope import _prepare_scope_channels, _restore_scope, _scope_definition
from _px_field_states_scope_scope import _scope_snapshot
from _px_field_states_scope_analysis import analyze_study


def run_capture(args: argparse.Namespace) -> int:
    require_hardware_access("Px 五态时域对照测量")
    root = runtime_root()
    params = _load_params(root, args)
    for ma in (WEAK_CONST_MA, STRONG_CONST_MA):
        validate_safety_limit(MAIN_FIELD_KEY, ma, load_safety_limits(root))
    study_dir = _create_study_directory(root, args.tag)
    ctx = StudyContext(params, root, study_dir)
    ctx.save()
    state_records: dict[str, dict[str, Any]] = {}
    scope_device_id = args.scope_device

    pump_dev: Any = None
    scope: Any = None
    scope_before: dict[str, Any] | None = None
    pump_initial_on: bool | None = None
    capture_failed: BaseException | None = None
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
                f"王湾pump ({PUMP_RESOURCE}) CH{PUMP_CHANNEL} 当前为 OFF；请先开启泵浦光再启动 Px 对照测量"
            )

        # 示波器先连上并配置好，连不上就在改任何输出之前退出。
        scope_cfg = _scope_definition(ctx, scope_device_id)
        scope = create_oscilloscope(scope_cfg)
        scope.connect()
        scope_before = _scope_snapshot(scope)
        channels = _prepare_scope_channels(scope, scope_before)
        acq = create_scope_acquisition(scope, maximum_points=MAX_MEMORY_POINTS)
        if args.use_scope_config:
            # 尊重面板：时基与存储深度由操作者设定，采样率由仪器自行推导；不改设置，冻结读帧。
            args.trigger_tdiv = float(scope.get_timebase_scale())
            depth_text = scope.get_memory_depth().strip()
            if depth_text.upper() == "AUTO":
                raise ValueError("示波器存储深度仍为 AUTO；请先在面板设定固定深度（如 10k）后重跑")
            print(f"[阶段] 使用示波器现有配置：{args.trigger_tdiv*1e6:g} us/div、深度 {depth_text}、"
                  f"采样率 {float(scope.get_sampling_rate())/1e6:g} MSa/s（不改设置）", flush=True)
            config = None
        else:
            config = _acquisition_config(float(args.window), float(args.rate), channels, float(args.trigger_level))
            # DHO900 没有采样率写命令：深度取 AUTO，把上限设成「窗口 × 目标采样率」，
            # 由采集器按回读把深度压到该上限（与 z_chain_stability 同一套已验证路径）。
            acq.use_auto_depth(int(round(float(args.window) * float(args.rate))))
            acq.apply_config(config)
            print("[阶段] 示波器采集配置完成", flush=True)
        ctx.state["scope"] = dict(
            device_id=scope_device_id,
            before=scope_before,
            channels=channels,
            window_s=(float(args.trigger_tdiv) * 10.0 if args.use_scope_config else float(args.window)),
            rate_sa_s=(float(scope.get_sampling_rate()) if args.use_scope_config else float(args.rate)),
            frames=int(args.frames),
            trigger=dict(mode="AUTO", source=f"C{TRIGGER_CHANNEL}", slope="RISing", level=float(args.trigger_level)),
            pulse_period_s=1.0 / float(params.y_rf_freq_hz),
            px_channel=PX_CHANNEL,
            trigger_channel=TRIGGER_CHANNEL,
        )
        ctx.save()

        print("[阶段] 泵浦与示波器就绪，开始准备输出", flush=True)
        preparation.prepare_measurement(ctx)
        print("[阶段] 输出准备完成（脉冲链已布防、RF 已关闭）", flush=True)
        ctx.state["rf_control"] = _disable_rf(ctx)
        ctx.save()
        ctx.state["scope"] = dict(
            device_id=scope_device_id,
            before=scope_before,
            channels=channels,
            window_s=float(args.window),
            rate_sa_s=float(args.rate),
            frames=int(args.frames),
            trigger=dict(mode="AUTO", source=f"C{TRIGGER_CHANNEL}", slope="RISing", level=float(args.trigger_level)),
            pulse_period_s=1.0 / float(params.y_rf_freq_hz),
            px_channel=PX_CHANNEL,
            trigger_channel=TRIGGER_CHANNEL,
        )
        ctx.save()

        ctx.state["px_states"] = dict(order=[s.state_id for s in STATES], states={})
        for idx, spec in enumerate(STATES, 1):
            record = dict(label_zh=spec.label_zh, label_en=spec.label_en, pump_on=spec.pump_on,
                          z_on=spec.z_on, const_field_ma=spec.const_field_ma,
                          frames=[], scope=ctx.state["scope"])
            state_records[spec.state_id] = record
            ctx.state["px_states"]["states"][spec.state_id] = record
            print(f"[{idx}/{len(STATES)}] 切换状态 {spec.state_id}: {spec.label_zh}"
                  f"（{int(args.frames)} 帧 × {float(args.window) * 1e3:g} ms）", flush=True)
            _capture_state(ctx, acq, config, pump_dev, spec, args, record)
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
            disconnect_targets=(DisconnectTarget(str(i), dev) for i, dev in enumerate(devices))
        )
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
    print(f"完成采集与出图：{study_dir.root}")
    for state_id, item in summary["states"].items():
        print(f"  {state_id:14s} | mean={item['mean_v']:+.4e} V | std={item['std_v']:.3e} V | "
              f"p2p={item['peak_to_peak_v']:.3e} V")
    return 0
