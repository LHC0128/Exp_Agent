"""汇总本轮 K0 测点，并用历史主网格预测 600/1000 mVpp 的 Y 最优点。"""
from __future__ import annotations

import argparse
import csv
import json
from pathlib import Path

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np
from scipy.optimize import curve_fit

from lab_workflows.plotting import ChartSeries, ChartSpec, MarkerSpec, PanelSpec, write_chart

HERE = Path(__file__).resolve().parent
HISTORY = HERE.parent / "20261204_rf_vpp_xy_bias_scan" / "runs_index.csv"
CURRENT_MANIFESTS = (
    "manifest_coarse.json",
    "manifest_extend_high.json",
    "manifest_fine.json",
    "manifest_refine_turnover.json",
    "manifest_verify.json",
    "manifest_verify_wide.json",
)


def gaussian(x, amplitude, center, width, baseline):
    return baseline + amplitude * np.exp(-0.5 * ((x - center) / width) ** 2)


def fit_history() -> tuple[dict, list[dict]]:
    rows = []
    with HISTORY.open(encoding="utf-8-sig", newline="") as stream:
        for row in csv.DictReader(stream):
            if row.get("status") != "completed":
                continue
            rows.append({key: (float(value) if key in {"vpp_mv", "x_mv", "y_mv", "k0_mv_per_rad", "floor_urad"} else value)
                         for key, value in row.items()})
    summary = {}
    clean = []
    for vpp in (300, 600, 1000):
        subset = [r for r in rows if r["vpp_mv"] == vpp]
        ys = np.array(sorted({r["y_mv"] for r in subset}))
        means = np.array([np.mean([r["k0_mv_per_rad"] for r in subset if r["y_mv"] == y]) for y in ys])
        summary[str(vpp)] = [{"y_mv": float(y), "k0_mv_per_rad": float(k)} for y, k in zip(ys, means)]
        if vpp == 600:
            # 只用同轮主网格，避免 125→130 的批次断点。
            mask = (ys >= 100) & (ys <= 125)
            popt, pcov = curve_fit(gaussian, ys[mask], means[mask], p0=[250, 120, 15, 2750],
                                   bounds=([0, 100, 2, 0], [2000, 140, 100, 5000]))
            residual = means[mask] - gaussian(ys[mask], *popt)
            chi2_red = float(np.sum(residual ** 2) / max(1, mask.sum() - len(popt))
                             / np.var(means[mask]))
            summary["600_fit"] = {"model": "gaussian", "range_mv": [100, 125],
                                  "y_opt_mv": float(popt[1]), "coefficients": popt.tolist(),
                                  "chi2_red": chi2_red,
                                  "note": "115–125 为宽平台，峰位只作测点选择。"}
        elif vpp == 1000:
            # 1000mVpp 低 K0 点与最低底噪点重合，按 K0 稳健性剔除，不删除原始记录。
            # 先在每个 Y 行内取中位数，避免单个 X 测点被重复加权。
            row_medians = {y: float(np.median([r["k0_mv_per_rad"] for r in subset if r["y_mv"] == y])) for y in ys}
            good_y = {y for y, median in row_medians.items() if median >= 4600}
            good = [r for r in subset if r["y_mv"] in good_y and r["k0_mv_per_rad"] >= 4600]
            excluded = [r for r in subset if r["k0_mv_per_rad"] < 4600]
            clean.extend(excluded)
            ys2 = np.array(sorted({r["y_mv"] for r in good}))
            means2 = np.array([np.mean([r["k0_mv_per_rad"] for r in good if r["y_mv"] == y]) for y in ys2])
            summary["1000"] = [{"y_mv": float(y), "k0_mv_per_rad": float(k)} for y, k in zip(ys2, means2)]
            mask = (ys2 >= 115) & (ys2 <= 125)
            plateau = means2[mask]
            summary["1000_fit"] = {"model": "constant plateau", "range_mv": [115, 125],
                                   "y_opt_mv": 120.0, "plateau_mv": [110, 125],
                                   "plateau_mean_mv_per_rad": float(np.mean(plateau)),
                                   "plateau_sem_mv_per_rad": float(np.std(plateau, ddof=1) / np.sqrt(len(plateau))),
                                   "excluded": excluded,
                                   "note": "平台内差异小于漂移，不报告精确尖峰。"}
    return summary, clean


def load_runs(paths: list[Path]) -> list[dict]:
    runs = []
    for path in paths:
        if not path.exists():
            continue
        data = json.loads(path.read_text(encoding="utf-8"))
        runs.extend(r for r in data.get("runs", []) if r.get("ok"))
    return runs


def plot(history: dict, runs: list[dict], output: Path) -> None:
    fig, axes = plt.subplots(2, 2, figsize=(11, 8), constrained_layout=True)
    for ax, vpp in zip(axes.flat[:3], (300, 600, 1000)):
        points = history[str(vpp)]
        ax.errorbar([p["y_mv"] for p in points], [p["k0_mv_per_rad"] for p in points],
                    fmt="o-", label="history (X-row mean)")
        current = sorted([r for r in runs if r["vpp_mv"] == vpp], key=lambda r: r["y_mv"])
        if current:
            ax.errorbar([r["y_mv"] for r in current], [r["metrics"]["k0_mv_per_rad"] for r in current],
                        fmt="s-", label="this round")
        ax.set(title=f"{vpp} mVpp: K0 vs Y bias", xlabel="Y bias (mV)", ylabel="K0 (mV/rad)")
        ax.grid(alpha=0.25)
        ax.legend()
    ax = axes.flat[3]
    ax.axis("off")
    lines = ["Historical predictions"]
    for vpp in (600, 1000):
        fit = history[f"{vpp}_fit"]
        lines.append(f"{vpp} mVpp: Yopt = {fit['y_opt_mv']:.1f} mV")
        if vpp == 1000:
            lines.append("Plateau: 110–125 mV; low-K0 points excluded")
    lines.append("")
    lines.append("Current-round maximum")
    for vpp in (300, 600, 1000):
        current = [r for r in runs if r["vpp_mv"] == vpp]
        if current:
            best = max(current, key=lambda r: r["metrics"]["k0_mv_per_rad"])
            lines.append(f"{vpp} mVpp: Y={best['y_mv']:+.0f} mV, K0={best['metrics']['k0_mv_per_rad']:.1f}")
    ax.text(0.02, 0.98, "\n".join(lines), va="top", fontsize=11)
    output.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(output, dpi=160)
    plt.close(fig)


def plot_final(runs: list[dict], output: Path, sources: list[Path]) -> None:
    """按 ChartSpec 输出六面板静态图与同源 Sidecar。"""
    panels: list[PanelSpec] = []
    for metric, yaxis in (("k0_mv_per_rad", "K0 (mV/rad)"), ("floor_urad", "Phase floor (urad/sqrtHz)")):
        for vpp in (300, 600, 1000):
            current = sorted([r for r in runs if r["vpp_mv"] == vpp], key=lambda r: r["y_mv"])
            customdata = [[r["run_dir"], r["stage"]] for r in current]
            best = (min if metric == "floor_urad" else max)(current, key=lambda r: r["metrics"][metric])
            panels.append(PanelSpec(
                title=f"{vpp} mVpp",
                xaxis_title="Y bias (mV)",
                yaxis_title=yaxis,
                showlegend=False,
                series=(ChartSeries(
                    metric, [r["y_mv"] for r in current], [r["metrics"][metric] for r in current],
                    mode="markers", customdata=customdata,
                    hovertemplate="Y=%{x:.0f} mV<br>%{y:.4g}<br>Stage=%{customdata[1]}<extra>%{customdata[0]}</extra>",
                ),),
                markers=(MarkerSpec("vline", float(best["y_mv"]), color="#777777", dash="dash"),),
            ))
    write_chart(ChartSpec(
        output=output,
        rows=2,
        cols=3,
        title="Current-round K0 and phase floor vs Y bias",
        height=760,
        source_script=str(Path(__file__).resolve()),
        data_sources=tuple(str(path.resolve()) for path in sources),
        panels=tuple(panels),
    ))


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--manifest", action="append", default=[])
    parser.add_argument("--output-dir", default=str(HERE / "figures"))
    args = parser.parse_args()
    history, excluded = fit_history()
    manifest_paths = [Path(p) for p in args.manifest] or [HERE / name for name in CURRENT_MANIFESTS]
    runs = load_runs(manifest_paths)
    output = Path(args.output_dir)
    output.mkdir(parents=True, exist_ok=True)
    (output / "history_fit.json").write_text(json.dumps(history, ensure_ascii=False, indent=2), encoding="utf-8")
    with (output / "current_runs.csv").open("w", encoding="utf-8", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=["vpp_mv", "x_mv", "y_mv", "stage", "k0_mv_per_rad", "floor_urad", "run_dir"])
        writer.writeheader()
        for run in runs:
            writer.writerow({**{k: run[k] for k in ("vpp_mv", "x_mv", "y_mv", "stage", "run_dir")},
                             **{k: run["metrics"][k] for k in ("k0_mv_per_rad", "floor_urad")}})
    plot(history, runs, output / "k0_y_bias.png")
    plot_final(runs, output / "final_k0_floor_vs_y.png", manifest_paths)
    print(json.dumps(history, ensure_ascii=False, indent=2, allow_nan=False))


if __name__ == "__main__":
    main()
