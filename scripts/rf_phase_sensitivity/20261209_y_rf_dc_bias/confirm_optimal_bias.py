"""在标准工作点和三个最优 Y 偏置点确认 CH4 的 VAVG/VPP。"""
from __future__ import annotations

import argparse
import json
import math
from pathlib import Path
import sys
import time

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

import measure_rf_offset_vs_amplitude as scan  # noqa: E402
import measure_scope as ms  # noqa: E402
from hardware_gate import require_hardware_access, runtime_root  # noqa: E402
from oscilloscope import create_oscilloscope  # noqa: E402
from lab_workflows.common import data_root, load_mapping, load_safety_limits, validate_safety_limit  # noqa: E402
from lab_workflows.devices import create_lockin  # noqa: E402
from lab_workflows.instrument_config import load_device_definitions  # noqa: E402

POINTS = ((0, 0), (500, 105), (300, 140), (600, 160), (1000, 180), (500, 105), (0, 0))


def configure_output(lockin, dev: str, *, vpp_mv: int, bias_mv: int, safety_key: str, limits) -> None:
    vpk = vpp_mv / 2000.0
    bias_v = bias_mv / 1000.0
    for value in (bias_v, bias_v - vpk, bias_v + vpk):
        validate_safety_limit(safety_key, value, limits)
    lockin.set_int(f"/{dev}/sigouts/0/on", 0)
    lockin.set_double(f"/{dev}/sigouts/0/range", 1.0)
    lockin.set_double(f"/{dev}/sigouts/0/offset", bias_v)
    lockin.set_double(f"/{dev}/mods/0/carrier/amplitude", vpk)
    lockin.set_int(f"/{dev}/mods/0/sidebands/0/enable", 0)
    lockin.set_int(f"/{dev}/mods/0/sidebands/1/enable", 0)
    lockin.set_int(f"/{dev}/mods/0/carrier/enable", 1)
    lockin.set_int(f"/{dev}/mods/0/output", 1)
    lockin.set_int(f"/{dev}/mods/0/enable", 1)
    lockin.set_int(f"/{dev}/sigouts/0/on", 1)
    lockin.sync()
    if not math.isclose(float(lockin.get_double(f"/{dev}/sigouts/0/offset")), bias_v, abs_tol=1e-6):
        raise RuntimeError("Y 偏置回读不符")
    if not math.isclose(float(lockin.get_double(f"/{dev}/mods/0/carrier/amplitude")), vpk, abs_tol=1e-6):
        raise RuntimeError("RF 幅度回读不符")


def measure_point(scope, *, vpp_mv: int, bias_mv: int, frames: int) -> dict:
    averages = []
    peaks = []
    scope.write(":MEASure:ITEM VAVG,CHANnel4")
    scope.write(":MEASure:ITEM VPP,CHANnel4")
    for index in range(frames):
        scan.freeze_only(scope)
        average_v = float(scope.query(":MEASure:ITEM? VAVG,CHANnel4"))
        p2p_v = float(scope.query(":MEASure:ITEM? VPP,CHANnel4"))
        if not (math.isfinite(average_v) and math.isfinite(p2p_v)) or abs(average_v) > 2.0 or p2p_v < 0 or p2p_v > 2.0:
            raise ValueError(f"内置测量异常: VAVG={average_v:g}, VPP={p2p_v:g}")
        averages.append(average_v)
        peaks.append(p2p_v)
        print(f"  {vpp_mv:4d} mVpp / Y {bias_mv:+4d} mV frame {index + 1}/{frames}: VAVG={average_v * 1000:+.4f} mV, VPP={p2p_v * 1000:.4f} mV", flush=True)
    values = np.asarray(averages)
    return {
        "vpp_mv": vpp_mv,
        "bias_mv": bias_mv,
        "frames": frames,
        "vavg_mean_v": float(np.mean(values)),
        "vavg_sem_v": float(np.std(values, ddof=1) / math.sqrt(len(values))),
        "vavg_std_v": float(np.std(values, ddof=1)),
        "vpp_mean_v": float(np.mean(peaks)),
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="标准点与最优 Y 偏置点确认测量")
    parser.add_argument("--frames", type=int, default=10)
    parser.add_argument("--settle-s", type=float, default=5.0)
    args = parser.parse_args(argv)
    if args.frames < 3:
        raise ValueError("至少采集 3 帧")

    require_hardware_access("标准点与最优 Y 偏置点确认")
    root = runtime_root()
    scope_def = load_device_definitions(root).get(scan.SCOPE_ID)
    mapping = load_mapping(root)
    lockin_key = next((key for key in ("lockin_demod1", "lockin_rxy_1", "lockin_xy") if key in mapping), None)
    if lockin_key is None:
        raise RuntimeError("映射缺少锁相 Demod1 键")
    lockin_cfg = mapping[lockin_key]
    limits = load_safety_limits(root)
    safety_key = f"{lockin_cfg.get('device_library_id') or lockin_cfg.get('device_id')}_signal_output_0"

    scope = create_oscilloscope(scope_def.to_config())
    lockin = create_lockin(lockin_cfg)
    saved_scope = None
    saved_mfli = None
    scope.connect()
    lockin.connect()
    try:
        saved_scope = ms.snapshot(scope)
        saved_mfli = scan.mfli_snapshot(lockin)
        dev = lockin.device_id
        ms.wait_stopped(scope)
        scope.set_channel_state(3, True)
        scope.set_channel_state(4, True)
        scope.set_channel_coupling(3, "DC")
        scope.set_channel_coupling(4, "DC")
        scope.set_channel_scale(3, 2.0)
        scope.set_channel_offset(3, 0.0)
        scope.set_channel_scale(4, 0.2)
        scope.set_channel_offset(4, 0.0)
        scope.set_timebase_scale(100e-6)
        scope.set_memory_depth(10000)
        ms.wait_stopped(scope)
        ms.wait_stable_depth(scope)
        scope.set_trigger_type("EDGE")
        scope.set_trigger_source("C3")
        scope.set_trigger_slope("RISING")
        scope.set_trigger_level(1.0)

        out = data_root(root) / "rf_phase_sensitivity" / "_studies" / "20261209_optimal_bias_confirmation" / time.strftime("%m%d_%H%M%S")
        out.mkdir(parents=True, exist_ok=True)
        results = []
        for vpp_mv, bias_mv in POINTS:
            print(f"开始 {vpp_mv} mVpp / Y {bias_mv:+d} mV，稳定 {args.settle_s:g} s", flush=True)
            configure_output(lockin, dev, vpp_mv=vpp_mv, bias_mv=bias_mv, safety_key=safety_key, limits=limits)
            time.sleep(args.settle_s)
            results.append(measure_point(scope, vpp_mv=vpp_mv, bias_mv=bias_mv, frames=args.frames))
            lockin.set_int(f"/{dev}/sigouts/0/on", 0)

        summary = {
            "lockin_key": lockin_key,
            "original_mfli": saved_mfli,
            "original_scope": saved_scope,
            "settle_s": args.settle_s,
            "results": results,
            "standard_repeat_difference_mv": float((results[5]["vavg_mean_v"] - results[1]["vavg_mean_v"]) * 1000),
            "zero_repeat_difference_mv": float((results[6]["vavg_mean_v"] - results[0]["vavg_mean_v"]) * 1000),
        }
        (out / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
        np.savetxt(out / "confirmation.csv", np.array([[r["vpp_mv"], r["bias_mv"], r["vavg_mean_v"] * 1000, r["vavg_sem_v"] * 1000, r["vpp_mean_v"] * 1000] for r in results]),
                   delimiter=",", header="RF_mVpp,Y_bias_mV,VAVG_mV,VAVG_SEM_mV,VPP_mV", comments="")
        labels = [f"{r['vpp_mv']}/{r['bias_mv']:+d}" for r in results]
        fig, axes = plt.subplots(1, 2, figsize=(12, 4.2), constrained_layout=True)
        axes[0].errorbar(np.arange(len(results)), [r["vavg_mean_v"] * 1000 for r in results],
                         yerr=[r["vavg_sem_v"] * 1000 for r in results], fmt="o", capsize=3)
        axes[0].set_xticks(np.arange(len(results)), labels, rotation=35)
        axes[0].set(xlabel="RF mVpp / Y bias mV", ylabel="VAVG (mV)", title="CH4 average vs working point")
        axes[0].grid(alpha=0.25)
        axes[1].plot(np.arange(len(results)), [r["vpp_mean_v"] * 1000 for r in results], "o-")
        axes[1].set_xticks(np.arange(len(results)), labels, rotation=35)
        axes[1].set(xlabel="RF mVpp / Y bias mV", ylabel="VPP (mV)", title="CH4 peak-to-peak vs working point")
        axes[1].grid(alpha=0.25)
        fig.savefig(out / "optimal_bias_confirmation.png", dpi=180)
        plt.close(fig)
        print(json.dumps({"output": str(out), "standard_repeat_difference_mv": summary["standard_repeat_difference_mv"],
                          "zero_repeat_difference_mv": summary["zero_repeat_difference_mv"]}, ensure_ascii=False), flush=True)
        return 0
    finally:
        errors = []
        if saved_mfli is not None:
            errors.extend(scan.restore_mfli(lockin, saved_mfli))
        if saved_scope is not None:
            errors.extend(ms.restore(scope, saved_scope))
        lockin.disconnect()
        scope.disconnect()
        if errors:
            raise RuntimeError("收尾恢复失败: " + "; ".join(errors))


if __name__ == "__main__":
    raise SystemExit(main())
