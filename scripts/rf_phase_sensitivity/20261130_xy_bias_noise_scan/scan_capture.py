"""scan 的阶段子模块：采集主流程编排与安全收尾（拆分自 scan.py）。"""
from __future__ import annotations
import argparse
from typing import Any
from hardware_gate import require_hardware_access, runtime_root
from lab_workflows.experiment_modules.rf_phase_sensitivity import acquisition, preparation
from lab_workflows.steps import DisconnectTarget, run_safety_shutdown
from lab_workflows.steps.coil_drive_chain import SafetyAbort, sleep
import noise_breakdown_6states as nb
from scan_common import StudyContext
from scan_setup import _apply_condition, _conditions
from scan_analysis import analyze_study


def run_capture(args: argparse.Namespace) -> int:
    require_hardware_access("XY 静态偏置噪声扫描脚本")
    root = runtime_root()
    params = nb._load_params(root, args)
    study_dir = nb._create_study_directory(root, args.tag or "xy_bias_scan")
    ctx = StudyContext(params, root, study_dir)
    ctx.save()

    pump_dev: Any = None
    pump_initial_on: bool | None = None
    capture_failed: BaseException | None = None
    try:
        preparation.connect_and_synchronize(ctx)
        pump_dev = nb._connect_or_reuse_pump(ctx)
        pump_initial_on = bool(pump_dev.get_output(channel=nb.PUMP_CHANNEL))
        ctx.state["pump_control"] = dict(
            resource=nb.PUMP_RESOURCE,
            device_id=nb.PUMP_DEVICE_ID,
            channel=nb.PUMP_CHANNEL,
            initial_output_on=pump_initial_on,
            restored=False,
        )
        ctx.save()
        if not pump_initial_on:
            raise SafetyAbort(
                f"王湾pump ({nb.PUMP_RESOURCE}) CH{nb.PUMP_CHANNEL} 当前为 OFF；请先开启泵浦光"
            )

        carrier = preparation.prepare_measurement(ctx)
        ctx.save()

        # A03 整周粗扫 + A04 局部 K0：基准偏置 (0,0) 上把 Demod 4 对齐到工作点。
        acquisition.phase_response(ctx, carrier)
        cal = acquisition.local_calibration(ctx, carrier)
        preparation.configure_dynamic_lockin(ctx, phase_deg=float(cal["lockin_phase_deg"]))
        dyn_lockin = acquisition.lockin_readback(ctx, dynamic=True)
        ctx.save()
        if params.system_settle_s > 0:
            sleep(params.system_settle_s)

        conditions = _conditions()
        ctx.state["xy_bias_scan"] = dict(
            study_question="全开工作点 10–100 Hz 解调噪声是否随 X/Y 静态偏置（横向剩余磁场）变化",
            order=[cond["label"] for cond in conditions],
            segments_per_condition=int(args.n_avg),
            segment_duration_s=float(args.duration),
            temp_switch_off_settle_s=float(ctx.params.system_settle_s),
            temp_switch_on_lag_s=float(args.temp_lag),
            settle_s=float(args.settle),
            bias_note="X 偏置写 DG4000 X 通道 DC；Y 偏置写 MFLI Out1 sigouts/0/offset；单位 mV",
            z_drive=dict(mode="dg_direct", pulse_vpp=float(params.z_pulse_vpp),
                         pulse_width_us=float(params.z_pulse_width_us),
                         estimated_peak_current_ma=float(params.estimated_peak_current_ma)),
            conditions={},
        )
        for idx, cond in enumerate(conditions, 1):
            print(
                f"[{idx}/{len(conditions)}] 设置偏置 {cond['label']}：X={cond['x_mv']:+g} mV，"
                f"Y={cond['y_mv']:+g} mV（{args.n_avg} 段 × {args.duration:g} s，"
                f"恢复温控后等 {args.temp_lag:g} s）",
                flush=True,
            )
            readbacks = _apply_condition(ctx, carrier, cond, settle_s=float(args.settle))
            record = dict(
                label=cond["label"],
                group=cond["group"],
                x_bias_mv=float(cond["x_mv"]),
                y_bias_mv=float(cond["y_mv"]),
                x_bias_v=float(readbacks["x_verify"]["x_bias_v"]),
                y_bias_v=float(readbacks["y_verify"]["y_bias_v"]),
                xy_labels=[],
                segments_requested=int(args.n_avg),
                segments_completed=0,
                mean_x_v=None,
                mean_y_v=None,
                verified_readbacks=readbacks,
            )
            ctx.state["xy_bias_scan"]["conditions"][cond["label"]] = record
            ctx.save()

            def _on_seg(done: int, total: int, _label: str, _mean_z: complex, labels: list[str],
                        means: list[complex], _rec: dict[str, Any] = record) -> None:
                mean_all = sum(means) / len(means)
                _rec["xy_labels"] = labels
                _rec["segments_completed"] = done
                _rec["mean_x_v"] = float(mean_all.real)
                _rec["mean_y_v"] = float(mean_all.imag)
                ctx.save()
                print(f"  [{_rec['label']}] 分段 {done}/{total} 完成", flush=True)

            acquisition.acquire_noise_segments(
                ctx,
                label_prefix=f"bias_{idx:02d}",
                count=int(args.n_avg),
                duration_s=float(args.duration),
                lockin=dyn_lockin,
                recovery_wait_s=float(args.temp_lag),
                on_segment=_on_seg,
                source_mode="xy_bias_noise_scan",
                x_bias_mv=float(cond["x_mv"]),
                y_bias_mv=float(cond["y_mv"]),
            )
        ctx.state["completion_status"] = "completed"
        ctx.save()
    except BaseException as exc:
        capture_failed = exc
        ctx.state["completion_status"] = "failed"
        ctx.state["failure_reason"] = str(exc)
    finally:
        cleanup_interrupt: KeyboardInterrupt | None = None
        pump_errors: list[str] = []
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

    summary = analyze_study(study_dir.root)
    print(f"完成采集与分析：{study_dir.root}")
    print(f"Y PSD 对照图：{study_dir.results / 'xy_bias_psd.png'}")
    print(f"噪声 vs 偏置图：{study_dir.results / 'xy_bias_noise.png'}")
    print(f"表格：{study_dir.results / 'xy_bias_scan.csv'}、{study_dir.results / 'xy_bias_psd.csv'}")
    return 0
