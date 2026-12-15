"""基础正弦模式：从原始 XY 独立重建局部切向、投影噪声与固定带宽等效输入谱。"""
from __future__ import annotations

import csv
import json
import math

import numpy as np
from scipy.signal import periodogram

from ...experiment_runtime import check_cancelled
from ..z_chain_common import mx_phase, welch_psd
from ..z_chain_common.mx_phase_sensitivity_analysis import output_path
from . import run_format


def _match(meta, **expected):
    for key, value in expected.items():
        got = meta.get(key)
        if key == "carrier_command_deg" and type(got) in (int, float) and math.isfinite(got):
            # 仪器读回有量化误差；只允许远小于载波硬件容差的 0.0001°。
            if abs(math.remainder(got - value, 360.0)) <= 1e-4:
                continue
        # 基础载波可能回读为有符号相位，只有绝对相位具有整周等价性。
        if key in ("carrier_command_deg", "command_deg") and type(got) in (int, float) and math.isfinite(got):
            got = value + math.remainder(got - value, 360.0)
        if (isinstance(got, bool) or not isinstance(got, (int, float))
                or not math.isclose(got, value, rel_tol=1e-7, abs_tol=1e-9)):
            raise ValueError(f"切向标定 {key} 与原始帧不一致，预期 {value}，记录 {got}")


def _read(path, labels, commands, *, dynamic=False, offsets=None):
    frames = mx_phase.load_frames(path, labels, read_frame=run_format.read_frame, dynamic=dynamic)
    for i, (frame, command) in enumerate(zip(frames, commands, strict=True)):
        meta = frame["metadata"]
        _match(meta, command_deg=float(command) % 360)
        if meta.get("dynamic") is not dynamic:
            raise ValueError(f"{frame['label']} 宽带标记不符")
        if offsets is not None:
            _match(meta, offset_deg=offsets[i])
    return frames


def _calibrate(run_dir, config, p):
    from .tangent_selection import coarse_candidate, select_tangent

    grid = p.phase_grid_deg
    labels = [f"mx_sine_coarse_{i:02d}" for i in range(len(grid))]
    coarse = _read(run_dir, labels + ["mx_sine_repeat_00"], [*grid, grid[0]])
    z = mx_phase.frame_phasors(coarse)
    center = coarse_candidate(z[:-1])["command_deg"]
    offsets = np.arange(-15., 15.25, .5)
    fine = _read(run_dir, [f"mx_sine_fine_{i:02d}" for i in range(len(offsets))],
                 center + offsets, offsets=offsets)
    detail = mx_phase.frame_phasors(fine)
    point = select_tangent(detail, center)
    _match(config["working_point"], **{key: point[key] for key in (
        "best_index", "command_deg", "kx_v_per_rad", "ky_v_per_rad", "slope_v_per_rad")})
    tangent = complex(point["kx_v_per_rad"], point["ky_v_per_rad"])
    if not 0 < abs(tangent) < math.inf:
        raise ValueError("切向标定斜率无效")
    static = mx_phase._lockin_state(coarse[0]["metadata"])
    _match(static, oscillator_hz=p.y_rf_freq_hz)
    for frame in coarse + fine:
        if not mx_phase.same_lockin(static, mx_phase._lockin_state(frame["metadata"])):
            raise ValueError("整周和细扫期间锁相状态不一致")
    noise = config["noise"]
    _match(noise, carrier_command_deg=point["command_deg"])
    labels = [f"mx_sine_noise_{i:02d}_xy" for i in range(p.noise_segments)]
    if noise.get("labels") != labels or noise.get("accepted") is not True:
        raise ValueError("切向噪声清单不完整或未通过采集验收")
    frames = _read(run_dir, labels, [point["command_deg"]] * len(labels), dynamic=True)
    state = mx_phase._lockin_state(frames[0]["metadata"])
    if not mx_phase.same_lockin(state, static | {key: state[key] for key in ("stream_rate_sa_s", "time_constant_s")}):
        raise ValueError("噪声档与标定档的解调参考不一致")
    for frame in frames:
        if not mx_phase.same_lockin(state, mx_phase._lockin_state(frame["metadata"])):
            raise ValueError("噪声段间锁相状态不一致")
    info = dict(point, first_point_drift_v=float(abs(z[0] - z[-1])),
                center_drift_v=float(abs(detail[len(detail) // 2] - z[grid.index(center)])),
                tangent_x=float(tangent.real / abs(tangent)), tangent_y=float(tangent.imag / abs(tangent)))
    return info, z, detail, frames


def _stats(f, output, phase, corrected):
    def report(mask):
        bins = f[mask]
        if bins.size == 0:
            raise ValueError("缺少统计频段")
        return dict(min_hz=float(bins[0]), max_hz=float(bins[-1]), bins=len(bins),
                    output_v_sqrt_hz=float(np.median(output[mask])),
                    static_urad_sqrt_hz=float(np.median(phase[mask]) * 1e6),
                    model_urad_sqrt_hz=float(np.median(corrected[mask]) * 1e6))

    j = int(np.argmin(abs(f - 50)))
    return dict(band_3_50_hz=report((f >= 3) & (f <= 50)),
                band_3_49_hz_open=report((f >= 3) & (f < 49)),
                mains_50_hz=report(np.arange(len(f)) == j))


def _spectra(frames, point, reference, fc, duration):
    k = point["slope_v_per_rad"]
    unit = complex(point["tangent_x"], point["tangent_y"])
    psds, rows = [], []
    rate = frames[0]["metadata"]["rate_sa_s"]
    for frame in frames:
        check_cancelled()
        t = frame["time_s"]
        n = len(t)
        if (abs(n - duration * rate) > 1.1 or not np.allclose(np.diff(t) * rate, 1, rtol=3e-3)
                or not math.isclose(frame["metadata"]["rate_sa_s"], rate, rel_tol=1e-8)):
            raise ValueError("噪声帧实际时长或采样网格不一致")
        z = frame["x_v"] + 1j * frame["y_v"]
        drift = z.mean() - reference
        amp = (z * unit.conjugate()).real
        bins, power = periodogram(amp, fs=rate, window="hann", detrend="constant", scaling="density")
        if psds and (len(bins) != len(f) or not np.array_equal(f, bins)):
            raise ValueError("独立噪声段频率网格不同")
        f = bins
        psds.append(power)
        rows.append(dict(label=frame["label"], samples=n, mean_x_v=float(z.mean().real),
                         mean_y_v=float(z.mean().imag), delta_x_v=float(drift.real), delta_y_v=float(drift.imag),
                         delta_xy_v=float(abs(drift)),
                         equivalent_offset_deg=math.degrees((drift * unit.conjugate()).real / k)))
    # 先平均单边功率谱，再开方；不能将段之间的温控间隔当连续记录。
    keep = (f > 0) & (f <= 1000)
    f = f[keep]
    asds = np.sqrt(np.vstack([*psds, np.mean(psds, axis=0)])[:, keep])
    if not np.isfinite(asds).all() or f[-1] < 51:
        raise ValueError("有效噪声谱未覆盖统计频段")
    gain = np.sqrt(1 + (f / fc) ** 2)
    for row, output in zip(rows, asds[:-1], strict=True):
        for band, stats in _stats(f, output, output / k, output / k * gain).items():
            row.update({f"{band}_{name}": value for name, value in stats.items()})
    voltage = asds[-1]
    return rows, f, voltage, voltage / k, voltage / k * gain


def _plots(directory, point, coarse, fine, f, voltage, phase, corrected, fc):
    from ...plotting import plot_style_context, save_figure_chart
    from matplotlib.figure import Figure

    with plot_style_context("paper"):
        fig = Figure(figsize=(9, 4), layout="constrained")
        xy, local = fig.subplots(1, 2)
        xy.plot(coarse.real, coarse.imag, ".-")
        xy.set(xlabel="X (V)", ylabel="Y (V)", aspect="equal")
        j = point["best_index"]
        axis = complex(point["tangent_x"], point["tangent_y"])
        offsets = (np.arange(len(fine)) - j) * .5
        local.plot(offsets, ((fine - fine[j]) * axis.conjugate()).real, ".-", label="Measured")
        local.plot([-2, 2], np.deg2rad([-2, 2]) * point["slope_v_per_rad"], "--", label="Local slope")
        local.set(xlabel="Offset from selected RF phase (deg)", ylabel="Tangent projection (V)")
        local.legend()
        save_figure_chart(fig, directory / run_format.DIAGRAM_PLOT, title="XY and tangent calibration")
        for name, title, ylabel, curves in (
            (run_format.NOISE_PLOT, "Tangent output", "ASD (uV/sqrt(Hz))", [("Output", voltage * 1e6)]),
            (run_format.PHASE_TRANSFER_PLOT, "Assumed response (no PM sweep)", "Normalized response",
             [(f"Model fc = {fc:g} Hz", 1 / np.sqrt(1 + (f / fc) ** 2))]),
            (run_format.PHASE_NOISE_PLOT, "Equivalent input phase", "ASD (urad/sqrt(Hz))",
             [("Static slope only", phase * 1e6), ("Model corrected", corrected * 1e6)]),
        ):
            check_cancelled()
            fig = Figure(figsize=(7, 4), layout="constrained")
            ax = fig.subplots()
            for label, values in curves:
                ax.loglog(f, values, label=label)
            ax.set(xlabel="Frequency (Hz)", ylabel=ylabel, title=title)
            ax.legend()
            save_figure_chart(fig, directory / name, title=title)


def analyze_data(run_dir, config):
    run_format.require_raw_format(config)
    p = run_format.parameters(config)
    if not (p.tangent_mode and p.skip_frequency_response and p.demod_idx == 0):
        raise ValueError("切向模式需要基础正弦和固定带宽")
    if config.get("completion_status") != "completed":
        raise ValueError("切向分析要求完整采集")
    point, coarse, fine, frames = _calibrate(run_dir, config, p)
    fc = float(p.default_response_fc_hz)
    reference = fine[point["best_index"]]
    rows, f, voltage, phase, corrected = _spectra(frames, point, reference, fc, p.noise_duration_s)
    reasons = []
    if len(rows) < welch_psd.MIN_WELCH_SEGMENTS:
        reasons.append("独立噪声段不足")
    if any(abs(r["equivalent_offset_deg"]) > 2 for r in rows):
        reasons.append("噪声均值切向偏移超出 ±2° 标定窗")
    if not np.any(voltage):
        reasons.append("切向噪声谱全零")
    summary = dict(experiment_id=run_format.EXPERIMENT_ID, analysis_version="sine-tangent-v1",
                   run_dir=str(run_dir), working_point=point, measurement_route="xy_tangent_projection",
                   quality_passed=not reasons, advisory_warnings=reasons, referral_available=not reasons,
                   segments=len(rows), response_fc_hz=fc, transfer_skipped=True,
                   response_model="default_fc_lorentzian", rate_sa_s=frames[0]["metadata"]["rate_sa_s"],
                   resolution_hz=float(f[0]), segment_duration_s=p.noise_duration_s,
                   method="逐段整帧去均值，周期 Hann 单边 PSD 等权平均后开方；静态折算除以 ±2° 窗局部斜率，"
                          "模型回补再乘 sqrt(1+(f/fc)^2)，非实测频响。50 Hz 取最近频点。",
                   **_stats(f, voltage, phase, corrected))
    results = output_path(run_dir, "results")
    results.mkdir(parents=True, exist_ok=True)
    with (results / "tangent_segments.csv").open("w", newline="", encoding="utf-8-sig") as stream:
        writer = csv.DictWriter(stream, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)
    np.savetxt(results / "tangent_asd.csv", np.column_stack((f, voltage, phase, corrected)),
               header="frequency_hz,output_v_sqrt_hz,static_rad_sqrt_hz,model_rad_sqrt_hz", delimiter=",", comments="")
    _plots(results, point, coarse, fine, f, voltage, phase, corrected, fc)
    payload = dict(summary, segment_metrics=rows, asd=dict(frequency_hz=f.tolist(),
                   tangent_v_sqrt_hz=voltage.tolist(), static_rad_sqrt_hz=phase.tolist(),
                   model_rad_sqrt_hz=corrected.tolist()))
    (results / run_format.SUMMARY).write_text(json.dumps(payload, ensure_ascii=False, allow_nan=False, indent=2),
                                               encoding="utf-8")
    return summary
