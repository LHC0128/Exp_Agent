"""对完整相图做等权复傅里叶分解、奇异值和周期差分；不加载仪器。"""
from __future__ import annotations

import argparse
import csv
import json
import math
from pathlib import Path

import numpy as np
import yaml

PREFIX = {"rf_phase_sensitivity": "coarse", "mx_standard_rf_phase_sensitivity": "mx_std_coarse",
          "mx_sine_control_rf_phase_sensitivity": "mx_sine_coarse"}


def decompose(z):
    """按 0 起点、等步长、无重复终点的整周相量计算，不对 XY 做独立缩放。"""
    z = np.asarray(z, dtype=complex)
    if z.ndim != 1 or len(z) < 6 or not np.isfinite(z).all():
        raise ValueError("相量必须为至少六点的有限一维数组")
    n = len(z)
    coeff = np.fft.fft(z) / n
    v = z - z.mean()
    _, s, axes = np.linalg.svd(np.column_stack((v.real, v.imag)), full_matrices=False)
    k = np.abs(np.roll(z, -1) - np.roll(z, 1)) / (4 * np.pi / n)
    hi, lo = sorted(abs(coeff[[1, -1]]), reverse=True)
    eps = 32 * np.finfo(float).eps * np.max(abs(z))
    row = dict(count=n, step_deg=360 / n, eta=lo / hi if hi > eps else None,
               axis_ratio=s[1] / s[0] if s[0] > eps else None, balanced_v=2 * lo,
               major_axis_deg=np.degrees(np.arctan2(*axes[0, ::-1])) % 180 if s[0] - s[1] > eps else None,
               relative_phase_deg=np.angle(coeff[1] * coeff[-1].conjugate(), deg=True) if lo > eps else None,
               kmax_v_per_rad=k.max(), best_deg=360 * k.argmax() / n if np.ptp(k) > eps else None,
               signed_area_v2=np.imag(np.vdot(v, np.roll(v, -1))) / 2,
               higher_rms_v=np.linalg.norm(coeff[2:-1]))
    for j, label in ((0, "c0"), (1, "plus"), (-1, "minus")):
        row[label + "_v"] = abs(coeff[j])
        row[label + "_x_v"], row[label + "_y_v"] = coeff[j].real, coeff[j].imag
    return row, k, coeff


def grids(config):
    """逐频率枚举应有的帧前缀与控制幅度；旧扫只用整周当时的目标。"""
    p, kind = config["parameters"], config["experiment_type"]
    if kind in PREFIX:
        yield PREFIX[kind], p["Y_RF_FREQ_HZ"], p.get("Z_CTRL_SINE_VPP", p.get("Z_PULSE_VPP", 0)), config.get("main_field_current_ma", p.get("MAIN_FIELD_CURRENT_MA"))
        return
    if kind != "mx_sine_control_field_optimization":
        raise ValueError(f"不支持：{kind}")
    full = p.get("FULL_PHASE_SCAN", False)
    freqs = p["FREQUENCIES_HZ"]
    records = config["frequencies"]
    if len(records) != len(freqs) or (full and len(config["amplitude_grids_vpp"]) != len(freqs)):
        raise ValueError("频率记录不全")
    for fi, (freq, rec) in enumerate(zip(freqs, records)):
        if not math.isclose(rec["frequency_hz"], freq):
            raise ValueError("频率记录顺序与计划不一致")
        if full:
            amps = config["amplitude_grids_vpp"][fi]
            if not amps or (p.get("AMPLITUDES_VPP") and amps != p["AMPLITUDES_VPP"]):
                raise ValueError("幅度网格与计划不一致")
            for ai, amp in enumerate(amps):
                yield f"mx_sine_full_{fi:02d}_{ai:02d}", freq, amp, rec["main_field_current_ma"]
        else:
            yield f"mx_sine_diagram_{fi:02d}", freq, rec["sine_vpp_target"], rec["main_field_current_ma"]


def load_run(run):
    cfg = yaml.safe_load((run / "experiment_config.yaml").read_text(encoding="utf-8-sig"))
    p = cfg["parameters"]
    step = float(p.get("PHASE_GRID_STEP_DEG", 15))
    if not 0 < step <= 60 or not math.isclose(round(360 / step) * step, 360):
        raise ValueError(f"{run} 整周步长无效")
    n = round(360 / step)
    for prefix, freq, amp, current in grids(cfg):
        names = [f"{prefix}_{i:02d}.npz" for i in range(n)]
        if {f.name for f in (run / "raw").glob(prefix + "_*.npz")} != set(names):
            raise ValueError(f"{run} {prefix} 帧不齐或重复，应有 {n} 帧")
        z = []
        for i, name in enumerate(names):
            with np.load(run / "raw" / name, allow_pickle=False) as data:
                m = json.loads(str(data["metadata"]))
                x, y = data["x_v"], data["y_v"]
                if not x.size or x.shape != y.shape or not (np.isfinite(x).all() and np.isfinite(y).all()):
                    raise ValueError(f"{name} XY 数据无效")
                phase = m["burst_command_deg" if prefix == "coarse" else "command_deg"]
                if not math.isclose(phase % 360, step * i, abs_tol=1e-6):
                    raise ValueError(f"{name} 相位标签不匹配：{phase}")
                if prefix.startswith(("mx_sine_full_", "mx_sine_diagram_")) and not math.isclose(m["frequency_hz"], freq):
                    raise ValueError(f"{name} 频率不匹配")
                if prefix.startswith("mx_sine_full_") and not math.isclose(m["vpp"], amp):
                    raise ValueError(f"{name} 幅度不匹配")
                z.append(complex(x.mean(), y.mean()))
        yield dict(run_dir=str(run), prefix=prefix, frequency_hz=freq, z_vpp=amp,
                   rf_vpp=p["Y_RF_VPP"], main_field_ma=current, x_bias_v=p.get("X_BIAS_V"),
                   y_bias_v=p.get("Y_BIAS_V")), np.array(z)


def analyze(runs, out):
    metrics, points, harmonics = [], [], []
    for run in runs:
        run = run.resolve()
        if out.resolve().is_relative_to(run):
            raise ValueError("请将输出放在输入运行目录之外")
        for meta, z in load_run(run):
            row, k, c = decompose(z)
            idx = len(metrics)
            metrics.append(dict(id=idx, **meta, **row))
            for i, value in enumerate(z):
                points.append(dict(id=idx, phase_deg=i * row["step_deg"], x_v=value.real,
                                   y_v=value.imag, k_v_per_rad=k[i]))
            for j, value in zip(np.fft.fftfreq(len(c)) * len(c), c):
                harmonics.append(dict(id=idx, order=round(j), real_v=value.real, imag_v=value.imag, abs_v=abs(value)))
    if not metrics:
        raise ValueError("没有可用整周网格")
    out.mkdir(exist_ok=True, parents=True)
    for name, table in (("metrics", metrics), ("points", points), ("harmonics", harmonics)):
        with (out / (name + ".csv")).open("w", newline="", encoding="utf-8-sig") as f:
            writer = csv.DictWriter(f, fieldnames=list(table[0]))
            writer.writeheader()
            writer.writerows(table)
    return metrics


if __name__ == "__main__":
    if __package__:
        from .plotting import plot
    else:
        from plotting import plot
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("runs", nargs="+", type=Path)
    parser.add_argument("--out", required=True, type=Path)
    args = parser.parse_args()
    rows = analyze(args.runs, args.out)
    plot(args.out)
    print(f"{len(rows)} 组完整相图，保存至 {args.out}")
