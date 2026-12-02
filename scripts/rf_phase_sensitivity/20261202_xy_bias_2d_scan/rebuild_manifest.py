
"""从运行目录重建二维扫描 manifest（按实验参数 X_BIAS_V/Y_BIAS_V/Y_RF_VPP 归点）。

用于首轮失败点被补跑后更新 manifest，避免依赖 lab_client 输出的 raw_tail。
"""
from __future__ import annotations

import argparse
import json
import math
from pathlib import Path

import yaml

_SCRIPT_DIR = Path(__file__).resolve().parent
DATA_ROOT = Path(r"D:\Code\exp_agent_run\data\rf_phase_sensitivity")
GRID_X = (-0.02, -0.01, 0.0, 0.01, 0.02)
GRID_Y = (0.08, 0.09, 0.10, 0.11, 0.12)


def _load_params(run_dir: Path) -> dict | None:
    path = run_dir / "experiment_config.yaml"
    if not path.is_file():
        return None
    try:
        config = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    except Exception:
        return None
    params = config.get("parameters") or {}
    return params if isinstance(params, dict) else None


def rebuild(rf_vpp: float, out_name: str) -> dict:
    candidates: dict[tuple[float, float], tuple[int, float, Path]] = {}
    for run_dir in sorted(DATA_ROOT.glob("*_phase_sensitivity")):
        params = _load_params(run_dir)
        if not params:
            continue
        try:
            rf = float(params.get("Y_RF_VPP"))
            x = float(params.get("X_BIAS_V"))
            y = float(params.get("Y_BIAS_V"))
        except (TypeError, ValueError):
            continue
        if not math.isclose(rf, rf_vpp, rel_tol=0.01):
            continue
        if not any(math.isclose(x, gx, abs_tol=1e-9) for gx in GRID_X):
            continue
        if not any(math.isclose(y, gy, abs_tol=1e-9) for gy in GRID_Y):
            continue
        noise_count = len(list((run_dir / "raw").glob("noise_seg_*_xy.npz")))
        mtime = run_dir.stat().st_mtime
        key = (round(x * 1000.0), round(y * 1000.0))
        previous = candidates.get(key)
        score = (noise_count, mtime)
        if previous is None or score > (previous[0], previous[1]):
            candidates[key] = (noise_count, mtime, run_dir)
    runs = [dict(x_mv=float(kx), y_mv=float(ky), run_dir=str(run_dir))
            for (kx, ky), (noise_count, _mtime, run_dir) in sorted(candidates.items(), key=lambda kv: (kv[0][1], kv[0][0]))]
    manifest = dict(rf_vpp=float(rf_vpp), x_mv=[gx * 1000.0 for gx in GRID_X],
                    y_mv=[gy * 1000.0 for gy in GRID_Y], runs=runs)
    (_SCRIPT_DIR / out_name).write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    return manifest


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="从运行目录重建二维扫描 manifest")
    parser.add_argument("--rf-vpp", type=float, required=True)
    parser.add_argument("--out", required=True)
    args = parser.parse_args(argv)
    manifest = rebuild(args.rf_vpp, args.out)
    print(f"写入 {args.out}：{len(manifest['runs'])} 点")
    for run in manifest["runs"]:
        print(f"  X={run['x_mv']:+5.0f} Y={run['y_mv']:+5.0f} {Path(run['run_dir']).name}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
