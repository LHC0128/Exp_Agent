"""measure 的阶段子模块：离线分析（Welch PSD、相位噪声三条路径与两张图）。"""
from __future__ import annotations
import json
import math
from pathlib import Path
import time
from typing import Any
import numpy as np
import yaml
from lab_workflows.experiment_modules.rf_phase_sensitivity import run_format
from measure_common import BAND_HZ, MAINS_HZ
from measure_scan import choose_working_point, circle_fit, diagram_metrics, fine_scan_slope
from measure_scan import frame_quality, phasor_angles_deg


def _load_xy_frames(study_root: Path, labels: list[str]) -> list[dict[str, Any]]:
    frames = []
    for label in labels:
        meta, arrays = run_format.read_frame(study_root, label, "xy")
        frames.append(dict(label=label, metadata=meta, time_s=arrays["time_s"],
                           x_v=arrays["x_v"], y_v=arrays["y_v"]))
    return frames


def _welch_psd(signals: list[np.ndarray], rate_sa_s: float,
               segment_s: float) -> tuple[np.ndarray, np.ndarray]:
    from scipy.signal import welch

    nperseg = max(16, int(round(segment_s * rate_sa_s)))
    spectra = []
    freqs = None
    for values in signals:
        if values.size < nperseg:
            raise ValueError(f"单段样本 {values.size} 少于 Welch 段长 {nperseg}")
        freqs, psd = welch(values - np.mean(values), fs=rate_sa_s, nperseg=nperseg,
                           detrend="constant", scaling="density")
        spectra.append(psd)
    return freqs, np.mean(np.stack(spectra, axis=0), axis=0)


def _band_median(freqs: np.ndarray, asd: np.ndarray, band: tuple[float, float]) -> float:
    mask = (freqs >= band[0]) & (freqs <= band[1])
    return float(np.median(asd[mask])) if np.any(mask) else float("nan")


def _mains_median(freqs: np.ndarray, asd: np.ndarray) -> float:
    values = []
    for line in MAINS_HZ:
        mask = np.abs(freqs - line) <= 1.0
        if np.any(mask):
            values.append(float(np.median(asd[mask])))
    return float(np.median(values)) if values else float("nan")


def analyze_study(study_root: Path, *, welch_segment_s: float | None = None) -> dict[str, Any]:
    """离线重算：读原始 XY 帧，体检后给出相图切线斜率、工作点斜率与三条相位噪声路径。"""
    config = yaml.safe_load((study_root / "study_config.yaml").read_text(encoding="utf-8")) or {}
    diagram = config.get("phase_diagram") or {}
    noise = config.get("noise_paths") or {}
    grid = [float(v) for v in diagram.get("grid_deg") or ()]
    coarse_labels = [str(v) for v in diagram.get("labels") or ()]
    noise_labels = [str(v) for v in noise.get("labels") or ()]
    if not coarse_labels or not noise_labels:
        raise ValueError("研究目录缺少相图或噪声帧清单，无法分析")
    segment_s = float(welch_segment_s or config.get("WELCH_SEGMENT_S") or 1.0)

    coarse = _load_xy_frames(study_root, coarse_labels)
    coarse_quality = [frame_quality(f["label"], f["x_v"], f["y_v"],
                                    float(f["metadata"]["rate_sa_s"])) for f in coarse]
    phasors = np.asarray([complex(np.mean(f["x_v"]), np.mean(f["y_v"])) for f in coarse], dtype=complex)
    fit = circle_fit(phasors.real, phasors.imag)
    radius = float(fit["radius_v"])
    metrics = diagram_metrics(phasors, fit)
    chosen = choose_working_point(np.asarray(grid, dtype=float), phasors, fit)
    tangent_over_radius = metrics["tangent_median_v_per_rad"] / radius

    frames = _load_xy_frames(study_root, noise_labels)
    rate = float(frames[0]["metadata"]["rate_sa_s"])
    noise_quality = [frame_quality(f["label"], f["x_v"], f["y_v"],
                                   float(f["metadata"]["rate_sa_s"])) for f in frames]
    for frame in frames:
        time = frame["time_s"]
        if not np.allclose(1.0 / np.median(np.diff(time)), rate, rtol=3e-3):
            raise ValueError(f"{frame['label']} 采样率与首段不一致")

    cx, cy = float(fit["center_x_v"]), float(fit["center_y_v"])
    # 工作点斜率取噪声帧自身的实测相位角：K = R|cos phi|，与帧内数据同口径，
    # 不用指令相位，也不把弦长当斜率。
    noise_means = np.asarray([complex(np.mean(f["x_v"]), np.mean(f["y_v"])) for f in frames],
                             dtype=complex)
    noise_angles = phasor_angles_deg(noise_means, fit)
    phi_deg = float(np.degrees(np.mean(np.unwrap(np.radians(noise_angles)))))
    slope_y = float(radius * abs(math.cos(math.radians(phi_deg))))
    if not math.isfinite(slope_y) or slope_y <= 1e-12:
        raise ValueError(f"工作点斜率无效：相位角 {phi_deg:.3f}°，K={slope_y}")
    fine = config.get("fine_scan") or {}
    fine_summary = None
    if fine.get("commands_deg") and fine.get("phasors"):
        fine_summary = fine_scan_slope([float(v) for v in fine["commands_deg"]],
                                       fine["phasors"], fit)

    tangent_dir = complex(-math.sin(math.radians(phi_deg)), math.cos(math.radians(phi_deg)))
    centered, projected = [], []
    for frame in frames:
        theta = np.arctan2(frame["y_v"] - cy, frame["x_v"] - cx)
        mean_angle = np.angle(np.mean(np.exp(1j * theta)))
        centered.append(np.angle(np.exp(1j * (theta - mean_angle))))
        dx = frame["x_v"] - cx
        dy = frame["y_v"] - cy
        projected.append((dx * tangent_dir.real + dy * tangent_dir.imag) / radius)

    freqs, psd_y = _welch_psd([frame["y_v"] for frame in frames], rate, segment_s)
    _, psd_theta = _welch_psd(centered, rate, segment_s)
    _, psd_proj = _welch_psd(projected, rate, segment_s)
    asd_theta = np.sqrt(psd_theta)
    asd_y_route = np.sqrt(psd_y) / slope_y
    asd_proj = np.sqrt(psd_proj)
    asd_raw_y = np.sqrt(psd_y)

    ratio = asd_theta / asd_y_route
    band_mask = (freqs >= BAND_HZ[0]) & (freqs <= BAND_HZ[1])
    ratio_band = float(np.median(ratio[band_mask])) if np.any(band_mask) else float("nan")
    consistent = math.isfinite(ratio_band) and abs(ratio_band - 1.0) <= 0.1
    verdict = ("theta 与 y 两条路径在 3-50 Hz 的相位噪声一致（中位比 %.2f）" % ratio_band if consistent
               else "theta 与 y 两条路径在 3-50 Hz 的相位噪声不一致（中位比 %.2f）" % ratio_band)
    slope_tolerance = 0.05
    circle_verdict = (
        "相图 R=%.3f mV，%d/%d 段切线斜率中位 %.3f mV/rad（散布 ±%.1f%%），与 R 之比 %.3f；"
        % (radius * 1e3, metrics["accepted_count"], metrics["accepted_total"],
           metrics["tangent_median_v_per_rad"] * 1e3, metrics["tangent_relative_spread"] * 100.0,
           tangent_over_radius)
        + ("切线斜率在圆上等于半径" if abs(tangent_over_radius - 1.0) <= slope_tolerance
           else "切线斜率与半径不符"))

    summary = {
        "study_root": str(study_root),
        "gs200_target_ma": config.get("gs200_target_ma"),
        "rf_frequency_hz": config.get("Y_RF_FREQ_HZ"),
        "rf_vpp": config.get("Y_RF_VPP"),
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
            "noise_phasor_angle_deg": phi_deg,
            "noise_slope_v_per_rad": slope_y,
            "noise_cos_phi": abs(math.cos(math.radians(phi_deg))),
            "fine_scan": fine_summary,
            "first_point_drift_v": diagram.get("first_point_drift_v"),
        },
        "rate_sa_s": rate,
        "welch_segment_s": segment_s,
        "segments": len(frames),
        "demod_dynamic": noise.get("demod_dynamic"),
        "time_constant_s": noise.get("time_constant_s"),
        "frame_quality": {"coarse": coarse_quality, "noise": noise_quality},
        "asd": {
            "frequency_hz": freqs.tolist(),
            "theta_rad_per_sqrt_hz": asd_theta.tolist(),
            "y_over_slope_rad_per_sqrt_hz": asd_y_route.tolist(),
            "projected_rad_per_sqrt_hz": asd_proj.tolist(),
            "y_v_per_sqrt_hz": asd_raw_y.tolist(),
            "theta_over_y_route_ratio": ratio.tolist(),
        },
        "band_3_50_hz": {
            "theta_rad_per_sqrt_hz": _band_median(freqs, asd_theta, BAND_HZ),
            "y_over_slope_rad_per_sqrt_hz": _band_median(freqs, asd_y_route, BAND_HZ),
            "projected_rad_per_sqrt_hz": _band_median(freqs, asd_proj, BAND_HZ),
            "theta_over_y_route_ratio": ratio_band,
            "mains_theta_rad_per_sqrt_hz": _mains_median(freqs, asd_theta),
        },
        "verdict": verdict,
        "circle_verdict": circle_verdict,
    }
    results = study_root / "results"
    results.mkdir(exist_ok=True)
    (results / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    _plot_diagram(results, summary)
    _plot_noise(results, summary)
    return summary


def _plot_diagram(results: Path, summary: dict[str, Any]) -> None:
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    points = np.asarray(summary["diagram"]["phasors"], dtype=float)
    fit = summary["circle_fit"]
    grid = np.asarray(summary["diagram"]["grid_deg"], dtype=float)
    theta_line = np.linspace(0.0, 2.0 * math.pi, 361)
    fig, axes = plt.subplots(1, 2, figsize=(11.0, 4.8))
    ax = axes[0]
    ax.scatter(points[:, 0], points[:, 1], c=grid, cmap="twilight", s=28, zorder=3, label="measured")
    ax.plot(fit["center_x_v"] + fit["radius_v"] * np.cos(theta_line),
            fit["center_y_v"] + fit["radius_v"] * np.sin(theta_line), "--", c="0.35", lw=1.0, label="circle fit")
    ax.plot([fit["center_x_v"]], [fit["center_y_v"]], "+", c="k", ms=9, label="center")
    ax.set_xlabel("X (V)")
    ax.set_ylabel("Y (V)")
    ax.set_aspect("equal", adjustable="box")
    ax.set_title(f"phase diagram, R={fit['radius_v'] * 1e3:.3f} mV, rms={fit['rms_residual_v'] * 1e3:.3f} mV")
    ax.legend(loc="best", fontsize=8)
    ax = axes[1]
    centers = np.asarray(summary["diagram"]["segment_center_deg"], dtype=float)
    tangent = np.asarray(summary["diagram"]["tangent_v_per_rad"], dtype=float)
    abs_dy = np.asarray(summary["diagram"]["abs_dy_v_per_rad"], dtype=float)
    accepted = np.asarray(summary["diagram"]["accepted"], dtype=bool)
    radius = float(summary["circle_fit"]["radius_v"])
    ax.plot(centers, tangent, "o-", ms=3, lw=1.0, label="|dS/dphi| tangent slope")
    if np.any(~accepted):
        ax.plot(centers[~accepted], tangent[~accepted], "x", ms=8, mec="C3", label="excluded segment")
    ax.axhline(radius, ls="--", c="C3", lw=1.0, label=f"R = {radius * 1e3:.2f} mV/rad")
    ax.plot(centers, abs_dy, ":", lw=0.9, c="0.5", label="|dY/dphi| = R|cos phi|")
    ax.axvline(summary["working_point"]["noise_phasor_angle_deg"], ls=":", c="0.2", lw=0.9,
               label="noise-phase angle")
    ax.set_xlabel("segment center on the circle (deg)")
    ax.set_ylabel("V/rad")
    ax.set_title("tangent slope = R; |dY/dphi| is only its Y projection")
    ax.legend(loc="best", fontsize=7)
    fig.tight_layout()
    fig.savefig(results / "phase_diagram.png", dpi=160)
    fig.savefig(results / "phase_diagram.pdf")
    plt.close(fig)


def _plot_noise(results: Path, summary: dict[str, Any]) -> None:
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    freq = np.asarray(summary["asd"]["frequency_hz"], dtype=float)
    fig, axes = plt.subplots(1, 2, figsize=(11.0, 4.6))
    ax = axes[0]
    ax.loglog(freq, summary["asd"]["theta_rad_per_sqrt_hz"], lw=1.0, label="theta = atan2(y-y0, x-x0)")
    ax.loglog(freq, summary["asd"]["y_over_slope_rad_per_sqrt_hz"], lw=1.0,
              label="Y / K, K=%.4f V/rad" % summary["working_point"]["noise_slope_v_per_rad"])
    ax.loglog(freq, summary["asd"]["projected_rad_per_sqrt_hz"], lw=0.8, ls=":", label="tangent projection")
    ax.axvspan(*BAND_HZ, color="0.9", zorder=0)
    ax.set_xlabel("Frequency (Hz)")
    ax.set_ylabel("phase noise (rad/sqrt(Hz))")
    ax.set_title("phase sensitivity: theta vs Y route (same frames)")
    ax.legend(loc="best", fontsize=8)
    ax = axes[1]
    ax.semilogx(freq, summary["asd"]["theta_over_y_route_ratio"], lw=1.0)
    ax.axhline(1.0, ls="--", c="0.4", lw=0.9)
    ax.axvspan(*BAND_HZ, color="0.9", zorder=0)
    ax.set_xlabel("Frequency (Hz)")
    ax.set_ylabel("theta / Y-route ratio")
    ax.set_title("ratio of the two paths")
    fig.tight_layout()
    fig.savefig(results / "noise_paths.png", dpi=160)
    fig.savefig(results / "noise_paths.pdf")
    plt.close(fig)
