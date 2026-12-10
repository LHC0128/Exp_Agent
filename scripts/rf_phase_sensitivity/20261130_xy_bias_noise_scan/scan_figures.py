"""scan 的阶段子模块：PSD/相量/分量对照图与 README（拆分自 scan.py）。"""
from __future__ import annotations
from pathlib import Path
from typing import Any
import numpy as np
from lab_workflows.experiment_modules.rf_phase_sensitivity import analysis_steps, run_format
from lab_workflows.plotting import COLOR_BROWN, COLOR_GRAY, COLOR_GREEN, COLOR_OPTIMAL, COLOR_ORANGE
from lab_workflows.plotting import COLOR_PURPLE, new_figure, plot_style_context, style_legend
from scan_common import _fmt
from scan_frame import _median_spectrum, _read_frames


def _write_alignment_figures(study_dir: Path, results_dir: Path) -> tuple[Path, Path]:
    config = run_format.read_config(study_dir / "study_config.yaml") or {}
    cal = config.get("calibration") or {}
    coarse = analysis_steps.coarse_plot_data(study_dir, config)
    local = analysis_steps.local_plot_data(study_dir, config, cal)
    a03_png = results_dir / "a03_phase_response.png"
    a04_png = results_dir / "a04_local_calibration.png"
    with plot_style_context("paper"):
        analysis_steps.coarse_figure(coarse).savefig(a03_png, dpi=240)
        analysis_steps.local_figure(local).savefig(a04_png, dpi=240)
    return a03_png, a04_png


def _write_figures(study_dir: Path, rows: dict[str, dict[str, Any]], spectra: dict[str, dict[str, Any]],
                   results_dir: Path) -> None:
    def _sweep(group: str, axis: str) -> list[tuple[float, dict[str, Any]]]:
        points = [(float(row[axis]), row) for row in rows.values() if row["group"] == group]
        points.sort(key=lambda item: item[0])
        return points

    def _add_baseline(points: list[tuple[float, dict[str, Any]]]) -> list[tuple[float, dict[str, Any]]]:
        baseline = rows.get("baseline")
        if baseline is None:
            return points
        return sorted([*points, (0.0, baseline)], key=lambda item: item[0])

    x_sweep = _add_baseline(_sweep("x_sweep", "x_bias_mv"))
    y_sweep = _add_baseline(_sweep("y_sweep", "y_bias_mv"))

    def _values(points, path: tuple[str, ...]) -> list[float]:
        out = []
        for _bias, row in points:
            value = row
            for key in path:
                value = value.get(key) if isinstance(value, dict) else None
            out.append(float(value) if value is not None else float("nan"))
        return out

    png_path = results_dir / "xy_bias_noise.png"
    with plot_style_context("paper"):
        fig, ((ax_am, ax_pm), (ax_frac, ax_50)) = new_figure(figsize=(7.8, 6.6), nrows=2, ncols=2,
                                                             constrained_layout=True)
        styles = (("X bias sweep (Y = 0)", COLOR_OPTIMAL, "o"), ("Y bias sweep (X = 0)", COLOR_ORANGE, "s"))
        for ax, field, title in (
            (ax_am, ("am", "10_100_hz", "rms_excl_mains_mv"), "AM noise 10-100 Hz"),
            (ax_pm, ("pm", "10_100_hz", "rms_excl_mains_mv"), "PM noise 10-100 Hz"),
        ):
            for points, (label, color, marker) in zip((x_sweep, y_sweep), styles):
                bias = [b for b, _ in points]
                ax.plot(bias, _values(points, field), marker + "-", color=color, lw=1.2, ms=4.5, label=label)
            ax.set(xlabel="Static bias (mV)", ylabel="Integrated RMS 10-100 Hz (mV)", title=title)
            ax.grid(alpha=0.22)
            ax.legend(fontsize=6.6)
        for points, (label, color, marker) in zip((x_sweep, y_sweep), styles):
            bias = [b for b, _ in points]
            ax_frac.plot(bias, [v * 100.0 for v in _values(points, ("am", "10_100_hz", "fraction_of_signal"))],
                         marker + "-", color=color, lw=1.2, ms=4.5, label=label + " (AM)")
            ax_frac.plot(bias, [v * 100.0 for v in _values(points, ("pm", "10_100_hz", "fraction_of_signal"))],
                         marker + "--", color=color, lw=0.9, ms=3.5, alpha=0.6)
        ax_frac.set(xlabel="Static bias (mV)", ylabel="Fractional noise in band (%)",
                    title="Fractional AM (solid) / PM (dashed)")
        ax_frac.grid(alpha=0.22)
        ax_frac.legend(fontsize=6.6)
        for points, (label, color, marker) in zip((x_sweep, y_sweep), styles):
            bias = [b for b, _ in points]
            ax_50.plot(bias, _values(points, ("mains_50hz_am_mv",)),
                       marker + "-", color=color, lw=1.2, ms=4.5, label=label + " (AM)")
        ax_50.set(xlabel="Static bias (mV)", ylabel="50 Hz coherent amplitude (mV)",
                  title="50 Hz amplitude vs bias")
        ax_50.grid(alpha=0.22)
        ax_50.legend(fontsize=6.6)
        cal = (run_format.read_config(study_dir / "study_config.yaml") or {}).get("calibration") or {}
        fig.suptitle(
            f"{study_dir.name}: XY static-bias scan at the aligned all-ON working point | "
            f"K0={cal.get('k0_v_per_rad')} V/rad, phi={cal.get('carrier_center_deg')} deg",
            fontsize=8.6,
        )
        fig.savefig(png_path, dpi=240)

    spectra_png = results_dir / "xy_bias_spectra.png"
    selected = [("baseline", COLOR_GRAY, "-"), ("x_m50", COLOR_OPTIMAL, "-"), ("x_p50", COLOR_GREEN, "-"),
                ("y_m50", COLOR_ORANGE, "-"), ("y_p50", COLOR_PURPLE, "-")]
    with plot_style_context("paper"):
        fig, (ax_am, ax_pm) = new_figure(figsize=(7.8, 4.4), nrows=1, ncols=2, constrained_layout=True)
        for ax, key, title in ((ax_am, "am", "AM (signal-direction) PSD"),
                               (ax_pm, "pm", "PM (orthogonal) PSD")):
            for label, color, ls in selected:
                item = spectra.get(label)
                if not item:
                    continue
                freq = np.asarray(item["freq"], float)
                psd = np.asarray(item[key], float)
                mask = (freq >= 1.0) & (freq <= 300.0) & (psd > 0)
                ax.loglog(freq[mask], psd[mask], ls, color=color, lw=0.9, alpha=0.9, label=label)
            ax.axvspan(10.0, 100.0, color="#DDDDDD", alpha=0.35, lw=0)
            ax.set(xlabel="Frequency (Hz)", ylabel="PSD (V$^2$/Hz)", title=title)
            ax.grid(True, which="both", alpha=0.2)
            ax.legend(fontsize=6.4, ncol=2)
        fig.suptitle(f"{study_dir.name}: projected spectra at selected static biases (1-300 Hz)", fontsize=8.6)
        fig.savefig(spectra_png, dpi=240)

    _write_alignment_figures(study_dir, results_dir)


def _write_psd_figure(study_dir: Path, rows: dict[str, dict[str, Any]],
                      spectra: dict[str, dict[str, Any]], results_dir: Path) -> None:
    """按六态噪声的样式画每个偏置条件的解调 Y PSD（逐帧中位），便于直接比较。"""
    import matplotlib.pyplot as plt

    order = [label for label in rows]
    baseline = "baseline" if "baseline" in rows else None
    x_sweep = [label for label in order if rows[label]["group"] == "x_sweep"]
    y_sweep = [label for label in order if rows[label]["group"] == "y_sweep"]
    corners = [label for label in order if rows[label]["group"] == "corners"]
    repeats = [label for label in order if label == "baseline_repeat"]
    x_sweep.sort(key=lambda label: rows[label]["x_bias_mv"])
    y_sweep.sort(key=lambda label: rows[label]["y_bias_mv"])
    blues = plt.get_cmap("Blues")(np.linspace(0.45, 0.95, max(1, len(x_sweep))))
    oranges = plt.get_cmap("Oranges")(np.linspace(0.45, 0.95, max(1, len(y_sweep))))
    corner_colors = [COLOR_GREEN, COLOR_PURPLE, COLOR_BROWN, COLOR_GRAY]

    def _plot(ax, labels: list[str], colors: list, f_max: float, *,
              marker_styles: list[str] | None = None) -> None:
        mask = np.asarray(spectra[order[0]]["freq"], float) <= f_max
        for index, label in enumerate(labels):
            freq = np.asarray(spectra[label]["freq"], float)[mask]
            psd = np.asarray(spectra[label]["y"], float)[mask]
            positive = psd > 0
            if not positive.any():
                continue
            style = marker_styles[index] if marker_styles else "-"
            ax.loglog(freq[positive], psd[positive], style, color=colors[index],
                      lw=1.05 if style == "-" else 1.2, label=_condition_label(rows[label]))

    def _shade(ax) -> None:
        ax.axvspan(10.0, 100.0, color="#DDDDDD", alpha=0.45, lw=0)
        ax.grid(True, which="both", alpha=0.2)

    fig, (ax_main, ax_corner, ax_wide) = new_figure(figsize=(7.8, 8.2), nrows=3, ncols=1,
                                                    constrained_layout=True)
    _plot(ax_main, ([*([baseline] if baseline else [])] + x_sweep + y_sweep),
          [COLOR_GRAY] + list(blues) + list(oranges), 300.0)
    _shade(ax_main)
    ax_main.set(xlim=(1.0, 300.0), xlabel="Frequency (Hz)", ylabel="Demod 4 Y PSD (V$^2$/Hz)",
                title="X/Y bias sweeps (1-300 Hz)")
    style_legend(ax_main, loc="upper right", fontsize=5.6, ncol=2, framealpha=0.92)

    corner_labels = ([*([baseline] if baseline else [])] + corners + repeats)
    _plot(ax_corner, corner_labels,
          [COLOR_GRAY] + corner_colors[:len(corners)] + [COLOR_GRAY], 300.0,
          marker_styles=["-"] + ["--"] * len(corners) + [":"])
    _shade(ax_corner)
    ax_corner.set(xlim=(1.0, 300.0), xlabel="Frequency (Hz)", ylabel="Demod 4 Y PSD (V$^2$/Hz)",
                  title="Corners and baseline repeat (1-300 Hz)")
    style_legend(ax_corner, loc="upper right", fontsize=5.8, ncol=2, framealpha=0.92)

    all_labels = order
    all_colors = []
    for label in all_labels:
        group = rows[label]["group"]
        if group == "x_sweep":
            all_colors.append(blues[x_sweep.index(label)])
        elif group == "y_sweep":
            all_colors.append(oranges[y_sweep.index(label)])
        elif group == "corners":
            all_colors.append(corner_colors[corners.index(label) % len(corner_colors)])
        else:
            all_colors.append(COLOR_GRAY)
    _plot(ax_wide, all_labels, all_colors, 1000.0)
    _shade(ax_wide)
    ax_wide.set(xlim=(1.0, 1000.0), xlabel="Frequency (Hz)", ylabel="Demod 4 Y PSD (V$^2$/Hz)",
                title="All conditions (1-1000 Hz; known 5 kHz demod image excluded)")

    cal = (run_format.read_config(study_dir / "study_config.yaml") or {}).get("calibration") or {}
    k0 = cal.get("k0_v_per_rad")
    k0_txt = f"K0={float(k0):.4g} V/rad" if isinstance(k0, (int, float)) else "K0=N/A"
    fig.suptitle(
        f"{study_dir.name}: Demod 4 Y PSD per static-bias condition (median across segments)\n"
        f"{k0_txt}, phi={cal.get('carrier_center_deg')} deg; 5 kHz demod image outside plot ranges",
        fontsize=8.4,
    )
    fig.savefig(results_dir / "xy_bias_psd.png", dpi=240)


def _condition_label(row: dict[str, Any]) -> str:
    x_mv, y_mv = float(row["x_bias_mv"]), float(row["y_bias_mv"])
    if row["label"] == "baseline":
        return "baseline (0,0)"
    if row["label"] == "baseline_repeat":
        return "baseline repeat"
    if row["group"] == "x_sweep":
        return f"X {x_mv:+g}, Y 0"
    if row["group"] == "y_sweep":
        return f"X 0, Y {y_mv:+g}"
    return f"XY ({x_mv:+g},{y_mv:+g})"


def _split_spectra_data(rows: dict[str, dict[str, Any]]):
    """按扫描轴分组：X 组（Y=0）与 Y 组（X=0），各组按偏置排序。"""
    x_labels = [label for label in rows if rows[label]["group"] == "x_sweep"]
    y_labels = [label for label in rows if rows[label]["group"] == "y_sweep"]
    x_labels.sort(key=lambda label: float(rows[label]["x_bias_mv"]))
    y_labels.sort(key=lambda label: float(rows[label]["y_bias_mv"]))
    return x_labels, y_labels


def _write_split_spectra_figure(study_dir: Path, rows: dict[str, dict[str, Any]],
                                results_dir: Path, segment_s: float = 0.5) -> None:
    """把 X 偏置各条件画在一起、Y 偏置各条件画在一起（原始 Y 通道 PSD，1–300 与 1–1000 Hz）。

    段长 4×2 s 时用 2 s Welch 只有 4 次平均、谱太毛；这里改用 0.5 s 分段（每帧 4 段、
    共 16 次平均）再跨帧取中位，形状稳定且 50 Hz 落在 2 Hz 频点上。
    """
    import matplotlib.pyplot as plt

    x_labels, y_labels = _split_spectra_data(rows)
    psd_cache: dict[str, tuple[np.ndarray, np.ndarray]] = {}

    def _psd(label: str) -> tuple[np.ndarray, np.ndarray]:
        if label not in psd_cache:
            frames = _read_frames(study_dir, {"xy_labels": list(rows[label]["xy_labels"])})
            y_frames = [(time_s, y_v, rate_sa_s) for time_s, _x_v, y_v, rate_sa_s in frames]
            freq, psd, _ = _median_spectrum(y_frames, float(segment_s))
            psd_cache[label] = (np.asarray(freq, float), np.asarray(psd, float))
        return psd_cache[label]
    baseline = "baseline" if "baseline" in rows else None
    blues = plt.get_cmap("Blues")(np.linspace(0.40, 0.95, max(1, len(x_labels))))
    oranges = plt.get_cmap("Oranges")(np.linspace(0.40, 0.95, max(1, len(y_labels))))
    colors = {label: color for label, color in zip(x_labels, blues)}
    colors.update({label: color for label, color in zip(y_labels, oranges)})

    def _draw(axis, labels: list[str], f_max: float) -> None:
        plotted = []
        if baseline is not None:
            plotted.append((baseline, "#333333", 1.6))
        plotted.extend((label, colors[label], 1.05) for label in labels)
        for label, color, lw in plotted:
            freq, psd = _psd(label)
            keep = (freq <= f_max) & (psd > 0)
            axis.loglog(freq[keep], psd[keep], "-", color=color, lw=lw,
                        label=_condition_label(rows[label]))
        axis.axvspan(10.0, 100.0, color="#DDDDDD", alpha=0.45, lw=0)
        axis.grid(True, which="both", alpha=0.2)
        axis.set(xlim=(1.0, f_max), xlabel="Frequency (Hz)",
                 ylabel="Demod 4 Y PSD (V$^2$/Hz)")

    fig, axes = new_figure(figsize=(7.8, 8.2), nrows=2, ncols=2, constrained_layout=True)
    _draw(axes[0][0], x_labels, 300.0)
    axes[0][0].set(title="X bias (Y = 0), 1-300 Hz")
    style_legend(axes[0][0], loc="upper right", fontsize=6.0, ncol=1, framealpha=0.92)
    _draw(axes[0][1], y_labels, 300.0)
    axes[0][1].set(title="Y bias (X = 0), 1-300 Hz")
    style_legend(axes[0][1], loc="upper right", fontsize=6.0, ncol=1, framealpha=0.92)
    _draw(axes[1][0], x_labels, 1000.0)
    axes[1][0].set(title="X bias (Y = 0), 1-1000 Hz")
    _draw(axes[1][1], y_labels, 1000.0)
    axes[1][1].set(title="Y bias (X = 0), 1-1000 Hz")
    fig.suptitle("XY static-bias noise spectra (Welch 0.5 s, 16 averages, median across 4 frames): "
                 "X conditions together (blue) and Y conditions together (orange); gray = baseline (0,0)",
                 fontsize=8.2)
    fig.savefig(results_dir / "xy_bias_psd_split.png", dpi=240)


def _write_phasor_figure(rows: dict[str, dict[str, Any]], results_dir: Path) -> None:
    """中位信号相量（Demod 4 X/Y）随偏置的轨迹，用来核对“信号”到底变的是幅度还是相位。"""
    import matplotlib.pyplot as plt

    x_labels, y_labels = _split_spectra_data(rows)
    fig, axis = new_figure(figsize=(6.0, 5.2))
    marker_groups = ([(label, "x", COLOR_OPTIMAL) for label in x_labels]
                     + [(label, "y", COLOR_ORANGE) for label in y_labels]
                     + ([(label, "corner", COLOR_PURPLE) for label in rows if rows[label]["group"] == "corners"]))
    for label, group, color in marker_groups:
        row = rows[label]
        sx, sy = float(row["signal_x_mv"]), float(row["signal_y_mv"])
        axis.plot([0.0, sx], [0.0, sy], "-", color=color, lw=0.8, alpha=0.6)
        axis.plot([sx], [sy], "o" if group == "x" else "s", color=color, ms=5.0)
        axis.annotate(label, (sx, sy), fontsize=5.6, xytext=(3, 2), textcoords="offset points")
    if "baseline" in rows:
        base = rows["baseline"]
        axis.plot([0.0, float(base["signal_x_mv"])], [0.0, float(base["signal_y_mv"])],
                  "-", color="#333333", lw=1.4)
        axis.plot([float(base["signal_x_mv"])], [float(base["signal_y_mv"])], "o", color="#333333", ms=6)
    axis.axhline(0.0, color="#999999", lw=0.7)
    axis.axvline(0.0, color="#999999", lw=0.7)
    axis.grid(alpha=0.22)
    axis.set(xlabel="Demod 4 X median phasor (mV)", ylabel="Demod 4 Y median phasor (mV)",
             title="Median signal phasor vs static XY bias (circle = X sweep, square = Y sweep, diamond = corner)")
    axis.set_aspect("equal", adjustable="datalim")
    fig.savefig(results_dir / "xy_bias_phasor.png", dpi=240)


def _write_study_readme(study_dir: Path, summary: dict[str, Any], *, csv_path: Path, summary_path: Path) -> None:
    rows = summary["rows"]
    order = [label for label in (run_format.read_config(study_dir / "study_config.yaml") or {})
             .get("xy_bias_scan", {}).get("order", []) if label in rows]
    lines = [
        f"# {study_dir.name}: XY 静态偏置扫描（全开工作点 10–100 Hz 噪声）",
        "",
        "- 脚本：`scripts/rf_phase_sensitivity/20261130_xy_bias_noise_scan/scan.py`",
        f"- 工作点：全开态（Pump ON + Y 射频 ON + Z 脉冲控制 ON），"
        f"`K0 = {summary['calibration']['k0_v_per_rad']}` V/rad，"
        f"`phi = {summary['calibration']['refined_carrier_center_deg']}`°",
        f"- 分段：每条件 `{summary['segments_per_condition']}` 段 × "
        f"`{summary['segment_duration_s']}` s，段间恢复温控 `{summary['temp_switch_on_lag_s']}` s",
        "- 口径：信号与投影方向取中位信号（先消 5 kHz 解调镜像再取中位）；PSD 逐帧取中位；"
        "AM = 沿信号投影、PM = 垂直方向；10–100 Hz RMS 已剔除 50/100 Hz 工频 bin。",
        "",
        "| 条件 | X (mV) | Y (mV) | 中位信号 (mV) | 相位 (°) | AM 10–100 Hz RMS (mV) | AM 占比 (%) | PM 10–100 Hz RMS (mV) | 50 Hz AM (mV) |",
        "| --- | --- | --- | --- | --- | --- | --- | --- | --- |",
    ]
    for label in order:
        row = rows[label]
        am = row["am"]["10_100_hz"]
        pm = row["pm"]["10_100_hz"]
        frac = am.get("fraction_of_signal")
        lines.append(
            f"| `{label}` | {row['x_bias_mv']:+g} | {row['y_bias_mv']:+g} | {row['signal_mv']:.4g} | "
            f"{row['phasor_angle_deg']:.2f} | {_fmt(am.get('rms_excl_mains_mv'))} | "
            f"{(frac * 100.0):.3f} | {_fmt(pm.get('rms_excl_mains_mv'))} | {_fmt(row.get('mains_50hz_am_mv'))} |"
            if frac is not None else
            f"| `{label}` | {row['x_bias_mv']:+g} | {row['y_bias_mv']:+g} | {row['signal_mv']:.4g} | "
            f"{row['phasor_angle_deg']:.2f} | {_fmt(am.get('rms_excl_mains_mv'))} | N/A | "
            f"{_fmt(pm.get('rms_excl_mains_mv'))} | {_fmt(row.get('mains_50hz_am_mv'))} |"
        )
    lines.extend((
        "",
        "- 产物：",
        "  - 各条件解调 Y PSD（逐帧中位，六态样式）：`results/xy_bias_psd.png`",
        "  - 噪声 vs 偏置：`results/xy_bias_noise.png`",
        "  - 投影谱：`results/xy_bias_spectra.png`",
        "  - A03/A04 对齐图：`results/a03_phase_response.png`、`results/a04_local_calibration.png`",
        "  - Y PSD 表（1–1000 Hz，median 与 mean 两套列）：`results/xy_bias_psd.csv`",
        f"  - 数据：`{csv_path.relative_to(study_dir).as_posix()}`、"
        f"`{summary_path.relative_to(study_dir).as_posix()}`",
    ))
    (study_dir / "README.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
