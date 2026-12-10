"""px_bias_map_scope 的阶段子模块：漂移/交错分析及其时间网格图。"""
from __future__ import annotations
import csv
import json
from pathlib import Path
from typing import Any
import numpy as np
from lab_workflows.plotting import new_figure, plot_style_context, style_legend
from _px_bias_map_scope_common import TRIGGER_CHANNEL
from _px_bias_map_scope_analysis_io import _fit_decay, _point_metrics


def analyze_drift(study_dir: Path, config: dict[str, Any], scope_cfg: dict[str, Any]) -> dict[str, Any]:
    drift = config.get("drift_control") or {}
    period = float(scope_cfg.get("pulse_period_s") or 200e-6)
    records = [p for p in (config.get("points") or []) if p.get("done")]
    if not records:
        raise ValueError(f"{study_dir} 下没有可用的漂移点")
    times, sync, mean, resid, folds = [], [], [], [], {}
    mon_sync, mon_means, mon_folds = [], [], {}
    for rec in records:
        metrics = _point_metrics(study_dir, rec["label"], period)
        if metrics is None:
            continue
        times.append(float(rec.get("elapsed_s", len(times) * 60.0)))
        sync.append(metrics["sync_p2p_v"] * 1e3)
        mean.append(metrics["mean_v"] * 1e3)
        resid.append(metrics["residual_std_v"] * 1e3)
        folds[rec["label"]] = (metrics["folded"], times[-1])
        if metrics.get("monitor"):
            mon_sync.append(metrics["monitor"]["sync_p2p_v"] * 1e3)
            mon_means.append(metrics["monitor"]["mean_v"] * 1e3)
            mon_folds[rec["label"]] = (metrics["monitor"]["folded"], times[-1])
    t_arr = np.asarray(times)
    sync_arr = np.asarray(sync)
    fit = _fit_decay(t_arr, sync_arr)
    mon_arr = np.asarray(mon_sync) if len(mon_sync) == len(t_arr) else None
    mon_mean_arr = np.asarray(mon_means) if len(mon_means) == len(t_arr) else None
    mon_fit = _fit_decay(t_arr, mon_arr) if mon_arr is not None and mon_arr.size > 3 else None
    results = study_dir / "results"
    results.mkdir(parents=True, exist_ok=True)
    summary = dict(
        study_dir=str(study_dir), mode="drift_control", x_v=drift.get("x_v"), y_v=drift.get("y_v"),
        points=len(t_arr), duration_min=float(t_arr[-1] / 60.0),
        sync_p2p_first_mv=float(sync_arr[0]), sync_p2p_last_mv=float(sync_arr[-1]),
        sync_p2p_min_mv=float(np.min(sync_arr)), sync_p2p_max_mv=float(np.max(sync_arr)),
        decay_tau_min=fit["tau_min"], decay_amplitude_mv=fit["amplitude"],
        decay_offset_mv=fit["offset"], decay_r2=fit["r2"],
        monitor_channel=int((scope_cfg.get("monitor") or {}).get("channel") or 0),
        monitor_p2p_first_mv=float(mon_arr[0]) if mon_arr is not None else None,
        monitor_p2p_last_mv=float(mon_arr[-1]) if mon_arr is not None else None,
        monitor_decay_tau_min=mon_fit["tau_min"] if mon_fit else None,
        monitor_decay_r2=mon_fit["r2"] if mon_fit else None,
    )
    (results / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    with (results / "px_drift_stats.csv").open("w", encoding="utf-8", newline="") as fh:
        writer = csv.writer(fh)
        writer.writerow(["label", "elapsed_min", "mean_mv", "sync_p2p_mv", "residual_std_mv", "fit_mv"])
        for idx, rec in enumerate(records):
            if idx >= len(t_arr):
                break
            writer.writerow([rec["label"], f"{t_arr[idx]/60:.3f}", f"{mean[idx]:.4f}",
                             f"{sync_arr[idx]:.4f}", f"{resid[idx]:.4f}", f"{fit['predicted'][idx]:.4f}"])

    with plot_style_context("paper"):
        ncols = 4 if mon_arr is not None else 3
        fig, axes = new_figure(figsize=(12.4 if ncols == 4 else 9.6, 3.2), nrows=1, ncols=ncols,
                               constrained_layout=True)
        ax_t, ax_s, ax_f = axes[0], axes[1], axes[-1]
        if ncols == 4:
            ax_m = axes[2]
            ax_m.plot(t_arr / 60.0, mon_arr, "o-", color="#117a65", ms=3.0, lw=1.0,
                      label=f"CH{int((scope_cfg.get('monitor') or {}).get('channel') or 2)} sync p2p")
            if mon_fit is not None:
                ax_m.plot(t_arr / 60.0, mon_fit["predicted"], "-", color="#d55e00", lw=1.2,
                          label=f"fit τ = {mon_fit['tau_min']:.1f} min (R²={mon_fit['r2']:.3f})")
            ax_m.plot(t_arr / 60.0, mon_mean_arr, "s--", color="#999999", ms=2.6, lw=0.8, label="mean")
            ax_m.set(xlabel="Elapsed time (min)", ylabel="mV", title="Monitor channel (coil current)")
            ax_m.grid(alpha=0.2)
            style_legend(ax_m, loc="upper right", fontsize=6.0, framealpha=0.9)
        ax_t.plot(t_arr / 60.0, sync_arr, "o-", color="#2a6f97", ms=3.2, lw=1.0, label="5 kHz-sync p2p")
        ax_t.plot(t_arr / 60.0, fit["predicted"], "-", color="#d55e00", lw=1.2,
                  label=f"fit τ = {fit['tau_min']:.1f} min (R²={fit['r2']:.3f})")
        ax_t.set(xlabel="Elapsed time (min)", ylabel="Px sync p2p (mV)",
                 title=f"Drift control X={drift.get('x_v', 0):+.3f} V, Y={drift.get('y_v', 0):+.3f} V")
        ax_t.grid(alpha=0.2)
        style_legend(ax_t, loc="upper right", fontsize=6.4, framealpha=0.9)
        ax_s.plot(t_arr / 60.0, mean, "s-", color="#1f77b4", ms=3.0, lw=0.9, label="Px mean")
        ax_s.plot(t_arr / 60.0, resid, "^-", color="#666666", ms=3.0, lw=0.9, label="residual std")
        ax_s.set(xlabel="Elapsed time (min)", ylabel="mV", title="DC mean and residual")
        ax_s.grid(alpha=0.2)
        style_legend(ax_s, loc="upper right", fontsize=6.4, framealpha=0.9)
        picks = sorted(folds.items(), key=lambda kv: kv[1][1])
        chosen = [picks[0], picks[len(picks) // 2], picks[-1]] if len(picks) >= 3 else picks
        for label, (folded, t_s) in chosen:
            offsets = np.linspace(0.0, period, folded.size, endpoint=False)
            ax_f.plot(offsets * 1e6, folded * 1e3, lw=1.1, label=f"{label} @ {t_s/60:.0f} min")
        ax_f.set(xlabel=f"Time since CH{TRIGGER_CHANNEL} edge (us)", ylabel="Px folded mean (mV)",
                 title="Fold shape at start / middle / end")
        ax_f.grid(alpha=0.2)
        style_legend(ax_f, loc="upper right", fontsize=6.0, framealpha=0.9)
        fig.savefig(results / "px_drift.png", dpi=240)

    readme = [
        f"# {study_dir.name}: Px 脉冲响应漂移对照（固定偏置）",
        "",
        "- 脚本：`scripts/rf_phase_sensitivity/px_bias_map_scope.py --drift-control`",
        f"- 固定偏置：X = {drift.get('x_v'):+.4f} V，Y = {drift.get('y_v'):+.4f} V；脉冲开、泵浦 ON、RF OFF",
        f"- 点数 {len(t_arr)}，总时长 {t_arr[-1]/60:.1f} min",
        f"- 5 kHz 同步 p2p：首点 {sync_arr[0]:.1f} mV → 末点 {sync_arr[-1]:.1f} mV，"
        f"最小 {np.min(sync_arr):.1f} mV、最大 {np.max(sync_arr):.1f} mV",
        f"- 单指数拟合：τ = {fit['tau_min']:.1f} min，幅度 {fit['amplitude']:.1f} mV，"
        f"偏置 {fit['offset']:.1f} mV，R² = {fit['r2']:.3f}",
        *([f"- 监视通道 CH{summary['monitor_channel']} 同步 p2p：首点 {mon_arr[0]:.1f} mV → 末点 {mon_arr[-1]:.1f} mV，"
           f"τ = {mon_fit['tau_min']:.1f} min（R² = {mon_fit['r2']:.3f}）"] if mon_fit else []),
        "",
        "产物：`results/px_drift.png`、`results/px_drift_stats.csv`、`results/summary.json`",
    ]
    (study_dir / "README.md").write_text("\n".join(readme) + "\n", encoding="utf-8")
    return summary



def _plot_bias_time_grid(results: Path, x_values: list[float], y_values: list[float],
                         cells: dict[tuple[int, int], dict[str, Any]], period_s: float) -> Path:
    """5x5 时域网格：每格是该偏置点的折叠波形（逐帧细线 + 平均粗线）。"""
    nx, ny = len(x_values), len(y_values)
    fig, axes = new_figure(figsize=(1.95 * nx, 1.45 * ny), nrows=ny, ncols=nx,
                           sharex=True, sharey=True, constrained_layout=True)
    axes = np.atleast_2d(axes)
    sample = next(iter(cells.values()), None)
    if sample is None:
        return results / "px_bias_time_grid.png"
    n = int(np.asarray(sample["metrics"]["folded"]).size)
    u_us = np.linspace(0.0, period_s, n, endpoint=False) * 1e6
    for (ix, iy), item in cells.items():
        ax = axes[ny - 1 - iy, ix]
        m = item["metrics"]
        folds = np.asarray(m.get("folds", []), dtype=float)
        if folds.size:
            for row in folds:
                ax.plot(u_us, row * 1e3, color="#9AA0A6", lw=0.35, alpha=0.55)
            ax.fill_between(u_us, np.percentile(folds, 10, axis=0) * 1e3,
                            np.percentile(folds, 90, axis=0) * 1e3, color="#4C78A8", alpha=0.16, lw=0)
        ax.plot(u_us, np.asarray(m["folded"]) * 1e3, color="#1F4E79", lw=1.2)
        ratio = item.get("ratio")
        label = f"p2p {m['sync_p2p_v']*1e3:.0f} mV"
        if m.get("plateau_diff_abs_v"):
            label += f"\nplateau {m['plateau_diff_abs_v']*1e3:.0f} mV"
        if ratio:
            label += f"\nratio {ratio:.2f}"
        ax.text(0.04, 0.06, label,
                transform=ax.transAxes, fontsize=5.2, va="bottom", ha="left",
                bbox=dict(boxstyle="round,pad=0.18", fc="white", ec="#CCCCCC", lw=0.3, alpha=0.85))
        ax.set_title(f"X={x_values[ix]*1e3:+.0f}, Y={y_values[iy]*1e3:+.0f} mV", fontsize=6.2, pad=2)
        ax.tick_params(labelsize=5, length=2)
        ax.grid(alpha=0.18, lw=0.3)
        if ix == 0:
            ax.set_ylabel("Px (mV)", fontsize=6)
        if iy == 0:
            ax.set_xlabel("t since CH3 edge (us)", fontsize=6)
    fig.suptitle("Folded Px waveform per X/Y bias point (thin: frames, band: 10-90%, bold: mean)",
                 fontsize=8.4)
    path = results / "px_bias_time_grid.png"
    fig.savefig(path, dpi=220)
    return path


def analyze_interleave(study_dir: Path, config: dict[str, Any], scope_cfg: dict[str, Any]) -> dict[str, Any]:
    """交错参考点：用参考点拟合连续打脉冲的时间衰减，再把每个偏置点除以同一时刻的参考值。"""
    inter = config.get("interleave") or {}
    period = float(scope_cfg.get("pulse_period_s") or 200e-6)
    grid = config.get("grid") or {}
    x_values = [float(v) for v in grid.get("x_values") or []]
    y_values = [float(v) for v in grid.get("y_values") or []]
    records = [p for p in (config.get("points") or []) if p.get("done")]
    refs, bias = [], []
    for rec in records:
        metrics = _point_metrics(study_dir, rec["label"], period)
        if metrics is None:
            continue
        item = dict(rec=rec, metrics=metrics, t_s=float(rec.get("elapsed_s", 0.0)))
        (refs if str(rec.get("kind") or "") == "ref" or str(rec["label"]).startswith("ref") else bias).append(item)
    if len(refs) < 3:
        raise ValueError(f"{study_dir} 的参考点不足 3 个，无法拟合时间背景")
    if not bias:
        raise ValueError(f"{study_dir} 没有偏置点")

    t_ref = np.asarray([r["t_s"] for r in refs])
    def _metric(item: dict[str, Any]) -> float:
        m = item["metrics"]
        value = m.get("plateau_diff_abs_v")
        return float((value if value is not None else m["sync_p2p_v"]) * 1e3)

    y_ref = np.asarray([_metric(r) for r in refs])
    order = np.argsort(t_ref)
    fit = _fit_decay(t_ref[order], y_ref[order])

    def model(t_s: np.ndarray | float) -> np.ndarray:
        return fit["offset"] + fit["amplitude"] * np.exp(-(np.asarray(t_s, dtype=float)) / (fit["tau_min"] * 60.0))

    nx, ny = len(x_values), len(y_values)
    raw = np.full((ny, nx), np.nan)
    ratio = np.full((ny, nx), np.nan)
    resid = np.full((ny, nx), np.nan)
    detail = []
    for item in bias:
        rec = item["rec"]
        ix = int(np.argmin(np.abs(np.asarray(x_values) - float(rec["x_v"]))))
        iy = int(np.argmin(np.abs(np.asarray(y_values) - float(rec["y_v"]))))
        metric_mv = _metric(item)
        p2p_mv = item["metrics"]["sync_p2p_v"] * 1e3
        ref_now = float(model(item["t_s"]))
        raw[iy, ix] = metric_mv
        ratio[iy, ix] = metric_mv / ref_now if ref_now > 0 else np.nan
        resid[iy, ix] = item["metrics"]["residual_std_v"] * 1e3
        detail.append(dict(x_v=float(rec["x_v"]), y_v=float(rec["y_v"]), t_min=item["t_s"] / 60.0,
                           plateau_diff_mv=metric_mv, p2p_mv=p2p_mv, ref_mv=ref_now,
                           ratio=float(ratio[iy, ix]), residual_mv=float(resid[iy, ix]),
                           metrics=item["metrics"]))

    finite = np.isfinite(ratio)
    if not finite.any():
        raise ValueError(f"{study_dir} 没有可用的归一化比值")
    iy_min, ix_min = np.unravel_index(np.nanargmin(np.where(finite, ratio, np.inf)), ratio.shape)
    iy_max, ix_max = np.unravel_index(np.nanargmax(np.where(finite, ratio, -np.inf)), ratio.shape)
    results = study_dir / "results"
    results.mkdir(parents=True, exist_ok=True)
    summary = dict(
        study_dir=str(study_dir), mode="interleave", ref_every=int(inter.get("ref_every") or 2),
        ref_points=len(refs), bias_points=len(bias),
        duration_min=float(max(r["t_s"] for r in refs + bias) / 60.0),
        decay_tau_min=fit["tau_min"], decay_amplitude_mv=fit["amplitude"],
        decay_offset_mv=fit["offset"], decay_r2=fit["r2"],
        ratio_min=float(ratio[iy_min, ix_min]), ratio_min_x_v=float(x_values[ix_min]),
        ratio_min_y_v=float(y_values[iy_min]),
        ratio_max=float(ratio[iy_max, ix_max]), ratio_max_x_v=float(x_values[ix_max]),
        ratio_max_y_v=float(y_values[iy_max]), metric="plateau_diff_abs_v",
        x_values=x_values, y_values=y_values,
    )
    (results / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    with (results / "px_interleave_stats.csv").open("w", encoding="utf-8", newline="") as fh:
        writer = csv.writer(fh)
        writer.writerow(["x_v", "y_v", "elapsed_min", "plateau_diff_mv", "sync_p2p_mv",
                         "ref_model_mv", "ratio", "residual_std_mv"])
        for row in detail:
            writer.writerow([f"{row['x_v']:+.4f}", f"{row['y_v']:+.4f}", f"{row['t_min']:.3f}",
                             f"{row['plateau_diff_mv']:.5e}", f"{row['p2p_mv']:.5e}",
                             f"{row['ref_mv']:.5e}", f"{row['ratio']:.5e}",
                             f"{row['residual_mv']:.5e}"])

    with plot_style_context("paper"):
        fig, (ax_t, ax_m) = new_figure(figsize=(9.2, 3.2), nrows=1, ncols=2, constrained_layout=True)
        ax_t.plot(t_ref[order] / 60.0, y_ref[order], "o", color="#d55e00", ms=3.4, label="reference (0,0)")
        grid_t = np.linspace(0.0, float(max(r["t_s"] for r in refs + bias)), 200)
        ax_t.plot(grid_t / 60.0, model(grid_t), "-", color="#d55e00", lw=1.2,
                  label=f"decay fit τ = {fit['tau_min']:.1f} min (R²={fit['r2']:.3f})")
        ax_t.plot([i["t_s"] / 60.0 for i in bias], [_metric(i) for i in bias],
                  "o", color="#2a6f97", ms=2.6, label="bias points")
        ax_t.set(xlabel="Elapsed time (min)", ylabel="Plateau difference (mV)",
                 title="Time background from interleaved references")
        ax_t.grid(alpha=0.2)
        style_legend(ax_t, loc="upper right", fontsize=6.2, framealpha=0.9)

        extent = [x_values[0] * 1e3, x_values[-1] * 1e3, y_values[0] * 1e3, y_values[-1] * 1e3]
        im = ax_m.imshow(ratio, origin="lower", aspect="auto", extent=extent, cmap="viridis")
        cs = ax_m.contour(np.asarray(x_values) * 1e3, np.asarray(y_values) * 1e3, ratio, levels=6,
                          colors="#ffffff", linewidths=0.4, alpha=0.75)
        ax_m.clabel(cs, fontsize=5, fmt="%.2f")
        ax_m.plot(x_values[ix_min] * 1e3, y_values[iy_min] * 1e3, marker="o", ms=8, mfc="none",
                  mec="#ffffff", mew=1.4)
        ax_m.set(xlabel="X bias (mV)", ylabel="Y bias (mV)",
                 title=f"Normalized pulse response (min {ratio[iy_min, ix_min]:.2f} at "
                       f"X={x_values[ix_min]*1e3:+.0f}, Y={y_values[iy_min]*1e3:+.0f} mV)")
        fig.colorbar(im, ax=ax_m, label="plateau diff / reference", fraction=0.046, pad=0.03)
        fig.suptitle(f"{study_dir.name}: Px plateau difference vs X/Y bias, decay-corrected", fontsize=8.6)
        fig.savefig(results / "px_interleave.png", dpi=240)

        cells = {}
        for row in detail:
            ix = int(np.argmin(np.abs(np.asarray(x_values) - row["x_v"])))
            iy = int(np.argmin(np.abs(np.asarray(y_values) - row["y_v"])))
            cells[(ix, iy)] = row
        _plot_bias_time_grid(results, x_values, y_values, cells, period)

    readme = [
        f"# {study_dir.name}: Px 脉冲响应对 X/Y 偏置的依赖（交错参考点、扣除时间衰减）",
        "",
        "- 脚本：`scripts/rf_phase_sensitivity/px_bias_map_scope.py --interleave`",
        f"- 网格：X {x_values[0]*1e3:+.0f} … {x_values[-1]*1e3:+.0f} mV、Y {y_values[0]*1e3:+.0f} … "
        f"{y_values[-1]*1e3:+.0f} mV，每 {summary['ref_every']} 点插一次参考点 (0,0)",
        f"- 参考点 {len(refs)} 个、偏置点 {len(bias)} 个，总时长 {summary['duration_min']:.1f} min",
        f"- 时间背景拟合：τ = {fit['tau_min']:.1f} min（幅度 {fit['amplitude']:.1f} mV、平台 "
        f"{fit['offset']:.1f} mV、R² = {fit['r2']:.3f}）",
        f"- 归一化后的脉冲响应：最小 {summary['ratio_min']:.2f}（X={summary['ratio_min_x_v']*1e3:+.0f}、"
        f"Y={summary['ratio_min_y_v']*1e3:+.0f} mV），最大 {summary['ratio_max']:.2f}"
        f"（X={summary['ratio_max_x_v']*1e3:+.0f}、Y={summary['ratio_max_y_v']*1e3:+.0f} mV）",
        "",
        "产物：`results/px_interleave.png`、`results/px_interleave_stats.csv`、`results/summary.json`",
    ]
    (study_dir / "README.md").write_text("\n".join(readme) + "\n", encoding="utf-8")
    return summary
