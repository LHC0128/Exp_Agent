"""A05 复振幅复核：同时拟合 x、y 两路正交信号，给出幅度与相对相位。

现有 A05 只发布 y 音调幅度（|H| = |Y|/β）。本脚本用同一设计矩阵同时拟合 x、y，
给出复振幅 X、Y 的幅度 |X|、|Y|（按工作点斜率 K0 归一）与相对相位 arg(Y)-arg(X)。
只读运行目录，不连接仪器。

原理：锁相 Demod 4 输出 x、y 两路正交信号；相位调制在 f 上让工作点在 x-y 平面里
运动。只看 y 的幅度，等于只看这个二维运动在切线方向上的投影；同时取 x、y 的复数
幅度和它们的相位差，才能区分“响应真的变大”与“响应方向转了”。

用法：
    python scripts/mx_standard_rf_phase_sensitivity/20261130_pm_complex/complex_transfer.py \
        --data-root D:/Code/exp_agent_run/data
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import numpy as np
import yaml

REPO_ROOT = Path(__file__).resolve().parents[3]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402

from lab_workflows.experiment_modules.z_chain_common import tone_fit  # noqa: E402

MAINS_HZ = (50.0, 100.0, 150.0, 200.0, 250.0)
CARRIER_HZ = (5000.0, 10000.0, 15000.0, 20000.0)
RUNS = (
    ("0.05", "1127_182021_mx_std_v3_vpp005"),
    ("0.15", "1127_183307_mx_std_v3_vpp015"),
    ("0.50", "1127_184422_mx_std_v3_vpp050"),
)
STUDY_DIR = Path(__file__).resolve().parent


def _design(t: np.ndarray, f: float, rate: float) -> np.ndarray:
    """与 tone_fit.fit_tone 相同的最小二乘设计矩阵（目标音调、2f、漂移、工频、载波泄漏）。"""
    span = float(t[-1] - t[0])
    th = 2 * np.pi * f * (t - t[0])
    cols = [np.sin(th), np.cos(th), np.ones_like(t), (t - t[0]) / span - 0.5]
    nyquist = rate / 2
    include_2f = 2 * f + 1 / span < nyquist
    if include_2f:
        cols += [np.sin(2 * th), np.cos(2 * th)]
    guard = max(2 / span, 0.5)
    avoid = (f, *((2 * f,) if include_2f else ()))
    for mains in MAINS_HZ:
        if mains + 1 / span >= nyquist:
            break
        if all(abs(mains - target) > guard for target in avoid):
            angle = 2 * np.pi * mains * (t - t[0])
            cols += [np.sin(angle), np.cos(angle)]
    for carrier in CARRIER_HZ:
        if carrier >= 0.45 * rate:
            continue
        if all(abs(carrier - target) > guard for target in avoid):
            angle = 2 * np.pi * carrier * (t - t[0])
            cols += [np.sin(angle), np.cos(angle)]
    return np.column_stack(cols)


def complex_tone(t, x, y, f, rate):
    """返回 x、y 在 f 处的复振幅（不含公共时间参考的绝对相位，只保留二者的相对相位）。"""
    design = _design(np.asarray(t, float), f, rate)
    coef, *_ = np.linalg.lstsq(design, np.column_stack((x, y)), rcond=None)
    x_c = coef[1, 0] - 1j * coef[0, 0]
    y_c = coef[1, 1] - 1j * coef[0, 1]
    return complex(x_c), complex(y_c)


def load_run(run_dir: Path):
    summary = json.loads((run_dir / "results" / "summary.json").read_text(encoding="utf-8"))
    config = yaml.safe_load((run_dir / "experiment_config.yaml").read_text(encoding="utf-8"))
    k0 = abs(float(summary["working_point"]["fine_scan"]["slope_v_per_rad"]))
    h0 = float(summary["transfer_lorentzian_fit"]["h0_v_per_rad"])
    fc = float(summary["transfer_lorentzian_fit"]["fc_hz"])
    rows = []
    attempts = config["transfer"]
    for index, attempt in enumerate(attempts):
        frequency = float(attempt["frequency_hz"])
        label = attempt["xy_label"]
        with np.load(run_dir / "raw" / f"{label}.npz", allow_pickle=False) as archive:
            meta = json.loads(archive["metadata"].item())
            x, y = archive["x_v"], archive["y_v"]
            time = archive["time_s"]
        pm_rad = float(attempt["phase_pk_rad"])
        x_c, y_c = complex_tone(time, x, y, frequency, meta["rate_sa_s"])
        check = tone_fit.fit_tone(time, x, y, meta["rate_sa_s"], frequency,
                                  correlation_s=meta["lockin"]["order"] * meta["lockin"]["time_constant_s"])
        rows.append(dict(
            frequency_hz=frequency,
            x_amp_v=abs(x_c), y_amp_v=abs(y_c),
            x_over_k0=abs(x_c) / (pm_rad * k0), y_over_k0=abs(y_c) / (pm_rad * k0),
            phase_diff_deg=float(np.degrees(np.angle(y_c) - np.angle(x_c))),
            y_pk_check=check["y_pk_v"], y_snr_clean=check["y_snr_clean"],
        ))
    return summary, k0, h0, fc, rows


def main() -> None:
    parser = argparse.ArgumentParser(description="A05 复振幅复核")
    parser.add_argument("--data-root", default=r"D:\Code\exp_agent_run\data")
    args = parser.parse_args()
    data_root = Path(args.data_root)

    results = []
    for vpp, name in RUNS:
        summary, k0, h0, fc, rows = load_run(data_root / "mx_standard_rf_phase_sensitivity" / name)
        worst = max(abs(row["y_pk_check"] - row["y_amp_v"]) / row["y_amp_v"] for row in rows)
        print(f"{vpp} Vpp: K0={k0*1e3:.4f} mV/rad  H0={h0*1e3:.4f}  fc={fc:.1f} Hz  "
              f"max rel diff vs fit_tone {worst:.2e}")
        results.append((vpp, name, k0, h0, fc, rows))

    out_dir = STUDY_DIR / "tables"
    out_dir.mkdir(parents=True, exist_ok=True)
    with (out_dir / "complex_transfer.csv").open("w", encoding="utf-8") as stream:
        stream.write("vpp,run,frequency_hz,x_over_k0,y_over_k0,phase_diff_deg,y_snr_clean\n")
        for vpp, name, k0, h0, fc, rows in results:
            for row in rows:
                stream.write(f"{vpp},{name},{row['frequency_hz']:.1f},{row['x_over_k0']:.5f},"
                             f"{row['y_over_k0']:.5f},{row['phase_diff_deg']:.2f},{row['y_snr_clean']:.2f}\n")

    fig, axes = plt.subplots(3, 2, figsize=(11.5, 9.5), sharex=True,
                             gridspec_kw=dict(width_ratios=(1.15, 1.0)))
    for row_index, (vpp, name, k0, h0, fc, rows) in enumerate(results):
        frequencies = np.array([row["frequency_hz"] for row in rows])
        ax_amp = axes[row_index, 0]
        ax_phase = axes[row_index, 1]
        ax_amp.semilogx(frequencies, [row["y_over_k0"] for row in rows], "o-", ms=3.2, lw=0.9,
                        color="#1f77b4", label="|Y| / K0 (published)")
        ax_amp.semilogx(frequencies, [row["x_over_k0"] for row in rows], "s-", ms=3.0, lw=0.9,
                        color="#d55e00", label="|X| / K0 (radial)")
        ax_amp.axhline(1.0, color="#777777", ls="--", lw=0.8)
        ax_amp.axvline(fc, color="#999999", ls=":", lw=0.9)
        ax_amp.set_ylabel("|X|/K0, |Y|/K0")
        ax_amp.set_title(f"{vpp} Vpp   fc = {fc:.1f} Hz   H0/K0 = {h0/k0:.2f}", fontsize=9.5)
        ax_amp.grid(True, which="both", alpha=0.18)
        ax_amp.set_ylim(0, 2.3 if vpp != "0.50" else 3.5)
        if row_index == 0:
            ax_amp.legend(fontsize=7.5, loc="upper right")

        mask = np.array([row["x_over_k0"] > 0.08 for row in rows])
        diag = np.degrees(np.unwrap(np.radians([row["phase_diff_deg"] for row in rows])))[mask]
        ax_phase.semilogx(frequencies[mask], diag, "o-", ms=3.0, lw=0.9, color="#2ca02c")
        ax_phase.axhline(0, color="#777777", ls="--", lw=0.8)
        ax_phase.axhline(-90, color="#bbbbbb", ls=":", lw=0.8)
        ax_phase.axvline(fc, color="#999999", ls=":", lw=0.9)
        ax_phase.set_ylabel("arg(Y) - arg(X) (deg)")
        ax_phase.set_ylim(-200, 200)
        ax_phase.grid(True, which="both", alpha=0.18)
        if row_index == 2:
            ax_amp.set_xlabel("Frequency (Hz)")
            ax_phase.set_xlabel("Frequency (Hz)")
        ax_amp.set_xlim(1, 1000)

    fig.suptitle("A05 complex response: tangential |Y| and radial |X|, with their relative phase", fontsize=11)
    fig.tight_layout(rect=(0, 0, 1, 0.97))
    fig_path = STUDY_DIR / "figures"
    fig_path.mkdir(parents=True, exist_ok=True)
    fig.savefig(fig_path / "complex_transfer.png", dpi=150)
    print("saved", fig_path / "complex_transfer.png")

    for vpp, name, k0, h0, fc, rows in results:
        peak = max(rows, key=lambda row: row["y_over_k0"])
        low = rows[0]
        print(f"{vpp} Vpp: |Y| peak {peak['y_over_k0']:.3f} K0 at {peak['frequency_hz']:.0f} Hz, "
              f"|X| there {peak['x_over_k0']:.3f} K0; 3 Hz |Y| {low['y_over_k0']:.3f} K0, "
              f"argY-argX {low['phase_diff_deg']:.0f} deg")


if __name__ == "__main__":
    main()
