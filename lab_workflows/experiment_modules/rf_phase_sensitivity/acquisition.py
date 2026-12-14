"""同一轮四段采集：MFLI 载波整周调相、纯锁相局部 K₀ 标定、相干边带 PM 频响与无调制噪声。

整周扫描、局部标定与 XY 帧采集已抽到 ``z_chain_common.rf_phase``；本模块保留灵敏度
实验的参数、帧标签与状态键绑定，并继续保存 A05/A06 的基带扫频与噪声分段流程。
SKIP_FREQUENCY_RESPONSE 为真时 A05 不开边带、不扫频、不写 PM 帧，但仍把 读出解调器 切到
宽带档供 A06 使用；A06 在没有频响记录时照常采集。
"""
from __future__ import annotations
from typing import Any

import math
import time

from lockin_amplifier import daq  # noqa: F401  历史测试与脚本按 acquisition.daq 替换 DAQ 读取

from ...experiment_runtime import check_cancelled, report_runtime_progress
from ...steps.coil_drive_chain import SafetyAbort, sleep
from ..z_chain_common import rf_phase, signal_fit
from . import preparation, run_format

class Carrier(rf_phase.Carrier):
    """灵敏度实验固定高包络扫描的输出量程，避免 Y 偏置扫描跨 1 V/10 V 挡位。"""

    def __init__(self, ctx):
        super().__init__(ctx)
        peak = max(abs(value) for value in ctx.params.y_output_envelope(pm_enabled=True))
        if peak > 0.9:
            self.output_range_v = 10.0


# 兼容入口：测试、准备步骤与现场脚本继续按旧路径引用这些名字。
lockin_readback = rf_phase.lockin_readback
local_offsets = rf_phase.local_offsets
_xy = rf_phase._xy
_STATIC_GRID_DEG = rf_phase.DEFAULT_STATIC_GRID_DEG
_LOCAL_STEPS_PER_SIDE = rf_phase.LOCAL_STEPS_PER_SIDE


def _save_frame(root, label, kind, metadata, **arrays):
    """把灵敏度实验的 run_format 写盘适配成共享模块的 save_frame 回调。"""
    return run_format.write_frame(root, label, kind, metadata, **arrays)


def acquire_noise_segments(
    ctx,
    *,
    label_prefix: str,
    count: int,
    duration_s: float,
    lockin: dict,
    recovery_wait_s: float | None = None,
    off_settle_s: float | None = None,
    single_label: str | None = None,
    on_segment=None,
    **record,
) -> tuple[list[str], list[complex]]:
    """按独立温控窗口分段采集噪声 XY 帧；每段恢复温控后写入磁盘并立即回调。"""
    if count < 1:
        raise SafetyAbort(f"噪声分段次数必须为正整数：{count}")
    labels: list[str] = []
    means: list[complex] = []
    for seg_idx in range(count):
        check_cancelled()
        label = single_label if (single_label is not None and count == 1) else f"{label_prefix}_seg_{seg_idx:02d}_xy"
        mean_z = _xy(
            ctx,
            label,
            duration_s,
            lockin=lockin,
            dynamic=True,
            recovery_wait_s=recovery_wait_s,
            off_settle_s=off_settle_s,
            segment_index=seg_idx,
            segment_count=count,
            save_frame=_save_frame,
            write_temperature=preparation.write_temperature,
            wait=sleep,
            **record,
        )
        labels.append(label)
        means.append(mean_z)
        if on_segment is not None:
            on_segment(seg_idx + 1, count, label, mean_z, list(labels), list(means))
    return labels, means


def phase_response(ctx, carrier):
    """整周调相扫描找最大切线，并把 MFLI 读出解调器 解调相位转到该切线。"""
    return rf_phase.phase_response(
        ctx, carrier, save_frame=_save_frame, write_temperature=preparation.write_temperature,
        wait=sleep, grid_deg=_STATIC_GRID_DEG, stage_tag="A03",
        state_key="phase_response", output_key="相位灵敏度",
    )


def local_calibration(ctx, carrier):
    """在整周工作点两侧以 MFLI 指令角加密细扫，线性回归标定本轮 K₀。"""
    return rf_phase.local_calibration(
        ctx, carrier, save_frame=_save_frame, write_temperature=preparation.write_temperature,
        wait=sleep, stage_tag="A04", state_key="calibration",
        phase_state_key="phase_response", output_key="相位灵敏度",
    )


def _sweep(ctx, carrier, cal, lockin):
    frequencies = ctx.params.sweep_order_hz
    start = time.monotonic()
    for i, f_hz in enumerate(frequencies):
        settings = carrier.frequency(f_hz)
        pm_rad = float(settings["mod_index_rad"])
        if not math.isfinite(pm_rad) or pm_rad <= 0:
            raise SafetyAbort(f"MFLI MF-MOD 调相深度回读无效：{pm_rad}")
        xy_label = f"pm_{i:02d}_xy"
        row: dict[str, Any] = dict(frequency_hz=f_hz, repeat=False, scope_label=None, xy_label=None,
                   phase_pk_rad=pm_rad, modulation_hz=f_hz, electrical_accepted=True,
                   accepted=False, reason="尚未完成")
        ctx.state["transfer"].append(row)
        _xy(ctx, xy_label, ctx.params.pm_tone_duration_s, lockin=lockin, dynamic=True,
            frequency_hz=f_hz, phase_pk_rad=pm_rad, save_frame=_save_frame,
            write_temperature=preparation.write_temperature, wait=sleep)
        row.update(xy_label=xy_label, accepted=True, reason="")
        ctx.save()
        done = i + 1
        report_runtime_progress("A05", f"基带频响 {done}/{len(frequencies)}，{f_hz:g} Hz：已采 XY",
                                15 + 75 * done / len(frequencies),
                                estimated_remaining_seconds=(time.monotonic() - start) / done * (len(frequencies) - done),
                                data={"eta_scope": "当前基带扫频"})


def _baseline(ctx, carrier, lockin):
    report_runtime_progress("A06", "确认工作点为无调制 5 kHz 连续载波", 10, estimated_remaining_seconds=None)
    basic = ctx.params.demod0_idx == 0
    if basic:
        carrier.verify(output=True)
    else:
        carrier.stop_pm()
    count = int(ctx.params.noise_n_avg)
    state: dict[str, Any] = dict(
        accepted=False,
        electrical_accepted=True,
        quality_passed=False,
        quality_warnings=[],
        reason="未完成基线采集",
        scope_labels=[],
        xy_label=None,
        xy_labels=[],
        segments_requested=count,
        segments_completed=0,
    )
    ctx.state["noise"] = state
    ctx.save()
    start = time.monotonic()

    def _on_segment(done, total, label, _mean_z, labels, means):
        mean_all = sum(means) / len(means)
        state.update(
            xy_labels=labels,
            xy_label=labels[0] if total == 1 else None,
            segments_completed=done,
            mean_x_v=float(mean_all.real),
            mean_y_v=float(mean_all.imag),
        )
        ctx.save()
        report_runtime_progress(
            "A06",
            f"无调制噪声分段 {done}/{total}",
            15 + 80 * done / total,
            estimated_remaining_seconds=(time.monotonic() - start) / done * (total - done),
            data={"eta_scope": "当前无调制噪声"},
        )

    report_runtime_progress("A06", f"开始分段采集无调制基带记录（共 {count} 段 × {ctx.params.noise_duration_s:g} s）",
                            15, estimated_remaining_seconds=None)
    acquire_noise_segments(
        ctx,
        label_prefix="noise",
        count=count,
        duration_s=ctx.params.noise_duration_s,
        lockin=lockin,
        single_label="noise_xy",
        on_segment=_on_segment,
        source_mode="unmodulated_carrier",
    )
    after = carrier.verify(output=True) if basic else carrier.verify_unmodulated()
    state.update(
        carrier_command_deg=after["command_deg"],
        accepted=True,
        quality_passed=True,
        quality_warnings=[],
        reason="",
    )


def _calibration_state(ctx, *, dynamic: bool = False):
    cal = ctx.state.get("calibration") or {}
    if cal.get("accepted") is not True:
        raise SafetyAbort("缺少本轮合格的局部 K₀ 标定；请先运行 A04")
    lockin = lockin_readback(ctx, dynamic=dynamic)
    if abs(signal_fit.wrap_deg(lockin["phase_deg"] - cal["lockin_phase_deg"])) > 0.5:
        raise SafetyAbort("MFLI 解调相位与本轮标定不一致；请整链重跑")
    return cal, lockin


def frequency_response(ctx):
    try:
        cal, _ = _calibration_state(ctx, dynamic=False)
        preparation.configure_dynamic_lockin(ctx, phase_deg=float(cal["lockin_phase_deg"]))
        _, lockin = _calibration_state(ctx, dynamic=True)
        if ctx.params.skip_frequency_response:
            return _skip_frequency_response(ctx, lockin)
        pm_settings = ctx.carrier.begin_pm()
        pm_rad = float(pm_settings["mod_index_rad"])
        ctx.state["pm_alignment"] = dict(skipped=True, method="mf_mod_coherent_direct",
                                         command_deg=pm_settings["command_deg"], index_rad=pm_rad,
                                         quality_passed=True, quality_warnings=[], reason="")
        ctx.save()
        _sweep(ctx, ctx.carrier, cal, lockin)
    except ValueError as exc:
        raise SafetyAbort(str(exc)) from exc
    ctx.outputs["相位灵敏度"] = "基带频率响应采集完成；待无调制噪声基线"
    report_runtime_progress("A05", "基带频响完成", 95, estimated_remaining_seconds=None)


def _skip_frequency_response(ctx, lockin):
    """A05 跳过分支：登记跳过原因与默认线宽，不开 PM 边带、不采 PM 帧，返回空频响表。"""
    p = ctx.params
    reason = "用户跳过基带频响测量"
    fc_hz = float(p.default_response_fc_hz)
    ctx.state["transfer"] = []
    ctx.state["transfer_skip"] = dict(requested=True, skipped=True, fc_hz=fc_hz, reason=reason)
    ctx.state["transfer_lockin"] = dict(lockin, frequencies_hz=[], skipped=True, fc_hz=fc_hz)
    ctx.save()
    ctx.outputs["相位灵敏度"] = (f"基带频响已跳过：按默认 fc {fc_hz:g} Hz 的 √Lorentzian 计算"
                                 "（H0 取工作点斜率 K0）")
    report_runtime_progress("A05", "基带频响已跳过", 95, estimated_remaining_seconds=None)
    return ctx.state["transfer"]


def noise_measurement(ctx):
    try:
        _, lockin = _calibration_state(ctx, dynamic=True)
        if not ctx.params.skip_frequency_response and not any(
                row.get("accepted") for row in ctx.state.get("transfer") or ()):
            raise SafetyAbort("缺少本轮有效频响采集记录；请先运行 A05")
        _baseline(ctx, ctx.carrier, lockin)
    except ValueError as exc:
        raise SafetyAbort(str(exc)) from exc
    ctx.outputs["相位灵敏度"] = "数据已读入；频响与相位噪声详情见离线分析"
    report_runtime_progress("A06", "完成原始采集，开始安全恢复", 95, estimated_remaining_seconds=None)
