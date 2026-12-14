"""5×5 主磁场与正弦幅度扫描：整周分解、±2° 局部选峰和二次曲面诊断。"""
from __future__ import annotations

import argparse
import json
from pathlib import Path

import matplotlib.pyplot as plt
import numpy as np
import yaml

if __package__:
    from .analyze import decompose, load_run
    from .fine_compare import fit, write_csv
else:
    from analyze import decompose, load_run
    from fine_compare import fit, write_csv


CURRENTS = [-27.2, -26.7, -26.2, -25.7, -25.2]  # µA
AMPLITUDES = [2.7, 2.8, 2.9, 3.0, 3.1]
OFFSETS = np.arange(-15, 15.25, .5)


def local_peak(center, z):
    """只要求主窗完整；附加窗口在同一峰位计算，不足时留空。"""
    if np.shape(z) != OFFSETS.shape or not np.isfinite(z).all():
        raise ValueError("细扫需要 61 个有限相量")
    phase = center + OFFSETS
    scores = [fit(phase, z, i, 2) for i in range(4, len(z) - 4)]
    j = int(np.argmax([s["kxy_v_rad"] for s in scores]))
    best = 4 + j
    row = dict(scores[j], offset_deg=OFFSETS[best], phase_edge=j in (0, len(scores) - 1))
    for width in (1, 5):
        valid = abs(OFFSETS[best]) + width <= 15
        other = fit(phase, z, best, width) if valid else {}
        row[f"available_{width}deg"] = bool(valid)
        row[f"kxy_{width}deg_v_rad"] = other.get("kxy_v_rad")
        row[f"rms_{width}deg_v"] = other.get("rms_v")
    return row


def sample(path, amp, phase, offset=None):
    with np.load(path, allow_pickle=False) as frame:
        meta = json.loads(str(frame["metadata"]))
        expected = dict(frequency_hz=5000, vpp=amp, command_deg=phase % 360)
        if offset is not None:
            expected["offset_deg"] = offset
        if not all(np.isclose(meta[k], val, rtol=0, atol=1e-7) for k, val in expected.items()):
            raise ValueError(f"{path} 频率、幅度或相位不符")
        x, y = frame["x_v"], frame["y_v"]
        if x.shape != y.shape or not x.size or not np.isfinite(x + 1j * y).all():
            raise ValueError(f"{path} XY 数据缺失或无效")
        return complex(x.mean(), y.mean())


def load_row(run):
    cfg = yaml.safe_load((run / "experiment_config.yaml").read_text(encoding="utf-8-sig"))
    p = cfg["parameters"]
    expected = dict(MAIN_FIELD_MODE="fixed", FREQUENCIES_HZ=[5000], FULL_PHASE_SCAN=True,
                    FINE_PHASE_SCAN=True, Y_RF_VPP=.5, X_BIAS_V=0, Y_BIAS_V=0, PHASE_GRID_STEP_DEG=15)
    current = round(1000 * p["MAIN_FIELD_CURRENT_MA"], 9)
    if current not in CURRENTS or any(p.get(k) != val for k, val in expected.items()):
        raise ValueError(f"{run} 不是目标实验配置")
    raw = run / "raw"
    if len(list(raw.glob("mx_sine_detail_*.npz"))) != 61 * len(AMPLITUDES):
        raise ValueError(f"{run} 细扫帧数不符")
    for ai, ((meta, coarse), amp) in enumerate(zip(load_run(run), AMPLITUDES, strict=True)):
        if (len(coarse) != 24 or not np.isclose(meta["z_vpp"], amp, rtol=0, atol=1e-8)
                or not np.isclose(meta["main_field_ma"] * 1000, current, rtol=0, atol=1e-8)):
            raise ValueError(f"{run} 实测记录不匹配")
        metrics, k, _ = decompose(coarse)
        center = 15 * int(k.argmax())
        repeat = sample(raw / f"mx_sine_scan_repeat_00_{ai:02}.npz", amp, 0)
        diameter = np.max(abs(coarse[:, None] - coarse))
        if diameter == 0:
            raise ValueError(f"{run} 整周无可辨响应")
        z = np.array([sample(raw / f"mx_sine_detail_00_{ai:02}_{j:02}.npz", amp, center + d, d)
                      for j, d in enumerate(OFFSETS)])
        yield dict(meta, current_ua=current, coarse_deg=center, balanced_v=metrics["balanced_v"],
                   closure_pct=100 * abs(repeat - coarse[0]) / diameter,
                   center_delta_v=abs(z[30] - coarse[k.argmax()]), **local_peak(center, z))


def surface(rows):
    """在网格单位下做等权最小二乘，严格区分实测最大点和拟合驻点。"""
    best = max(rows, key=lambda r: r["kxy_v_rad"])
    result = dict(valid=False, observed={k: best[k] for k in ("current_ua", "z_vpp", "kxy_v_rad")},
                  points=len(rows), phase_edges=sum(int(r["phase_edge"]) for r in rows))
    if len(rows) != 25:
        return dict(result, reason="主场行尚未齐全")
    if result["phase_edges"]:
        return dict(result, reason="有相位峰被细扫区间截断的风险")
    i, v, k = np.array([(r["current_ua"], r["z_vpp"], r["kxy_v_rad"]) for r in rows]).T
    x, y = (i + 26.2) / .5, (v - 2.9) / .1
    a = np.column_stack((np.ones_like(x), x, y, x*x, x*y, y*y))
    coeff, _, rank, _ = np.linalg.lstsq(a, k, rcond=None)
    result.update(coefficients=coeff.tolist(), rms_v_rad=np.sqrt(np.mean((a @ coeff - k)**2)))
    h = np.array([[2*coeff[3], coeff[4]], [coeff[4], 2*coeff[5]]])
    if rank < 6 or np.linalg.eigvalsh(h).max() >= -1e-12:
        return dict(result, reason="曲面不满秩或非严格凹面")
    peak = np.linalg.solve(h, -coeff[1:3])
    if np.max(np.abs(peak)) >= 2 - 1e-9:
        return dict(result, reason="拟合峰不在网格内部")
    if np.max(np.abs([x[k.argmax()], y[k.argmax()]])) >= 2 - 1e-9:
        return dict(result, reason="实测峰在参数边界")
    return dict(result, valid=True, current_ua=-26.2 + .5 * peak[0], z_vpp=2.9 + .1 * peak[1],
                kxy_v_rad=coeff[0] + .5 * coeff[1:3] @ peak, reason="内部候选，未做漂移校正或复测")


def plot(rows, path):
    panels = [("kxy_v_rad", 1, "Peak XY slope (V/rad)"), ("rms_v", 1000, "Fit RMS (mV)"),
              ("balanced_v", 1000, "Balanced response (mV)")]
    fig, axes = plt.subplots(1, 3, figsize=(13, 4.6), layout="constrained")
    fig.suptitle("5 kHz  |  RF 0.5 Vpp  |  +/-2 deg local fit  |  * phase edge  |  raw values")
    for ax, (key, factor, title) in zip(axes, panels):
        values = np.full((5, 5), np.nan)
        for row in rows:
            values[CURRENTS.index(row["current_ua"]), AMPLITUDES.index(round(row["z_vpp"], 1))] = row[key] * factor
        image = ax.imshow(values, origin="lower", cmap="Blues")
        for row in rows:
            i = CURRENTS.index(row["current_ua"])
            j = AMPLITUDES.index(round(row["z_vpp"], 1))
            label = f"{values[i, j]:.3f}" + ("*" if row["phase_edge"] else "")
            ax.text(j, i, label, ha="center", va="center", fontsize=8,
                    color="white" if image.norm(values[i, j]) > .55 else "black")
        ax.set(title=title, xlabel="Z (Vpp)", xticks=range(5), xticklabels=AMPLITUDES,
               ylabel="Main current (uA)", yticks=range(5), yticklabels=CURRENTS)
    fig.savefig(path, dpi=170)
    plt.close(fig)


def analyze(runs, out):
    rows = []
    seen = set()
    for run in runs:
        if out.resolve().is_relative_to(run.resolve()):
            raise ValueError("结果应写入独立研究目录")
        points = list(load_row(run.resolve()))
        current = points[0]["current_ua"]
        if current in seen:
            raise ValueError(f"主场 {current} µA 重复")
        seen.add(current)
        rows.extend(points)
    rows.sort(key=lambda r: (r["current_ua"], r["z_vpp"]))
    report = surface(rows)
    out.mkdir(parents=True, exist_ok=True)
    write_csv(out / "fine_grid.csv", rows)
    (out / "surface.json").write_text(json.dumps(report, indent=2, allow_nan=False, ensure_ascii=False), encoding="utf8")
    plot(rows, out / "fine_grid.png")
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", required=True, type=Path)
    parser.add_argument("runs", nargs="+", type=Path)
    args = parser.parse_args()
    print(analyze(args.runs, args.out))
