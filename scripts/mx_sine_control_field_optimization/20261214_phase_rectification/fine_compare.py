"""根目录运行 fine_compare.py --out 独立目录 正弦目录 [...] [--pulse 脉冲目录]。
每帧取原始 XY 均值；按采集顺序展开相位，在完整 ±5° 范围内用 ±2° 局部斜率选点。
所有宽度共用选点，保留真实步长，不插值。边缘峰提示可能截断，网格最大值不代表全局最优。
"""
from __future__ import annotations

import argparse
import csv
import json
from pathlib import Path

import matplotlib.pyplot as plt
import numpy as np
import yaml

PULSE = Path("D:/Code/exp_agent_run/data/rf_phase_sensitivity/1214_192827_phase_sensitivity")
EPS = 1e-7


def read_scan(run: Path, pulse: bool):
    params = yaml.safe_load((run / "experiment_config.yaml").read_text(encoding="utf-8"))["parameters"]
    label = "local_{:02d}_xy.npz" if pulse else "mx_sine_detail_00_00_{:02d}.npz"
    key = "burst_command_deg" if pulse else "command_deg"
    names = [label.format(i) for i in range(35 if pulse else 41)]
    angles, points = [], []
    sine_conditions = set()
    for name in names:
        with np.load(run / "raw" / name, allow_pickle=False) as frame:
            meta = json.loads(str(frame["metadata"]))
            if not pulse:
                sine_conditions.add((float(meta["frequency_hz"]), float(meta["vpp"])))
            x, y = frame["x_v"], frame["y_v"]
            if not x.size or x.shape != y.shape:
                raise ValueError(f"{name} 的 XY 数据缺失或长度不同")
            angles.append(float(meta[key]))
            points.append(complex(x.mean(), y.mean()))
    phase = np.unwrap(angles, period=360)
    z = np.asarray(points)
    if not np.isfinite(phase).all() or not np.isfinite(z).all():
        raise ValueError(f"{run} 含非有限相位或信号")
    drift = None
    if pulse:
        # 脉冲首尾为独立中心复测，不让该相位在拟合中获得三倍权重。
        if not np.allclose(phase[[0, -1]], phase[17], atol=EPS, rtol=0):
            raise ValueError("脉冲首尾应复测中心点")
        drift = abs(z[-1] - z[0])
        phase, z, names = phase[1:-1], z[1:-1], names[1:-1]
    expected = 0.9375 if pulse else 0.5
    if not np.allclose(np.diff(phase), expected, atol=EPS, rtol=0):
        raise ValueError(f"{run} 不符合 {expected}° 升序网格")
    if not pulse and len(sine_conditions) != 1:
        raise ValueError("正弦细扫频率或幅度不一致")
    freq, amp = (params["Y_RF_FREQ_HZ"], params["Z_PULSE_VPP"]) if pulse else sine_conditions.pop()
    info = dict(run_dir=str(run), mode="Pulse" if pulse else "Sine",
                main_field_ma=params["MAIN_FIELD_CURRENT_MA"], rf_vpp=params["Y_RF_VPP"],
                freq_hz=freq, z_vpp=amp,
                step_deg=float(np.median(np.diff(phase))), repeat_delta_v=drift)
    return info, phase, z, names


def fit(phase, z, index, width):
    offset = phase - phase[index]
    keep = np.abs(offset) <= width + EPS
    x = np.deg2rad(offset[keep])
    slope, intercept = np.polyfit(x, z[keep], 1)
    err = z[keep] - intercept - slope * x
    return dict(center_deg=phase[index] % 360, window_deg=width, count=len(x),
                actual_half_deg=np.max(np.abs(offset[keep])), kx_v_rad=slope.real,
                ky_v_rad=slope.imag, kxy_v_rad=abs(slope), rms_v=np.sqrt(np.mean(abs(err)**2)))


def select_peak(phase, z):
    indices = np.flatnonzero((phase >= phase[0] + 5 - EPS) & (phase <= phase[-1] - 5 + EPS))
    if not len(indices):
        raise ValueError("没有覆盖 ±5° 的候选点")
    scores = [fit(phase, z, i, 2)["kxy_v_rad"] for i in indices]
    best = indices[np.argmax(scores)]
    boundary = best in (indices[0], indices[-1])
    return best, boundary, indices, scores


def write_csv(path, rows):
    with path.open("w", newline="", encoding="utf-8-sig") as stream:
        writer = csv.DictWriter(stream, fieldnames=rows[0].keys())
        writer.writeheader()
        writer.writerows(rows)


def compare(sine_runs, pulse_run, out):
    fits, points = [], []
    fig, axes = plt.subplots(1, 3, figsize=(13, 4), layout="constrained")
    for n, run in enumerate([pulse_run, *sine_runs]):
        if out.is_relative_to(run):
            raise ValueError("请将结果保存到各输入运行目录以外")
        info, phase, z, names = read_scan(run, pulse=n == 0)
        best, edge, idx, scores = select_peak(phase, z)
        scan_offset = phase - phase[len(phase) // 2]
        info.update(id=n, at_boundary=edge, center_offset_deg=scan_offset[best])
        rows = [info | fit(phase, z, best, width) for width in (1, 2, 5)]
        fits.extend(rows)
        table = dict(zip(idx, scores))
        for j, name in enumerate(names):
            points.append(dict(id=n, source=str(run / "raw" / name), unwrapped_deg=phase[j],
                               offset_deg=scan_offset[j], x_v=z[j].real, y_v=z[j].imag,
                               kxy_2deg_v_rad=table.get(j), selected=j == best))
        label = f"{n} {info['mode']} {1000 * info['main_field_ma']:.1f} uA" + (" [edge]" if edge else "")
        curve, = axes[0].plot(scan_offset[idx], scores, ".-", label=label)
        axes[0].scatter(scan_offset[best], rows[1]["kxy_v_rad"], color=curve.get_color(), marker="x", s=80)
        k = complex(rows[1]["kx_v_rad"], rows[1]["ky_v_rad"])
        axes[1].plot(phase - phase[best], ((z-z[best])*np.exp(-1j*np.angle(k))).real, ".-")
        axes[2].plot([r["actual_half_deg"] for r in rows], [r["kxy_v_rad"] for r in rows], "o-")
        print(label, "phase", round(rows[1]["center_deg"], 4), "Kxy",
              [round(float(r["kxy_v_rad"]), 6) for r in rows])
    axes[0].set(xlabel="Offset from scan center (deg)", ylabel="±2° fit |Kxy| (V/rad)")
    axes[0].legend(fontsize=8)
    axes[1].set(xlabel="Offset from selected phase (deg)", ylabel="Tangent projection (V)", xlim=(-5, 5))
    axes[2].set(xlabel="Sampled half-width (deg)", ylabel="|Kxy| (V/rad)")
    for ax in axes:
        ax.grid(alpha=0.2)
    out.mkdir(parents=True, exist_ok=True)
    write_csv(out / "fine_fits.csv", fits)
    write_csv(out / "fine_points.csv", points)
    fig.savefig(out / "fine_compare.png", dpi=170)
    plt.close(fig)
    return fits


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("runs", nargs="+", type=Path)
    parser.add_argument("--pulse", type=Path, default=PULSE)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    compare([run.resolve() for run in args.runs], args.pulse.resolve(), args.out.resolve())
