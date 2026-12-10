"""px_bias_map_scope 的阶段子模块：离线分析主流程 analyze_study。"""
from __future__ import annotations
import csv
import json
from pathlib import Path
from typing import Any
import numpy as np
from lab_workflows.plotting import new_figure, plot_style_context, style_legend
from _px_bias_map_scope_common import TRIGGER_CHANNEL
from _px_bias_map_scope_analysis_io import _point_metrics, _read_config
from _px_bias_map_scope_drift import analyze_drift, analyze_interleave


def analyze_study(study_dir: Path) -> dict[str, Any]:
    study_dir = Path(study_dir).resolve()
    config = _read_config(study_dir)
    scope_cfg = config.get("scope") or {}
    if (config.get("drift_control") or {}).get("enabled"):
        return analyze_drift(study_dir, config, scope_cfg)
    if (config.get("interleave") or {}).get("enabled"):
        return analyze_interleave(study_dir, config, scope_cfg)
    grid = config.get("grid") or {}
    x_values = [float(v) for v in grid.get("x_values") or []]
    y_values = [float(v) for v in grid.get("y_values") or []]
    period = float(scope_cfg.get("pulse_period_s") or 200e-6)
    if not x_values or not y_values:
        raise ValueError(f"{study_dir} 配置缺少 X/Y 网格")
    points: dict[tuple[int, int], dict[str, Any]] = {}
    for ix in range(len(x_values)):
        for iy in range(len(y_values)):
            label = f"x{ix:02d}_y{iy:02d}"
            metrics = _point_metrics(study_dir, label, period)
            if metrics is not None:
                points[(ix, iy)] = metrics
    if not points:
        raise ValueError(f"{study_dir} 下没有可用的偏置点数据")

    nx, ny = len(x_values), len(y_values)
    sync = np.full((ny, nx), np.nan)
    mean = np.full((ny, nx), np.nan)
    resid = np.full((ny, nx), np.nan)
    for (ix, iy), item in points.items():
        sync[iy, ix] = item["sync_p2p_v"] * 1e3
        mean[iy, ix] = item["mean_v"] * 1e3
        resid[iy, ix] = item["residual_std_v"] * 1e3

    results = study_dir / "results"
    results.mkdir(parents=True, exist_ok=True)
    summary = dict(
        study_dir=str(study_dir), period_s=period, x_values=x_values, y_values=y_values,
        sync_p2p_min_v=float(np.nanmin(sync)) * 1e-3, sync_p2p_max_v=float(np.nanmax(sync)) * 1e-3,
        residual_std_min_v=float(np.nanmin(resid)) * 1e-3, residual_std_max_v=float(np.nanmax(resid)) * 1e-3,
        points=len(points),
    )
    (results / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    csv_path = results / "px_bias_stats.csv"
    with csv_path.open("w", encoding="utf-8", newline="") as fh:
        writer = csv.writer(fh)
        writer.writerow(["x_v", "y_v", "frames", "mean_mv", "std_mv", "sync_p2p_mv", "residual_std_mv"])
        for iy, y_v in enumerate(y_values):
            for ix, x_v in enumerate(x_values):
                item = points.get((ix, iy))
                if item is None:
                    continue
                writer.writerow([f"{x_v:+.4f}", f"{y_v:+.4f}", item["frames"],
                                 f"{item['mean_v']*1e3:.5e}", f"{item['std_v']*1e3:.5e}",
                                 f"{item['sync_p2p_v']*1e3:.5e}", f"{item['residual_std_v']*1e3:.5e}"])

    with plot_style_context("paper"):
        fig, axes = new_figure(figsize=(9.0, 3.0), nrows=1, ncols=3, constrained_layout=True)
        extent = [float(x_values[0]) * 1e3, float(x_values[-1]) * 1e3, float(y_values[0]) * 1e3, float(y_values[-1]) * 1e3]
        for ax, data, title, unit in ((axes[0], sync, "5 kHz-synchronous p2p", "mV"),
                                      (axes[1], mean, "Px mean", "mV"),
                                      (axes[2], resid, "Residual std (sync removed)", "mV")):
            im = ax.imshow(data, origin="lower", aspect="auto", extent=extent, cmap="viridis")
            cs = ax.contour(np.asarray(x_values) * 1e3, np.asarray(y_values) * 1e3, data, levels=6,
                            colors="#ffffff", linewidths=0.4, alpha=0.7)
            ax.clabel(cs, fontsize=5, fmt="%.1f")
            ax.set(xlabel="X bias (mV)", ylabel="Y bias (mV)", title=title)
            fig.colorbar(im, ax=ax, label=unit, fraction=0.046, pad=0.03)
        fig.suptitle(f"{study_dir.name}: Px vs X/Y bias, Z pulse ON, RF OFF, "
                     f"{scope_cfg.get('window_s', 0) * 1e3:.0f} ms window", fontsize=8.6)
        fig.savefig(results / "px_bias_map.png", dpi=240)

        # 沿 X=0 与 Y=0 的折叠波形切片
        ix0 = int(np.argmin(np.abs(np.asarray(x_values))))
        iy0 = int(np.argmin(np.abs(np.asarray(y_values))))
        fig, (ax_x, ax_y) = new_figure(figsize=(8.4, 3.4), nrows=1, ncols=2, constrained_layout=True)
        from matplotlib import colormaps as _colormaps
        colours = _colormaps["viridis"](np.linspace(0.1, 0.9, max(nx, ny)))
        for ix, x_v in enumerate(x_values):
            item = points.get((ix, iy0))
            if item is None:
                continue
            offsets = np.linspace(0.0, period, item["folded"].size, endpoint=False)
            ax_x.plot(offsets * 1e6, item["folded"] * 1e3, color=colours[ix], lw=0.9,
                      label=f"X={x_v*1e3:+.0f} mV")
        for iy, y_v in enumerate(y_values):
            item = points.get((ix0, iy))
            if item is None:
                continue
            offsets = np.linspace(0.0, period, item["folded"].size, endpoint=False)
            ax_y.plot(offsets * 1e6, item["folded"] * 1e3, color=colours[iy], lw=0.9,
                      label=f"Y={y_v*1e3:+.0f} mV")
        for ax, title in ((ax_x, f"Fold along X (Y={y_values[iy0]*1e3:+.0f} mV)"),
                          (ax_y, f"Fold along Y (X={x_values[ix0]*1e3:+.0f} mV)")):
            ax.set(xlabel=f"Time since CH{TRIGGER_CHANNEL} edge (us)", ylabel="Px folded mean (mV)", title=title)
            ax.grid(alpha=0.2)
            style_legend(ax, loc="upper right", fontsize=5.2, ncol=2, framealpha=0.85)
        fig.suptitle(f"{study_dir.name}: pulse-synchronous Px shape vs bias", fontsize=8.6)
        fig.savefig(results / "px_bias_folded_slices.png", dpi=240)

        # 四角与中心的折叠波形对比
        picks = [(0, 0), (0, ny - 1), (nx - 1, 0), (nx - 1, ny - 1), (ix0, iy0)]
        fig, ax = new_figure(figsize=(7.0, 3.0), constrained_layout=True)
        for ix, iy in picks:
            item = points.get((ix, iy))
            if item is None:
                continue
            offsets = np.linspace(0.0, period, item["folded"].size, endpoint=False)
            ax.plot(offsets * 1e6, item["folded"] * 1e3, lw=1.2,
                    label=f"X={x_values[ix]*1e3:+.0f}, Y={y_values[iy]*1e3:+.0f} mV")
        ax.set(xlabel=f"Time since CH{TRIGGER_CHANNEL} edge (us)", ylabel="Px folded mean (mV)",
               title="Corner/centre pulse-synchronous shapes")
        ax.grid(alpha=0.2)
        style_legend(ax, loc="upper right", fontsize=6.2, framealpha=0.9)
        fig.savefig(results / "px_bias_shapes.png", dpi=240)

    readme = [
        f"# {study_dir.name}: Px 随 X/Y 静态偏置的变化（脉冲开、RF 关）",
        "",
        "- 脚本：`scripts/rf_phase_sensitivity/px_bias_map_scope.py`",
        f"- 网格：X {x_values[0]*1e3:+.0f} … {x_values[-1]*1e3:+.0f} mV × Y {y_values[0]*1e3:+.0f} … "
        f"{y_values[-1]*1e3:+.0f} mV，{nx}×{ny} = {len(points)} 点，步长 "
        f"{(x_values[1]-x_values[0])*1e3:g} / {(y_values[1]-y_values[0])*1e3:g} mV",
        f"- 采集：{float(scope_cfg.get('window_s') or 0)*1e3:g} ms 窗、"
        f"{float(scope_cfg.get('rate_sa_s') or 0)/1e6:g} MS/s、每点 {scope_cfg.get('frames')} 帧；",
        f"- 状态：脉冲控制场 ON、泵浦 ON、RF OFF；GS200 保持脉冲工作点",
        f"- 5 kHz 同步 p2p 范围：{summary['sync_p2p_min_v']*1e3:.1f} … {summary['sync_p2p_max_v']*1e3:.1f} mV",
        f"- 去同步残差 std 范围：{summary['residual_std_min_v']*1e3:.1f} … {summary['residual_std_max_v']*1e3:.1f} mV",
        "",
        "产物：",
        "  - 二维图：`results/px_bias_map.png`",
        "  - 折叠切片：`results/px_bias_folded_slices.png`",
        "  - 形状对比：`results/px_bias_shapes.png`",
        "  - 统计表：`results/px_bias_stats.csv`",
        "  - 摘要：`results/summary.json`",
    ]
    (study_dir / "README.md").write_text("\n".join(readme) + "\n", encoding="utf-8")
    return summary
