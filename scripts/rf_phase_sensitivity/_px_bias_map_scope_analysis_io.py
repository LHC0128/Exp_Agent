"""px_bias_map_scope 的阶段子模块：帧文件读取与逐点指标。"""
from __future__ import annotations
import math
from pathlib import Path
from typing import Any
import numpy as np
from lab_workflows.experiment_modules.rf_phase_sensitivity import run_format


# ---------------------------------------------------------------- 离线分析


def _read_config(study_dir: Path) -> dict[str, Any]:
    path = study_dir / "study_config.yaml"
    if not path.is_file():
        raise FileNotFoundError(f"找不到研究配置：{path}")
    return run_format.read_config(path) or {}


def _rising_edges(t: np.ndarray, v: np.ndarray, min_gap_s: float = 0.0) -> np.ndarray:
    if t.size < 3:
        return np.empty(0)
    v_min = float(np.percentile(v, 1.0))
    v_max = float(np.percentile(v, 99.0))
    if not math.isfinite(v_min) or not math.isfinite(v_max) or v_max - v_min < 1e-3:
        return np.empty(0)
    threshold = 0.5 * (v_min + v_max)
    above = v >= threshold
    idxs = np.flatnonzero(above[1:] & ~above[:-1]) + 1
    times = []
    for idx in idxs:
        v0, v1 = float(v[idx - 1]), float(v[idx])
        span = v1 - v0
        frac = 0.5 if span == 0 else (threshold - v0) / span
        times.append(float(t[idx - 1] + frac * (t[idx] - t[idx - 1])))
    if not times:
        return np.empty(0)
    keep = [times[0]]
    gap = max(0.2 * (t[1] - t[0]), float(min_gap_s))
    for value in times[1:]:
        if value - keep[-1] > gap:
            keep.append(value)
    return np.asarray(keep, dtype=float)


def _folded(t: np.ndarray, v: np.ndarray, edges: np.ndarray, period_s: float, n_points: int) -> np.ndarray:
    if edges.size == 0 or not (period_s > 0):
        return np.empty(0)
    offsets = np.linspace(0.0, period_s, n_points, endpoint=False)
    acc = np.zeros_like(offsets)
    used = 0
    for edge in edges:
        mask = (t >= edge) & (t < edge + period_s)
        if int(mask.sum()) < 3:
            continue
        acc += np.interp(offsets + edge, t[mask], v[mask])
        used += 1
    return acc / used if used else np.empty(0)


def _point_files(study_dir: Path, label: str) -> list[Path]:
    return sorted((study_dir / "raw").glob(f"{label}_frame*.npz"))


def _point_metrics(study_dir: Path, label: str, period_s: float) -> dict[str, Any] | None:
    """单点的同步分量（折叠均值）与去同步残差（逐帧扣掉该帧的周期平均）。"""
    files = _point_files(study_dir, label)
    if not files:
        return None
    folds, means, residuals = [], [], []
    plateau_a, plateau_b = [], []
    mon_folds, mon_means = [], []
    x_v = y_v = None
    for path in files:
        with np.load(path, allow_pickle=False) as data:
            t = data["t_px"]
            v = data["v_px"]
            x_v = float(data["x_v"])
            y_v = float(data["y_v"])
            edges = _rising_edges(data["t_trigger"], data["v_trigger"], min_gap_s=0.5 * period_s)
            mon = (data["t_mon"], data["v_mon"]) if "v_mon" in data.files else None
        period_samples = max(int(round(period_s / float(np.median(np.diff(t))))), 8)
        folded = _folded(t, v, edges, period_s, period_samples)
        if folded.size:
            folds.append(folded)
            m = (v.size // folded.size) * folded.size
            grid = v[:m].reshape(-1, folded.size)
            seg = grid.mean(axis=0)
            residuals.append(float(np.std(grid - seg, ddof=1)))
            # 两个平台的中位电平：避开沿附近，各取半周期中部 30%
            u = np.linspace(0.0, period_s, folded.size, endpoint=False)
            seg_a = folded[(u >= 0.10 * period_s) & (u < 0.40 * period_s)]
            seg_b = folded[(u >= 0.60 * period_s) & (u < 0.90 * period_s)]
            if seg_a.size and seg_b.size:
                plateau_a.append(float(np.median(seg_a)))
                plateau_b.append(float(np.median(seg_b)))
        means.append(float(np.mean(v)))
        if mon is not None:
            mon_folded = _folded(mon[0], mon[1], edges, period_s, period_samples)
            if mon_folded.size:
                mon_folds.append(mon_folded)
            mon_means.append(float(np.mean(mon[1])))
    if not folds:
        return None
    folded_mean = np.mean(folds, axis=0)
    monitor = None
    if mon_folds:
        monitor = dict(sync_p2p_v=float(np.ptp(np.mean(mon_folds, axis=0))),
                       mean_v=float(np.mean(mon_means)),
                       folded=np.mean(mon_folds, axis=0))
    pa = float(np.mean(plateau_a)) if plateau_a else None
    pb = float(np.mean(plateau_b)) if plateau_b else None
    return dict(
        label=label, x_v=x_v, y_v=y_v, frames=len(files),
        mean_v=float(np.mean(means)), std_v=float(np.std(means, ddof=1)) if len(means) > 1 else 0.0,
        sync_p2p_v=float(np.ptp(folded_mean)),
        plateau_a_v=pa, plateau_b_v=pb,
        plateau_diff_v=(pb - pa) if (pa is not None and pb is not None) else None,
        plateau_diff_abs_v=abs(pb - pa) if (pa is not None and pb is not None) else None,
        residual_std_v=float(np.mean(residuals)) if residuals else 0.0,
        folded=folded_mean, folds=np.asarray(folds, dtype=float), monitor=monitor,
    )


def _fit_decay(t_s: np.ndarray, y: np.ndarray) -> dict[str, Any]:
    """单指数衰减 A·exp(-t/τ)+C 的网格搜索拟合；返回 τ(min)、幅度、偏置与 R²。"""
    best: tuple[float, float, np.ndarray, np.ndarray] | None = None
    for tau_s in np.geomspace(20.0, 7200.0, 600):
        basis = np.column_stack([np.exp(-t_s / tau_s), np.ones_like(t_s)])
        coef, *_ = np.linalg.lstsq(basis, y, rcond=None)
        pred = basis @ coef
        sse = float(np.sum((y - pred) ** 2))
        if best is None or sse < best[0]:
            best = (sse, float(tau_s), coef, pred)
    assert best is not None
    sse, tau_s, coef, pred = best
    ss_tot = float(np.sum((y - y.mean()) ** 2))
    return dict(tau_min=tau_s / 60.0, amplitude=float(coef[0]), offset=float(coef[1]),
                r2=float(1.0 - sse / ss_tot) if ss_tot > 0 else float("nan"), predicted=pred)
