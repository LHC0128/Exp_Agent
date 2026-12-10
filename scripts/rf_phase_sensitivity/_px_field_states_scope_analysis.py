"""px_field_states_scope 的阶段子模块：帧读取、折叠与跨状态对比分析。"""
from __future__ import annotations
import csv
import json
import math
from pathlib import Path
from typing import Any
import numpy as np
from lab_workflows.experiment_modules.rf_phase_sensitivity import run_format
from lab_workflows.plotting import COLOR_GRAY, new_figure, plot_style_context, style_legend
from _px_field_states_scope_common import BASELINE_ID, PX_CHANNEL, STATES, TRIGGER_CHANNEL


# ---------------------------------------------------------------- 离线分析


def _read_config(study_dir: Path) -> dict[str, Any]:
    path = study_dir / "study_config.yaml"
    if not path.is_file():
        raise FileNotFoundError(f"找不到研究配置：{path}")
    return run_format.read_config(path) or {}


def _state_frames(study_dir: Path, state_id: str) -> tuple[list[dict[str, Any]], float | None]:
    """按文件名顺序读回某状态的全部帧；采样率由首帧 preamble 换算。"""
    frames = []
    for path in sorted((study_dir / "raw").glob(f"{state_id}_frame*.npz")):
        with np.load(path, allow_pickle=False) as data:
            frames.append(dict(t_px=data["t_px"], v_px=data["v_px"],
                               t_trigger=data["t_trigger"], v_trigger=data["v_trigger"],
                               sampling_rate=float(data["sampling_rate"])))
    rate = frames[0]["sampling_rate"] if frames else None
    return frames, rate


def _rising_edges(t: np.ndarray, v: np.ndarray, count_hint: int | None = None) -> np.ndarray:
    """以中值为阈值的上升沿时刻（线性插值到阈值），与采样率无关。"""
    if t.size < 3:
        return np.empty(0)
    v_min = float(np.percentile(v, 1.0))
    v_max = float(np.percentile(v, 99.0))
    if not math.isfinite(v_min) or not math.isfinite(v_max) or v_max - v_min < 1e-3:
        return np.empty(0)
    threshold = 0.5 * (v_min + v_max)
    above = v >= threshold
    edges = np.flatnonzero(above[1:] & ~above[:-1]) + 1
    times = []
    for idx in edges:
        v0, v1 = float(v[idx - 1]), float(v[idx])
        span = v1 - v0
        frac = 0.5 if span == 0 else (threshold - v0) / span
        times.append(float(t[idx - 1] + frac * (t[idx] - t[idx - 1])))
    # 去掉抖动造成的过近重复沿。
    if not times:
        return np.empty(0)
    keep = [times[0]]
    min_gap = 0.2 * (t[1] - t[0]) if t.size > 1 else 0.0
    for value in times[1:]:
        if value - keep[-1] > max(min_gap, 0.0):
            keep.append(value)
    return np.asarray(keep, dtype=float)


def _folded(t: np.ndarray, v: np.ndarray, edges: np.ndarray, period_s: float, n_points: int = 400) -> np.ndarray:
    """按触发边沿折叠到 [0, period) 的平均波形；无沿时返回空数组。"""
    if edges.size == 0 or not (period_s > 0):
        return np.empty(0)
    offsets = np.linspace(0.0, period_s, n_points, endpoint=False)
    acc = np.zeros_like(offsets)
    count = 0
    for edge in edges:
        window = v[(t >= edge) & (t < edge + period_s)]
        window_t = t[(t >= edge) & (t < edge + period_s)]
        if window.size < 3:
            continue
        acc += np.interp(offsets + edge, window_t, window)
        count += 1
    return acc / count if count else np.empty(0)


def analyze_study(study_dir: Path, *, period_s: float | None = None) -> dict[str, Any]:
    study_dir = Path(study_dir).resolve()
    config = _read_config(study_dir)
    scope_cfg = config.get("scope") or {}
    period = float(period_s if period_s is not None else scope_cfg.get("pulse_period_s") or 200e-6)
    order = (config.get("px_states") or {}).get("order") or [s.state_id for s in STATES]
    specs = {s.state_id: s for s in STATES}

    summary: dict[str, Any] = dict(
        study_dir=str(study_dir),
        states={},
        period_s=period,
        px_channel=scope_cfg.get("px_channel", PX_CHANNEL),
        trigger_channel=scope_cfg.get("trigger_channel", TRIGGER_CHANNEL),
        window_s=scope_cfg.get("window_s"),
        rate_sa_s=scope_cfg.get("rate_sa_s"),
        trigger=scope_cfg.get("trigger"),
        baseline=BASELINE_ID,
    )
    folds: dict[str, dict[str, np.ndarray]] = {}
    frames_cache: dict[str, list[dict[str, Any]]] = {}
    for state_id in order:
        frames, rate = _state_frames(study_dir, state_id)
        frames_cache[state_id] = frames
        if not frames:
            continue
        v_all = np.concatenate([f["v_px"] for f in frames])
        t0 = frames[0]["t_px"] - frames[0]["t_px"][0]
        folded_list = []
        for frame in frames:
            edges = _rising_edges(frame["t_trigger"], frame["v_trigger"])
            folded = _folded(frame["t_trigger"], frame["v_px"], edges, period)
            if folded.size:
                folded_list.append(folded)
        folded_mean = np.mean(folded_list, axis=0) if folded_list else np.empty(0)
        folded_std = np.std(folded_list, axis=0, ddof=1) if len(folded_list) > 1 else np.empty(0)
        base_time = frames[0]["t_px"]
        rel_time = base_time - float(np.mean(base_time))
        mean_curve = np.mean([np.interp(rel_time, f["t_px"] - float(np.mean(f["t_px"])), f["v_px"])
                              for f in frames], axis=0)
        edges_first = _rising_edges(frames[0]["t_trigger"], frames[0]["v_trigger"])
        stats = dict(
            label_zh=specs[state_id].label_zh if state_id in specs else state_id,
            label_en=specs[state_id].label_en if state_id in specs else state_id,
            frames=len(frames),
            mean_v=float(np.mean(v_all)),
            std_v=float(np.std(v_all, ddof=1)) if v_all.size > 1 else 0.0,
            peak_to_peak_v=float(np.ptp(v_all)),
            per_frame_mean_v=[float(np.mean(f["v_px"])) for f in frames],
            per_frame_std_v=[float(np.std(f["v_px"], ddof=1)) for f in frames],
            clipped_fraction=float(np.mean(np.abs(v_all) >= 0.98 * 4.0 * float(
                ((config.get("scope") or {}).get("channels") or {}).get(PX_CHANNEL, {}).get("scale") or 1.0)
            )) if v_all.size else None,
            folded_points=int(folded_mean.size),
            folded_peak_to_peak_v=float(np.ptp(folded_mean)) if folded_mean.size else None,
            trigger_edges_per_frame=len(edges_first),
        )
        summary["states"][state_id] = stats
        folds[state_id] = dict(rel_time=rel_time, mean_curve=mean_curve,
                               offsets=np.linspace(0.0, period, folded_mean.size, endpoint=False) if folded_mean.size else np.empty(0),
                               folded_mean=folded_mean, folded_std=folded_std)

    if not summary["states"]:
        raise ValueError(f"{study_dir} 下没有可用的 Px 帧数据")

    base = summary["states"].get(BASELINE_ID)
    for state_id, item in summary["states"].items():
        item["delta_mean_vs_baseline_v"] = (item["mean_v"] - base["mean_v"]) if base else None
        item["ratio_std_vs_baseline"] = (item["std_v"] / base["std_v"]) if base and base["std_v"] else None

    results = study_dir / "results"
    results.mkdir(parents=True, exist_ok=True)
    summary_path = results / "summary.json"
    summary_path.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    csv_path = results / "px_states_stats.csv"
    with csv_path.open("w", encoding="utf-8", newline="") as fh:
        writer = csv.writer(fh)
        writer.writerow(["state", "label_en", "frames", "mean_v", "std_v", "peak_to_peak_v",
                         "delta_mean_vs_baseline_v", "ratio_std_vs_baseline", "folded_peak_to_peak_v",
                         "trigger_edges_per_frame"])
        for state_id, item in summary["states"].items():
            writer.writerow([
                state_id, item["label_en"], item["frames"], f"{item['mean_v']:.6e}", f"{item['std_v']:.6e}",
                f"{item['peak_to_peak_v']:.6e}",
                "" if item["delta_mean_vs_baseline_v"] is None else f"{item['delta_mean_vs_baseline_v']:.6e}",
                "" if item["ratio_std_vs_baseline"] is None else f"{item['ratio_std_vs_baseline']:.4g}",
                "" if item["folded_peak_to_peak_v"] is None else f"{item['folded_peak_to_peak_v']:.6e}",
                item["trigger_edges_per_frame"],
            ])

    pxsel = summary["px_channel"]
    trigsel = summary["trigger_channel"]
    with plot_style_context("paper"):
        # 图 1：五态 Px 时域（逐帧细线 + 均值粗线 + 触发上升沿）
        nrows = len(summary["states"])
        fig, axes = new_figure(figsize=(7.6, 1.35 * nrows + 1.0), nrows=nrows, ncols=1,
                               sharex=True, constrained_layout=True)
        axes = np.atleast_1d(axes)
        for ax, state_id in zip(axes, summary["states"]):
            item = summary["states"][state_id]
            frames = frames_cache.get(state_id, [])
            color = getattr(specs[state_id], "color", COLOR_GRAY) if state_id in specs else COLOR_GRAY
            for frame in frames:
                rel = frame["t_px"] - float(np.mean(frame["t_px"]))
                ax.plot(rel * 1e3, frame["v_px"] * 1e3, color="#999999", lw=0.5, alpha=0.45)
            if frames:
                # 只用第一帧的触发沿做时间参考，避免五帧叠加把图糊满。
                edges = _rising_edges(frames[0]["t_trigger"], frames[0]["v_trigger"])
                for edge in edges[:10]:
                    ax.axvline((edge - float(np.mean(frames[0]["t_px"]))) * 1e3,
                               color="#CCCCCC", lw=0.4, alpha=0.45, zorder=0)
            ax.plot(folds[state_id]["rel_time"] * 1e3, folds[state_id]["mean_curve"] * 1e3,
                    color=color, lw=1.3, label=f"{item['label_en']} | mean {item['mean_v']*1e3:.2f} mV, "
                                               f"std {item['std_v']*1e3:.3f} mV")
            ax.set_ylabel("Px (mV)")
            ax.grid(alpha=0.2)
            style_legend(ax, loc="upper right", fontsize=6.2, framealpha=0.9)
        axes[-1].set_xlabel("Time from frame centre (ms)")
        fig.suptitle(f"{study_dir.name}: Px (CH{pxsel}) time series, {nrows} Z-field/pump states, "
                     f"trigger CH{trigsel} | RF OFF, {summary['window_s']*1e3:.0f} ms window",
                     fontsize=8.6)
        fig.savefig(results / "px_states_time.png", dpi=240)

        # 图 2：折叠到脉冲周期的波形 + 均值/起伏统计
        fig, (ax_fold, ax_bar) = new_figure(figsize=(7.6, 3.2), nrows=1, ncols=2, constrained_layout=True)
        for state_id, item in summary["states"].items():
            fold = folds[state_id]
            if not fold["folded_mean"].size:
                continue
            color = getattr(specs[state_id], "color", COLOR_GRAY) if state_id in specs else COLOR_GRAY
            ls = getattr(specs[state_id], "linestyle", "-") if state_id in specs else "-"
            ax_fold.plot(fold["offsets"] * 1e6, fold["folded_mean"] * 1e3, color=color, ls=ls, lw=1.2,
                         label=item["label_en"])
            if fold["folded_std"].size:
                ax_fold.fill_between(fold["offsets"] * 1e6,
                                     (fold["folded_mean"] - fold["folded_std"]) * 1e3,
                                     (fold["folded_mean"] + fold["folded_std"]) * 1e3,
                                     color=color, alpha=0.12, lw=0)
        ax_fold.set(xlabel=f"Time since CH{trigsel} rising edge (us)",
                    ylabel="Px folded mean (mV)",
                    title=f"Px folded on trigger, period {period*1e6:.1f} us")
        ax_fold.grid(alpha=0.2)
        style_legend(ax_fold, loc="upper right", fontsize=6.2, framealpha=0.9)

        labels = [item["label_en"] for item in summary["states"].values()]
        means = [item["mean_v"] * 1e3 for item in summary["states"].values()]
        stds = [item["std_v"] * 1e3 for item in summary["states"].values()]
        xs = np.arange(len(labels))
        ax_bar.bar(xs - 0.19, means, width=0.36, color=[getattr(specs[sid], "color", COLOR_GRAY)
                                                        for sid in summary["states"]],
                   label="mean")
        ax_bar.bar(xs + 0.19, stds, width=0.36, color="#999999", label="std")
        ax_bar.set_xticks(xs)
        ax_bar.set_xticklabels([sid for sid in summary["states"]], rotation=25, ha="right", fontsize=6.5)
        ax_bar.set(ylabel="Px (mV)", title="Per-state mean and std")
        ax_bar.grid(alpha=0.2, axis="y")
        style_legend(ax_bar, loc="upper right", fontsize=6.5, framealpha=0.9)
        fig.savefig(results / "px_states_folded.png", dpi=240)

    readme = [
        f"# {study_dir.name}: Px 五态时域对照",
        "",
        "- 脚本：`scripts/rf_phase_sensitivity/px_field_states_scope.py`",
        f"- 示波器：{scope_cfg.get('device_id')}；CH{pxsel} = 平衡探测器 Px，CH{trigsel} = 控制场触发",
        f"- 窗口：{float(scope_cfg.get('window_s') or 0) * 1e3:g} ms（1 ms/div）、"
        f"{float(scope_cfg.get('rate_sa_s') or 0) / 1e6:g} MS/s、每态 {scope_cfg.get('frames')} 帧；RF 全程 OFF",
        f"- 触发：{scope_cfg.get('trigger')}",
        "- 温控：每态拍照前 `Temp_Switch` 0 V，拍完恢复 5 V 并等待",
        "",
        "| 状态 | 帧数 | 均值 (mV) | 标准差 (mV) | p2p (mV) | 相对基线均值 (mV) | std 比基线 |",
        "| --- | --- | --- | --- | --- | --- | --- |",
    ]
    for state_id, item in summary["states"].items():
        delta = item["delta_mean_vs_baseline_v"]
        ratio = item["ratio_std_vs_baseline"]
        readme.append(
            f"| `{state_id}` | {item['frames']} | {item['mean_v'] * 1e3:+.3f} | {item['std_v'] * 1e3:.3f} | "
            f"{item['peak_to_peak_v'] * 1e3:.2f} | {'' if delta is None else f'{delta * 1e3:+.3f}'} | "
            f"{'' if ratio is None else f'{ratio:.3f}'} |"
        )
    readme += ["", "产物：",
               "  - 时域图：`results/px_states_time.png`",
               "  - 折叠图与统计：`results/px_states_folded.png`",
               "  - 统计表：`results/px_states_stats.csv`",
               "  - 摘要：`results/summary.json`"]
    (study_dir / "README.md").write_text("\n".join(readme) + "\n", encoding="utf-8")
    return summary
