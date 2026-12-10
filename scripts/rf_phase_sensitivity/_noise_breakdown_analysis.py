"""noise_breakdown_6states 的阶段子模块：离线分析主流程 analyze_study。"""
from __future__ import annotations
import csv
import json
import math
from pathlib import Path
from typing import Any
import numpy as np
from lab_workflows.experiment_modules.rf_phase_sensitivity import analysis_steps, run_format
from lab_workflows.plotting import new_figure, plot_style_context, style_legend
from _noise_breakdown_common import CONST_Z_MA_DEFAULT, FOUR_STATES, MAINS_HARMONICS_HZ
from _noise_breakdown_common import SHORT_LABELS, _format_labels, _median_phasor, _median_spectrum
from _noise_breakdown_common import _noise_config
from _noise_breakdown_metrics import _band_metrics, _frame_signal_estimates, _noise_budget
from _noise_breakdown_metrics import _phase_band_metrics, _resolve_state_frame_labels
from _noise_breakdown_metrics import _selected_specs_from_config, _write_study_readme


def analyze_study(study_dir: Path, *, welch_segment_s: float | None = None) -> dict[str, Any]:
    study_dir = Path(study_dir).resolve()
    cfg_path = study_dir / "study_config.yaml"
    if not cfg_path.is_file():
        raise FileNotFoundError(f"找不到研究配置：{cfg_path}")
    config = run_format.read_config(cfg_path)
    params_dict = config.get("parameters") or {}
    segment_s = float(welch_segment_s if welch_segment_s is not None else params_dict.get("WELCH_SEGMENT_S", 4.0))

    cal = config.get("calibration") or {}
    dyn = config.get("dynamic_lockin") or {}
    phase_resp = config.get("phase_response") or {}
    noise_cfg = _noise_config(config)
    state_records = noise_cfg.get("states") or {}
    const_z_ma = noise_cfg.get("const_z_ma", CONST_Z_MA_DEFAULT)
    pulse_z_ma = float(params_dict.get("MAIN_FIELD_CURRENT_MA", -0.028))
    active_specs = _selected_specs_from_config(study_dir, config)
    k0_raw = cal.get("k0_v_per_rad")
    k0_valid = isinstance(k0_raw, (int, float)) and math.isfinite(float(k0_raw)) and abs(float(k0_raw)) > 0
    k0 = float(k0_raw) if k0_valid else None

    spectra: dict[str, dict[str, Any]] = {}
    ref_freq: np.ndarray | None = None
    for spec in active_specs:
        state_rec = state_records.get(spec.state_id) or {}
        frame_labels = _resolve_state_frame_labels(study_dir, spec, state_rec)
        y_frames = []
        complex_frames = []
        first_meta: dict[str, Any] = {}
        x_means, y_means = [], []
        for idx, label in enumerate(frame_labels):
            meta, arr = run_format.read_frame(study_dir, label, "xy")
            if idx == 0:
                first_meta = meta
            time_s = np.asarray(arr["time_s"], float)
            x_v = np.asarray(arr["x_v"], float)
            y_v = np.asarray(arr["y_v"], float)
            rate = float(meta["rate_sa_s"])
            y_frames.append((time_s, y_v, rate))
            complex_frames.append((time_s, x_v, y_v, rate))
            x_means.append(float(np.mean(x_v)))
            y_means.append(float(np.mean(y_v)))
        median_phasors, mean_phasors = _frame_signal_estimates(complex_frames)
        median_signal = _median_phasor(median_phasors)
        mean_signal = _median_phasor(mean_phasors)
        freq, psd, details = _median_spectrum(y_frames, segment_s)
        details["unit"] = "V^2/Hz"
        if ref_freq is None:
            ref_freq = freq
        elif freq.shape != ref_freq.shape or not np.allclose(freq, ref_freq, rtol=1e-9, atol=1e-9):
            raise ValueError(f"{spec.state_id} 频点网格与 {active_specs[0].state_id} 不一致")
        label_zh, label_en = _format_labels(spec, const_z_ma)
        label_zh = str(state_rec.get("label_zh") or label_zh)
        label_en = str(state_rec.get("label_en") or label_en)
        default_ma = float(const_z_ma) if spec.main_field_mode == "const_z" else pulse_z_ma
        main_field_ma = state_rec.get("main_field_ma", first_meta.get("main_field_ma", default_ma))
        mains = {}
        for hz in MAINS_HARMONICS_HZ:
            if hz <= freq[-1]:
                idx = int(np.argmin(np.abs(freq - hz)))
                mains[f"{int(hz)}Hz"] = dict(bin_hz=float(freq[idx]), psd_v2_per_hz=float(psd[idx]))
        phase_noise = None
        if spec.state_id == "all_on" and k0 is not None:
            phase_noise = dict(
                k0_v_per_rad=k0,
                reference_note="仅 all_on 态用本轮局部 K0 折算；其余态没有同一工作点的原子斜率，故作原始 PSD 对照。",
                band_1_250=_phase_band_metrics(freq, psd, k0, 1.0, 250.0),
                band_3_203=_phase_band_metrics(freq, psd, k0, 3.0, 203.0),
                band_3_50=_phase_band_metrics(freq, psd, k0, 3.0, 50.0),
                # 全频段积分含 5 kHz 载波泄漏及其谐波（已知寄生项，不属于原子相位噪声），
                # 因此只在 100–203 Hz 这个纯底噪带上再给一个对照，不给全频段相位 RMS。
                band_100_203=_phase_band_metrics(freq, psd, k0, 100.0, 203.0),
            )
        spectra[spec.state_id] = dict(
            spec=spec,
            label_zh=label_zh,
            label_en=label_en,
            xy_labels=frame_labels,
            main_field_ma=float(main_field_ma),
            freq=freq,
            psd=psd,
            welch=details,
            mean_x_v=float(state_rec.get("mean_x_v", float(np.mean(x_means)))),
            mean_y_v=float(state_rec.get("mean_y_v", float(np.mean(y_means)))),
            median_signal_mv=float(abs(median_signal) * 1e3),
            median_signal_angle_deg=float(math.degrees(math.atan2(median_signal.imag, median_signal.real))),
            mean_signal_mv=float(abs(mean_signal) * 1e3),
            mean_signal_angle_deg=float(math.degrees(math.atan2(mean_signal.imag, mean_signal.real))),
            band_1_250=_band_metrics(freq, psd, 1.0, 250.0),
            band_3_203=_band_metrics(freq, psd, 3.0, 203.0),
            band_3_50=_band_metrics(freq, psd, 3.0, 50.0),
            band_250_5k=_band_metrics(freq, psd, 250.0, 5000.0),
            band_full=_band_metrics(freq, psd, float(freq[0]), float(freq[-1])),
            mains_peaks=mains,
            phase_noise=phase_noise,
        )

    assert ref_freq is not None
    results_dir = study_dir / "results"
    results_dir.mkdir(parents=True, exist_ok=True)
    is_legacy_four = len(active_specs) == 4 and {s.state_id for s in active_specs} == {s.state_id for s in FOUR_STATES}
    prefix = "noise_4states" if is_legacy_four else "noise_breakdown"
    csv_path = results_dir / f"{prefix}_psd.csv"
    phase_column = "phase_asd_all_on_urad_per_sqrt_hz" if k0 is not None and "all_on" in spectra else None
    header = ["frequency_hz", *[f"psd_{spec.state_id}_v2_per_hz" for spec in active_specs]]
    if phase_column:
        header.append(phase_column)
    with csv_path.open("w", encoding="utf-8", newline="") as fh:
        writer = csv.writer(fh)
        writer.writerow(header)
        for i, f_val in enumerate(ref_freq):
            row = [f"{float(f_val):.10g}", *[f"{float(spectra[s.state_id]['psd'][i]):.10e}" for s in active_specs]]
            if phase_column:
                row.append(f"{float(np.sqrt(max(spectra['all_on']['psd'][i], 0.0)) / abs(k0) * 1e6):.10e}")
            writer.writerow(row)

    ref_id = "all_on" if "all_on" in spectra else active_specs[0].state_id
    base_med_1_250 = spectra[ref_id]["band_1_250"]["median_v2_per_hz"]
    base_med_3_203 = spectra[ref_id]["band_3_203"]["median_v2_per_hz"]
    base_med_3_50 = spectra[ref_id]["band_3_50"]["median_v2_per_hz"]
    budget = _noise_budget(spectra, ref_id)
    z_drive_cfg = noise_cfg.get("z_drive") if isinstance(noise_cfg.get("z_drive"), dict) else {}
    legacy_z_chain = not bool(z_drive_cfg)
    z_drive_mode = str(z_drive_cfg.get("mode") or ("legacy_1200b" if legacy_z_chain else "dg_direct"))
    z_drive_note = ("DG4000 direct drive, 1200B bypassed" if z_drive_mode == "dg_direct"
                    else "历史 1200B 功放链（按旧配置快照读取，不是本轮新链路）")

    summary: dict[str, Any] = dict(
        study_dir=str(study_dir),
        state_count=len(active_specs),
        reference_state=ref_id,
        psd_unit="V^2/Hz",
        lorentzian_backfill=False,
        psd_aggregation="median_across_frames",
        signal_aggregation="median_after_5kHz_image_removal",
        welch_segment_s=segment_s,
        z_drive=dict(
            mode=z_drive_mode,
            legacy_config=legacy_z_chain,
            pulse_vpp=(z_drive_cfg.get("pulse_vpp") if z_drive_cfg else params_dict.get("Z_PULSE_VPP")),
            pulse_width_us=(z_drive_cfg.get("pulse_width_us") if z_drive_cfg
                            else params_dict.get("Z_PULSE_WIDTH_US")),
            estimated_peak_current_ma=(z_drive_cfg.get("estimated_peak_current_ma") if z_drive_cfg
                                       else params_dict.get("Z_PEAK_CURRENT_MA")),
            driver=z_drive_note,
        ),
        calibration=dict(
            coarse_work_point_deg=phase_resp.get("burst_command_deg"),
            lockin_phase_deg=cal.get("lockin_phase_deg"),
            refined_carrier_center_deg=cal.get("carrier_center_deg"),
            k0_v_per_rad=k0,
            slope_x_v_per_rad=cal.get("slope_x_v_per_rad"),
        ),
        dynamic_lockin=dict(
            rate_sa_s=dyn.get("actual_rate_Sa_s"),
            time_constant_s=dyn.get("time_constant_s"),
            order=dyn.get("order"),
            signal_range_v=dyn.get("signal_range_v"),
        ),
        noise_budget=budget,
        states={},
    )
    for spec in active_specs:
        item = spectra[spec.state_id]
        med1 = item["band_1_250"]["median_v2_per_hz"]
        med3 = item["band_3_203"]["median_v2_per_hz"]
        med3_50 = item["band_3_50"]["median_v2_per_hz"]
        summary["states"][spec.state_id] = dict(
            label_zh=item["label_zh"],
            label_en=item["label_en"],
            xy_label=spec.xy_label,
            pump_on=spec.pump_on,
            rf_on=spec.rf_on,
            z_control_on=spec.z_on,
            z_drive_mode="dg_direct",
            main_field_mode=spec.main_field_mode,
            main_field_ma=item["main_field_ma"],
            mean_x_v=item["mean_x_v"],
            mean_y_v=item["mean_y_v"],
            median_signal_mv=item["median_signal_mv"],
            median_signal_angle_deg=item["median_signal_angle_deg"],
            mean_signal_mv=item["mean_signal_mv"],
            mean_signal_angle_deg=item["mean_signal_angle_deg"],
            welch=item["welch"],
            band_1_250hz=item["band_1_250"],
            band_3_203hz=item["band_3_203"],
            band_3_50hz=item["band_3_50"],
            band_250_5000hz=item["band_250_5k"],
            band_full=item["band_full"],
            mains_peaks=item["mains_peaks"],
            phase_noise=item["phase_noise"],
            ratio_vs_all_on_median_1_250hz=(med1 / base_med_1_250) if (med1 is not None and base_med_1_250) else None,
            ratio_vs_all_on_median_3_203hz=(med3 / base_med_3_203) if (med3 is not None and base_med_3_203) else None,
            ratio_vs_all_on_median_3_50hz=(med3_50 / base_med_3_50) if (med3_50 is not None and base_med_3_50) else None,
        )

    summary_path = results_dir / f"{prefix}_summary.json"
    summary_path.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")

    # 复用相位灵敏度实验的 A03/A04 绘图逻辑，补出工作点对齐的两张图。
    coarse_data = analysis_steps.coarse_plot_data(study_dir, config)
    local_data = analysis_steps.local_plot_data(study_dir, config, cal)
    a03_png = results_dir / "a03_phase_response.png"
    a04_png = results_dir / "a04_local_calibration.png"
    with plot_style_context("paper"):
        analysis_steps.coarse_figure(coarse_data).savefig(a03_png, dpi=240)
        analysis_steps.local_figure(local_data).savefig(a04_png, dpi=240)

    png_path = results_dir / f"{prefix}_psd.png"
    with plot_style_context("paper"):
        fig, ax_bb = new_figure(figsize=(7.8, 4.6))
        f_max = 1000.0
        mask = ref_freq <= f_max
        f_plot = ref_freq[mask]
        for spec in active_specs:
            item = spectra[spec.state_id]
            p_plot = item["psd"][mask]
            pos = p_plot > 0
            if not pos.any():
                continue
            med3 = item["band_3_203"]["median_v2_per_hz"]
            lbl = (f"{SHORT_LABELS.get(spec.state_id, spec.state_id)} "
                   f"(3-203 Hz med: {med3:.2e} V^2/Hz)" if med3 is not None else SHORT_LABELS.get(spec.state_id, spec.state_id))
            ax_bb.loglog(
                f_plot[pos], p_plot[pos], color=spec.color, ls=spec.linestyle, lw=spec.linewidth,
                alpha=spec.alpha, zorder=spec.zorder, label=lbl,
            )
        ax_bb.grid(True, which="both", alpha=0.22)
        ax_bb.set_ylabel("Demod 4 Y PSD (V$^2$/Hz)")

        ax_bb.set(
            xlim=(1.0, f_max),
            xlabel="Frequency (Hz)",
            title="Detector Y noise by source state (1-1000 Hz)",
        )
        for mains in (50.0, 100.0, 150.0, 200.0, 250.0):
            ax_bb.axvline(mains, color="#BBBBBB", ls=":", lw=0.7, zorder=1)
        style_legend(ax_bb, loc="upper right", fontsize=6.4, framealpha=0.92)
        k0_val = summary["calibration"]["k0_v_per_rad"]
        wp_deg = summary["calibration"]["refined_carrier_center_deg"]
        df_hz = spectra[ref_id]["welch"]["resolution_hz"]
        rate_hz = summary["dynamic_lockin"]["rate_sa_s"]
        tc_s = summary["dynamic_lockin"]["time_constant_s"]
        k0_txt = f"K0={k0_val:.4g} V/rad" if isinstance(k0_val, (int, float)) else "K0=N/A"
        wp_txt = f"phi={wp_deg:.2f} deg" if isinstance(wp_deg, (int, float)) else "phi=N/A"
        rate_txt = f"{rate_hz:g}" if isinstance(rate_hz, (int, float)) else "N/A"
        tc_txt = f"{tc_s:g}" if isinstance(tc_s, (int, float)) else "N/A"
        acq_segs = spectra[ref_id]["welch"].get("acquisition_segments", 1)
        seg_dur = spectra[ref_id]["welch"].get("segment_duration_s", spectra[ref_id]["welch"].get("duration_s"))
        seg_txt = f", {acq_segs}x{seg_dur:.2g}s" if isinstance(seg_dur, (int, float)) and acq_segs > 1 else ""
        all_on_phase = summary["states"].get("all_on", {}).get("phase_noise") or {}
        phi3 = (all_on_phase.get("band_3_203") or {}).get("median_urad_per_sqrt_hz")
        phi_txt = f" | all-ON phase ASD 3-203 Hz {phi3:.3g} urad/rtHz" if isinstance(phi3, (int, float)) else ""
        fig.suptitle(
            f"{study_dir.name}: {len(active_specs)}-State Demod 4 Y Noise PSD (V^2/Hz)\n"
            f"{k0_txt}, {wp_txt} | Demod4 tc={tc_txt} s, fs={rate_txt} Sa/s, df={df_hz:.2g} Hz{seg_txt}{phi_txt}",
            fontsize=8.8,
        )
        fig.savefig(png_path, dpi=240)

    budget_png = results_dir / f"{prefix}_budget.png"
    with plot_style_context("paper"):
        fig, ax_med = new_figure(figsize=(7.8, 4.0))
        ids = [spec.state_id for spec in active_specs]
        labels = [SHORT_LABELS.get(state_id, state_id) for state_id in ids]
        color_by_id = {spec.state_id: spec.color for spec in active_specs}
        colors = [color_by_id[state_id] for state_id in ids]
        positions = np.arange(len(ids))
        med = [spectra[state_id]["band_3_203"]["median_v2_per_hz"] or np.nan for state_id in ids]
        ax_med.bar(positions, med, color=colors, alpha=0.85)
        ax_med.set_yscale("log")
        ax_med.set(xticks=positions, xticklabels=labels, ylabel="Median PSD 3-203 Hz (V$^2$/Hz)",
                   title="Detector Y noise by state")
        ax_med.grid(True, axis="y", which="both", alpha=0.22)
        fig.suptitle(
            f"{study_dir.name}: 6-state noise budget | reference = {ref_id} | "
            f"all-ON 3-203 Hz med {spectra[ref_id]['band_3_203']['median_v2_per_hz']:.3e} V^2/Hz",
            fontsize=8.8,
        )
        fig.savefig(budget_png, dpi=240)

    _write_study_readme(study_dir, summary, csv_path=csv_path, summary_path=summary_path,
                        png_path=png_path, budget_png=budget_png, extra_plots=(a03_png, a04_png))
    return summary
