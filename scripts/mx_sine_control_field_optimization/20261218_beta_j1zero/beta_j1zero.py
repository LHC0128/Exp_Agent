"""正弦控制 Z 幅度扫过 J₁ 零点：原位标定 β/Vpp，判别斜率峰是 J₁ 极大还是 J₀ 零点；不加载仪器。

只读两轮运行的 results/summary.json（B01 逐幅度表），输出 figures/beta_j1zero.png 与同名 .json 汇总。
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import numpy as np
from scipy.optimize import least_squares
from scipy.special import j0, j1, jn_zeros

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[2]))
from lab_workflows.common import data_root  # noqa: E402
from lab_workflows.plotting.interactive import WONG_PALETTE  # noqa: E402

RUNS = ("mx_sine_control_field_optimization/1218_135204_mx_sine_beta_j1zero",
        "mx_sine_control_field_optimization/1218_141427_mx_sine_beta_j1zero_r2")
J1_ZERO = float(jn_zeros(1, 1)[0])   # 3.8317
J1_MAX = 1.8412
J0_ZERO = 2.4048
ZERO_WINDOW_VPP = (5.3, 6.5)


def load_rows(root: Path) -> list[dict]:
    rows = []
    for run in RUNS:
        summary = json.loads((root / run / "results" / "summary.json").read_text(encoding="utf-8"))
        rows += [dict(row, run=run.rsplit("/", 1)[1]) for row in summary["amplitudes"]]
    return rows


def j1_zero_vpp(rows: list[dict]) -> float:
    """零点两侧的 |c₋₁| 取相反符号，二次拟合求根。"""
    near = sorted((r for r in rows if ZERO_WINDOW_VPP[0] <= r["vpp"] <= ZERO_WINDOW_VPP[1]), key=lambda r: r["vpp"])
    v = np.array([r["vpp"] for r in near])
    c = np.array([r["c_minus1_v"] for r in near])
    k = int(np.argmin(c))
    signed = np.where(np.arange(len(c)) <= k, c, -c)
    roots = [z.real for z in np.roots(np.polyfit(v, signed, 2)) if abs(z.imag) < 1e-12 and v[0] < z.real < v[-1]]
    if len(roots) != 1:
        raise ValueError(f"零点窗口内应恰有一个根：{roots}")
    return float(roots[0])


def peak_vpp(rows: list[dict], column: str) -> float:
    """第 1 轮在最大点两侧各取两点的抛物线顶点。"""
    first = sorted((r for r in rows if r["run"].endswith("j1zero")), key=lambda r: r["vpp"])
    v = np.array([r["vpp"] for r in first])
    y = np.array([r[column] for r in first])
    i = int(np.argmax(y))
    p = np.polyfit(v[max(i - 2, 0):i + 3], y[max(i - 2, 0):i + 3], 2)
    return float(-p[1] / (2 * p[0]))


def j0_factor_model(params, v, k=None):
    """斜率 ∝ J₁(β)² / (1 + (b/Γ)² J₀(β)²)，β = k·Vpp。"""
    amp, ratio = params[0], params[1]
    beta = (params[2] if k is None else k) * v
    return amp * j1(beta) ** 2 / (1 + (ratio * j0(beta)) ** 2)


def fit_slope(rows: list[dict], k: float | None) -> dict:
    v = np.array([r["vpp"] for r in rows])
    y = np.array([r["kmax_v_per_rad"] for r in rows])
    fit = least_squares(lambda p: j0_factor_model(p, v, k) - y, [1.0, 0.5] + ([] if k else [0.65]))
    kk = k if k is not None else float(fit.x[2])
    betas = np.linspace(0.5, 3.5, 30001)
    curve = j0_factor_model(fit.x, betas / kk, k)
    return {"k_per_vpp": kk, "b_over_gamma": abs(float(fit.x[1])), "peak_beta": float(betas[np.argmax(curve)]),
            "j1_zero_vpp": J1_ZERO / kk, "rms_v_per_rad": float(np.sqrt(np.mean(fit.fun ** 2))), "params": fit.x.tolist()}


def plot(rows: list[dict], k: float, fixed: dict, target: Path) -> None:
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    peak = max(r["c_minus1_v"] for r in rows)
    vv = np.linspace(0.3, 7.0, 600)
    fig, ax = plt.subplots(figsize=(7.2, 4.2), dpi=150)
    for idx, tag in enumerate(("j1zero", "j1zero_r2")):
        sel = [r for r in rows if r["run"].endswith(tag)]
        ax.plot([r["vpp"] for r in sel], [r["c_minus1_v"] / peak for r in sel], "o", ms=4,
                color=WONG_PALETTE[idx], label=f"|c-1| / peak, run {sel[0]['run'][:11]}")
    ref = j1(k * 2.92) ** 2
    ax.plot(vv, j1(k * vv) ** 2 / ref, color=WONG_PALETTE[2], lw=1.2, label="J1(beta)^2, beta/Vpp from J1 zero")
    model = j0_factor_model(fixed["params"], vv, k)
    ax.plot(vv, model / model.max(), "--", color=WONG_PALETTE[3], lw=1.2,
            label=f"J1^2/(1+(b/G)^2 J0^2), b/G={fixed['b_over_gamma']:.2f}")
    for x, name in ((J1_MAX / k, "J1 max"), (J0_ZERO / k, "J0 zero"), (J1_ZERO / k, "J1 zero")):
        ax.axvline(x, color="0.6", lw=0.8, ls=":")
        ax.text(x, 1.04, name, ha="center", fontsize=8, color="0.3")
    ax.set_xlabel("Z drive amplitude (Vpp, DG direct, 5 kHz)")
    ax.set_ylabel("normalized |c-1|")
    ax.set_ylim(0, 1.12)
    ax.set_title(f"Sine control: J1 zero at {J1_ZERO / k:.2f} Vpp gives beta/Vpp = {k:.4f}")
    ax.legend(fontsize=7, loc="center right")
    fig.tight_layout()
    fig.savefig(target)
    plt.close(fig)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--data-root", type=Path, default=None, help="数据根，默认 lab_workflows.common.data_root()")
    parser.add_argument("--out", type=Path, default=HERE / "figures", help="输出目录")
    args = parser.parse_args(argv)
    rows = load_rows(args.data_root or data_root())
    zero = j1_zero_vpp(rows)
    k = J1_ZERO / zero
    peaks = {col: peak_vpp(rows, col) for col in ("c_minus1_v", "kmax_v_per_rad")}
    reference = [r["c_minus1_v"] for r in rows if abs(r["vpp"] - 2.9) < 1e-9]
    fixed, free = fit_slope(rows, k), fit_slope(rows, None)
    result = {
        "source_runs": list(RUNS),
        "j1_zero_vpp": zero,
        "beta_per_vpp": k,
        "peak_vpp": peaks,
        "peak_beta": {col: vpp * k for col, vpp in peaks.items()},
        "predicted_vpp": {"j1_max": J1_MAX / k, "j0_zero": J0_ZERO / k},
        "reference_2p9_c_minus1_v": reference,
        "j0_factor_fit_k_fixed": {key: val for key, val in fixed.items() if key != "params"},
        "j0_factor_fit_k_free": {key: val for key, val in free.items() if key != "params"},
    }
    args.out.mkdir(parents=True, exist_ok=True)
    plot(rows, k, fixed, args.out / "beta_j1zero.png")
    (args.out / "beta_j1zero.json").write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
