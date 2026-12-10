"""measure 的阶段子模块：相图/稳定等待/细扫/噪声段采集（拆分自 measure.py）。"""
from __future__ import annotations
import math
import time
from typing import Any
import numpy as np
from lab_workflows.experiment_modules.rf_phase_sensitivity import acquisition, preparation
from lab_workflows.steps.coil_drive_chain import sleep
from measure_common import FINE_SPAN_DEG, FINE_STEP_DEG, MAX_STD_OVER_DC, MAX_TONE_OVER_DC
from measure_common import MIN_DC_MV, STABLE_POLL_S, STABLE_READ_S, STABLE_TIMEOUT_S, STABLE_TOL_V
from measure_common import StudyContext, TONE_MIN_HZ
from measure_carrier import _carrier_set_phase


def circle_fit(x: np.ndarray, y: np.ndarray) -> dict[str, float]:
    """代数最小二乘圆拟合：x^2+y^2 = a*x + b*y + c。"""
    x = np.asarray(x, dtype=float)
    y = np.asarray(y, dtype=float)
    if x.size < 3 or x.size != y.size:
        raise ValueError(f"圆拟合至少需要 3 个同长数据点：x={x.size}, y={y.size}")
    design = np.column_stack([x, y, np.ones_like(x)])
    sol, *_ = np.linalg.lstsq(design, x * x + y * y, rcond=None)
    cx, cy = float(sol[0] / 2.0), float(sol[1] / 2.0)
    radius_sq = float(sol[2] + cx * cx + cy * cy)
    if not math.isfinite(radius_sq) or radius_sq <= 0:
        raise ValueError(f"圆拟合失败：半径平方 {radius_sq}")
    radius = math.sqrt(radius_sq)
    residual = np.hypot(x - cx, y - cy) - radius
    return dict(center_x_v=cx, center_y_v=cy, radius_v=radius,
                rms_residual_v=float(np.sqrt(np.mean(residual ** 2))),
                max_abs_residual_v=float(np.max(np.abs(residual))))


def phasor_angles_deg(phasors: np.ndarray, fit: dict[str, float]) -> np.ndarray:
    """相量相对拟合圆心的角度（度）；相图上沿圆周转过的角度，用它做差分而不是用指令相位。"""
    rel = np.asarray(phasors, dtype=complex) - complex(fit["center_x_v"], fit["center_y_v"])
    return np.degrees(np.arctan2(rel.imag, rel.real))


def diagram_metrics(phasors: np.ndarray, fit: dict[str, float]) -> dict[str, Any]:
    """逐段差分给出切线斜率 |dS/dphi| 与 |dY/dphi|；角度取实测相位角，闭合回绕到首点。

    圆上切线斜率恒等于半径 |dS/dphi| = R；|dY/dphi| = R|cos phi| 只是切线在 Y 上的投影，
    随相位角在 0 与 R 之间变化。两者不是同一个量，报告斜率时只用前者。
    """
    phasors = np.asarray(phasors, dtype=complex)
    angles = phasor_angles_deg(phasors, fit)
    # 相位角跨 ±180° 时原始差分会出现 ±360° 跳变：先解缠再差分，闭合方向随扫描方向。
    unwrapped = np.unwrap(np.radians(angles))
    steps = np.diff(unwrapped)
    if steps.size == 0 or np.median(np.abs(steps)) <= 0:
        raise ValueError(f"相图相邻点相位角没有推进：{np.round(angles, 3).tolist()}")
    closing = unwrapped[0] + math.copysign(2.0 * math.pi, float(np.median(steps)))
    closed_angles = np.r_[unwrapped, closing]
    closed = np.r_[phasors, phasors[0]]
    dphi = np.diff(closed_angles)
    dphi_deg = np.degrees(dphi)
    step_deg = float(np.median(np.abs(dphi_deg)))
    dphasor = np.diff(closed)
    with np.errstate(invalid="ignore", divide="ignore"):
        # 弦长 = 2R sin(dphi/2)：直接用弦长除 dphi 会带 sinc 偏差（15° 步进低 0.29%），
        # 这里按 sin(dphi/2) 精确反解，圆上得到的就是半径本身。
        tangent = np.abs(dphasor) / (2.0 * np.abs(np.sin(dphi / 2.0)))
        abs_dy = np.abs(np.diff(closed.imag) / dphi)
    accepted = np.abs(np.abs(dphi_deg) - step_deg) <= max(0.2 * step_deg, 1.0)
    valid = accepted & np.isfinite(tangent) & np.isfinite(abs_dy)
    if not np.any(valid):
        raise ValueError(f"相图没有可用的段差分：步进 {step_deg:.3f}°，相位角 {np.round(angles, 3).tolist()}")
    return dict(
        phasor_angle_deg=angles.tolist(),
        tangent_v_per_rad=tangent.tolist(),
        abs_dy_v_per_rad=abs_dy.tolist(),
        segment_dphi_deg=dphi_deg.tolist(),
        segment_center_deg=(np.degrees((closed_angles[:-1] + closed_angles[1:]) / 2.0) % 360.0).tolist(),
        accepted=accepted.tolist(),
        step_deg_median=step_deg,
        tangent_median_v_per_rad=float(np.median(tangent[valid])),
        tangent_relative_spread=float((np.max(tangent[valid]) - np.min(tangent[valid]))
                                      / max(np.median(tangent[valid]), 1e-15)),
        abs_dy_median_v_per_rad=float(np.median(abs_dy[valid])),
        accepted_count=int(np.sum(valid)),
        accepted_total=int(valid.size),
    )


def choose_working_point(phases_deg: np.ndarray, phasors: np.ndarray,
                         fit: dict[str, float]) -> dict[str, Any]:
    """按圆模型取 |dY/dphi| = R|cos phi| 最大的相图点，作为细扫中心。"""
    angles = phasor_angles_deg(phasors, fit)
    score = np.abs(np.cos(np.radians(angles)))
    index = int(np.argmax(score))
    radius = float(fit["radius_v"])
    return dict(index=index,
                command_deg=float(np.asarray(phases_deg, dtype=float)[index]),
                phasor_angle_deg=float(angles[index]),
                cos_phi=float(score[index]),
                radius_v=radius,
                analytic_dy_dphi_v_per_rad=float(radius * score[index]))


def frame_quality(label: str, x_v: np.ndarray, y_v: np.ndarray, rate_sa_s: float) -> dict[str, Any]:
    """体检一段 XY 帧：直流幅度、最强单音幅度与频率；不合格直接报错，不把坏帧当有效记录。"""
    x = np.asarray(x_v, dtype=float)
    y = np.asarray(y_v, dtype=float)
    if x.size != y.size or x.size < 64:
        raise ValueError(f"{label} 帧样本数异常：x={x.size}, y={y.size}")
    z = x + 1j * y
    dc = complex(np.mean(z))
    spectrum = np.fft.fft(z - dc)
    freqs = np.fft.fftfreq(z.size, 1.0 / float(rate_sa_s))
    high = np.abs(freqs) >= TONE_MIN_HZ
    peak = int(np.argmax(np.where(high, np.abs(spectrum), -1.0)))
    tone_v = float(2.0 * abs(spectrum[peak]) / z.size)
    quality = dict(label=label, samples=int(z.size), rate_sa_s=float(rate_sa_s),
                   dc_v=float(abs(dc)), tone_v=tone_v, tone_hz=float(freqs[peak]),
                   std_x_v=float(np.std(x)), std_y_v=float(np.std(y)))
    if quality["dc_v"] * 1e3 < MIN_DC_MV:
        raise ValueError(f"{label} 直流幅度 {quality['dc_v'] * 1e3:.3f} mV 低于 {MIN_DC_MV:g} mV，"
                         "不能当解调输出")
    if tone_v > MAX_TONE_OVER_DC * quality["dc_v"]:
        raise ValueError(
            f"{label} 帧内 {quality['tone_hz']:.1f} Hz 单音 {tone_v * 1e3:.1f} mV 超过直流 "
            f"{quality['dc_v'] * 1e3:.1f} mV 的 {MAX_TONE_OVER_DC:.0%}；该帧不是滤波后的解调直流")
    if quality["std_x_v"] > MAX_STD_OVER_DC * quality["dc_v"]:
        raise ValueError(
            f"{label} 帧内标准差 {quality['std_x_v'] * 1e3:.1f} mV 超过直流 "
            f"{quality['dc_v'] * 1e3:.1f} mV 的 {MAX_STD_OVER_DC:g} 倍；该帧被宽带分量主导，"
            "不能用于噪声谱")
    return quality


def _read_point(ctx: StudyContext, label: str, phase_deg: float, duration_s: float,
                lockin: dict[str, Any]) -> complex:
    """采一段 XY 并返回其直流相量；温控窗口、写盘与前后回读一致性由 _xy 内部保证。"""
    return acquisition._xy(ctx, label, duration_s, lockin=lockin,
                           burst_command_deg=float(phase_deg), save_frame=acquisition._save_frame,
                           write_temperature=preparation.write_temperature, wait=sleep)


def _wait_for_stable(ctx: StudyContext, carrier: dict[str, Any], phase_deg: float,
                     lockin: dict[str, Any]) -> dict[str, Any]:
    """等原子响应建立：相邻两次直流相量差小于阈值才开扫；超时也继续，但记进研究目录。"""
    _carrier_set_phase(ctx, carrier, phase_deg)
    history: list[complex] = []
    started = time.monotonic()
    index = 0
    while True:
        mean = _read_point(ctx, f"mx_std_settle_{index:02d}", phase_deg, STABLE_READ_S, lockin)
        history.append(mean)
        elapsed = time.monotonic() - started
        delta = abs(history[-1] - history[-2]) if len(history) > 1 else float("nan")
        shown = "—" if not math.isfinite(delta) else f"{delta * 1e3:.3f} mV"
        print(f"  稳定等待 {index + 1}：|S|={abs(mean) * 1e3:.3f} mV，与上次差 {shown}（已 {elapsed:.1f} s）",
              flush=True)
        if len(history) > 1 and delta <= STABLE_TOL_V:
            record = dict(stable=True, waited_s=elapsed, reads=len(history), last_delta_v=float(delta),
                          phasors=[[float(z.real), float(z.imag)] for z in history])
            ctx.state["settle"] = record
            ctx.save()
            return record
        if elapsed >= STABLE_TIMEOUT_S:
            record = dict(stable=False, waited_s=elapsed, reads=len(history), last_delta_v=float(delta),
                          phasors=[[float(z.real), float(z.imag)] for z in history])
            ctx.state["settle"] = record
            ctx.save()
            print(f"  [警告] 稳定等待超时（{elapsed:.1f} s），按当前读数继续", flush=True)
            return record
        index += 1
        sleep(STABLE_POLL_S)


def _scan_phase(ctx: StudyContext, carrier: dict[str, Any], grid_deg: list[float],
                point_duration_s: float) -> tuple[list[str], np.ndarray, dict[str, Any]]:
    """整周相位扫描；先等响应稳定并在首点采一段丢弃，末尾再回采首点量整圈漂移。"""
    coarse_lockin = acquisition.lockin_readback(ctx)
    settle = _wait_for_stable(ctx, carrier, grid_deg[0], coarse_lockin)
    warm = _read_point(ctx, "mx_std_warmup_00", grid_deg[0], point_duration_s, coarse_lockin)
    print(f"  预热丢弃：{grid_deg[0]:6.1f}° -> X={warm.real:+.6f} V, Y={warm.imag:+.6f} V "
          f"（稳定等待 {settle['waited_s']:.1f} s，{settle['reads']} 次读数）", flush=True)
    labels: list[str] = []
    phasors: list[complex] = []
    for index, phase in enumerate(grid_deg):
        _carrier_set_phase(ctx, carrier, phase)
        label = f"mx_std_coarse_{index:02d}"
        mean = _read_point(ctx, label, phase, point_duration_s, coarse_lockin)
        labels.append(label)
        phasors.append(mean)
        print(f"  相图 {index + 1}/{len(grid_deg)}：{phase:6.1f}° -> "
              f"X={mean.real:+.6f} V, Y={mean.imag:+.6f} V", flush=True)
    _carrier_set_phase(ctx, carrier, grid_deg[0])
    repeat = _read_point(ctx, "mx_std_repeat_00", grid_deg[0], point_duration_s, coarse_lockin)
    drift_v = float(abs(repeat - phasors[0]))
    print(f"  回采首点：{grid_deg[0]:6.1f}° -> 与首点相差 {drift_v * 1e6:.3f} uV", flush=True)
    info = dict(warmup_label="mx_std_warmup_00", repeat_label="mx_std_repeat_00",
                first_point_drift_v=drift_v,
                warmup_delta_v=float(abs(warm - phasors[0])),
                settle=settle,
                warmup_phasor=[float(warm.real), float(warm.imag)],
                repeat_phasor=[float(repeat.real), float(repeat.imag)])
    ctx.state["phase_diagram"] = {"labels": labels, "grid_deg": list(grid_deg), **info}
    ctx.save()
    return labels, np.asarray(phasors, dtype=complex), info


def as_phasors(values) -> np.ndarray:
    """把复数相量或 [[real, imag], ...] 记录统一成一维复数数组。"""
    items = []
    for item in values:
        if isinstance(item, (complex, int, float, np.floating, np.integer)):
            items.append(complex(item))
        else:
            items.append(complex(float(item[0]), float(item[1])))
    return np.asarray(items, dtype=complex)


def fine_scan_slope(commands_deg: list[float], phasors, fit: dict[str, float]) -> dict[str, Any]:
    """用细扫各点的实测相位角线性拟合 dY/dphi，并给出最接近切向沿 Y 的那个点。"""
    values = as_phasors(phasors)
    if values.size < 3:
        raise ValueError(f"细扫点数不足 3 个，无法拟合斜率：{values.size}")
    angles = phasor_angles_deg(values, fit)
    unwrapped = np.unwrap(np.radians(angles))
    design = unwrapped - unwrapped.mean()
    slope, intercept = np.polyfit(design, values.imag, 1)
    score = np.abs(np.cos(np.radians(angles)))
    best = int(np.argmax(score))
    residual = values.imag - (intercept + slope * design)
    return dict(slope_v_per_rad=float(slope), intercept_v=float(intercept),
                residual_v=float(np.std(residual)),
                best_index=best,
                best_command_deg=float(np.asarray(commands_deg, dtype=float)[best]),
                best_phasor_angle_deg=float(angles[best]),
                best_cos_phi=float(score[best]),
                analytic_v_per_rad=float(fit["radius_v"] * score[best]),
                phasor_angle_deg=angles.tolist())


def _fine_scan(ctx: StudyContext, carrier: dict[str, Any], center_deg: float,
               point_duration_s: float, lockin: dict[str, Any]) -> dict[str, Any]:
    """工作点附近等步长细扫；用实测相位角回归 |dY/dphi|，与圆模型 R|cos phi| 互校。"""
    offsets = np.arange(-FINE_SPAN_DEG, FINE_SPAN_DEG + 0.5 * FINE_STEP_DEG, FINE_STEP_DEG)
    commands = [float((center_deg + float(offset)) % 360.0) for offset in offsets]
    labels: list[str] = []
    phasors: list[complex] = []
    for index, phase in enumerate(commands):
        _carrier_set_phase(ctx, carrier, phase)
        label = f"mx_std_fine_{index:02d}"
        mean = _read_point(ctx, label, phase, point_duration_s, lockin)
        labels.append(label)
        phasors.append(mean)
        print(f"  细扫 {index + 1}/{len(commands)}：{phase:7.2f}° -> "
              f"X={mean.real:+.6f} V, Y={mean.imag:+.6f} V", flush=True)
    record = dict(labels=labels, commands_deg=commands,
                  phasors=[[float(z.real), float(z.imag)] for z in phasors])
    ctx.state["fine_scan"] = record
    ctx.save()
    return record


def _capture_noise(ctx: StudyContext, segments: int, duration_s: float) -> list[str]:
    """静态解调配置下分段采集噪声：与相图同一条时间常数与采样率，5 kHz 分量已被滤掉。

    动态配置（1 us 时间常数、50 kSa/s）是为脉冲瞬态准备的，会把 5 kHz 射频分量原样放过，
    噪声谱会被这个单音主导，不能用于相位噪声。
    """
    lockin = acquisition.lockin_readback(ctx)
    labels: list[str] = []
    for index in range(segments):
        label = f"mx_std_noise_{index:02d}_xy"
        acquisition._xy(ctx, label, duration_s, lockin=lockin,
                        segment_index=index, segment_count=segments,
                        save_frame=acquisition._save_frame,
                        write_temperature=preparation.write_temperature, wait=sleep,
                        source_mode="mx_standard_unpulsed")
        labels.append(label)
        print(f"  噪声 {index + 1}/{segments} 段完成（温控已恢复并等待）", flush=True)
    ctx.state["noise_paths"] = dict(labels=labels, segments=segments, duration_s=duration_s,
                                    demod_dynamic=False,
                                    time_constant_s=float(lockin["time_constant_s"]),
                                    stream_rate_sa_s=float(lockin["stream_rate_sa_s"]))
    ctx.save()
    return labels
