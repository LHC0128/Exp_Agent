"""两个 Mx 实验共用的相图、帧体检与细扫斜率纯算法；不连接仪器、不写文件、不依赖实验包。

跨实验的 Mx 读出链分析在这里统一：

- 帧体检把直流幅度、最强单音与标准差当作解调直流的有效性判据；宽带档（dynamic=True）
  的 5 kHz 载波泄漏连同 10/15/20 kHz 谐波是读出链已知寄生项，单音搜索限制在目标分析
  频段内并按 FFT bin 宽自适应扣除，不据此判坏帧；
- 代数圆拟合、实测相位角、逐段切线/|dY/dphi| 指标与工作点选择；
- 细扫斜率回归：标准 Mx 用实测相位角口径（basis="measured"），逐幅度点扫描用细扫指令
  相位口径（basis="command"，对圆心漂移不敏感）；
- 锁相回读状态校验、帧加载与逐帧直流相量。

两条斜率口径的算法数值、字段与错误信息由两个实验的回归测试固定，迁移前后保持一致。
"""
from __future__ import annotations

import math
from pathlib import Path
from typing import Any

import numpy as np

from . import tone_fit

# 帧体检：帧内最强单音不得超过直流的这一比例，否则该帧不是滤波后的解调直流。
# 只查 100 Hz 以上的单音：低频段的涨落就是待测噪声本身，不能当单音。
MAX_TONE_OVER_DC = 0.2
TONE_MIN_HZ = 100.0
# 宽带档的帧体检只看目标分析频段：5 kHz 载波泄漏连同它的工频边带（实测 −5050 Hz）属于
# 读出链已知寄生项，落在 1–1000 Hz 之外，不能据此把整帧判坏。
TONE_MAX_HZ_DYNAMIC = 1200.0
MAX_STD_OVER_DC = 5.0
MIN_DC_MV = 0.5
# 宽带档下 5 kHz 载波泄漏是读出链的已知寄生项：帧体检不看这些频点的单音。
LEAKAGE_EXCLUSION_HZ = tone_fit.CARRIER_HARMONICS_HZ
# 剔除窗口既给绝对下限，也按 FFT bin 宽自适应：真机的 5 kHz 泄漏会偏到整频点 1 Hz 处
# （实测 −4999.0 Hz），固定 ±1 Hz 会把边界上的强单音误判成坏帧。
TONE_EXCLUSION_TOL_HZ = 1.0
TONE_EXCLUSION_BINS = 8.0
LOCKIN_KEYS = ("phase_deg", "order", "time_constant_s", "stream_rate_sa_s", "oscillator_hz")
LOCKIN_PHASE_ATOL_DEG = 1e-3
LOCKIN_RTOL = 1e-6
DAQ_STREAM_RTOL = 0.003


def _number(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    try:
        value = float(value)
    except OverflowError:
        return None
    return value if math.isfinite(value) else None


def frame_quality(label: str, x_v: np.ndarray, y_v: np.ndarray, rate_sa_s: float, *, dynamic: bool = False) -> dict:
    """体检一段 XY 帧：直流幅度、最强单音幅度与频率；不合格直接报错，不把坏帧当有效记录。

    宽带档（dynamic=True）下 5 kHz 载波及其低次谐波是读出链的已知寄生项，单音搜索限制在
    TONE_MAX_HZ_DYNAMIC 以内的目标分析频段，并把剔除的谐波记进 excluded_hz；窄带档沿用原来的
    全频段单音判据。标准差判据只按分析频段内的分量判定，宽带档的全频段标准差仍记录便于核查。
    """
    x = np.asarray(x_v, dtype=float)
    y = np.asarray(y_v, dtype=float)
    if x.size != y.size or x.size < 64:
        raise ValueError(f"{label} 帧样本数异常：x={x.size}, y={y.size}")
    z = x + 1j * y
    dc = complex(np.mean(z))
    spectrum = np.fft.fft(z - dc)
    freqs = np.fft.fftfreq(z.size, 1.0 / float(rate_sa_s))
    high = np.abs(freqs) >= TONE_MIN_HZ
    excluded: list[float] = []
    if dynamic:
        high &= np.abs(freqs) <= TONE_MAX_HZ_DYNAMIC
        bin_hz = float(rate_sa_s) / float(z.size)
        tolerance = max(TONE_EXCLUSION_TOL_HZ, TONE_EXCLUSION_BINS * bin_hz)
        for spur in LEAKAGE_EXCLUSION_HZ:
            if spur < 0.5 * float(rate_sa_s):
                high &= np.abs(np.abs(freqs) - spur) > tolerance
                excluded.append(float(spur))
    if not np.any(high):
        raise ValueError(f"{label} 帧没有可用于单音体检的频段")
    peak = int(np.argmax(np.where(high, np.abs(spectrum), -1.0)))
    tone_v = float(2.0 * abs(spectrum[peak]) / z.size)
    std_x, std_y = float(np.std(x)), float(np.std(y))
    if dynamic:
        # 宽带帧的全频段涨落主要由 5 kHz 泄漏贡献；判据只看分析频段内的分量，
        # 全频段标准差仍记录，便于事后核查。
        in_band = np.fft.ifft(np.where(np.abs(freqs) <= TONE_MAX_HZ_DYNAMIC, spectrum, 0.0))
        std_x_band = float(np.std(np.real(in_band)))
        std_y_band = float(np.std(np.imag(in_band)))
    else:
        std_x_band, std_y_band = std_x, std_y
    dc_v = float(abs(dc))
    tone_hz = float(freqs[peak])
    quality = dict(label=label, samples=int(z.size), rate_sa_s=float(rate_sa_s), dynamic=bool(dynamic),
                   dc_v=dc_v, tone_v=tone_v, tone_hz=tone_hz,
                   std_x_v=std_x, std_y_v=std_y,
                   std_x_band_v=std_x_band, std_y_band_v=std_y_band, excluded_hz=excluded)
    if dc_v * 1e3 < MIN_DC_MV:
        raise ValueError(f"{label} 直流幅度 {dc_v * 1e3:.3f} mV 低于 {MIN_DC_MV:g} mV，"
                         "不能当解调输出")
    if tone_v > MAX_TONE_OVER_DC * dc_v:
        raise ValueError(
            f"{label} 帧内 {tone_hz:.1f} Hz 单音 {tone_v * 1e3:.1f} mV 超过直流 "
            f"{dc_v * 1e3:.1f} mV 的 {MAX_TONE_OVER_DC:.0%}；该帧不是滤波后的解调直流")
    # std 判据按分析频段内的分量判定：宽带档全频段涨落主要由 5 kHz 泄漏贡献（实测约
    # 250 mV 对直流 14 mV），只有频段内分量才反映这一帧能否当解调直流用。
    if std_x_band > MAX_STD_OVER_DC * dc_v:
        raise ValueError(
            f"{label} 帧内分析频段标准差 {std_x_band * 1e3:.1f} mV 超过直流 "
            f"{dc_v * 1e3:.1f} mV 的 {MAX_STD_OVER_DC:g} 倍；该帧被宽带分量主导，"
            "不能用于噪声谱")
    return quality


def circle_fit(x: np.ndarray, y: np.ndarray) -> dict:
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


def phasor_angles_deg(phasors, fit: dict) -> np.ndarray:
    """相量相对拟合圆心的角度（度）；相图上沿圆周转过的角度，用它做差分而不是用指令相位。"""
    rel = np.asarray(phasors, dtype=complex) - complex(fit["center_x_v"], fit["center_y_v"])
    return np.degrees(np.arctan2(rel.imag, rel.real))


def diagram_metrics(phasors, fit: dict) -> dict:
    """逐段差分给出切线斜率 |dS/dphi| 与 |dY/dphi|；角度取实测相位角，闭合回绕到首点。

    圆上切线斜率恒等于半径 |dS/dphi| = R；|dY/dphi| = R|cos phi| 只是切线在 Y 上的投影，
    随相位角在 0 与 R 之间变化，报告斜率时只用前者。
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


def choose_working_point(phases_deg, phasors, fit: dict) -> dict:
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


def as_phasors(values) -> np.ndarray:
    """把复数相量或 [[real, imag], ...] 记录统一成一维复数数组。"""
    items = []
    for item in values:
        if isinstance(item, (complex, int, float, np.floating, np.integer)):
            items.append(complex(item))
        else:
            items.append(complex(float(item[0]), float(item[1])))
    return np.asarray(items, dtype=complex)


def fine_offsets(span_deg: float, step_deg: float) -> np.ndarray:
    """工作点附近等步长细扫的偏移序列：半宽 span_deg、步长 step_deg（含两端）。"""
    return np.arange(-span_deg, span_deg + 0.5 * step_deg, step_deg)


def fine_scan_slope(commands_deg, phasors, fit: dict, *, basis: str = "measured") -> dict:
    """细扫斜率回归，并给出最接近切向沿 Y 的那个点。

    basis="measured"（标准 Mx 口径）：回归自变量取实测相位角，圆模型拟合圆心与相位角
    直接确定 dY/dphi；basis="command"（逐幅度点扫描口径）：回归自变量取细扫指令相位差，
    逐幅度点的圆心/相位随控制场幅度漂移不会混进斜率，实测相位角仍用于选切向点并给出
    局部切线幅值。
    """
    values = as_phasors(phasors)
    if values.size < 3:
        raise ValueError(f"细扫点数不足 3 个，无法拟合斜率：{values.size}")
    angles = phasor_angles_deg(values, fit)
    score = np.abs(np.cos(np.radians(angles)))
    best = int(np.argmax(score))
    if basis == "measured":
        unwrapped = np.unwrap(np.radians(angles))
        design = unwrapped - unwrapped.mean()
        slope, intercept = np.polyfit(design, np.imag(values), 1)
        residual = np.imag(values) - (intercept + slope * design)
        return dict(slope_v_per_rad=float(slope), intercept_v=float(intercept),
                    residual_v=float(np.std(residual)),
                    best_index=best,
                    best_command_deg=float(np.asarray(commands_deg, dtype=float)[best]),
                    best_phasor_angle_deg=float(angles[best]),
                    best_cos_phi=float(score[best]),
                    analytic_v_per_rad=float(fit["radius_v"] * score[best]),
                    phasor_angle_deg=angles.tolist())
    if basis != "command":
        raise ValueError(f"未知的细扫斜率口径：{basis!r}")
    command_rad = np.unwrap(np.radians(np.asarray(commands_deg, dtype=float)))
    design = command_rad - command_rad.mean()
    slope, intercept = np.polyfit(design, np.imag(values), 1)
    slope_x, _ = np.polyfit(design, np.real(values), 1)
    local_radius = float(np.hypot(float(slope_x), float(slope)))
    residual = np.imag(values) - (intercept + slope * design)
    return dict(slope_v_per_rad=float(slope), abs_slope_v_per_rad=float(abs(slope)),
                intercept_v=float(intercept), residual_v=float(np.std(residual)),
                best_index=best,
                best_command_deg=float(np.asarray(commands_deg, dtype=float)[best]),
                best_phasor_angle_deg=float(angles[best]),
                best_cos_phi=float(score[best]),
                local_tangent_radius_v=local_radius,
                analytic_v_per_rad=float(local_radius * score[best]),
                phasor_angle_deg=angles.tolist())


def _lockin_state(metadata) -> dict[str, Any]:
    """从帧元数据读回锁相状态：相位、阶数、时间常数、传输率与振荡器频率。"""
    state = metadata.get("lockin")
    if not isinstance(state, dict):
        raise ValueError("缺少锁相回读状态")
    numbers = {key: _number(state.get(key)) for key in LOCKIN_KEYS}
    attestation: dict[str, float] = {}
    for key, value in numbers.items():
        if value is None:
            raise ValueError("锁相回读状态不完整或数值无效")
        attestation[key] = value
    order = attestation["order"]
    if (any(attestation[key] <= 0 for key in LOCKIN_KEYS[1:])
            or not 1 <= order <= 8 or not order.is_integer()):
        raise ValueError("锁相回读状态不完整或数值无效")
    if not math.isclose(metadata["rate_sa_s"], attestation["stream_rate_sa_s"], rel_tol=DAQ_STREAM_RTOL):
        raise ValueError("XY 帧实际率与锁相传输率回读不一致")
    attestation["order"] = int(order)
    return attestation


def same_lockin(a: dict, b: dict) -> bool:
    """两帧的锁相回读状态是否一致：相位按 360° 余数、阶数严格相等、其余按相对容差。"""
    return (abs(math.remainder(a["phase_deg"] - b["phase_deg"], 360.0)) <= LOCKIN_PHASE_ATOL_DEG
            and a["order"] == b["order"]
            and all(math.isclose(a[key], b[key], rel_tol=LOCKIN_RTOL) for key in LOCKIN_KEYS[2:]))


def load_frames(run_dir: Path, labels, *, read_frame, dynamic: bool = False) -> list[dict]:
    """按标签读取原始 XY 帧并体检；任一帧不合格即中止。

    read_frame(run_dir, label, "xy") 由调用方实验模块提供，本模块不依赖具体实验的 run_format。
    """
    frames = []
    for label in labels:
        meta, arrays = read_frame(run_dir, label, "xy")
        quality = frame_quality(label, arrays["x_v"], arrays["y_v"], float(meta["rate_sa_s"]), dynamic=dynamic)
        frames.append(dict(label=label, metadata=meta, quality=quality, time_s=arrays["time_s"],
                           x_v=arrays["x_v"], y_v=arrays["y_v"]))
    return frames


def frame_phasors(frames) -> np.ndarray:
    """逐帧直流相量（复数数组）。"""
    return np.asarray([complex(np.mean(f["x_v"]), np.mean(f["y_v"])) for f in frames], dtype=complex)
