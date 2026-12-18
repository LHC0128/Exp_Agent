"""Mx 相位灵敏度族共用的相图、基带频响与相位灵敏度离线算法；不连接仪器、不改写 raw。

A03/A04 的圆拟合、工作点斜率与帧体检同时用作采集期判据；A05 的基带频响用共享泄漏模型
拟合音调幅值，并按 √Lorentzian H0 归一化；A06 的无调制噪声经 Welch PSD 与共享回补折算成
相位灵敏度（µrad/√Hz）。A05 被跳过时不拟合实测频响，改用默认 √Lorentzian（fc 取参数、
H0 = K0）回补全频段，summary 标记 transfer_skipped 与 response_model。
实验差异全部由 AnalysisSpec 提供：run_format 模块（读帧与参数快照）、experiment_id、
data_type、analysis_version、summary 与四张图的文件名、细扫半宽/步长、分析覆盖键和
summary 的 method_notes。本模块不导入任何具体实验包；调用方保留自己的薄封装、公开函数
与实验产物名。帧体检、圆拟合、切线指标、细扫斜率与锁相回读校验放在
z_chain_common.mx_phase，各实验的采集判据由同一份代码保证。所有拟合都基于已保存的原始帧，
可离线重算。

调用方的运行配置须包含 A03–A06 的状态记录（phase_diagram / fine_scan / noise /
pm_alignment / transfer 与 main_field.current_after_ma），参数快照须提供
y_rf_freq_hz、y_rf_vpp、welch_segment_s、demod_dynamic_tc_s、skip_frequency_response、
default_response_fc_hz 与 pm_frequencies_hz；这些键与标准 Mx 的 run_format 约定一致。
"""
from __future__ import annotations

import json
import math
from dataclasses import dataclass
from pathlib import Path
from types import ModuleType
from typing import Any

import numpy as np
import yaml

from ...analysis_execution import file_signature
from ...experiment_runtime import check_cancelled
from . import mx_phase, spectrum_plot, tone_fit, transfer, welch_psd

# 帧体检、圆拟合、逐段切线指标、细扫斜率与锁相回读校验放在 z_chain_common.mx_phase；
# 模块级别名保持既有导入路径不变。默认细扫斜率取 measured 口径（实测相位角）。
frame_quality = mx_phase.frame_quality
circle_fit = mx_phase.circle_fit
phasor_angles_deg = mx_phase.phasor_angles_deg
diagram_metrics = mx_phase.diagram_metrics
choose_working_point = mx_phase.choose_working_point
as_phasors = mx_phase.as_phasors
frame_phasors = mx_phase.frame_phasors
_lockin_state = mx_phase._lockin_state
_same_lockin = mx_phase.same_lockin
fine_scan_slope = mx_phase.fine_scan_slope

# 测量口径固定取 y 走线（工作点切线投影）：线性折算不受相角缠绕影响。
# θ 走线只作诊断；宽带档（TC 1 µs）解调输出带出 −5 kHz 载波镜像（输入直流偏置经解调混频
# 落到载波频率，实测幅值可达圆半径的 49 倍），不先隔离就会把 atan2 拖成整周缠绕。
NOISE_LOWPASS_HZ = 1200.0
THETA_WRAP_LIMIT_RAD = 0.25
# 与 rf_phase_response / rf_phase_sensitivity 研究同口径的低频段；50/100 Hz 工频另行报告。
BAND_HZ = (3.0, 50.0)
MAINS_HZ = (50.0, 100.0, 150.0, 200.0, 250.0)
FRAME_ERRORS = (OSError, ValueError, TypeError, KeyError, EOFError, np.linalg.LinAlgError)

DEFAULT_TRANSFER_PLOT_TITLE = "A05/A06: Phase sensitivity ASD (left) and |H(f)| / H0 (right)"
DEFAULT_TRANSFER_PLOT_TITLE_SKIPPED = (
    "A05 skipped: A06 phase sensitivity (left) and default sqrt-Lorentzian response (right)")
# summary 的方法说明与实验口径绑定；不同实验可在 AnalysisSpec 里整体替换。
DEFAULT_METHOD_NOTES: tuple[str, ...] = (
    "A05 用 MF-MOD 2° 峰值相干边带调相，|H(f)| = |Y_pk(f)| / phase_pk(f)，与 Mx 脉冲射频相位灵敏度实验同一张频率表与同一采样口径。",
    "A05 行内 y_pk_se_v / y_snr 保留未扣工频与载波泄漏的原始口径，y_pk_se_clean_v / y_snr_clean 为联合扣除 50–250 Hz 工频谐波与 5 kHz 载波泄漏（含 10/15/20 kHz 谐波）后的 clean 口径；与基频/二次谐波不碰撞的工频谐波在最小二乘正交解调中一并投影去除。",
    "A05 的 5 kHz 载波泄漏来自 Demod 4 宽带解调（DEMOD_DYNAMIC_TC 为微秒级）：输入直流偏置经解调混频落到载波频率，10/15/20 kHz 为其谐波；它是读出链已知寄生项、不是原子信号，只作为回归干扰项扣除。",
    "A05 对 |H(f)| 拟合以 0 Hz 为中心的 √Lorentzian 线型 H0 / sqrt(1 + (f/fc)²) 并以零频截距 H0 归一化；A06 灵敏度谱用同一模型做全频段回补。",
    "A05 被跳过（SKIP_FREQUENCY_RESPONSE）时不测基带频响，改用默认 √Lorentzian：fc 取 DEFAULT_RESPONSE_FC_HZ、H0 取工作点实测斜率 K0，summary 标记 transfer_skipped=true 与 response_model=default_fc_lorentzian，属假设口径而非实测拟合。",
    "A06 灵敏度谱以 µrad/√Hz 输出：多温控分段各自计算 Welch PSD 后按段数等权平均，不跨恢复温控窗口拼接波形；只要存在 ≥2 个相邻硬合格频点就做对数插值与全频段回补，质检不足只标 referral_quality=advisory。",
    "相位灵敏度测量口径为 y 走线（工作点切线投影）：宽带档 A06 帧先按保留直流低通隔离 −5 kHz 载波镜像再取切线投影；θ 走线只作诊断，帧内相角散布超过阈值即判为缠绕不可用，不参与灵敏度结果。",
    "低频闭合（|H|/|K0| 0.8–1.2）等参考指标仅作告警与图例标注，不阻止有效频点参与出图与相位噪声折算。",
)


@dataclass(frozen=True, slots=True)
class AnalysisSpec:
    """Mx 相位灵敏度族分析的身份、产物与实验差异参数。

    run_format 是实验模块的 run_format，调用方经它提供 read_frame、parameters 与
    require_raw_format。experiment_id / data_type 用于身份核对与 summary 缺省值；
    analysis_version 原样写入 summary；summary_name 与四张图文件名必须与 run_format
    的产物常量一致；fine_span_deg / fine_step_deg 决定工作点细扫偏移；analysis_keys
    决定允许的分析覆盖值；method_notes 原样写入 summary 的方法说明。
    """
    run_format: ModuleType
    experiment_id: str
    data_type: str
    analysis_version: str
    summary_name: str = "summary.json"
    diagram_plot: str = "phase_diagram.png"
    noise_plot: str = "noise_paths.png"
    phase_transfer_plot: str = "phase_transfer.png"
    phase_noise_plot: str = "phase_noise.png"
    fine_span_deg: float = 5.0
    fine_step_deg: float = 1.0
    analysis_keys: tuple[str, ...] = ()
    method_notes: tuple[str, ...] = DEFAULT_METHOD_NOTES
    transfer_plot_title: str = DEFAULT_TRANSFER_PLOT_TITLE
    transfer_plot_title_skipped: str = DEFAULT_TRANSFER_PLOT_TITLE_SKIPPED


def fine_offsets(spec: AnalysisSpec) -> np.ndarray:
    """工作点附近等步长细扫的偏移序列（半宽与步长由 spec 给出，含两端）。"""
    return mx_phase.fine_offsets(spec.fine_span_deg, spec.fine_step_deg)


def load_frames(spec: AnalysisSpec, run_dir: Path, labels, *, dynamic: bool = False) -> list[dict]:
    """按标签读取原始 XY 帧并体检；任一帧不合格即中止。"""
    return mx_phase.load_frames(run_dir, labels, read_frame=spec.run_format.read_frame, dynamic=dynamic)


def output_path(run_dir, name):
    """运行目录内的产物路径；越界即拒绝。"""
    root = Path(run_dir).resolve()
    path = (root / name).resolve()
    if path != root and root not in path.parents:
        raise ValueError("输入或产物路径越出运行目录")
    return path


def load_config(spec: AnalysisSpec, run_dir: Path):
    """读取本轮 experiment_config.yaml 与参数快照，不使用当前默认值代替。"""
    with output_path(run_dir, "experiment_config.yaml").open(encoding="utf-8") as stream:
        config = yaml.load(stream, Loader=getattr(yaml, "CSafeLoader", yaml.SafeLoader))
    spec.run_format.require_raw_format(config)
    if config.get("completion_status") == "running":
        raise ValueError("本轮采集仍在写入")
    if spec.data_type and config.get("data_type") not in (None, spec.data_type):
        raise ValueError("运行目录的数据类型与本实验不符")
    return config, spec.run_format.parameters(config)


def resolve_options(spec: AnalysisSpec, base, options):
    if unknown := options.keys() - set(spec.analysis_keys):
        raise ValueError("不支持的分析覆盖值：" + "、".join(sorted(unknown)))
    return type(base).from_external(base.to_external() | options)


def signature(path):
    return file_signature(path)


def fingerprint(run_dir):
    """分析输入指纹：运行配置与全部原始帧的大小与摘要。"""
    root = Path(run_dir)
    result = {"experiment_config.yaml": signature(output_path(root, "experiment_config.yaml"))}
    result.update(("raw/" + p.name, signature(p)) for p in sorted(output_path(root, "raw").glob("*.npz")))
    return result


def _number(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    try:
        value = float(value)
    except OverflowError:
        return None
    return value if math.isfinite(value) else None


def _mapping(value):
    return value if isinstance(value, dict) else {}


def _text(value):
    return value if isinstance(value, str) and value.strip() else None


def _verify_attestations(metadata, **expected):
    if any(key in metadata and metadata[key] != value for key, value in expected.items()):
        raise ValueError("帧的频率、激励模式或监视标签与采集清单不符")


def band_median(freqs, asd, band=BAND_HZ) -> float:
    mask = (freqs >= band[0]) & (freqs <= band[1])
    return float(np.median(asd[mask])) if np.any(mask) else float("nan")


def mains_median(freqs, asd) -> float:
    """50 Hz 及其谐波附近的 ASD 中位值，单独报告工频，不并入低频段结论。"""
    values = []
    for line in MAINS_HZ:
        mask = np.abs(freqs - line) <= 1.0
        if np.any(mask):
            values.append(float(np.median(asd[mask])))
    return float(np.median(values)) if values else float("nan")


def lowpass_keep_dc(values, rate_sa_s: float, hi_hz: float = NOISE_LOWPASS_HZ) -> np.ndarray:
    """保留直流的频域低通：隔离宽带档 −5 kHz 载波镜像，供 θ 走线诊断使用。"""
    data = np.asarray(values, dtype=float)
    if data.size < 8 or not math.isfinite(rate_sa_s) or rate_sa_s <= 0:
        return data
    spectrum = np.fft.rfft(data)
    freqs = np.fft.rfftfreq(data.size, 1.0 / rate_sa_s)
    mask = np.ones(freqs.shape, dtype=float)
    mask[freqs > hi_hz] = 0.0
    taper = (freqs > hi_hz * 0.85) & (freqs <= hi_hz)
    if np.any(taper):
        mask[taper] = np.linspace(1.0, 0.0, int(taper.sum()))
    return np.fft.irfft(spectrum * mask, data.size)


def _frames_are_dynamic(spec: AnalysisSpec, run_dir: Path, labels, params) -> bool:
    """按首帧回读的时间常数判断噪声段是宽带档还是历史窄带档。"""
    if not labels:
        return False
    meta, _ = spec.run_format.read_frame(run_dir, labels[0], "xy")
    state = _mapping(meta.get("lockin"))
    tc = _number(state.get("time_constant_s"))
    return tc is not None and math.isclose(tc, params.demod_dynamic_tc_s, rel_tol=0.01)


def transfer_rows(spec: AnalysisSpec, run_dir: Path, attempts) -> list[dict]:
    """读取 A05 每档 XY 帧，按共享泄漏模型拟合音调并给出 |H(f)|。"""
    rows: list[dict] = []
    reference = None
    for index, item in enumerate(attempts, 1):
        check_cancelled()
        frequency = _number(item.get("frequency_hz"))
        pm_rad = _number(item.get("phase_pk_rad"))
        label = _text(item.get("xy_label"))
        row: dict[str, Any] = dict(attempt=index, frequency_hz=frequency, repeat=False, phase_pk_rad=pm_rad,
                                   xy_label=label, accepted=False, quality_passed=False, warnings="", reason="")
        hard, warnings = [], []
        if frequency is None:
            hard.append("频点缺失或不是有限数值")
        if pm_rad is None or pm_rad <= 0:
            hard.append("缺少有效的调相峰值（phase_pk_rad）")
        if label is None:
            hard.append("缺少 XY 帧")
        else:
            try:
                metadata, arrays = spec.run_format.read_frame(run_dir, label, "xy")
                _verify_attestations(metadata, frequency_hz=frequency)
                state = _lockin_state(metadata)
                if reference is None:
                    reference = state
                elif not _same_lockin(state, reference):
                    hard.append("频响帧锁相状态与本轮首个频点不一致")
                fit = tone_fit.fit_tone(arrays["time_s"], arrays["x_v"], arrays["y_v"],
                                        metadata["rate_sa_s"], frequency,
                                        correlation_s=state["order"] * state["time_constant_s"])
                collisions = fit.pop("mains_collision_hz", [])
                fit.pop("mains_harmonics_hz", None)
                fit.pop("mains_guard_hz", None)
                carrier_terms = fit.pop("carrier_terms_hz", [])
                carrier_skipped = fit.pop("carrier_skipped", [])
                row.update(fit)
                row["mains_collision"] = "，".join(f"{value:g}" for value in collisions)
                row["carrier_terms_hz"] = "，".join(f"{value:g}" for value in carrier_terms)
                row["carrier_skipped"] = "；".join(carrier_skipped)
                if row["y_snr_clean"] < tone_fit.MIN_TONE_SNR:
                    warnings.append(f"Y 音调信噪比低于 {tone_fit.MIN_TONE_SNR:g}"
                                    f"（原始 {row['y_snr']:.2f}，扣除工频与载波泄漏后 {row['y_snr_clean']:.2f}）")
                gain = row["y_pk_v"] / pm_rad
                gain_se = row["y_pk_se_clean_v"] / pm_rad
                if not math.isfinite(gain) or gain <= 0 or not math.isfinite(gain_se):
                    hard.append("实测调相幅值换算的增益无效")
                else:
                    row.update(h_v_per_rad=gain, h_fit_se_v_per_rad=gain_se)
            except FRAME_ERRORS as exc:
                hard.append(f"XY 帧或音调拟合无效：{exc}")
        row.update(accepted=not hard, reason="；".join(hard),
                   quality_passed=(not hard) and (not warnings), warnings="；".join(warnings))
        rows.append(row)
    return rows


def _closure(configured, accepted, k0) -> dict:
    """最低配置频点的 |H| 与静态工作点斜率 |K0| 的闭合比，只作告警不扣留。"""
    closure = dict(frequency_hz=configured[0] if configured else None,
                   accepted_range=list(transfer.CLOSURE_RANGE), passed=False)
    gain = accepted.get(configured[0], {}).get("h_v_per_rad") if configured else None
    if gain is None or not k0:
        closure["reason"] = "最低配置频点缺少合格增益或有效工作点斜率"
        return closure
    ratio = float(gain / abs(k0))
    closure.update(normalized_gain=ratio, passed=transfer.CLOSURE_RANGE[0] <= ratio <= transfer.CLOSURE_RANGE[1])
    if not closure["passed"]:
        closure["reason"] = "最低频点 H/|K0| 超出 0.8–1.2；仅作告警"
    return closure


def _coarse_diagram(spec: AnalysisSpec, run_dir, coarse_labels, diagram_state):
    """A03 相图：圆拟合、切线指标与工作点选择。"""
    coarse = load_frames(spec, run_dir, coarse_labels)
    phasors = frame_phasors(coarse)
    fit = circle_fit(np.real(phasors), np.imag(phasors))
    radius = float(fit["radius_v"])
    metrics = diagram_metrics(phasors, fit)
    grid = [float(value) for value in diagram_state.get("grid_deg") or ()]
    chosen = choose_working_point(np.asarray(grid, dtype=float), phasors, fit)
    tangent_over_radius = metrics["tangent_median_v_per_rad"] / radius
    return dict(coarse=coarse, phasors=phasors, fit=fit, radius=radius,
                metrics=metrics, grid=grid, chosen=chosen,
                tangent_over_radius=tangent_over_radius)


def _noise_frames(spec: AnalysisSpec, run_dir, noise_labels, params):
    """A06 噪声帧加载与采样率、锁相状态一致性检查。"""
    dynamic = _frames_are_dynamic(spec, run_dir, noise_labels, params)
    frames = load_frames(spec, run_dir, noise_labels, dynamic=dynamic)
    rate = float(frames[0]["metadata"]["rate_sa_s"])
    for frame in frames:
        time = frame["time_s"]
        if not np.allclose(1.0 / np.median(np.diff(time)), rate, rtol=3e-3):
            raise ValueError(f"{frame['label']} 采样率与首段不一致")
    lockin_states = [_lockin_state(frame["metadata"]) for frame in frames]
    for state in lockin_states[1:]:
        if not _same_lockin(state, lockin_states[0]):
            raise ValueError("噪声分段帧之间锁相状态不一致")
    return dict(dynamic=dynamic, frames=frames, rate=rate, lockin_states=lockin_states)


def _noise_route(diagram, noise, fine_state, segment_s):
    """工作点斜率、三条相位噪声走线与 θ 走线诊断。"""
    frames = noise["frames"]
    rate = noise["rate"]
    dynamic = noise["dynamic"]
    fit = diagram["fit"]
    radius = diagram["radius"]
    metrics = diagram["metrics"]
    tangent_over_radius = diagram["tangent_over_radius"]
    cx, cy = float(fit["center_x_v"]), float(fit["center_y_v"])
    # 工作点斜率取噪声帧自身的实测相位角：K = R|cos phi|，与帧内数据同口径，
    # 不用指令相位，也不把弦长当斜率。
    noise_angles = phasor_angles_deg(frame_phasors(frames), fit)
    phi_deg = float(np.degrees(np.mean(np.unwrap(np.radians(noise_angles)))))
    slope_y = float(radius * abs(math.cos(math.radians(phi_deg))))
    if not math.isfinite(slope_y) or slope_y <= 1e-12:
        raise ValueError(f"工作点斜率无效：相位角 {phi_deg:.3f}°，K={slope_y}")
    fine_summary = None
    if fine_state.get("commands_deg") and fine_state.get("phasors"):
        fine_summary = fine_scan_slope([float(value) for value in fine_state["commands_deg"]],
                                       fine_state["phasors"], fit)

    # 宽带档先把 −5 kHz 载波镜像隔离掉再算 θ：镜像幅值远大于圆半径，
    # 不隔离时 atan2 会整周缠绕，θ 走线读数完全失真（实测比值掉到 0.00）。
    raw_xy = [(np.asarray(frame["x_v"], dtype=float), np.asarray(frame["y_v"], dtype=float))
              for frame in frames]
    # 只有是非线性的 θ 走线需要隔离：y/K 与切向投影是线性折算，保持原始帧，
    # 免得把 1.2 kHz 以上的真实读出内容人为削掉。
    theta_xy = ([(lowpass_keep_dc(x_v, rate), lowpass_keep_dc(y_v, rate)) for x_v, y_v in raw_xy]
                if dynamic else raw_xy)
    tangent_dir = complex(-math.sin(math.radians(phi_deg)), math.cos(math.radians(phi_deg)))
    centered, projected = [], []
    for (x_theta, y_theta), (x_v, y_v) in zip(theta_xy, raw_xy):
        theta = np.arctan2(y_theta - cy, x_theta - cx)
        mean_angle = np.angle(np.mean(np.exp(1j * theta)))
        centered.append(np.angle(np.exp(1j * (theta - mean_angle))))
        dx = x_v - cx
        dy = y_v - cy
        projected.append((dx * tangent_dir.real + dy * tangent_dir.imag) / radius)

    theta_spread = max((float(np.std(values)) for values in centered), default=0.0)
    theta_usable = theta_spread <= THETA_WRAP_LIMIT_RAD
    samples = [(frame["time_s"], y_v, rate) for frame, (_, y_v) in zip(frames, raw_xy)]
    freqs, psd_y, welch_details = welch_psd.segment_average(samples, segment_s)
    _, psd_theta, _ = welch_psd.segment_average(
        [(frame["time_s"], values, rate) for frame, values in zip(frames, centered)], segment_s)
    _, psd_proj, _ = welch_psd.segment_average(
        [(frame["time_s"], values, rate) for frame, values in zip(frames, projected)], segment_s)
    asd_theta = np.sqrt(psd_theta)
    asd_y_route = np.sqrt(psd_y) / slope_y
    asd_proj = np.sqrt(psd_proj)
    asd_raw_y = np.sqrt(psd_y)

    ratio = asd_theta / asd_y_route
    band_mask = (freqs >= BAND_HZ[0]) & (freqs <= BAND_HZ[1])
    ratio_band = float(np.median(ratio[band_mask])) if np.any(band_mask) else float("nan")
    consistent = math.isfinite(ratio_band) and abs(ratio_band - 1.0) <= 0.1
    y_band = band_median(freqs, asd_y_route)
    if not theta_usable:
        theta_note = f"θ 走线诊断不可用：帧内相角散布 {theta_spread:.2f} rad（缠绕未消除）"
    elif consistent:
        theta_note = f"θ 走线诊断通过：与 y 走线中位比 {ratio_band:.3f}"
    else:
        theta_note = f"θ 走线诊断偏离：与 y 走线中位比 {ratio_band:.3f}"
    verdict = (f"相位灵敏度以 y 走线上报（3–50 Hz 中位 {y_band * 1e6:.1f} urad/√Hz）；{theta_note}")
    slope_tolerance = 0.05
    circle_verdict = (
        f"相图 R={radius * 1e3:.3f} mV，{metrics['accepted_count']}/{metrics['accepted_total']} 段"
        f"切线斜率中位 {metrics['tangent_median_v_per_rad'] * 1e3:.3f} mV/rad"
        f"（散布 ±{metrics['tangent_relative_spread'] * 100.0:.1f}%），与 R 之比 {tangent_over_radius:.3f}；"
        + ("切线斜率在圆上等于半径" if abs(tangent_over_radius - 1.0) <= slope_tolerance
           else "切线斜率与半径不符"))
    return dict(phi_deg=phi_deg, slope_y=slope_y, fine_summary=fine_summary,
                freqs=freqs, welch_details=welch_details, psd_y=psd_y,
                asd_theta=asd_theta, asd_y_route=asd_y_route, asd_proj=asd_proj,
                asd_raw_y=asd_raw_y, ratio=ratio, ratio_band=ratio_band,
                theta_usable=theta_usable, theta_spread=theta_spread,
                theta_note=theta_note, verdict=verdict, circle_verdict=circle_verdict)


def _transfer_stage(spec: AnalysisSpec, run_dir, config, params, route):
    """A05 基带频响：共享泄漏模型拟合 + √Lorentzian H0 归一化。

    A05 已跳过（无频响记录且 SKIP_FREQUENCY_RESPONSE 为真）时不拟合实测频响，改用默认模型：
    fc 取 DEFAULT_RESPONSE_FC_HZ、H0 取工作点实测斜率 K0；configured/rows/accepted 均为空。
    """
    attempts = config.get("transfer")
    attempts = [_mapping(item) for item in attempts] if isinstance(attempts, list) else []
    k0_reference = abs(float((route["fine_summary"] or {}).get("slope_v_per_rad") or route["slope_y"]))
    if params.skip_frequency_response and not attempts:
        return dict(configured=[], rows=[], accepted={}, k0_reference=k0_reference,
                    lor_fit=transfer.default_lorentzian_fit(params.default_response_fc_hz, k0_reference),
                    bands=[], skipped=True,
                    closure=dict(frequency_hz=None, accepted_range=list(transfer.CLOSURE_RANGE),
                                 passed=False, reason="A05 已跳过：无最低频点闭合校验"))
    configured = sorted(float(value) for value in params.pm_frequencies_hz)
    rows = transfer_rows(spec, run_dir, attempts)
    accepted = {row["frequency_hz"]: row for row in rows if row["accepted"]}
    lor_fit = transfer.fit_transfer_lorentzian(rows, accepted, k0_reference)
    bands = transfer.transfer_bands(configured, accepted)
    closure = _closure(configured, accepted, k0_reference)
    return dict(configured=configured, rows=rows, accepted=accepted,
                k0_reference=k0_reference, lor_fit=lor_fit, bands=bands, closure=closure, skipped=False)


def _referral_stage(config, route, transfer_ctx, alignment_state, noise_state, dynamic):
    """A06 相位灵敏度：相邻合格频点插值 + 全频段 √Lorentzian 回补。"""
    if transfer_ctx.get("skipped"):
        return _skipped_referral(config, route, transfer_ctx, alignment_state, noise_state, dynamic)
    freqs = route["freqs"]
    welch_details = route["welch_details"]
    asd = np.sqrt(route["psd_y"])
    rows = transfer_ctx["rows"]
    configured = transfer_ctx["configured"]
    accepted = transfer_ctx["accepted"]
    bands = transfer_ctx["bands"]
    closure = transfer_ctx["closure"]
    block_reasons = []
    if welch_details["segments"] < welch_psd.MIN_WELCH_SEGMENTS:
        block_reasons.append("噪声帧长度不足最少 Welch 分段数")
    if not bands:
        block_reasons.append("相邻有效主测频点不足，不能在任何频带插值")
    if block_reasons:
        h = phase = h_lor = phase_lor = np.full(freqs.shape, np.nan)
        band_ids = np.zeros(freqs.shape, dtype=int)
        lor_summary = dict(available=False, reason="存在阻断噪声折算的完整性故障")
        referral_bands = []
    else:
        h, phase, band_ids, referral_bands, h_lor, phase_lor, lor_summary = transfer.refer_phase_asd(
            freqs, asd, bands, accepted, lorentzian_fit=transfer_ctx["lor_fit"])
        if not referral_bands:
            block_reasons.append("有效频带内没有可折算的 Welch 频点")

    advisory_warnings = []
    for row in rows:
        if row["accepted"] and row["warnings"]:
            advisory_warnings.append(f"频响 {row['frequency_hz']:g} Hz：{row['warnings']}")
        if not row["accepted"] and row["reason"]:
            advisory_warnings.append(f"频响 {row['frequency_hz']:g} Hz 未通过：{row['reason']}")
    if not closure["passed"] and closure.get("reason"):
        advisory_warnings.append(closure["reason"])
    for text in alignment_state.get("quality_warnings") or ():
        if isinstance(text, str) and text:
            advisory_warnings.append(f"调制对准：{text}")
    for text in noise_state.get("quality_warnings") or ():
        if isinstance(text, str) and text:
            advisory_warnings.append(f"噪声：{text}")
    if dynamic and not welch_details["resolution_met"]:
        advisory_warnings.append("噪声帧未达到请求的 Welch 频率分辨率")
    advisory_warnings = list(dict.fromkeys(advisory_warnings))
    referral_available = bool(referral_bands)
    referral_quality = "ok" if referral_available and not advisory_warnings else "advisory"

    status = _text(config.get("completion_status"))
    complete = bool(referral_bands) and len(accepted) == len(configured) and status == "completed"
    clean_primary = sum(1 for row in accepted.values() if row["quality_passed"])
    return dict(h=h, phase=phase, band_ids=band_ids, referral_bands=referral_bands,
                h_lor=h_lor, phase_lor=phase_lor, lor_summary=lor_summary,
                block_reasons=block_reasons, advisory_warnings=advisory_warnings,
                referral_available=referral_available, referral_quality=referral_quality,
                complete=complete, clean_primary=clean_primary)


def _skipped_referral(config, route, transfer_ctx, alignment_state, noise_state, dynamic):
    """A05 已跳过时的相位折算：只用默认 √Lorentzian（fc 取参数、H0 = K0）回补全频段。

    没有实测频点可插值，h/phase 保持 NaN、band_ids 保持 0；referral_bands 用一条
    source=default_fc 的合成记录说明回补覆盖范围，没有有效 bin 时保持空列表并记 block_reason。
    """
    freqs = route["freqs"]
    asd = np.sqrt(route["psd_y"])
    welch_details = route["welch_details"]
    lor_fit = transfer_ctx["lor_fit"]
    h = np.full(freqs.shape, np.nan)
    phase = np.full(freqs.shape, np.nan)
    band_ids = np.zeros(freqs.shape, dtype=int)
    h_lor, phase_lor, lor_summary = transfer.refer_phase_asd_from_lorentzian(freqs, asd, lor_fit)
    block_reasons = []
    if welch_details["segments"] < welch_psd.MIN_WELCH_SEGMENTS:
        block_reasons.append("噪声帧长度不足最少 Welch 分段数")
    referral_bands = []
    if lor_summary.get("available"):
        valid = np.isfinite(phase_lor)
        if valid.any():
            values = phase_lor[valid]
            chosen = freqs[valid]
            middle = int(np.argmin(np.abs(chosen - (chosen[0] + chosen[-1]) / 2.0)))
            median = float(np.median(values))
            referral_bands = [dict(transfer_band=1, bins=int(valid.sum()),
                                   frequency_min_hz=float(chosen[0]), frequency_max_hz=float(chosen[-1]),
                                   midpoint_bin_hz=float(chosen[middle]),
                                   midpoint_rad_per_sqrt_hz=float(values[middle]),
                                   midpoint_urad_per_sqrt_hz=float(values[middle] * 1e6),
                                   midpoint_deg_per_sqrt_hz=float(math.degrees(values[middle])),
                                   median_rad_per_sqrt_hz=median,
                                   median_urad_per_sqrt_hz=median * 1e6,
                                   median_deg_per_sqrt_hz=float(math.degrees(median)),
                                   source=transfer.DEFAULT_SOURCE)]
        else:
            block_reasons.append("默认 √Lorentzian 回补没有可用频点")
    else:
        block_reasons.append(str(lor_summary.get("reason") or "默认 √Lorentzian 回补不可用"))

    # 跳过 A05 是用户选择的正常测量路径：默认 fc/H0 来源已写入 summary 的
    # transfer_skipped / response_model / response_fc_hz，不再作为质量告警。
    advisory_warnings: list[str] = []
    for text in alignment_state.get("quality_warnings") or ():
        if isinstance(text, str) and text:
            advisory_warnings.append(f"调制对准：{text}")
    for text in noise_state.get("quality_warnings") or ():
        if isinstance(text, str) and text:
            advisory_warnings.append(f"噪声：{text}")
    if dynamic and not welch_details["resolution_met"]:
        advisory_warnings.append("噪声帧未达到请求的 Welch 频率分辨率")
    advisory_warnings = list(dict.fromkeys(advisory_warnings))
    referral_available = bool(referral_bands)
    status = _text(config.get("completion_status"))
    # 跳过时没有 PM 频响点数可对账，完整性只看折算是否可用与终态。
    complete = bool(referral_bands) and status == "completed"
    return dict(h=h, phase=phase, band_ids=band_ids, referral_bands=referral_bands,
                h_lor=h_lor, phase_lor=phase_lor, lor_summary=lor_summary,
                block_reasons=block_reasons, advisory_warnings=advisory_warnings,
                referral_available=referral_available,
                referral_quality="ok" if referral_available and not advisory_warnings else "advisory",
                complete=complete, clean_primary=0)


def analyze_data(spec: AnalysisSpec, run_dir: Path, config: dict) -> dict:
    """读原始帧，输出 summary.json 与四张图；返回供会话摘要使用的精简结论。"""
    diagram_state = _mapping(config.get("phase_diagram"))
    fine_state = _mapping(config.get("fine_scan"))
    noise_state = _mapping(config.get("noise"))
    alignment_state = _mapping(config.get("pm_alignment"))
    coarse_labels = [label for label in (_text(item) for item in diagram_state.get("labels") or ()) if label]
    noise_labels = [label for label in (_text(item) for item in noise_state.get("labels") or ()) if label]
    if not coarse_labels or not noise_labels:
        raise ValueError("运行目录缺少相图或噪声帧清单，无法分析")
    params = spec.run_format.parameters(config)
    segment_s = float(params.welch_segment_s)
    results = output_path(run_dir, "results")
    results.mkdir(parents=True, exist_ok=True)

    diagram = _coarse_diagram(spec, run_dir, coarse_labels, diagram_state)
    noise = _noise_frames(spec, run_dir, noise_labels, params)
    route = _noise_route(diagram, noise, fine_state, segment_s)
    transfer_ctx = _transfer_stage(spec, run_dir, config, params, route)
    referral = _referral_stage(config, route, transfer_ctx, alignment_state, noise_state,
                               noise["dynamic"])

    ctx = dict(
        run_dir=run_dir,
        config=config,
        params=params,
        segment_s=segment_s,
        diagram_state=diagram_state,
        **diagram,
        **noise,
        **route,
        **transfer_ctx,
        **referral,
    )
    summary = _build_summary(spec, ctx)
    (results / spec.summary_name).write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    _plots(spec, results, summary, transfer_ctx["rows"], transfer_ctx["accepted"],
           route["freqs"], referral["phase"], referral["band_ids"], referral["phase_lor"])
    return compact(summary)


def _build_summary(spec: AnalysisSpec, ctx: dict) -> dict:
    """按原字段顺序拼出 summary.json 内容。"""
    return {**_summary_identity(spec, ctx), **_summary_diagram(ctx),
            **_summary_measurement(ctx), **_summary_tail(spec, ctx)}


def _summary_identity(spec: AnalysisSpec, ctx):
    advisory_warnings = ctx['advisory_warnings']
    block_reasons = ctx['block_reasons']
    complete = ctx['complete']
    config = ctx['config']
    freqs = ctx['freqs']
    params = ctx['params']
    lor_fit = ctx['lor_fit']
    referral_available = ctx['referral_available']
    referral_bands = ctx['referral_bands']
    referral_quality = ctx['referral_quality']
    rows = ctx['rows']
    run_dir = ctx['run_dir']
    skipped = bool(ctx['skipped'])
    response_fc_hz = lor_fit.get("fc_hz") if lor_fit.get("available") else None
    return {
        "run_dir": str(Path(run_dir).resolve()),
        "experiment_id": config.get("experiment_id", spec.experiment_id),
        "analysis_version": spec.analysis_version,
        "gs200_target_ma": (config.get("main_field") or {}).get("current_after_ma"),
        "calibration_formula": config.get("calibration_formula"),
        "rf_frequency_hz": params.y_rf_freq_hz,
        "rf_vpp": params.y_rf_vpp,
        "result_status": "complete" if complete else "partial" if rows or freqs.size else "no_usable_data",
        "quality_passed": bool(referral_bands) and not block_reasons and not advisory_warnings,
        "advisory_warnings": advisory_warnings,
        "referral_available": referral_available,
        "referral_quality": referral_quality,
        "referral_warnings": list(advisory_warnings),
        "transfer_skipped": skipped,
        "response_fc_hz": response_fc_hz,
        "response_model": "default_fc_lorentzian" if skipped else "measured_lorentzian",
    }


def _summary_diagram(ctx):
    chosen = ctx['chosen']
    diagram_state = ctx['diagram_state']
    fine_summary = ctx['fine_summary']
    fit = ctx['fit']
    grid = ctx['grid']
    metrics = ctx['metrics']
    phasors = ctx['phasors']
    phi_deg = ctx['phi_deg']
    slope_y = ctx['slope_y']
    tangent_over_radius = ctx['tangent_over_radius']
    return {
        "circle_fit": fit,
        "diagram": {
            "grid_deg": grid,
            "phasors": [[float(z.real), float(z.imag)] for z in phasors],
            "phasor_angle_deg": metrics["phasor_angle_deg"],
            "tangent_v_per_rad": metrics["tangent_v_per_rad"],
            "tangent_median_v_per_rad": metrics["tangent_median_v_per_rad"],
            "tangent_relative_spread": metrics["tangent_relative_spread"],
            "tangent_over_radius": tangent_over_radius,
            "abs_dy_v_per_rad": metrics["abs_dy_v_per_rad"],
            "abs_dy_median_v_per_rad": metrics["abs_dy_median_v_per_rad"],
            "segment_center_deg": metrics["segment_center_deg"],
            "segment_dphi_deg": metrics["segment_dphi_deg"],
            "accepted": metrics["accepted"],
            "step_deg_median": metrics["step_deg_median"],
            "accepted_count": metrics["accepted_count"],
            "accepted_total": metrics["accepted_total"],
        },
        "working_point": {
            "coarse_candidate": chosen,
            "command_deg": (fine_summary or {}).get("best_command_deg", chosen["command_deg"]),
            "noise_phasor_angle_deg": phi_deg,
            "coarse_phasor_angle_deg": chosen["phasor_angle_deg"],
            "noise_slope_v_per_rad": slope_y,
            "noise_cos_phi": abs(math.cos(math.radians(phi_deg))),
            "fine_scan": fine_summary,
            "first_point_drift_v": diagram_state.get("first_point_drift_v"),
            "warmup_delta_v": diagram_state.get("warmup_delta_v"),
        },
    }


def _summary_measurement(ctx):
    asd_proj = ctx['asd_proj']
    asd_raw_y = ctx['asd_raw_y']
    asd_theta = ctx['asd_theta']
    asd_y_route = ctx['asd_y_route']
    circle_verdict = ctx['circle_verdict']
    coarse = ctx['coarse']
    dynamic = ctx['dynamic']
    frames = ctx['frames']
    freqs = ctx['freqs']
    lockin_states = ctx['lockin_states']
    params = ctx['params']
    rate = ctx['rate']
    ratio = ctx['ratio']
    ratio_band = ctx['ratio_band']
    segment_s = ctx['segment_s']
    theta_note = ctx['theta_note']
    theta_spread = ctx['theta_spread']
    theta_usable = ctx['theta_usable']
    verdict = ctx['verdict']
    return {
        "rate_sa_s": rate,
        "welch_segment_s": segment_s,
        "segments": len(frames),
        "demod_dynamic": bool(dynamic),
        "measurement_route": "y_tangent_projection",
        "theta_diagnostic": {
            "available": theta_usable,
            "wrap_spread_rad": theta_spread,
            "ratio_band": ratio_band,
            "lowpass_hz": NOISE_LOWPASS_HZ if dynamic else None,
            "note": theta_note,
        },
        "time_constant_s": lockin_states[0]["time_constant_s"],
        "demod_dynamic_tc_s": params.demod_dynamic_tc_s,
        "frame_quality": {"coarse": [frame["quality"] for frame in coarse],
                          "noise": [frame["quality"] for frame in frames]},
        "asd": {
            "frequency_hz": freqs.tolist(),
            "theta_rad_per_sqrt_hz": asd_theta.tolist(),
            "y_over_slope_rad_per_sqrt_hz": asd_y_route.tolist(),
            "projected_rad_per_sqrt_hz": asd_proj.tolist(),
            "y_v_per_sqrt_hz": asd_raw_y.tolist(),
            "theta_over_y_route_ratio": ratio.tolist(),
        },
        "band_3_50_hz": {
            "theta_rad_per_sqrt_hz": band_median(freqs, asd_theta),
            "y_over_slope_rad_per_sqrt_hz": band_median(freqs, asd_y_route),
            "projected_rad_per_sqrt_hz": band_median(freqs, asd_proj),
            "theta_over_y_route_ratio": ratio_band,
            "mains_theta_rad_per_sqrt_hz": mains_median(freqs, asd_theta),
        },
        "verdict": verdict,
        "circle_verdict": circle_verdict,
    }


def _summary_tail(spec: AnalysisSpec, ctx):
    accepted = ctx['accepted']
    advisory_warnings = ctx['advisory_warnings']
    bands = ctx['bands']
    block_reasons = ctx['block_reasons']
    clean_primary = ctx['clean_primary']
    closure = ctx['closure']
    configured = ctx['configured']
    lor_fit = ctx['lor_fit']
    lor_summary = ctx['lor_summary']
    referral_bands = ctx['referral_bands']
    rows = ctx['rows']
    return {
        "configured_frequencies_hz": configured,
        "transfer_attempts": len(rows),
        "accepted_primary_points": len(accepted),
        "clean_primary_points": clean_primary,
        "k0_closure": closure,
        "transfer_lorentzian_fit": lor_fit,
        "transfer_bands_hz": [[band[0], band[-1]] for band in bands],
        "transfer_plot_title": (spec.transfer_plot_title_skipped if ctx['skipped']
                                else spec.transfer_plot_title),
        "phase_referral": dict(available=bool(referral_bands), reasons=block_reasons,
                               advisory_warnings=advisory_warnings, bands=referral_bands,
                               lorentzian_full_band=lor_summary,
                               minimum_frequency_hz=welch_psd.MIN_NOISE_HZ,
                               interpolation="log_frequency_log_magnitude_within_adjacent_accepted_points",
                               backfill="zero_centered_sqrt_lorentzian_full_band"),
        "method_notes": list(spec.method_notes),
    }


def _plots(spec: AnalysisSpec, directory: Path, summary: dict, rows, accepted, frequency, phase,
           band_ids, phase_lor) -> None:
    """按固定顺序写四张图：相图、三条噪声路径、A05/A06 合并双纵轴图与相位灵敏度单面板。"""
    from ...plotting import plot_style_context, save_figure_chart

    save_figure_chart(plot_diagram(summary), directory / spec.diagram_plot,
                      title="Phase diagram and tangent slope")
    check_cancelled()
    save_figure_chart(plot_noise(summary), directory / spec.noise_plot, title="Phase sensitivity paths")
    check_cancelled()
    with plot_style_context("paper"):
        if summary.get("transfer_skipped"):
            # A05 已跳过：不出 PM 实测点，只画 A06 灵敏度与默认 √Lorentzian 归一化响应。
            figure = _default_response_figure(summary, frequency, phase_lor)
            save_figure_chart(figure, directory / spec.phase_transfer_plot,
                              title="A05 skipped: phase sensitivity and default sqrt-Lorentzian response")
        else:
            figure = spectrum_plot.phase_transfer_figure(rows, accepted, summary, frequency, phase, phase_lor, band_ids)
            save_figure_chart(figure, directory / spec.phase_transfer_plot,
                              title="Phase sensitivity and normalized response")
        check_cancelled()
        figure = spectrum_plot.phase_noise_figure(frequency, phase, phase_lor, band_ids, summary,
                                                  title="A06: Phase sensitivity spectrum")
        save_figure_chart(figure, directory / spec.phase_noise_plot, title="A06: Phase sensitivity spectrum")


def _default_response_figure(summary: dict, frequency, phase_lor):
    """A05 已跳过时的合并图：左 A06 相位灵敏度，右默认 √Lorentzian 归一化响应。

    右轴不画 PM 实测点，只画 H(f)/H0 = 1 / sqrt(1 + (f/fc)²) 并标注 default fc；左轴画按同一
    默认模型回补的 A06 灵敏度。图中文字用英文。
    """
    from matplotlib.backends.backend_agg import FigureCanvasAgg
    from matplotlib.figure import Figure

    from ...plotting import figure_size

    _pin_aggregate_backend()
    lo_hz, hi_hz = spectrum_plot.PLOT_FREQUENCY_RANGE_HZ
    fc = _number(summary.get("response_fc_hz"))
    fig = Figure(figsize=figure_size("wide", height_mm=98), layout="constrained")
    FigureCanvasAgg(fig)
    ax_phase = fig.subplots()
    ax_gain = ax_phase.twinx()
    ax_phase.set(xscale="log", xlabel="Frequency (Hz)",
                 ylabel=r"Phase sensitivity ASD ($\mu$rad/$\sqrt{\mathrm{Hz}}$)")
    freq = np.asarray(frequency, dtype=float)
    with np.errstate(invalid="ignore"):
        values = np.asarray(phase_lor, dtype=float) * 1e6
    band = (freq >= lo_hz) & (freq <= hi_hz) & np.isfinite(values) & (values > 0)
    if np.any(band):
        median = float(np.nanmedian(values[band]))
        ax_phase.loglog(freq[band], values[band], color="#1f77b4", lw=0.95, alpha=0.85,
                        label=f"A06 sensitivity, default sqrt-Lorentzian (median {median:.3g} urad/sqrt(Hz))")
        ax_phase.grid(True, which="both", alpha=0.2)
        ax_phase.legend(fontsize=7.3, loc="lower left")
    else:
        ax_phase.text(0.5, 0.5, "No A06 phase sensitivity after referral", ha="center", va="center",
                      transform=ax_phase.transAxes)
    if fc is not None and fc > 0:
        grid = np.geomspace(lo_hz, hi_hz, 300)
        ax_gain.plot(grid, 1.0 / np.sqrt(1.0 + (grid / fc) ** 2), "-", color="#d55e00", lw=1.4,
                     label=f"default sqrt-Lorentzian response (fc = {fc:.1f} Hz)")
        ax_gain.axvline(fc, color="#7f7f7f", ls=":", lw=1.0)
        ax_gain.text(0.98, 0.08, f"default fc = {fc:.1f} Hz", transform=ax_gain.transAxes,
                     ha="right", va="bottom", fontsize=7.5,
                     bbox=dict(boxstyle="round,pad=0.25", facecolor="white", edgecolor="#999999", alpha=0.85))
        ax_gain.legend(fontsize=7.0, loc="upper right")
    else:
        ax_gain.text(0.5, 0.42, "Default fc is not a positive number", ha="center", va="center",
                     transform=ax_gain.transAxes)
    ax_gain.set(yscale="linear", ylim=(0.0, 1.08), ylabel="Normalized |H(f)| / H0 (default model)")
    ax_phase.set_xlim(lo_hz, hi_hz)
    fig.suptitle(summary.get("transfer_plot_title") or "A05 skipped: default sqrt-Lorentzian response")
    return fig


def _pin_aggregate_backend() -> None:
    """图只写文件：统一用 Agg，避免无显示环境退回 Tk 后端时报 TclError。"""
    import os

    import matplotlib

    matplotlib.use(os.environ.get("MPLBACKEND", "Agg"))


def compact(summary: dict) -> dict:
    """会话状态只保存结论与关键标量，谱数组留在 results/summary.json。"""
    lor_fit = summary.get("transfer_lorentzian_fit") or {}
    referral = summary.get("phase_referral") or {}
    bands = referral.get("bands") or []
    return {
        "circle_fit": summary["circle_fit"],
        "diagram": {key: summary["diagram"][key] for key in
                    ("tangent_median_v_per_rad", "tangent_relative_spread", "tangent_over_radius",
                     "accepted_count", "accepted_total", "step_deg_median")},
        "working_point": {key: summary["working_point"][key] for key in
                          ("command_deg", "coarse_phasor_angle_deg", "noise_phasor_angle_deg",
                           "noise_slope_v_per_rad", "first_point_drift_v", "warmup_delta_v")},
        "band_3_50_hz": summary["band_3_50_hz"],
        "segments": summary["segments"],
        "rate_sa_s": summary["rate_sa_s"],
        "demod_dynamic": summary["demod_dynamic"],
        "transfer_skipped": bool(summary.get("transfer_skipped")),
        "response_fc_hz": summary.get("response_fc_hz"),
        "measurement_route": summary["measurement_route"],
        "theta_diagnostic": summary["theta_diagnostic"],
        "circle_verdict": summary["circle_verdict"],
        "verdict": summary["verdict"],
        "transfer": {
            "configured_points": len(summary.get("configured_frequencies_hz") or []),
            "accepted_points": summary.get("accepted_primary_points", 0),
            "clean_points": summary.get("clean_primary_points", 0),
            "bands_hz": summary.get("transfer_bands_hz") or [],
            "h0_v_per_rad": lor_fit.get("h0_v_per_rad"),
            "fc_hz": lor_fit.get("fc_hz"),
            "h0_to_k0_ratio": lor_fit.get("h0_to_k0_ratio"),
            "k0_closure": summary.get("k0_closure"),
            "lorentzian_available": bool(lor_fit.get("available")),
        },
        "phase_referral": {
            "available": summary.get("referral_available"),
            "quality": summary.get("referral_quality"),
            "reasons": referral.get("reasons") or [],
            "median_urad_per_sqrt_hz": [band.get("median_urad_per_sqrt_hz") for band in bands],
            "lorentzian_full_band": bool((referral.get("lorentzian_full_band") or {}).get("available")),
        },
    }


def plot_diagram(summary: dict):
    """左：实测相图与拟合圆；右：逐段切线斜率与 R、|dY/dphi| 投影对比。"""
    from ...plotting import (COLOR_GRAY, COLOR_OPTIMAL, COLOR_TRAD, format_axis, new_figure,
                             plot_style_context)

    _pin_aggregate_backend()
    with plot_style_context("paper"):
        points = np.asarray(summary["diagram"]["phasors"], dtype=float)
        fit = summary["circle_fit"]
        grid = np.asarray(summary["diagram"]["grid_deg"], dtype=float)
        theta_line = np.linspace(0.0, 2.0 * math.pi, 361)
        fig, axes = new_figure(kind="wide", nrows=1, ncols=2)
        ax = axes[0]
        scatter = ax.scatter(points[:, 0] * 1e3, points[:, 1] * 1e3, c=grid, cmap="twilight", s=18,
                             zorder=3, label="measured")
        ax.plot((fit["center_x_v"] + fit["radius_v"] * np.cos(theta_line)) * 1e3,
                (fit["center_y_v"] + fit["radius_v"] * np.sin(theta_line)) * 1e3,
                "--", color=COLOR_GRAY, lw=1.0, label="circle fit")
        ax.plot([fit["center_x_v"] * 1e3], [fit["center_y_v"] * 1e3], "+", color="k", ms=8, label="center")
        ax.set_aspect("equal", adjustable="box")
        format_axis(ax, xlabel="X (mV)", ylabel="Y (mV)")
        ax.set_title(f"phase diagram, R = {fit['radius_v'] * 1e3:.2f} mV, "
                     f"rms = {fit['rms_residual_v'] * 1e3:.2f} mV")
        ax.legend(loc="best")
        fig.colorbar(scatter, ax=ax, label="commanded phase (deg)")

        ax = axes[1]
        centers = np.asarray(summary["diagram"]["segment_center_deg"], dtype=float)
        tangent = np.asarray(summary["diagram"]["tangent_v_per_rad"], dtype=float) * 1e3
        abs_dy = np.asarray(summary["diagram"]["abs_dy_v_per_rad"], dtype=float) * 1e3
        accepted = np.asarray(summary["diagram"]["accepted"], dtype=bool)
        radius = float(summary["circle_fit"]["radius_v"]) * 1e3
        ax.plot(centers, tangent, "o-", ms=2.5, lw=1.0, color=COLOR_OPTIMAL, label="|dS/dphi| tangent slope")
        if np.any(~accepted):
            ax.plot(centers[~accepted], tangent[~accepted], "x", ms=7, color=COLOR_TRAD,
                    label="excluded segment")
        ax.axhline(radius, ls="--", color=COLOR_TRAD, lw=1.0, label=f"R = {radius:.2f} mV/rad")
        ax.plot(centers, abs_dy, ":", lw=0.9, color=COLOR_GRAY, label="|dY/dphi| = R|cos phi|")
        ax.axvline(summary["working_point"]["noise_phasor_angle_deg"], ls=":", color="0.2", lw=0.9,
                   label="working-point angle")
        format_axis(ax, xlabel="segment center on the circle (deg)", ylabel="slope (mV/rad)")
        ax.set_title("tangent slope = R; |dY/dphi| is only its Y projection")
        ax.legend(loc="best", fontsize=6)
        return fig


def plot_noise(summary: dict):
    """左：三条相位噪声路径；右：theta 与 y 路径的逐频比值。"""
    from ...plotting import COLOR_OPTIMAL, COLOR_TRAD, format_axis, new_figure, plot_style_context

    _pin_aggregate_backend()
    with plot_style_context("paper"):
        freq = np.asarray(summary["asd"]["frequency_hz"], dtype=float)
        fig, axes = new_figure(kind="wide", nrows=1, ncols=2)
        ax = axes[0]
        ax.loglog(freq, np.asarray(summary["asd"]["theta_rad_per_sqrt_hz"]) * 1e6, lw=1.0,
                  color=COLOR_OPTIMAL, label="theta = atan2(y-y0, x-x0)")
        ax.loglog(freq, np.asarray(summary["asd"]["y_over_slope_rad_per_sqrt_hz"]) * 1e6, lw=1.0,
                  color=COLOR_TRAD, label=f"Y / K, K = {summary['working_point']['noise_slope_v_per_rad']:.4f} V/rad")
        ax.loglog(freq, np.asarray(summary["asd"]["projected_rad_per_sqrt_hz"]) * 1e6, lw=0.8, ls=":",
                  color="0.35", label="tangent projection")
        ax.axvspan(*BAND_HZ, color="0.92", zorder=0)
        format_axis(ax, xlabel="Frequency (Hz)", ylabel="phase noise (urad/sqrt(Hz))")
        ax.set_title("phase sensitivity: theta vs Y route (same frames)")
        ax.legend(loc="best", fontsize=6)
        ax = axes[1]
        ax.semilogx(freq, np.asarray(summary["asd"]["theta_over_y_route_ratio"]), lw=1.0, color=COLOR_OPTIMAL)
        ax.axhline(1.0, ls="--", color="0.4", lw=0.9)
        ax.axvspan(*BAND_HZ, color="0.92", zorder=0)
        format_axis(ax, xlabel="Frequency (Hz)", ylabel="theta / Y-route ratio")
        ax.set_title("ratio of the two paths")
        return fig
