"""scan 的阶段子模块：离线分析主流程 analyze_study（拆分自 scan.py）。"""
from __future__ import annotations
import csv
import json
import math
from pathlib import Path
from typing import Any
import numpy as np
from lab_workflows.experiment_modules.rf_phase_sensitivity import run_format
from scan_common import PSD_TABLE_MAX_HZ, SEGMENT_DURATION_S, _fmt
from scan_frame import _fifty_hz_amplitude, _frame_signal_estimates, _median_phasor
from scan_frame import _median_spectrum, _metrics, _project_frames, _read_frames, _spectrum
from scan_figures import _write_figures, _write_phasor_figure, _write_psd_figure
from scan_figures import _write_split_spectra_figure, _write_study_readme


def analyze_study(study_dir: Path) -> dict[str, Any]:
    study_dir = Path(study_dir).resolve()
    config = run_format.read_config(study_dir / "study_config.yaml")
    scan = config.get("xy_bias_scan") or {}
    records = scan.get("conditions") or {}
    order = scan.get("order") or list(records)
    segment_s = float(scan.get("segment_duration_s") or SEGMENT_DURATION_S)
    cal = config.get("calibration") or {}
    dyn = config.get("dynamic_lockin") or {}

    rows: dict[str, dict[str, Any]] = {}
    spectra: dict[str, dict[str, Any]] = {}
    for label in order:
        record = records.get(label)
        if not record:
            continue
        frames = _read_frames(study_dir, record)
        median_phasors, mean_phasors = _frame_signal_estimates(frames)
        phasor = _median_phasor(median_phasors)
        mean_phasor = _median_phasor(mean_phasors)
        mean_abs = abs(phasor)
        if mean_abs > 0:
            ux, uy = phasor.real / mean_abs, phasor.imag / mean_abs
        else:
            ux, uy = 1.0, 0.0
        am_frames, pm_frames = _project_frames(frames, ux, uy)
        y_frames = [(t, y, rate) for t, _x, y, rate in frames]
        f_am, p_am, _ = _median_spectrum(am_frames, segment_s)
        f_pm, p_pm, _ = _median_spectrum(pm_frames, segment_s)
        f_y, p_y, _ = _median_spectrum(y_frames, segment_s)
        _, p_am_mean, _ = _spectrum(am_frames, segment_s)
        _, p_pm_mean, _ = _spectrum(pm_frames, segment_s)
        _, p_y_mean, _ = _spectrum(y_frames, segment_s)
        amp50_am, per_seg_am = _fifty_hz_amplitude(am_frames)
        amp50_pm, _ = _fifty_hz_amplitude(pm_frames)
        am_metrics = _metrics(f_am, p_am, mean_abs)
        pm_metrics = _metrics(f_pm, p_pm, mean_abs)
        am_mean_metrics = _metrics(f_am, p_am_mean, mean_abs)
        pm_mean_metrics = _metrics(f_pm, p_pm_mean, mean_abs)
        rows[label] = dict(
            label=label,
            group=record.get("group"),
            x_bias_mv=float(record["x_bias_mv"]),
            y_bias_mv=float(record["y_bias_mv"]),
            signal_x_mv=float(phasor.real * 1e3),
            signal_y_mv=float(phasor.imag * 1e3),
            signal_mv=float(mean_abs * 1e3),
            mean_signal_mv=float(abs(mean_phasor) * 1e3),
            phasor_angle_deg=float(math.degrees(math.atan2(phasor.imag, phasor.real))),
            mean_phasor_angle_deg=float(math.degrees(math.atan2(mean_phasor.imag, mean_phasor.real))),
            xy_labels=list(record.get("xy_labels") or ()),
            am=am_metrics,
            pm=pm_metrics,
            y=_metrics(f_y, p_y, mean_abs),
            am_mean_psd_10_100_rms_excl_mains_mv=am_mean_metrics["10_100_hz"]["rms_excl_mains_mv"],
            pm_mean_psd_10_100_rms_excl_mains_mv=pm_mean_metrics["10_100_hz"]["rms_excl_mains_mv"],
            mains_50hz_am_mv=(amp50_am * 1e3) if amp50_am is not None else None,
            mains_50hz_pm_mv=(amp50_pm * 1e3) if amp50_pm is not None else None,
            mains_50hz_am_per_segment_mv=[value * 1e3 for value in per_seg_am],
        )
        spectra[label] = dict(freq=f_am, am=p_am, pm=p_pm, y=p_y, y_mean=p_y_mean)

    baseline = rows.get("baseline")
    if baseline is not None:
        angle0 = baseline["phasor_angle_deg"]
        for row in rows.values():
            row["phasor_rotation_rel_baseline_deg"] = (
                float(((row["phasor_angle_deg"] - angle0 + 180.0) % 360.0) - 180.0))

    results_dir = study_dir / "results"
    results_dir.mkdir(parents=True, exist_ok=True)
    csv_path = results_dir / "xy_bias_scan.csv"
    header = ["label", "group", "x_bias_mv", "y_bias_mv", "signal_mv", "mean_signal_mv",
              "phasor_angle_deg", "mean_phasor_angle_deg", "phasor_rotation_rel_baseline_deg",
              "am_10_100_median_v2_per_hz", "am_10_100_rms_excl_mains_mv", "am_10_100_fraction",
              "am_10_100_rms_excl_mains_mean_psd_mv",
              "am_10_50_median_v2_per_hz", "am_50_100_median_v2_per_hz",
              "pm_10_100_median_v2_per_hz", "pm_10_100_rms_excl_mains_mv", "pm_10_100_fraction",
              "pm_10_100_rms_excl_mains_mean_psd_mv",
              "y_10_100_median_v2_per_hz", "y_10_100_rms_excl_mains_mv",
              "am_3_10_median_v2_per_hz", "am_100_203_median_v2_per_hz",
              "mains_50hz_am_mv", "mains_50hz_pm_mv"]
    with csv_path.open("w", encoding="utf-8", newline="") as stream:
        writer = csv.writer(stream)
        writer.writerow(header)
        for label in order:
            row = rows.get(label)
            if not row:
                continue
            am, pm = row["am"], row["pm"]
            writer.writerow([
                label, row["group"], f"{row['x_bias_mv']:g}", f"{row['y_bias_mv']:g}",
                f"{row['signal_mv']:.6g}", f"{row['mean_signal_mv']:.6g}",
                f"{row['phasor_angle_deg']:.4f}", f"{row['mean_phasor_angle_deg']:.4f}",
                f"{row.get('phasor_rotation_rel_baseline_deg', 0.0):.4f}",
                _fmt(am["10_100_hz"]["median_v2_per_hz"]), _fmt(am["10_100_hz"]["rms_excl_mains_mv"]),
                _fmt(am["10_100_hz"]["fraction_of_signal"]),
                _fmt(row["am_mean_psd_10_100_rms_excl_mains_mv"]),
                _fmt(am["10_50_hz"]["median_v2_per_hz"]), _fmt(am["50_100_hz"]["median_v2_per_hz"]),
                _fmt(pm["10_100_hz"]["median_v2_per_hz"]), _fmt(pm["10_100_hz"]["rms_excl_mains_mv"]),
                _fmt(pm["10_100_hz"]["fraction_of_signal"]),
                _fmt(row["pm_mean_psd_10_100_rms_excl_mains_mv"]),
                _fmt(row["y"]["10_100_hz"]["median_v2_per_hz"]), _fmt(row["y"]["10_100_hz"]["rms_excl_mains_mv"]),
                _fmt(am["3_10_hz"]["median_v2_per_hz"]), _fmt(am["100_203_hz"]["median_v2_per_hz"]),
                _fmt(row["mains_50hz_am_mv"]), _fmt(row["mains_50hz_pm_mv"]),
            ])

    psd_csv_path = results_dir / "xy_bias_psd.csv"
    psd_labels = [label for label in order if label in rows]
    psd_freq_full = np.asarray(spectra[psd_labels[0]]["freq"], float)
    psd_keep = psd_freq_full <= PSD_TABLE_MAX_HZ
    psd_freq = psd_freq_full[psd_keep]
    psd_header = (["frequency_hz"]
                  + [f"psd_y_{label}_median_v2_per_hz" for label in psd_labels]
                  + [f"psd_y_{label}_mean_v2_per_hz" for label in psd_labels])
    with psd_csv_path.open("w", encoding="utf-8", newline="") as stream:
        writer = csv.writer(stream)
        writer.writerow(psd_header)
        for value, index in zip(psd_freq, np.flatnonzero(psd_keep)):
            row = [f"{float(value):.10g}"]
            row.extend(f"{float(spectra[label]['y'][index]):.10e}" for label in psd_labels)
            row.extend(f"{float(spectra[label]['y_mean'][index]):.10e}" for label in psd_labels)
            writer.writerow(row)

    summary = dict(
        study_dir=str(study_dir),
        condition_count=len(rows),
        segment_duration_s=segment_s,
        segments_per_condition=scan.get("segments_per_condition"),
        temp_switch_on_lag_s=scan.get("temp_switch_on_lag_s"),
        calibration=dict(k0_v_per_rad=cal.get("k0_v_per_rad"),
                         refined_carrier_center_deg=cal.get("carrier_center_deg"),
                         lockin_phase_deg=cal.get("lockin_phase_deg")),
        dynamic_lockin=dict(rate_sa_s=dyn.get("actual_rate_Sa_s"),
                            time_constant_s=dyn.get("time_constant_s")),
        note=("Y 通道 PSD 的对照口径与六态噪声一致：逐帧 Welch 后按频率点取中位（单帧瞬态不会"
              "把整条谱抬起来），原按段平均的谱在 xy_bias_psd.csv 里以 *_mean_v2_per_hz 同时给出。"
              "信号相量与投影方向取中位信号（先按整数个 5 kHz 解调镜像周期做移动平均，再逐帧取中位"
              "并跨帧取中位）；AM = 沿信号投影（幅度噪声），PM = 垂直方向（相位噪声）；"
              "10–100 Hz 的 RMS 已剔除 50/100 Hz 附近 ±0.75 Hz 的工频 bin。"),
        outputs=dict(
            psd_figure="results/xy_bias_psd.png",
            psd_table="results/xy_bias_psd.csv",
            metrics_table="results/xy_bias_scan.csv",
            metrics_figure="results/xy_bias_noise.png",
            spectra_figure="results/xy_bias_spectra.png",
            psd_split_figure="results/xy_bias_psd_split.png",
            phasor_figure="results/xy_bias_phasor.png",
        ),
        rows=rows,
    )
    summary_path = results_dir / "xy_bias_scan_summary.json"
    summary_path.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    _write_figures(study_dir, rows, spectra, results_dir)
    _write_psd_figure(study_dir, rows, spectra, results_dir)
    _write_split_spectra_figure(study_dir, rows, results_dir, segment_s=min(0.5, segment_s))
    _write_phasor_figure(rows, results_dir)
    _write_study_readme(study_dir, summary, csv_path=csv_path, summary_path=summary_path)
    return summary
