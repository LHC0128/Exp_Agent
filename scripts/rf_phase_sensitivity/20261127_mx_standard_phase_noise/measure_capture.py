"""measure 的阶段子模块：采集主流程编排与安全收尾（拆分自 measure.py）。"""
from __future__ import annotations
import argparse
import json
from typing import Any
import numpy as np
from hardware_gate import require_hardware_access, runtime_root
from lab_workflows.common import load_safety_limits, validate_safety_limit
from lab_workflows.experiment_modules.rf_phase_sensitivity import acquisition, preparation
from lab_workflows.experiment_modules.z_chain_common.keys import MAIN_FIELD_KEY
from lab_workflows.steps import DisconnectTarget, run_safety_shutdown
from lab_workflows.steps.coil_drive_chain import SafetyAbort, sleep
from measure_common import FINE_POINT_S, PUMP_CHANNEL, PUMP_DEVICE_ID, PUMP_RESOURCE, StudyContext
from measure_common import _create_study_directory, _load_params, gs200_current_for_frequency_ma
from measure_devices import _connect_or_reuse_pump, _disable_z, _set_main_field_ma, _set_pump_output
from measure_carrier import _carrier_set_phase, _carrier_verify, _prepare_standard_chain
from measure_scan import _capture_noise, _fine_scan, _scan_phase, choose_working_point, circle_fit
from measure_scan import fine_scan_slope
from measure_analysis import analyze_study


def run_capture(args: argparse.Namespace) -> int:
    require_hardware_access("Mx 标准射频相位噪声脚本")
    root = runtime_root()
    params = _load_params(root, args)
    grid = [float(v) for v in (args.grid_deg or list(np.arange(0.0, 360.0, 15.0)))]
    if len(grid) < 6:
        raise ValueError(f"相图相位点数过少：{len(grid)}")
    current_ma = gs200_current_for_frequency_ma(params.y_rf_freq_hz, args.k_hz_per_ma, args.b_hz)
    validate_safety_limit(MAIN_FIELD_KEY, current_ma, load_safety_limits(root))

    study_dir = _create_study_directory(root, args.tag or "mx_std_phase_noise")
    ctx = StudyContext(params, root, study_dir)
    ctx.state.update(main_field_current_ma=float(current_ma),
                     gs200_target_ma=float(current_ma),
                     calibration_formula=dict(k_hz_per_ma=float(args.k_hz_per_ma), b_hz=float(args.b_hz)),
                     phase_grid_deg=list(grid),
                     Y_RF_FREQ_HZ=float(params.y_rf_freq_hz),
                     Y_RF_VPP=float(params.y_rf_vpp),
                     WELCH_SEGMENT_S=float(params.welch_segment_s))
    ctx.outputs["主磁场"] = f"GS200 {current_ma:.4f} mA（由 f={params.y_rf_freq_hz:g} Hz 与标定式反算）"
    ctx.save()
    print(f"研究目录：{study_dir.root}", flush=True)
    print(f"GS200 目标电流：{current_ma:.4f} mA（K={args.k_hz_per_ma:g} Hz/mA，b={args.b_hz:g} Hz，"
          f"f={params.y_rf_freq_hz:g} Hz）", flush=True)

    pump_dev: Any = None
    pump_initial_on: bool | None = None
    capture_failed: BaseException | None = None
    try:
        preparation.connect_and_synchronize(ctx)
        pump_dev = _connect_or_reuse_pump(ctx)
        pump_initial_on = bool(pump_dev.get_output(channel=PUMP_CHANNEL))
        ctx.state["pump_control"] = dict(resource=PUMP_RESOURCE, device_id=PUMP_DEVICE_ID,
                                         channel=PUMP_CHANNEL, initial_output_on=pump_initial_on,
                                         restored=False)
        ctx.save()
        if not pump_initial_on:
            raise SafetyAbort(f"王湾pump ({PUMP_RESOURCE}) CH{PUMP_CHANNEL} 当前为 OFF；请先开启泵浦光")

        carrier = _prepare_standard_chain(ctx)
        ctx.save()
        _disable_z(ctx)
        readback = _set_main_field_ma(ctx, current_ma)
        ctx.state["readbacks"] = dict(gs200=readback, carrier=_carrier_verify(ctx, carrier, output=True))
        ctx.save()
        if params.system_settle_s > 0:
            sleep(params.system_settle_s)

        print(f"开始整周相位扫描：{len(grid)} 点 x {params.static_point_duration_s:g} s", flush=True)
        _, phasors, scan_info = _scan_phase(ctx, carrier, grid, float(params.static_point_duration_s))
        fit = circle_fit(phasors.real, phasors.imag)
        print(f"圆拟合 R={fit['radius_v'] * 1e3:.3f} mV，圆心 ({fit['center_x_v'] * 1e3:.2f}, "
              f"{fit['center_y_v'] * 1e3:.2f}) mV，残差 rms {fit['rms_residual_v'] * 1e3:.3f} mV", flush=True)
        chosen = choose_working_point(np.asarray(grid, dtype=float), phasors, fit)
        print(f"工作点候选：指令 {chosen['command_deg']:.1f}°，相位角 {chosen['phasor_angle_deg']:.1f}°，"
              f"R|cos phi|={chosen['analytic_dy_dphi_v_per_rad']:.6g} V/rad", flush=True)
        fine = _fine_scan(ctx, carrier, chosen["command_deg"], FINE_POINT_S,
                          acquisition.lockin_readback(ctx))
        slope = fine_scan_slope(fine["commands_deg"], fine["phasors"], fit)
        work_phase = float(slope["best_command_deg"])
        print(f"细扫定工作点：指令 {work_phase:.2f}°，相位角 {slope['best_phasor_angle_deg']:.2f}°，"
              f"局部斜率 {slope['slope_v_per_rad']:.6g} V/rad（圆模型 "
              f"{slope['analytic_v_per_rad']:.6g} V/rad）", flush=True)
        _carrier_set_phase(ctx, carrier, work_phase)
        ctx.state["working_point_deg"] = work_phase
        ctx.state["working_point"] = dict(
            command_deg=work_phase,
            phasor_angle_deg=float(slope["best_phasor_angle_deg"]),
            local_slope_v_per_rad=float(slope["slope_v_per_rad"]),
            analytic_slope_v_per_rad=float(slope["analytic_v_per_rad"]),
            circle_fit=fit, coarse_candidate=chosen, scan=scan_info)
        ctx.save()
        print(f"开始噪声采集：{params.noise_n_avg} 段 x {params.noise_duration_s:g} s（静态解调配置）",
              flush=True)
        _capture_noise(ctx, int(params.noise_n_avg), float(params.noise_duration_s))
        ctx.state["completion_status"] = "completed"
        ctx.save()
    except BaseException as exc:
        capture_failed = exc
        ctx.state["completion_status"] = "failed"
        ctx.state["failure_reason"] = str(exc)
        ctx.save()
    finally:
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
            disconnect_targets=(DisconnectTarget(str(i), dev) for i, dev in enumerate(devices)))
        prior_sd = ctx.state.get("safety_shutdown") or disconnect_report.to_dict()
        all_errors = [*pump_errors, *park_errors, *disconnect_report.errors]
        ctx.state["safety_shutdown"] = {**prior_sd, "completed": not all_errors, "errors": all_errors,
                                        "pump_errors": pump_errors, "action_errors": park_errors,
                                        "disconnect_errors": list(disconnect_report.disconnect_errors)}
        ctx.save()
        if capture_failed is None and cleanup_interrupt is not None:
            raise cleanup_interrupt
        if capture_failed is None and all_errors:
            raise SafetyAbort("安全收尾存在未完成项：" + "；".join(all_errors))

    if capture_failed is not None:
        raise capture_failed

    summary = analyze_study(study_dir.root, welch_segment_s=float(params.welch_segment_s))
    print(f"完成：{study_dir.root}", flush=True)
    print(f"相图：{study_dir.results / 'phase_diagram.png'}", flush=True)
    print(f"噪声路径对比：{study_dir.results / 'noise_paths.png'}", flush=True)
    print("3-50 Hz：" + json.dumps(summary["band_3_50_hz"], ensure_ascii=False), flush=True)
    print(summary["circle_verdict"], flush=True)
    print(summary["verdict"], flush=True)
    return 0
