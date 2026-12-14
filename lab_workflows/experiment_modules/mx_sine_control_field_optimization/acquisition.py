"""Mx 正弦控制场最优幅度扫描的两段采集：逐频率整周相图与逐频率幅度扫描。

每帧顺序固定：确认锁相配置未变 → 关温控 → SYSTEM_SETTLE_S 稳定 → DAQ 采到内存 →
恢复温控（5 V DC + ON）→ 等恢复滞后 → 写盘。帧体检在写盘前完成，含 100 Hz 以上单音或
标准差过大的帧直接抛错，不落盘。A03 逐频率做一次整周相图定工作点相位；A04 在同一相位上
逐频率改正弦幅度并做 ±5° 细扫回归 |dY/dphi|。判据算法在 analysis_steps，采集只调用不复制；
XY 帧采集编排抽到 z_chain_common.mx_acquisition，本模块保留参数、帧标签与状态键绑定。
"""
from __future__ import annotations

import math
import time

import numpy as np
from lockin_amplifier import daq  # noqa: F401  历史测试与脚本按 acquisition.daq 替换 DAQ 读取

from ...experiment_runtime import check_cancelled, report_runtime_progress
from ...instrument_monitor import report_value
from ...steps.coil_drive_chain import SafetyAbort
from ..z_chain_common import mx_acquisition
from . import preparation, run_format
from .models import DETAIL_OFFSETS_DEG
from .analysis_steps import (choose_working_point, circle_fit, detail_center, diagram_metrics, fine_offsets,
                             fine_scan_slope, frame_quality)

# 帧元数据里的激励模式：Z 通道连续正弦控制场 + 无调制载波。
SOURCE_SINE = "mx_sine_control_continuous"


def lockin_readback(ctx, *, dynamic: bool = False) -> dict:
    """回读参考、滤波与传输，确认原子读出锁定在 所选解调器 且参考等于当前频点。"""
    current = ctx.state.get("current_frequency") or {}
    frequency = float(current.get("frequency_hz", ctx.params.frequencies_hz[0]))
    return mx_acquisition.lockin_readback(ctx, dynamic=dynamic, frequency_hz=frequency,
                                          readout_osc_idx=ctx.params.demod_idx)


def _daq(ctx, duration_s: float, lockin: dict, *, requested_rate: float):
    """连续流采一帧同步 X/Y；短帧、丢样、配置改变或无真实时间戳都拒绝。"""
    return mx_acquisition.daq_frame(ctx, duration_s, lockin, requested_rate=requested_rate)


def _save_frame(root, label: str, kind: str, metadata: dict, **arrays):
    """把本实验的 run_format 写盘适配成共享采集的 save_frame 回调。"""
    return run_format.write_frame(root, label, kind, metadata, **arrays)


def _xy(ctx, label: str, duration_s: float, *, lockin=None, **record) -> complex:
    """仪器设置在关温控前，缓冲数据仅在开温控后保存；返回该帧直流相量。"""
    return mx_acquisition.xy_frame(
        ctx, label, duration_s, lockin=lockin,
        save_frame=_save_frame, write_temperature=preparation.write_temperature,
        wait=preparation.wait, readback=lockin_readback, read_daq=_daq,
        quality=frame_quality, **record)


def _read_point(ctx, label: str, duration_s: float, lockin: dict, **record) -> complex:
    """采一段 XY 并返回其直流相量；温控窗口、写盘与前后回读一致性由 _xy 保证。"""
    return mx_acquisition.read_point(ctx, label, duration_s, lockin, frame=_xy,
                                     source_mode=SOURCE_SINE, **record)


def wait_for_stable(ctx, phase_deg: float, lockin: dict, *, frequency_index: int,
                    label_prefix: str = "mx_sine_settle", state_key: str = "settle",
                    collect_key: str | None = None) -> dict:
    """等原子响应建立：相邻两次直流相量差小于阈值才开扫；超时也继续，但记进状态。"""
    return mx_acquisition.wait_for_stable(
        ctx, phase_deg, lockin, read_point=_read_point, set_phase=preparation.carrier_set_phase,
        wait=preparation.wait, label_prefix=label_prefix, frequency_index=frequency_index,
        state_key=state_key, collect_key=collect_key)


def acquire_phase_diagrams(ctx) -> list[dict]:
    """A03：逐频率整周相位扫描（预热丢弃 + N 点 + 末尾回采首点）、圆拟合与工作点相位。"""
    p = ctx.params
    grid = [float(value) for value in p.phase_grid_deg]
    if len(grid) < 6:
        raise SafetyAbort(f"相位网格点数过少：{len(grid)}")
    frequencies = list(p.frequencies_hz)
    ctx.state["frequencies"] = []
    if p.full_phase_scan:
        ctx.state["frequencies"] = [
            dict(index=i, frequency_hz=f, main_field_current_ma=p.main_field_current_ma_for(f),
                 grid_deg=grid, labels=[]) for i, f in enumerate(frequencies)]
        ctx.outputs["相位扫描"] = f"每幅度独立采 {len(grid)} 个整周相位点，A04 执行"
        ctx.save()
        return ctx.state["frequencies"]
    start = time.monotonic()
    for frequency_index, frequency in enumerate(frequencies):
        check_cancelled()
        preparation.switch_frequency(ctx, frequency_index)
        lockin = lockin_readback(ctx)
        settle = wait_for_stable(ctx, grid[0], lockin, frequency_index=frequency_index)
        warm = _read_point(ctx, f"mx_sine_warmup_{frequency_index:02d}", p.point_duration_s, lockin,
                           frequency_hz=float(frequency))
        labels: list[str] = []
        phasors: list[complex] = []
        for point_index, phase in enumerate(grid):
            check_cancelled()
            preparation.carrier_set_phase(ctx, phase)
            label = f"mx_sine_diagram_{frequency_index:02d}_{point_index:02d}"
            mean = _read_point(ctx, label, p.point_duration_s, lockin, frequency_hz=float(frequency))
            labels.append(label)
            phasors.append(mean)
            report_value("rf_phase_deg", float(phase), "°", label="RF 相位指令")
            report_value("lockin_r_mv", float(abs(mean)) * 1e3, "mV", label="锁相 R")
            done = point_index + 1
            report_runtime_progress(
                "A03", f"整周相图 {frequency_index + 1}/{len(frequencies)}、{frequency:g} Hz "
                       f"{done}/{len(grid)}，{phase:g}°", 5 + 90 * (frequency_index + done / len(grid)) / len(frequencies),
                estimated_remaining_seconds=(time.monotonic() - start) / done * (len(grid) - done),
                data={"eta_scope": "当前频率相图"})
        preparation.carrier_set_phase(ctx, grid[0])
        repeat = _read_point(ctx, f"mx_sine_repeat_{frequency_index:02d}", p.point_duration_s, lockin,
                             frequency_hz=float(frequency))
        drift = float(abs(repeat - phasors[0]))
        fit = circle_fit(np.asarray([z.real for z in phasors]), np.asarray([z.imag for z in phasors]))
        metrics = diagram_metrics(phasors, fit)
        chosen = choose_working_point(np.asarray(grid, dtype=float), phasors, fit)
        record = dict(index=int(frequency_index), frequency_hz=float(frequency),
                      main_field_mode=p.main_field_mode, main_field_current_ma=float(p.main_field_current_ma_for(frequency)),
                      sine_vpp_target=float(p.predicted_vpp(frequency)),
                      labels=labels, grid_deg=grid,
                      warmup_label=f"mx_sine_warmup_{frequency_index:02d}",
                      repeat_label=f"mx_sine_repeat_{frequency_index:02d}",
                      first_point_drift_v=drift, warmup_delta_v=float(abs(warm - phasors[0])),
                      settle=settle,
                      warmup_phasor=[float(warm.real), float(warm.imag)],
                      repeat_phasor=[float(repeat.real), float(repeat.imag)],
                      phasors=[[float(z.real), float(z.imag)] for z in phasors],
                      circle_fit=fit, coarse_candidate=chosen,
                      tangent_median_v_per_rad=metrics["tangent_median_v_per_rad"],
                      tangent_relative_spread=metrics["tangent_relative_spread"],
                      tangent_over_radius=metrics["tangent_median_v_per_rad"] / fit["radius_v"],
                      accepted_count=metrics["accepted_count"], accepted_total=metrics["accepted_total"],
                      working_point=dict(command_deg=float(chosen["command_deg"]),
                                          phasor_angle_deg=float(chosen["phasor_angle_deg"]),
                                          cos_phi=float(chosen["cos_phi"]),
                                          radius_v=float(fit["radius_v"]),
                                          analytic_slope_v_per_rad=float(chosen["analytic_dy_dphi_v_per_rad"])))
        ctx.state["frequencies"].append(record)
        ctx.save()
        report_value("circle_radius_mv", float(fit["radius_v"]) * 1e3, "mV", label="相位圆半径")
        print(f"  {frequency:g} Hz：圆拟合 R={fit['radius_v'] * 1e3:.3f} mV、"
              f"残差 rms {fit['rms_residual_v'] * 1e3:.3f} mV；工作点 指令 {chosen['command_deg']:.1f}°、"
              f"相位角 {chosen['phasor_angle_deg']:.1f}°", flush=True)
    ctx.outputs["相位扫描"] = (f"{len(frequencies)} 个频点各做一次整周相图"
                               f"（{len(grid)} 点，工作点取 |cos phi| 最大的相图点）")
    report_runtime_progress("A03", "逐频率整周相图完成", 95, estimated_remaining_seconds=None)
    return ctx.state["frequencies"]


def _full_scan(ctx) -> list[dict]:
    """每频率稳定后逐幅度采整周，末尾回采首点，不假定圆形响应。"""
    p = ctx.params
    grid = p.phase_grid_deg
    rows = ctx.state["amplitude_scan"] = []
    total = len(p.frequencies_hz) * p.amplitude_point_count
    start = time.monotonic()
    for fi, frequency in enumerate(p.frequencies_hz):
        preparation.switch_frequency(ctx, fi)
        lockin = lockin_readback(ctx)
        wait_for_stable(ctx, grid[0], lockin, frequency_index=fi, label_prefix="mx_sine_scan_settle",
                        state_key="", collect_key="amplitude_scan_settle")
        for ai, vpp in enumerate(p.amplitude_grid(frequency)):
            check_cancelled()
            preparation.set_z_control_amplitude(ctx, frequency_hz=frequency, vpp=vpp)
            report_value("sine_vpp", vpp, "Vpp", label="正弦控制场幅度")
            offsets = DETAIL_OFFSETS_DEG if p.fine_phase_scan else ()
            count = len(grid) + 1 + len(offsets)
            labels = []
            samples = []
            center = None
            for pi in range(count):
                check_cancelled()
                record = {}
                if pi < len(grid):
                    phase = grid[pi]
                    label = f"mx_sine_full_{fi:02d}_{ai:02d}_{pi:02d}"
                elif pi == len(grid):
                    phase = grid[0]
                    label = f"mx_sine_scan_repeat_{fi:02d}_{ai:02d}"
                else:
                    j = pi - len(grid) - 1
                    if center is None:
                        center = detail_center(grid, samples[:-1])
                    record["offset_deg"] = offsets[j]
                    phase = (center + offsets[j]) % 360
                    label = f"mx_sine_detail_{fi:02d}_{ai:02d}_{j:02d}"
                preparation.carrier_set_phase(ctx, phase)
                samples.append(_read_point(ctx, label, p.point_duration_s, lockin,
                                           frequency_hz=frequency, vpp=vpp, **record))
                labels.append(label)
                report_value("rf_phase_deg", phase, "°", label="RF 相位指令")
                done = len(rows) + len(labels) / count
                mode = "细扫" if record else "整周"
                report_runtime_progress(
                    "A04", f"{mode} {len(rows)+1}/{total}，{frequency:g} Hz，{vpp:g} Vpp，{phase:g}°",
                    5 + 90 * done / total,
                    estimated_remaining_seconds=(time.monotonic() - start) / done * (total - done))
            rows.append(dict(index=fi, frequency_hz=frequency, amplitude_index=ai, vpp=vpp,
                             labels=labels[:len(grid)], commands_deg=list(grid), repeat_label=labels[len(grid)],
                             first_point_drift_v=float(abs(samples[len(grid)] - samples[0]))))
            if offsets:
                rows[-1].update(detail_center_deg=center, detail_labels=labels[len(grid) + 1:])
            ctx.save()
    ctx.outputs["幅度扫描"] = f"{len(rows)} 张整周相图，不推断最优幅度"
    return rows


def acquire_amplitude_scan(ctx) -> list[dict]:
    """A04：逐频率在预测 Vpp 为中心的幅度网格上逐点改幅度，并在工作点相位附近细扫回归斜率。"""
    p = ctx.params
    diagrams = ctx.state.get("frequencies") or []
    if len(diagrams) != len(p.frequencies_hz):
        raise SafetyAbort("缺少本轮逐频率相图结果；A04 必须在 A03 之后按同一轮执行")
    if p.full_phase_scan:
        return _full_scan(ctx)
    offsets = [float(value) for value in fine_offsets()]
    ctx.state["amplitude_scan"] = []
    ctx.state["optimum"] = []
    start = time.monotonic()
    for frequency_index, frequency in enumerate(p.frequencies_hz):
        check_cancelled()
        record = diagrams[frequency_index]
        if not math.isclose(float(record.get("frequency_hz", float("nan"))), float(frequency), rel_tol=1e-9):
            raise SafetyAbort(f"第 {frequency_index + 1} 个频点的相图记录与本轮参数不一致")
        preparation.switch_frequency(ctx, frequency_index)
        lockin = lockin_readback(ctx)
        fit = dict(record["circle_fit"])
        center_deg = float(record["working_point"]["command_deg"])
        # 逐频点会重设主场与载波；A04 再次进入该频点时同样要等原子响应建立后再扫幅。
        wait_for_stable(
            ctx, center_deg, lockin, frequency_index=frequency_index,
            label_prefix="mx_sine_scan_settle", state_key="", collect_key="amplitude_scan_settle")
        commands = [float((center_deg + offset) % 360.0) for offset in offsets]
        grid = list(p.amplitude_grid(frequency))
        rows: list[dict] = []
        for amplitude_index, vpp in enumerate(grid):
            check_cancelled()
            preparation.set_z_control_amplitude(ctx, frequency_hz=float(frequency), vpp=float(vpp))
            labels: list[str] = []
            phasors: list[complex] = []
            for point_index, phase in enumerate(commands):
                check_cancelled()
                preparation.carrier_set_phase(ctx, phase)
                label = f"mx_sine_scan_{frequency_index:02d}_{amplitude_index:02d}_{point_index:02d}"
                phasors.append(_read_point(ctx, label, p.point_duration_s, lockin,
                                           frequency_hz=float(frequency), vpp=float(vpp),
                                           offset_deg=float(offsets[point_index])))
                labels.append(label)
            slope = fine_scan_slope(commands, phasors, fit)
            row = dict(index=int(frequency_index), frequency_hz=float(frequency),
                       amplitude_index=int(amplitude_index), vpp=float(vpp),
                       predicted_vpp=float(p.predicted_vpp(frequency)),
                       labels=labels, commands_deg=commands,
                       phasors=[[float(z.real), float(z.imag)] for z in phasors],
                       slope_v_per_rad=slope["slope_v_per_rad"],
                       abs_slope_v_per_rad=slope["abs_slope_v_per_rad"],
                       residual_v=slope["residual_v"],
                       best_index=slope["best_index"],
                       best_command_deg=slope["best_command_deg"],
                       best_phasor_angle_deg=slope["best_phasor_angle_deg"],
                       best_cos_phi=slope["best_cos_phi"],
                       analytic_slope_v_per_rad=slope["analytic_v_per_rad"])
            rows.append(row)
            ctx.state["amplitude_scan"].append(row)
            report_value("sine_vpp", float(vpp), "Vpp", label="正弦控制场幅度")
            report_value("k_mv_per_rad", float(slope["abs_slope_v_per_rad"]) * 1e3, "mV/rad", label="斜率 |K|")
            ctx.save()
            done = frequency_index * len(grid) + amplitude_index + 1
            total = len(p.frequencies_hz) * len(grid)
            report_runtime_progress(
                "A04", f"幅度扫描 {done}/{total}，{frequency:g} Hz、{vpp:g} Vpp", 5 + 90 * done / total,
                estimated_remaining_seconds=(time.monotonic() - start) / done * (total - done),
                data={"eta_scope": "当前幅度扫描"})
        best = max(rows, key=lambda item: item["abs_slope_v_per_rad"])
        best_position = grid.index(best["vpp"])
        optimum = dict(index=int(frequency_index), frequency_hz=float(frequency),
                       main_field_mode=p.main_field_mode, main_field_current_ma=float(p.main_field_current_ma_for(frequency)),
                       predicted_vpp=float(p.predicted_vpp(frequency)),
                       vpp=float(best["vpp"]), abs_slope_v_per_rad=float(best["abs_slope_v_per_rad"]),
                       slope_v_per_rad=float(best["slope_v_per_rad"]),
                       amplitude_index=int(best["amplitude_index"]),
                       vpp_position=int(best_position), vpp_count=len(grid),
                       grid_position=float(best_position / (len(grid) - 1)) if len(grid) > 1 else 0.5,
                       at_grid_edge=bool(best_position in (0, len(grid) - 1)),
                       working_point_deg=float(center_deg),
                       neighbour_slopes_v_per_rad=[float(row["abs_slope_v_per_rad"]) for row in rows])
        ctx.state["optimum"].append(optimum)
        ctx.save()
        print(f"  {frequency:g} Hz：最优 {optimum['vpp']:g} Vpp、|K|={optimum['abs_slope_v_per_rad']:.5g} V/rad"
              f"（网格第 {best_position + 1}/{len(grid)} 点，边界命中 {optimum['at_grid_edge']}）", flush=True)
    ctx.outputs["工作点"] = (f"{len(diagrams)} 个频点各在 |cos phi| 最大的相图相位上做"
                             f"±{abs(offsets[0]):g}° 细扫回归 |dY/dphi|")
    spacing = "指定列表" if p.amplitudes_vpp else f"步长 {p.amp_step_vpp:g} Vpp"
    ctx.outputs["幅度扫描"] = f"{len(p.frequencies_hz)} 个频点 × {p.amplitude_point_count} 点幅度网格（{spacing}）"
    report_runtime_progress("A04", "逐频率幅度扫描完成", 95, estimated_remaining_seconds=None)
    return ctx.state["amplitude_scan"]
