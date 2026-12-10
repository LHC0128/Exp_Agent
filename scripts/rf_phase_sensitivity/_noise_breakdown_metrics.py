"""noise_breakdown_6states 的阶段子模块：频段指标、帧估计与 README。"""
from __future__ import annotations
import math
from pathlib import Path
from typing import Any
import numpy as np
from lab_workflows.experiment_modules.rf_phase_sensitivity import run_format
from _noise_breakdown_common import ALL_STATES, StateSpec, _noise_config, _smooth, _spur_window
from _noise_breakdown_common import _trapz


def _band_metrics(freq: np.ndarray, psd: np.ndarray, f_lo: float, f_hi: float) -> dict[str, Any]:
    mask = (freq >= f_lo) & (freq <= f_hi)
    if not mask.any():
        return dict(bins=0, median_v2_per_hz=None, mean_v2_per_hz=None, rms_v=None)
    f_sub = freq[mask]
    p_sub = psd[mask]
    integrated = _trapz(p_sub, f_sub) if f_sub.size >= 2 else float(p_sub[0] * (f_sub[0] if f_sub.size == 1 else 0.0))
    return dict(
        bins=int(f_sub.size),
        median_v2_per_hz=float(np.median(p_sub)),
        mean_v2_per_hz=float(np.mean(p_sub)),
        rms_v=float(math.sqrt(max(0.0, integrated))),
    )


def _phase_band_metrics(freq: np.ndarray, psd: np.ndarray, k0_v_per_rad: float | None,
                        f_lo: float, f_hi: float) -> dict[str, Any]:
    """把工作点的探测器 PSD 折算成相位 ASD；K0 无效时如实返回空项。"""
    mask = (freq >= f_lo) & (freq <= f_hi)
    if (not mask.any() or not isinstance(k0_v_per_rad, (int, float))
            or not math.isfinite(k0_v_per_rad) or abs(k0_v_per_rad) <= 0):
        return dict(bins=0, median_urad_per_sqrt_hz=None, rms_mrad=None)
    f_sub = freq[mask]
    p_sub = np.clip(psd[mask], 0.0, None)
    asd = np.sqrt(p_sub) / abs(float(k0_v_per_rad))
    variance = _trapz(p_sub, f_sub) / float(k0_v_per_rad) ** 2
    return dict(
        bins=int(f_sub.size),
        median_urad_per_sqrt_hz=float(np.median(asd) * 1e6),
        rms_mrad=float(math.sqrt(max(0.0, variance)) * 1e3),
    )


def _frame_signal_estimates(frames):
    """每帧的中位信号相量与均值相量。

    宽带 Demod 4 输出含约 0.8 V、5 kHz 的解调镜像（输入直流偏置经解调混频）。
    原始样本分布是反正弦形，直接取中位数会被镜像的相位覆盖偏差带偏（实测 +13.7 mV，
    而真值约 +0.2 mV）；先用覆盖整数个镜像周期的移动平均把镜像压掉，再取中位才是
    稳健信号估计。均值相量保留作对照。
    """
    median_phasors, mean_phasors = [], []
    for _time_s, x, y, rate in frames:
        window = _spur_window(rate)
        med_phasors_x = _smooth(x, window)
        med_phasors_y = _smooth(y, window)
        median_phasors.append(complex(float(np.median(med_phasors_x)), float(np.median(med_phasors_y))))
        mean_phasors.append(complex(float(np.mean(x)), float(np.mean(y))))
    return np.asarray(median_phasors, dtype=complex), np.asarray(mean_phasors, dtype=complex)


def _resolve_state_frame_labels(
    study_dir: Path,
    spec: StateSpec,
    state_rec: dict[str, Any],
) -> list[str]:
    """解析某状态的全部噪声原始帧（兼容新版分段 xy_labels 与历史单帧 xy_label）。"""
    recorded_labels = state_rec.get("xy_labels")
    if isinstance(recorded_labels, list) and recorded_labels:
        existing = [str(lbl) for lbl in recorded_labels if run_format.frame_path(study_dir, str(lbl)).is_file()]
        if existing:
            return existing
    single = state_rec.get("xy_label")
    if isinstance(single, str) and single.strip() and run_format.frame_path(study_dir, single.strip()).is_file():
        return [single.strip()]
    prefix = spec.xy_label.removesuffix("_xy")
    seg_files = sorted((study_dir / "raw").glob(f"{prefix}_seg_*_xy.npz"))
    if seg_files:
        return [path.stem for path in seg_files]
    if run_format.frame_path(study_dir, spec.xy_label).is_file():
        return [spec.xy_label]
    return []


def _selected_specs_from_config(study_dir: Path, config: dict[str, Any]) -> tuple[StateSpec, ...]:
    by_id = {spec.state_id: spec for spec in ALL_STATES}
    noise_cfg = _noise_config(config)
    state_records = noise_cfg.get("states") or {}
    order = noise_cfg.get("order") or [spec.state_id for spec in ALL_STATES]
    selected: list[StateSpec] = []
    for state_id in order:
        spec = by_id.get(state_id)
        if spec is not None and _resolve_state_frame_labels(study_dir, spec, state_records.get(state_id) or {}):
            selected.append(spec)
    if not selected:
        selected = [spec for spec in ALL_STATES
                    if _resolve_state_frame_labels(study_dir, spec, state_records.get(spec.state_id) or {})]
    if not selected:
        raise FileNotFoundError(f"{study_dir / 'raw'} 下未找到任何可分析的噪声帧")
    return tuple(selected)


def _noise_budget(spectra: dict[str, dict[str, Any]], ref_id: str) -> dict[str, Any]:
    """按态间差分拆噪声构成：参考态减对照态即该源在参考态 PSD 中的扣除量。"""
    ref = spectra[ref_id]
    freq = ref["freq"]
    band_defs = {"1_250_hz": (1.0, 250.0), "3_203_hz": (3.0, 203.0), "3_50_hz": (3.0, 50.0)}
    bands: dict[str, Any] = {}
    for name, (f_lo, f_hi) in band_defs.items():
        mask = (freq >= f_lo) & (freq <= f_hi)
        if not mask.any():
            continue
        base = float(np.median(ref["psd"][mask]))
        states: dict[str, Any] = {}
        for state_id, item in spectra.items():
            if state_id == ref_id:
                continue
            med = float(np.median(item["psd"][mask]))
            states[state_id] = dict(
                median_v2_per_hz=med,
                ratio_vs_reference=(med / base) if base > 0 else None,
                reference_minus_state_v2_per_hz=base - med,
                removed_fraction_of_reference=((base - med) / base) if base > 0 else None,
            )
        bands[name] = dict(bins=int(mask.sum()), reference_state=ref_id,
                           reference_median_v2_per_hz=base, states=states)

    contributions: dict[str, Any] = {}
    for name, (high_id, low_id) in (
        ("control_field", (ref_id, "rf_only")),
        ("rf_carrier", (ref_id, "ctrl_only")),
        ("pump_light", (ref_id, "pump_off")),
        ("const_z_rf", ("const_z_rf_on", "const_z_rf_off")),
    ):
        if high_id not in spectra or low_id not in spectra:
            continue
        high = spectra[high_id]
        diff = high["psd"] - spectra[low_id]["psd"]
        item: dict[str, Any] = dict(high_state=high_id, low_state=low_id)
        for name_band, (f_lo, f_hi) in band_defs.items():
            mask = (freq >= f_lo) & (freq <= f_hi)
            if not mask.any():
                continue
            h = high["psd"][mask]
            d = diff[mask]
            frac = np.divide(d, h, out=np.full(d.shape, np.nan), where=h > 0)
            item[name_band] = dict(
                bins=int(mask.sum()),
                median_difference_v2_per_hz=float(np.median(d)),
                median_fraction=(None if np.all(np.isnan(frac)) else float(np.nanmedian(frac))),
                positive_bin_fraction=float(np.mean(d > 0)),
                integrated_difference_rms_v=float(math.sqrt(max(0.0, _trapz(np.clip(d, 0.0, None), freq[mask])))),
            )
        contributions[name] = item
    return dict(reference_state=ref_id, bands=bands, contributions=contributions)


def _write_study_readme(
    study_dir: Path,
    summary: dict[str, Any],
    *,
    csv_path: Path,
    summary_path: Path,
    png_path: Path,
    budget_png: Path,
    extra_plots: tuple[Path, ...] = (),
) -> None:
    n_states = summary.get("state_count", len(summary["states"]))
    ref_state = next(iter(summary["states"].values())) if summary["states"] else {}
    welch_ref = ref_state.get("welch") or {}
    z_drive = summary.get("z_drive") or {}
    all_on_phase = (summary["states"].get("all_on") or {}).get("phase_noise") or {}
    phi_band = all_on_phase.get("band_3_203") or {}
    contributions = (summary.get("noise_budget") or {}).get("contributions") or {}
    z_numbers = tuple(z_drive.get(key) for key in ("pulse_vpp", "pulse_width_us", "estimated_peak_current_ma"))
    if all(isinstance(value, (int, float)) for value in z_numbers):
        z_chain_txt = (f"（{z_numbers[0]:g} Vpp、脉宽 {z_numbers[1]:g} µs、估算峰值 {z_numbers[2]:g} mA；"
                       f"1200B 已物理旁路）")
    else:
        z_chain_txt = f"（{z_drive.get('driver')}）"
    lines = [
        f"# {study_dir.name}: {n_states} 态解调 Y 噪声谱对照与噪声构成（V^2/Hz）",
        "",
        "- 脚本：`scripts/rf_phase_sensitivity/noise_breakdown_6states.py`",
        "- 链路：Y 射频 = MFLI Out1 MF-MOD 连续 5 kHz 载波；Z 控制场 = DG4000 直驱 Z 线圈" + z_chain_txt,
        f"- 工作点：`refined_carrier_center_deg = {summary['calibration']['refined_carrier_center_deg']}`°，"
        f"`K0 = {summary['calibration']['k0_v_per_rad']}` V/rad，"
        f"`slope_X = {summary['calibration']['slope_x_v_per_rad']}` V/rad",
        f"- 宽带 Demod 4：`tc = {summary['dynamic_lockin']['time_constant_s']}` s，"
        f"`fs = {summary['dynamic_lockin']['rate_sa_s']}` Sa/s，"
        f"`order = {summary['dynamic_lockin']['order']}`",
        f"- 分段 Welch：`acquisition_segments = {welch_ref.get('acquisition_segments', 1)}`，"
        f"`segment_duration_s = {welch_ref.get('segment_duration_s', welch_ref.get('duration_s'))}` s，"
        f"`welch_segments = {welch_ref.get('segments')}`，`df = {welch_ref.get('resolution_hz')}` Hz",
        f"- all_on 相位噪声（3–203 Hz）：中位 `{phi_band.get('median_urad_per_sqrt_hz')}` µrad/√Hz，"
        f"积分 RMS `{phi_band.get('rms_mrad')}` mrad（只有 all_on 有同一工作点的原子斜率）",
        "- 产物：",
        f"  - 噪声谱图：`{png_path.relative_to(study_dir).as_posix()}`",
        f"  - 噪声构成图：`{budget_png.relative_to(study_dir).as_posix()}`",
        *[f"  - 对齐图：`{path.relative_to(study_dir).as_posix()}`" for path in extra_plots],
        f"  - 数据：`{csv_path.relative_to(study_dir).as_posix()}`",
        f"  - 摘要：`{summary_path.relative_to(study_dir).as_posix()}`",
        "",
        "| 状态 | Pump | Y 射频 | Z 脉冲控制 | GS200 (mA) | 1–250 Hz 中位 PSD (V^2/Hz) | 3–203 Hz 中位 PSD (V^2/Hz) | vs all_on (3–203 Hz) |",
        "| --- | --- | --- | --- | --- | --- | --- | --- |",
    ]
    for state_id, item in summary["states"].items():
        med1 = item["band_1_250hz"]["median_v2_per_hz"]
        med3 = item["band_3_203hz"]["median_v2_per_hz"]
        ratio = item["ratio_vs_all_on_median_3_203hz"]
        ma_val = item.get("main_field_ma")
        ma_s = f"{ma_val:g}" if isinstance(ma_val, (int, float)) else "N/A"
        med1_s = f"{med1:.3e}" if med1 is not None else "N/A"
        med3_s = f"{med3:.3e}" if med3 is not None else "N/A"
        ratio_s = f"{ratio:.3f}" if ratio is not None else "N/A"
        lines.append(
            f"| `{state_id}` | {'ON' if item['pump_on'] else 'OFF'} | {'ON' if item['rf_on'] else 'OFF'} | "
            f"{'ON' if item['z_control_on'] else 'OFF'} | {ma_s} | {med1_s} | {med3_s} | {ratio_s} |"
        )
    if contributions:
        lines.extend(("", "构成拆分（3–203 Hz，`all_on` 减对照态的中位 PSD 差 / `all_on` PSD；"
                          "各项不可相加——去掉任一驱动都会同时消掉同一份被驱动原子信号）：", ""))
        for key, label in (("control_field", "Z 脉冲控制场"), ("rf_carrier", "Y 射频载波"),
                           ("pump_light", "泵浦光"), ("const_z_rf", "常数 Z 下的 Y 射频")):
            parent = contributions.get(key) or {}
            entry = parent.get("3_203_hz")
            if not entry:
                continue
            frac = entry.get("median_fraction")
            frac_s = f"{frac:.3f}" if isinstance(frac, (int, float)) else "N/A"
            lines.append(f"- {label}：`{parent.get('high_state')} − {parent.get('low_state')}`，"
                         f"中位扣除比例 {frac_s}，正差频点占比 {entry['positive_bin_fraction']:.2f}")
    (study_dir / "README.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
