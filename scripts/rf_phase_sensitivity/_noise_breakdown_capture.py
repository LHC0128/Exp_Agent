"""noise_breakdown_6states 的阶段子模块：六态采集主流程与干跑计划。"""
from __future__ import annotations
import argparse
import json
import math
from typing import Any
from hardware_gate import require_hardware_access, runtime_root
from lab_workflows.common import load_safety_limits, validate_safety_limit
from lab_workflows.experiment_modules.rf_phase_sensitivity import acquisition, preparation
from lab_workflows.experiment_modules.z_chain_common.keys import MAIN_FIELD_KEY
from lab_workflows.steps import DisconnectTarget, run_safety_shutdown
from lab_workflows.steps.coil_drive_chain import SafetyAbort, sleep
from _noise_breakdown_common import ALL_STATES, FOUR_STATES, PUMP_CHANNEL, PUMP_DEVICE_ID
from _noise_breakdown_common import PUMP_RESOURCE, StudyContext, _create_study_directory
from _noise_breakdown_common import _format_labels, _load_params
from _noise_breakdown_devices import _apply_noise_state, _connect_or_reuse_pump, _set_pump_output
from _noise_breakdown_analysis import analyze_study


def _dry_run(args: argparse.Namespace) -> int:
    """只校验参数与激励计划，不连接任何仪器、不创建目录。"""
    root = runtime_root()
    params = _load_params(root, args)
    const_z_ma = float(args.const_z_ma)
    if not math.isfinite(const_z_ma):
        raise ValueError(f"非法 Z 常数控制电流：{const_z_ma}")
    if not args.skip_const_z:
        validate_safety_limit(MAIN_FIELD_KEY, const_z_ma, load_safety_limits(root))
    active_specs = FOUR_STATES if args.skip_const_z else ALL_STATES
    print(f"[dry-run] 运行目录：{root}")
    print(f"[dry-run] Y 射频 {params.y_rf_freq_hz:g} Hz / {params.y_rf_vpp:g} Vpp（MFLI Out1 MF-MOD）")
    print(f"[dry-run] Z 控制 DG 直驱 {params.z_pulse_vpp:g} Vpp / {params.z_pulse_width_us:g} us，"
          f"估算峰值 {params.estimated_peak_current_ma:.1f} mA；主磁场 {params.main_field_current_ma:g} mA")
    print(f"[dry-run] 分段 {params.noise_n_avg} × {params.noise_duration_s:g} s，"
          f"温控恢复等待 {params.dynamic_temp_switch_on_lag_s:g} s，Welch {params.welch_segment_s:g} s")
    print(f"[dry-run] 状态数 {len(active_specs)}：{', '.join(spec.state_id for spec in active_specs)}")
    return 0


def run_capture(args: argparse.Namespace) -> int:
    require_hardware_access("六态射频相位噪声分解脚本")
    root = runtime_root()
    params = _load_params(root, args)
    const_z_ma = float(args.const_z_ma)
    if not math.isfinite(const_z_ma):
        raise ValueError(f"非法 Z 常数控制电流：{const_z_ma}")
    if not args.skip_const_z:
        validate_safety_limit(MAIN_FIELD_KEY, const_z_ma, load_safety_limits(root))
    active_specs = FOUR_STATES if args.skip_const_z else ALL_STATES
    tag = args.tag or ("noise_4states" if args.skip_const_z else "noise_6states")
    study_dir = _create_study_directory(root, tag)
    ctx = StudyContext(params, root, study_dir)
    ctx.save()

    pump_dev: Any = None
    pump_initial_on: bool | None = None
    capture_failed: BaseException | None = None
    try:
        preparation.connect_and_synchronize(ctx)
        pump_dev = _connect_or_reuse_pump(ctx)
        pump_initial_on = bool(pump_dev.get_output(channel=PUMP_CHANNEL))
        ctx.state["pump_control"] = dict(
            resource=PUMP_RESOURCE,
            device_id=PUMP_DEVICE_ID,
            channel=PUMP_CHANNEL,
            initial_output_on=pump_initial_on,
            restored=False,
        )
        ctx.save()
        if not pump_initial_on:
            raise SafetyAbort(
                f"王湾pump ({PUMP_RESOURCE}) CH{PUMP_CHANNEL} 当前为 OFF；"
                "请先开启泵浦光再启动六态噪声分解测量"
            )

        carrier = preparation.prepare_measurement(ctx)
        ctx.save()

        # A03 整周粗扫 + A04 局部 Eq.(2.2.2) 细化并更新工作点与解调相位。
        acquisition.phase_response(ctx, carrier)
        cal = acquisition.local_calibration(ctx, carrier)

        # 切换到 A05/A06 宽带 Demod 4 设置并回读核验。
        preparation.configure_dynamic_lockin(ctx, phase_deg=float(cal["lockin_phase_deg"]))
        dyn_lockin = acquisition.lockin_readback(ctx, dynamic=True)
        ctx.save()
        if ctx.params.system_settle_s > 0:
            sleep(ctx.params.system_settle_s)

        n_avg = int(ctx.params.noise_n_avg)
        seg_duration_s = float(ctx.params.noise_duration_s)
        temp_lag_s = float(ctx.params.dynamic_temp_switch_on_lag_s)
        ctx.state["noise_breakdown"] = dict(
            study_question="新链路（MFLI Y 射频 + DG 直驱 Z 控制场）下解调 Y 基带噪声的构成",
            order=[s.state_id for s in active_specs],
            const_z_ma=None if args.skip_const_z else const_z_ma,
            segment_duration_s=seg_duration_s,
            segments_per_state=n_avg,
            duration_s=seg_duration_s * n_avg,
            temp_switch_off_settle_s=float(ctx.params.system_settle_s),
            temp_switch_on_lag_s=temp_lag_s,
            settle_after_switch_s=float(args.settle_after_switch),
            z_drive=dict(
                mode="dg_direct",
                pulse_vpp=float(ctx.params.z_pulse_vpp),
                pulse_width_us=float(ctx.params.z_pulse_width_us),
                estimated_peak_current_ma=float(ctx.params.estimated_peak_current_ma),
                source_impedance_ohm=float(ctx.params.z_drive_source_impedance_ohm),
                amplifier_bypassed=True,
            ),
            states={},
        )
        for idx, spec in enumerate(active_specs, 1):
            label_zh, label_en = _format_labels(spec, const_z_ma)
            target_ma = const_z_ma if spec.main_field_mode == "const_z" else float(ctx.params.main_field_current_ma)
            print(
                f"[{idx}/{len(active_specs)}] 切换状态 {spec.state_id}: {label_zh} "
                f"({n_avg} 段 × {seg_duration_s:g} s（关温控期间采集），恢复温控后等 {temp_lag_s:g} s)",
                flush=True,
            )
            readbacks = _apply_noise_state(
                ctx,
                pump_dev,
                carrier,
                spec,
                const_z_ma=const_z_ma,
                settle_s=float(args.settle_after_switch),
            )
            state_record = dict(
                label_zh=label_zh,
                label_en=label_en,
                xy_label=spec.xy_label if n_avg == 1 else None,
                xy_labels=[],
                segments_requested=n_avg,
                segments_completed=0,
                pump_on=spec.pump_on,
                rf_on=spec.rf_on,
                z_control_on=spec.z_on,
                z_drive_mode="dg_direct",
                main_field_mode=spec.main_field_mode,
                main_field_target_ma=target_ma,
                main_field_ma=float(readbacks["gs200_current_ma"]),
                mean_x_v=None,
                mean_y_v=None,
                verified_readbacks=readbacks,
            )
            ctx.state["noise_breakdown"]["states"][spec.state_id] = state_record
            ctx.save()

            def _on_seg(done: int, total: int, _label: str, _mean_z: complex, labels: list[str], means: list[complex],
                        _state_id: str = spec.state_id, _rec: dict[str, Any] = state_record) -> None:
                mean_all = sum(means) / len(means)
                _rec["xy_labels"] = labels
                _rec["xy_label"] = labels[0] if total == 1 else None
                _rec["segments_completed"] = done
                _rec["mean_x_v"] = float(mean_all.real)
                _rec["mean_y_v"] = float(mean_all.imag)
                ctx.save()
                print(f"  [{_state_id}] 分段 {done}/{total} 完成（温控已恢复并等待 {temp_lag_s:g} s）", flush=True)

            acquisition.acquire_noise_segments(
                ctx,
                label_prefix=spec.xy_label.removesuffix("_xy"),
                count=n_avg,
                duration_s=seg_duration_s,
                lockin=dyn_lockin,
                recovery_wait_s=temp_lag_s,
                single_label=spec.xy_label,
                on_segment=_on_seg,
                source_mode=f"noise_breakdown_{spec.state_id}",
                state_id=spec.state_id,
                pump_on=spec.pump_on,
                rf_on=spec.rf_on,
                z_control_on=spec.z_on,
                z_drive_mode="dg_direct",
                main_field_mode=spec.main_field_mode,
                main_field_ma=float(readbacks["gs200_current_ma"]),
                carrier_command_deg=readbacks["carrier_command_deg"],
            )
        ctx.state["completion_status"] = "completed"
        ctx.save()
    except BaseException as exc:
        capture_failed = exc
        ctx.state["completion_status"] = "failed"
        ctx.state["failure_reason"] = str(exc)
    finally:
        # 收尾各项兜住中断（Ctrl+C 或代跑取消落在收尾里），记录后继续执行后续项，全部完成再重抛。
        cleanup_interrupt: KeyboardInterrupt | None = None
        pump_errors: list[str] = []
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
        prior_sd = ctx.state.get("safety_shutdown") or disconnect_report.to_dict()
        all_errors = [*pump_errors, *park_errors, *disconnect_report.errors]
        ctx.state["safety_shutdown"] = {
            **prior_sd,
            "completed": not all_errors,
            "errors": all_errors,
            "pump_errors": pump_errors,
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

    summary = analyze_study(study_dir.root, welch_segment_s=ctx.params.welch_segment_s)
    prefix = "noise_4states" if args.skip_const_z else "noise_breakdown"
    print(f"完成采集与 PSD 分析：{study_dir.root}")
    print(f"对照图：{study_dir.results / f'{prefix}_psd.png'}")
    print(f"构成图：{study_dir.results / f'{prefix}_budget.png'}")
    print(f"汇总：{json.dumps(summary['states'], ensure_ascii=False, indent=2)}")
    return 0
