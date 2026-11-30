"""GS200 电流扫描的 A05 频响对比：找接近零频中心洛伦兹的电流。

已完成点读 summary 与原始帧；+222 Hz 点在 300 Hz 帧被 A05 质量门中止，只拟合已保存的
3–250 Hz 帧，画成空心点。失谐通过 CAL_B_HZ 平移实现，GS200 电流 = (5000 − CAL_B)/11089。
"""
from __future__ import annotations

import csv
import json
import sys
from pathlib import Path

import numpy as np
import yaml

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parents[2]))

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402

import complex_transfer as ct  # noqa: E402

DATA = Path(r"D:\Code\exp_agent_run\data\mx_standard_rf_phase_sensitivity")
RUNS = (
    ("-111 Hz", "1130_143041_det_m111", False),
    ("-100 Hz", "1130_150243_det_m100", False),
    ("-80 Hz", "1130_151333_det_m80", False),
    ("-60 Hz", "1130_152425_det_m60", False),
    ("-40 Hz", "1130_153634_det_m40", False),
    ("-20 Hz", "1130_154739_det_m20", False),
    ("0 Hz", "1130_140814_det_0", False),
    ("+111 Hz", "1130_141931_det_p111", False),
    ("+222 Hz", "1130_144147_det_p222", True),
)
PM_RAD_DEFAULT = 0.03490658476948738


def partial_run(run_dir: Path):
    """读未完成运行的已保存帧，返回 rows（与 ct.load_run 相同字段）。"""
    config = yaml.safe_load((run_dir / "experiment_config.yaml").read_text(encoding="utf-8"))
    working = config.get("working_point") or {}
    k0 = working.get("local_slope_v_per_rad") or working.get("analytic_slope_v_per_rad")
    if not k0:
        raise ValueError(f"{run_dir.name} 缺少工作点斜率")
    k0 = abs(float(k0))
    rows = []
    for attempt in config.get("transfer") or []:
        label = attempt.get("xy_label")
        frame = run_dir / "raw" / f"{label}.npz"
        if not label or not frame.exists():
            continue
        frequency = float(attempt["frequency_hz"])
        pm_rad = float(attempt.get("phase_pk_rad") or PM_RAD_DEFAULT)
        with np.load(frame, allow_pickle=False) as archive:
            meta = json.loads(archive["metadata"].item())
            x_c, y_c = ct.complex_tone(archive["time_s"], archive["x_v"], archive["y_v"],
                                       frequency, meta["rate_sa_s"])
        rows.append(dict(
            frequency_hz=frequency,
            x_over_k0=abs(x_c) / (pm_rad * k0),
            y_over_k0=abs(y_c) / (pm_rad * k0),
            phase_diff_deg=float(np.degrees(np.angle(y_c) - np.angle(x_c))),
            y_amp_mv=abs(y_c) * 1e3,
            dc_mv=float((meta.get("quality") or {}).get("dc_v") or 0.0) * 1e3,
        ))
    return k0, rows


def main() -> None:
    curves = {}
    metrics = []
    for label, name, partial in RUNS:
        run_dir = DATA / name
        if partial:
            k0, rows = partial_run(run_dir)
            h0 = fc = None
            partial_config = yaml.safe_load((run_dir / "experiment_config.yaml").read_text(encoding="utf-8"))
            partial_working = partial_config.get("working_point") or {}
            r_mv = abs(float(partial_working.get("analytic_slope_v_per_rad") or k0)) * 1e3
        else:
            summary, k0, h0, fc, rows = ct.load_run(run_dir)
            r_mv = summary["circle_fit"]["radius_v"] * 1e3
        curves[label] = (partial, rows)
        peak_y = max(rows, key=lambda row: row["y_over_k0"])
        peak_x = max(rows, key=lambda row: row["x_over_k0"])
        metrics.append(dict(label=label, run=name, detuning=float(label.split()[0]),
                            r_mv=r_mv, k0_mv=k0 * 1e3, h0_mv=(h0 or 0) * 1e3,
                            fc_hz=fc or float("nan"), h0_over_k0=(h0 / k0) if h0 else float("nan"),
                            peak_y=peak_y["y_over_k0"], peak_y_hz=peak_y["frequency_hz"],
                            peak_x=peak_x["x_over_k0"], peak_x_hz=peak_x["frequency_hz"]))

    header = "label | run | R_mV | K0_mV | H0_mV | fc_Hz | H0/K0 | peakY_K0 | peakY_Hz | peakX_K0 | peakX_Hz"
    print(header)
    for item in metrics:
        print(" | ".join([item["label"], item["run"], f"{item['r_mv']:.3f}", f"{item['k0_mv']:.3f}",
                          f"{item['h0_mv']:.3f}", f"{item['fc_hz']:.2f}", f"{item['h0_over_k0']:.4f}",
                          f"{item['peak_y']:.3f}", f"{item['peak_y_hz']:.0f}",
                          f"{item['peak_x']:.3f}", f"{item['peak_x_hz']:.0f}"]))

    out_dir = HERE / "tables"
    out_dir.mkdir(parents=True, exist_ok=True)
    with (out_dir / "field_compare.csv").open("w", encoding="utf-8", newline="") as stream:
        writer = csv.writer(stream)
        writer.writerow(["detuning", "run", "f_Hz", "y_over_K0", "x_over_K0", "phase_deg", "y_mV"])
        for label, (partial, rows) in curves.items():
            for row in rows:
                writer.writerow([label, dict((m["label"], m["run"]) for m in metrics)[label],
                                 row["frequency_hz"], f"{row['y_over_k0']:.6f}",
                                 f"{row['x_over_k0']:.6f}", f"{row['phase_diff_deg']:.3f}",
                                 f"{row.get('y_amp_mv', float('nan')):.4f}"])

    detunings = [item["detuning"] for item in metrics]
    norm = matplotlib.colors.Normalize(vmin=min(detunings), vmax=max(detunings))
    cmap = plt.get_cmap("viridis")

    fig, axes = plt.subplots(2, 2, figsize=(13.2, 9.0), constrained_layout=True)
    for item in metrics:
        label = item["label"]
        partial, rows = curves[label]
        color = cmap(norm(item["detuning"]))
        frequencies = [row["frequency_hz"] for row in rows]
        highlight = label in ("-60 Hz", "-40 Hz")
        marker = "s" if partial else "o"
        face = "none" if partial else color
        for ax, key in ((axes[0, 0], "y_over_k0"), (axes[0, 1], "x_over_k0")):
            ax.semilogx(frequencies, [row[key] for row in rows], marker=marker, ms=2.8,
                        lw=2.0 if highlight else 0.9, color=color, markerfacecolor=face,
                        markeredgecolor=color)
    for ax, ylabel, title in (
        (axes[0, 0], r"|Y|/K0 (published)", "(a) tangential response"),
        (axes[0, 1], r"|X|/K0 (radial)", "(b) radial response"),
    ):
        ax.set_xlim(1, 1000)
        ax.set_xlabel("Frequency (Hz)")
        ax.set_ylabel(ylabel)
        ax.set_title(title, fontsize=9.5)
        ax.grid(True, which="both", alpha=0.18)
    axes[0, 0].axhline(1.0, color="0.6", ls="--", lw=0.8)
    axes[0, 1].axhline(1.0, color="0.6", ls="--", lw=0.8)
    mappable = matplotlib.cm.ScalarMappable(norm=norm, cmap=cmap)
    fig.colorbar(mappable, ax=axes[0, :], label="detuning from 5 kHz (Hz)", shrink=0.9)
    axes[0, 0].plot([], [], color="0.2", lw=2.0, label="-60 / -40 Hz")
    axes[0, 0].legend(fontsize=7.5, loc="upper right")

    ax = axes[1, 0]
    complete = [item for item in metrics if np.isfinite(item["h0_over_k0"])]
    ax.plot([item["detuning"] for item in complete], [item["h0_over_k0"] for item in complete],
            "o-", color="#4c72b0", ms=5)
    ax.axhline(1.0, color="0.6", ls="--", lw=0.8)
    for item in complete:
        if item["label"] in ("-60 Hz", "-40 Hz", "0 Hz"):
            ax.annotate(item["label"], (item["detuning"], item["h0_over_k0"]),
                        textcoords="offset points", xytext=(4, 6), fontsize=7.5)
    ax.set_xlabel("detuning from 5 kHz (Hz)")
    ax.set_ylabel(r"$H_0/K_0$")
    ax.set_title("(c) fit intercept vs static slope", fontsize=9.5)
    ax.grid(True, alpha=0.2)

    ax = axes[1, 1]
    ax.plot([item["detuning"] for item in complete], [item["fc_hz"] for item in complete],
            "o-", color="#ff7f0e", ms=5)
    ax.set_xlabel("detuning from 5 kHz (Hz)")
    ax.set_ylabel("fc (Hz)")
    ax.set_title("(d) fitted corner frequency", fontsize=9.5)
    ax.grid(True, alpha=0.2)

    fig.suptitle("A05 phase response vs GS200 current (0.15 Vpp, 5 kHz carrier)", fontsize=11)
    out = HERE / "figures" / "field_compare.png"
    out.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(out, dpi=150)
    print("saved", out)


if __name__ == "__main__":
    main()
