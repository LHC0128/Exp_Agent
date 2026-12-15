"""Mx 相位灵敏度族共用的 A03–A06 采集编排；不导入任何具体实验包。

每帧顺序固定：确认锁相配置未变 → 关温控 → SYSTEM_SETTLE_S 稳定 → DAQ 采到内存 →
恢复温控（5 V DC + ON）→ 等恢复滞后 → 写盘。帧体检在写盘前完成，含 100 Hz 以上单音
（宽带档忽略 5 kHz 载波泄漏的已知寄生频点）或标准差过大的帧直接抛错，不落盘。

A03 整周相位扫描、A04 工作点细扫、A05 基带频响（可跳过）、A06 无调制噪声的时序、进度与
状态键固定，实验差异由 AcquisitionSpec 与 AcquisitionHooks 提供：

- AcquisitionSpec：帧标签前缀（标准 Mx 用 mx_std、正弦控制场版本用 mx_sine 等）与三个
  激励模式字符串（连续无调制载波、相干边带 PM、无调制载波），后者原样写入帧元数据
  source_mode；细扫半宽/步长也在这里给出；
- AcquisitionHooks：锁相回读、载波相移写入、单帧读取、可取消等待、宽带档切换、PM 边带
  开始/逐点换频/关闭与载波回读。调用方传入自己模块的 preparation/run_format 函数，本模块
  只管时序、进度与状态登记，因此保留各实验的 monkeypatch 点。

状态键固定为 phase_diagram / working_point / transfer / transfer_lockin / transfer_skip /
pm_alignment / noise，输出键固定为「相位扫描」「工作点」「基带频响」「噪声」；ctx.params 须
提供 phase_grid_deg、point_duration_s、pm_tone_duration_s、sweep_order_hz、
skip_frequency_response、default_response_fc_hz、noise_segments、noise_duration_s 与
demod_dynamic_tc_s。帧体检与温控窗口原语在 z_chain_common.mx_acquisition。
"""

from __future__ import annotations

import math
import time
from dataclasses import dataclass
from typing import Any, Callable

import numpy as np

from ...experiment_runtime import check_cancelled, report_runtime_progress
from ...instrument_monitor import report_value
from ...steps.coil_drive_chain import SafetyAbort
from . import mx_acquisition, mx_phase


@dataclass(frozen=True, slots=True)
class AcquisitionSpec:
    """Mx 相位灵敏度族采集的实验差异：帧标签前缀、激励模式与细扫网格。"""
    label_prefix: str
    source_unpulsed: str
    source_pm: str
    source_unmodulated: str
    fine_span_deg: float = 5.0
    fine_step_deg: float = 1.0
    tangent_coarse: Callable | None = None
    tangent_fine: Callable | None = None

    @property
    def settle_prefix(self) -> str:
        """稳定等待帧的标签前缀；与整周、细扫、频响、噪声标签共用同一前缀。"""
        return f"{self.label_prefix}_settle"


@dataclass(frozen=True, slots=True)
class AcquisitionHooks:
    """调用方绑定的硬件与读帧函数；每次 acquire_* 调用时按调用方模块当前属性构造。"""
    readback: Callable[..., dict]
    set_phase: Callable[[Any, float], Any]
    read_point: Callable[..., complex]
    wait: Callable[[float], None]
    configure_dynamic_lockin: Callable[..., Any]
    begin_pm: Callable[[Any], dict]
    set_pm_frequency: Callable[[Any, float], dict]
    stop_pm: Callable[[Any], dict]
    verify_carrier: Callable[..., dict]
    verify_working: Callable | None = None


def wait_for_stable(ctx, spec: AcquisitionSpec, hooks: AcquisitionHooks, phase_deg: float,
                    lockin: dict) -> dict:
    """等原子响应建立：相邻两次直流相量差小于阈值才开扫；超时也继续，但记进状态。"""
    return mx_acquisition.wait_for_stable(
        ctx, phase_deg, lockin, read_point=hooks.read_point, set_phase=hooks.set_phase,
        wait=hooks.wait, label_prefix=spec.settle_prefix, state_key="settle")


def acquire_phase_diagram(ctx, spec: AcquisitionSpec, hooks: AcquisitionHooks) -> dict:
    """A03：整周相位扫描（预热丢弃 + N 点 + 末尾回采首点）与圆拟合。"""
    p = ctx.params
    grid = list(p.phase_grid_deg)
    if len(grid) < 6:
        raise SafetyAbort(f"相位网格点数过少：{len(grid)}")
    lockin = hooks.readback(ctx)
    settle = wait_for_stable(ctx, spec, hooks, grid[0], lockin)
    warmup_label = f"{spec.label_prefix}_warmup_00"
    repeat_label = f"{spec.label_prefix}_repeat_00"
    warm = hooks.read_point(ctx, warmup_label, p.point_duration_s, lockin,
                            source_mode=spec.source_unpulsed)
    start = time.monotonic()
    labels: list[str] = []
    phasors: list[complex] = []
    for index, phase in enumerate(grid):
        check_cancelled()
        hooks.set_phase(ctx, phase)
        label = f"{spec.label_prefix}_coarse_{index:02d}"
        mean = hooks.read_point(ctx, label, p.point_duration_s, lockin,
                                source_mode=spec.source_unpulsed)
        labels.append(label)
        phasors.append(mean)
        report_value("rf_phase_deg", float(phase), "°", label="RF 相位指令")
        report_value("lockin_r_mv", float(abs(mean)) * 1e3, "mV", label="锁相 R")
        done = index + 1
        report_runtime_progress("A03", f"整周相位扫描 {done}/{len(grid)}，{phase:g}°", 10 + 80 * done / len(grid),
                                estimated_remaining_seconds=(time.monotonic() - start) / done * (len(grid) - done),
                                data={"eta_scope": "当前相位扫描"})
    hooks.set_phase(ctx, grid[0])
    repeat = hooks.read_point(ctx, repeat_label, p.point_duration_s, lockin,
                              source_mode=spec.source_unpulsed)
    drift = float(abs(repeat - phasors[0]))
    if spec.tangent_coarse:
        try:
            chosen = spec.tangent_coarse(phasors)
        except ValueError as exc:
            raise SafetyAbort(str(exc)) from exc
        ctx.state["phase_diagram"] = dict(
            labels=labels, grid_deg=grid, warmup_label=warmup_label, repeat_label=repeat_label,
            first_point_drift_v=drift, warmup_delta_v=float(abs(warm - phasors[0])), settle=settle,
            coarse_candidate=chosen)
        ctx.save()
        ctx.outputs["相位扫描"] = f"周期切向差分峰位 {chosen['command_deg']:g}°，首点漂移 {drift*1e6:.1f} μV"
        report_runtime_progress("A03", ctx.outputs["相位扫描"], 95, estimated_remaining_seconds=None)
        return ctx.state["phase_diagram"]
    fit = mx_phase.circle_fit(np.asarray([z.real for z in phasors]), np.asarray([z.imag for z in phasors]))
    metrics = mx_phase.diagram_metrics(phasors, fit)
    chosen = mx_phase.choose_working_point(np.asarray(grid, dtype=float), phasors, fit)
    ctx.state["phase_diagram"] = dict(
        labels=labels, grid_deg=grid, warmup_label=warmup_label, repeat_label=repeat_label,
        first_point_drift_v=drift, warmup_delta_v=float(abs(warm - phasors[0])), settle=settle,
        warmup_phasor=[float(warm.real), float(warm.imag)],
        repeat_phasor=[float(repeat.real), float(repeat.imag)],
        circle_fit=fit, coarse_candidate=chosen,
        tangent_median_v_per_rad=metrics["tangent_median_v_per_rad"],
        tangent_relative_spread=metrics["tangent_relative_spread"],
        tangent_over_radius=metrics["tangent_median_v_per_rad"] / fit["radius_v"],
        accepted_count=metrics["accepted_count"], accepted_total=metrics["accepted_total"])
    ctx.save()
    report_value("circle_radius_mv", float(fit["radius_v"]) * 1e3, "mV", label="相位圆半径")
    ctx.outputs["相位扫描"] = (f"整周 {len(grid)} 点，R={fit['radius_v'] * 1e3:.3f} mV，"
                               f"回采首点漂移 {drift * 1e6:.1f} uV")
    print(f"  圆拟合 R={fit['radius_v'] * 1e3:.3f} mV，残差 rms {fit['rms_residual_v'] * 1e3:.3f} mV；"
          f"工作点候选 指令 {chosen['command_deg']:.1f}°、相位角 {chosen['phasor_angle_deg']:.1f}°", flush=True)
    report_runtime_progress("A03", f"整周扫描完成，R={fit['radius_v'] * 1e3:.3f} mV", 95,
                            estimated_remaining_seconds=None)
    return ctx.state["phase_diagram"]


def acquire_working_point(ctx, spec: AcquisitionSpec, hooks: AcquisitionHooks) -> dict:
    """A04：在工作点附近细扫，用实测相位角回归 |dY/dphi| 并与圆模型互校，定最终工作点。"""
    p = ctx.params
    diagram = ctx.state.get("phase_diagram") or {}
    chosen = diagram.get("coarse_candidate")
    fit = diagram.get("circle_fit")
    if not chosen or (not spec.tangent_fine and not fit):
        raise SafetyAbort("缺少本轮整周扫描结果；A04 必须在 A03 之后按同一轮执行")
    lockin = hooks.readback(ctx)
    offsets = mx_phase.fine_offsets(spec.fine_span_deg, spec.fine_step_deg)
    commands = [float((chosen["command_deg"] + float(offset)) % 360.0) for offset in offsets]
    start = time.monotonic()
    labels: list[str] = []
    phasors: list[complex] = []
    for index, phase in enumerate(commands):
        check_cancelled()
        hooks.set_phase(ctx, phase)
        label = f"{spec.label_prefix}_fine_{index:02d}"
        phasors.append(hooks.read_point(ctx, label, p.point_duration_s, lockin,
                                        source_mode=spec.source_unpulsed,
                                        **({"offset_deg": float(offsets[index])} if spec.tangent_fine else {})))
        labels.append(label)
        report_value("rf_phase_deg", float(phase), "°", label="RF 相位指令")
        report_value("lockin_r_mv", float(abs(phasors[-1])) * 1e3, "mV", label="锁相 R")
        done = index + 1
        report_runtime_progress("A04", f"工作点细扫 {done}/{len(commands)}，{phase:.2f}°", 10 + 80 * done / len(commands),
                                estimated_remaining_seconds=(time.monotonic() - start) / done * (len(commands) - done),
                                data={"eta_scope": "当前工作点细扫"})
    if spec.tangent_fine:
        try:
            working = spec.tangent_fine(phasors, chosen["command_deg"])
        except ValueError as exc:
            raise SafetyAbort(str(exc)) from exc
        hooks.set_phase(ctx, working["command_deg"])
        ctx.state["fine_scan"] = dict(labels=labels, commands_deg=commands, offsets_deg=offsets.tolist(),
                                      phasors=[[z.real, z.imag] for z in phasors], **working)
        ctx.state["working_point"] = working
        ctx.save()
        slope = working["slope_v_per_rad"]
        ctx.outputs["工作点"] = f"指令 {working['command_deg']:.2f}°，XY 切向斜率 {slope:.5g} V/rad"
        report_value("k0_mv_per_rad", slope * 1e3, "mV/rad", label="K0 切向斜率")
        report_runtime_progress("A04", ctx.outputs["工作点"], 95, estimated_remaining_seconds=None)
        return working
    slope = mx_phase.fine_scan_slope(commands, phasors, fit)
    work_phase = float(slope["best_command_deg"])
    hooks.set_phase(ctx, work_phase)
    ctx.state["fine_scan"] = dict(labels=labels, commands_deg=commands,
                                  phasors=[[float(z.real), float(z.imag)] for z in phasors],
                                  slope_v_per_rad=slope["slope_v_per_rad"],
                                  residual_v=slope["residual_v"],
                                  analytic_v_per_rad=slope["analytic_v_per_rad"],
                                  best_index=slope["best_index"])
    ctx.state["working_point"] = dict(command_deg=work_phase,
                                      phasor_angle_deg=float(slope["best_phasor_angle_deg"]),
                                      cos_phi=float(slope["best_cos_phi"]),
                                      local_slope_v_per_rad=float(slope["slope_v_per_rad"]),
                                      analytic_slope_v_per_rad=float(slope["analytic_v_per_rad"]),
                                      coarse_command_deg=float(chosen["command_deg"]))
    ctx.save()
    ctx.outputs["工作点"] = (f"指令 {work_phase:.2f}°、相位角 {slope['best_phasor_angle_deg']:.2f}°、"
                             f"局部斜率 {slope['slope_v_per_rad']:.5g} V/rad（圆模型 {slope['analytic_v_per_rad']:.5g}）")
    report_value("k0_mv_per_rad", float(slope["slope_v_per_rad"]) * 1e3, "mV/rad", label="K0 局部斜率")
    report_runtime_progress("A04", f"工作点 {work_phase:.2f}°", 95, estimated_remaining_seconds=None)
    return ctx.state["working_point"]


def acquire_frequency_response(ctx, spec: AcquisitionSpec, hooks: AcquisitionHooks) -> list[dict]:
    """A05：切宽带档、开启 2° 峰值相干边带 PM，按频率表逐点采集 XY 并登记频响行。"""
    p = ctx.params
    working = ctx.state.get("working_point") or {}
    if "command_deg" not in working:
        raise SafetyAbort("缺少本轮工作点；A05 必须在 A04 之后按同一轮执行")
    if hooks.verify_working:
        hooks.verify_working(ctx)
    else:
        hooks.set_phase(ctx, float(working["command_deg"]))
    phase_deg = float(hooks.readback(ctx)["phase_deg"])
    hooks.configure_dynamic_lockin(ctx, phase_deg=phase_deg)
    lockin = hooks.readback(ctx, dynamic=True)
    if p.skip_frequency_response:
        return _skip_frequency_response(ctx, spec, lockin)
    pm_settings = hooks.begin_pm(ctx)
    pm_rad = float(pm_settings["mod_index_rad"])
    if not math.isfinite(pm_rad) or pm_rad <= 0:
        raise SafetyAbort(f"MFLI MF-MOD 调相深度回读无效：{pm_rad}")
    ctx.state["pm_alignment"] = dict(skipped=True, method="mf_mod_coherent_direct",
                                     command_deg=pm_settings["command_deg"], index_rad=pm_rad,
                                     quality_passed=True, quality_warnings=[], reason="")
    ctx.state["transfer"] = []
    ctx.save()
    frequencies = list(p.sweep_order_hz)
    start = time.monotonic()
    for index, frequency_hz in enumerate(frequencies):
        check_cancelled()
        settings = hooks.set_pm_frequency(ctx, frequency_hz)
        row_pm = float(settings["mod_index_rad"])
        if not math.isfinite(row_pm) or row_pm <= 0:
            raise SafetyAbort(f"MFLI MF-MOD 调相深度回读无效：{row_pm}")
        label = f"{spec.label_prefix}_pm_{index:02d}_xy"
        row = dict(frequency_hz=float(frequency_hz), repeat=False, scope_label=None, xy_label=None,
                   phase_pk_rad=row_pm, modulation_hz=float(frequency_hz),
                   electrical_accepted=True, accepted=False, reason="尚未完成")
        ctx.state["transfer"].append(row)
        hooks.read_point(ctx, label, p.pm_tone_duration_s, lockin, dynamic=True, source_mode=spec.source_pm,
                         frequency_hz=float(frequency_hz), phase_pk_rad=row_pm,
                         modulation_hz=float(frequency_hz))
        row.update(xy_label=label, accepted=True, reason="")
        report_value("pm_frequency_hz", float(frequency_hz), "Hz", label="频响频率")
        ctx.save()
        done = index + 1
        report_runtime_progress("A05", f"基带频响 {done}/{len(frequencies)}，{frequency_hz:g} Hz：已采 XY",
                                10 + 80 * done / len(frequencies),
                                estimated_remaining_seconds=(time.monotonic() - start) / done * (len(frequencies) - done),
                                data={"eta_scope": "当前基带扫频"})
    ctx.state["transfer_lockin"] = dict(lockin, pm_depth_deg=math.degrees(pm_rad),
                                        frequencies_hz=frequencies)
    ctx.save()
    ctx.outputs["基带频响"] = (f"{len(frequencies)} 档调相扫频完成（2° 峰值，{frequencies[0]:g}–"
                              f"{frequencies[-1]:g} Hz，宽带档 TC {p.demod_dynamic_tc_s:g} s）")
    report_runtime_progress("A05", "基带频响完成", 95, estimated_remaining_seconds=None)
    return ctx.state["transfer"]


def _skip_frequency_response(ctx, spec: AcquisitionSpec, lockin: dict) -> list[dict]:
    """A05 跳过分支：登记跳过原因与默认线宽，不开 PM 边带、不采 PM 帧，返回空频响表。"""
    p = ctx.params
    reason = "用户跳过基带频响测量"
    fc_hz = float(p.default_response_fc_hz)
    ctx.state["transfer"] = []
    ctx.state["transfer_skip"] = dict(requested=True, skipped=True, fc_hz=fc_hz, reason=reason)
    ctx.state["transfer_lockin"] = dict(lockin, frequencies_hz=[], skipped=True, fc_hz=fc_hz)
    ctx.state["pm_alignment"] = dict(skipped=True, method="frequency_response_skipped",
                                    command_deg=float(ctx.carrier["command_deg"]) if ctx.carrier else None,
                                    index_rad=None, quality_passed=True, quality_warnings=[], reason=reason)
    ctx.save()
    ctx.outputs["基带频响"] = f"已跳过：按默认 fc {fc_hz:g} Hz 计算线宽（H0 取工作点斜率 K0）"
    report_runtime_progress("A05", "基带频响已跳过", 95, estimated_remaining_seconds=None)
    return ctx.state["transfer"]


def acquire_noise(ctx, spec: AcquisitionSpec, hooks: AcquisitionHooks) -> dict:
    """A06：关闭调相边带、保持宽带档，按独立温控窗口分段采集无调制噪声。"""
    p = ctx.params
    working = ctx.state.get("working_point") or {}
    if "command_deg" not in working:
        raise SafetyAbort("缺少本轮工作点；A06 必须在 A04 之后按同一轮执行")
    if (not p.skip_frequency_response
            and not any(row.get("accepted") for row in ctx.state.get("transfer") or ())):
        raise SafetyAbort("缺少本轮有效频响采集记录；A06 必须在 A05 之后按同一轮执行")
    if hooks.verify_working:
        hooks.verify_working(ctx)
    else:
        hooks.set_phase(ctx, float(working["command_deg"]))
    if p.demod_idx == 0:
        hooks.verify_carrier(ctx, output=True)
    else:
        hooks.stop_pm(ctx)
    lockin = hooks.readback(ctx, dynamic=True)
    segments = int(p.noise_segments)
    state: dict[str, Any] = dict(accepted=False, electrical_accepted=True, quality_passed=False,
                                 quality_warnings=[], reason="未完成噪声采集", labels=[], xy_label=None,
                                 segments=segments, duration_s=p.noise_duration_s,
                                 segments_requested=segments, segments_completed=0,
                                 demod_dynamic=True, time_constant_s=lockin["time_constant_s"],
                                 stream_rate_sa_s=lockin["stream_rate_sa_s"],
                                 carrier_command_deg=float(working["command_deg"]))
    if hooks.verify_working:
        state["command_deg"] = float(working["command_deg"])
    ctx.state["noise"] = state
    ctx.save()
    start = time.monotonic()
    for index in range(segments):
        check_cancelled()
        label = f"{spec.label_prefix}_noise_{index:02d}_xy"
        if hooks.verify_working:
            hooks.verify_working(ctx)
        mean = hooks.read_point(ctx, label, p.noise_duration_s, lockin, dynamic=True,
                                source_mode=spec.source_unmodulated)
        if hooks.verify_working:
            hooks.verify_working(ctx)
        state["labels"].append(label)
        state.update(xy_label=state["labels"][0] if segments == 1 else None,
                     segments_completed=index + 1,
                     mean_x_v=float(mean.real), mean_y_v=float(mean.imag))
        ctx.save()
        done = index + 1
        report_runtime_progress("A06", f"无调制噪声分段 {done}/{segments}", 10 + 80 * done / segments,
                                estimated_remaining_seconds=(time.monotonic() - start) / done * (segments - done),
                                data={"eta_scope": "当前噪声分段"})
    verification = hooks.verify_carrier(ctx, output=True)
    state.update(accepted=True, quality_passed=True, reason="",
                 carrier_command_deg=float(verification["command_deg"]))
    ctx.save()
    ctx.outputs["噪声"] = (f"{segments} 段 × {p.noise_duration_s:g} s（宽带档 TC {p.demod_dynamic_tc_s:g} s，"
                           f"无调制载波，独立温控窗口）")
    report_runtime_progress("A06", "噪声采集完成", 95, estimated_remaining_seconds=None)
    return ctx.state["noise"]
