"""扫描 Y RF 幅度，检验信号源寄生直流偏置是否随幅度变化。"""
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

import measure_scope as ms  # noqa: E402
from hardware_gate import require_hardware_access, runtime_root  # noqa: E402
from oscilloscope import create_oscilloscope, create_scope_acquisition  # noqa: E402
from lab_workflows.common import data_root, load_mapping, load_safety_limits, validate_safety_limit  # noqa: E402
from lab_workflows.devices import create_lockin  # noqa: E402
from lab_workflows.instrument_config import load_device_definitions  # noqa: E402

SCOPE_ID = "rigol_dho900_192_168_124_21"
LOCKIN_KEYS = ("lockin_rxy_1", "lockin_xy")
AMPLITUDES_MV = (0, 10, 50, 150, 300, 600, 1000, 300, 0)
SCOPES = (0.0005, 0.001, 0.002, 0.005, 0.01, 0.02, 0.05, 0.1, 0.2, 0.5, 1.0, 2.0, 5.0, 10.0, 20.0)


def choose_scope_scale(vpp_mv: int) -> float:
    """按 RF 峰峰值保留约 6 格动态范围；零幅度时用 5 mV/div。"""
    required = max(vpp_mv / 1000.0 / 6.0, 0.005)
    return next(scale for scale in SCOPES if scale >= required)


def mfli_snapshot(lockin) -> dict:
    dev = lockin.device_id
    return {
        "output_on": int(lockin.get_int(f"/{dev}/sigouts/0/on")),
        "range_v": float(lockin.get_double(f"/{dev}/sigouts/0/range")),
        "offset_v": float(lockin.get_double(f"/{dev}/sigouts/0/offset")),
        "mod_enable": int(lockin.get_int(f"/{dev}/mods/0/enable")),
        "mod_output": int(lockin.get_int(f"/{dev}/mods/0/output")),
        "carrier_enable": int(lockin.get_int(f"/{dev}/mods/0/carrier/enable")),
        "carrier_vpk": float(lockin.get_double(f"/{dev}/mods/0/carrier/amplitude")),
        "sideband0_enable": int(lockin.get_int(f"/{dev}/mods/0/sidebands/0/enable")),
        "sideband1_enable": int(lockin.get_int(f"/{dev}/mods/0/sidebands/1/enable")),
    }


def restore_mfli(lockin, saved: dict) -> list[str]:
    dev = lockin.device_id
    errors = []
    try:
        lockin.set_int(f"/{dev}/sigouts/0/on", 0)
        lockin.set_double(f"/{dev}/mods/0/carrier/amplitude", float(saved["carrier_vpk"]))
        lockin.set_double(f"/{dev}/sigouts/0/offset", float(saved["offset_v"]))
        lockin.set_double(f"/{dev}/sigouts/0/range", float(saved["range_v"]))
        lockin.set_int(f"/{dev}/mods/0/sidebands/0/enable", int(saved["sideband0_enable"]))
        lockin.set_int(f"/{dev}/mods/0/sidebands/1/enable", int(saved["sideband1_enable"]))
        lockin.set_int(f"/{dev}/mods/0/carrier/enable", int(saved["carrier_enable"]))
        lockin.set_int(f"/{dev}/mods/0/output", int(saved["mod_output"]))
        lockin.set_int(f"/{dev}/mods/0/enable", int(saved["mod_enable"]))
        lockin.set_int(f"/{dev}/sigouts/0/on", int(saved["output_on"]))
        lockin.sync()
    except Exception as exc:  # noqa: BLE001
        errors.append(f"恢复 MFLI 失败: {exc}")
    return errors


def force_mfli_safe_off(lockin) -> list[str]:
    dev = lockin.device_id
    errors = []
    for path, value in ((f"/{dev}/sigouts/0/on", 0),
                        (f"/{dev}/mods/0/sidebands/0/enable", 0),
                        (f"/{dev}/mods/0/sidebands/1/enable", 0),
                        (f"/{dev}/mods/0/carrier/amplitude", 0.0),
                        (f"/{dev}/mods/0/output", 0),
                        (f"/{dev}/mods/0/enable", 0),
                        (f"/{dev}/sigouts/0/offset", 0.0)):
        try:
            if isinstance(value, int):
                lockin.set_int(path, value)
            else:
                lockin.set_double(path, value)
        except Exception as exc:  # noqa: BLE001
            errors.append(f"{path}: {exc}")
    try:
        lockin.sync()
    except Exception as exc:  # noqa: BLE001
        errors.append(f"sync: {exc}")
    return errors


def freeze_only(scope) -> None:
    """冻结一帧并等待 STOP 后缓冲可读；不读取 ASCII 波形。"""
    scope.set_trigger_mode("SINGle")
    scope.trigger_run()
    deadline = time.monotonic() + 5.0
    while scope.trigger_status() != "Stop":
        if time.monotonic() > deadline:
            scope.set_trigger_mode("SINGle")
            scope.write(":TFORce")
            deadline = time.monotonic() + 5.0
            while scope.trigger_status() != "Stop":
                if time.monotonic() > deadline:
                    raise TimeoutError("SINGle 强制触发后等待 STOP 超时")
                time.sleep(0.02)
            break
        time.sleep(0.02)
    ms.wait_stopped(scope)
    time.sleep(ms.READ_DELAY_S)


def measure_amplitude(scope, acq, tdiv: float, vpp_mv: int, frames: int, out: Path, scale_v_div: float) -> dict:
    amplitudes = []
    peak_to_peak = []
    scope.write(":MEASure:ITEM VAVG,CHANnel4")
    scope.write(":MEASure:ITEM VPP,CHANnel4")
    for index in range(frames):
        freeze_only(scope)
        average_v = float(scope.query(":MEASure:ITEM? VAVG,CHANnel4"))
        p2p_v = float(scope.query(":MEASure:ITEM? VPP,CHANnel4"))
        if not (math.isfinite(average_v) and math.isfinite(p2p_v)) or abs(average_v) > 2.0 or p2p_v < 0 or p2p_v > 2.0:
            raise ValueError(f"{vpp_mv} mVpp 第 {index + 1} 帧内置测量异常: VAVG={average_v:g}, VPP={p2p_v:g}")
        amplitudes.append(average_v)
        peak_to_peak.append(p2p_v)
        print(f"  {vpp_mv:4d} mVpp frame {index + 1}/{frames}: DC={average_v * 1000:+.4f} mV, VPP={p2p_v * 1000:.4f} mV", flush=True)
    values = np.asarray(amplitudes)
    return {
        "vpp_mv": int(vpp_mv),
        "frames": int(frames),
        "scope_scale_v_div": float(scale_v_div),
        "dc_mean_v": float(np.mean(values)),
        "dc_sem_v": float(np.std(values, ddof=1) / math.sqrt(len(values))),
        "dc_std_v": float(np.std(values, ddof=1)),
        "dc_min_v": float(np.min(values)),
        "dc_max_v": float(np.max(values)),
        "p2p_mean_v": float(np.mean(peak_to_peak)),
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Y RF 幅度—直流偏置扫描")
    parser.add_argument("--frames", type=int, default=10)
    parser.add_argument("--settle-s", type=float, default=1.0)
    parser.add_argument("--inspect-only", action="store_true", help="只读打印 MFLI/示波器状态，不写任何设置")
    parser.add_argument("--restore-standard", action="store_true", help="扫描前先恢复 Y=+105 mV、RF=500 mVpp 标准工作点")
    parser.add_argument("--fixed-scale-v-div", type=float, default=None, help="所有幅度使用固定 CH4 量程，排除自动量程伪影")
    args = parser.parse_args(argv)
    if args.frames < 3:
        raise ValueError("至少采集 3 帧")

    require_hardware_access("Y RF 幅度—直流偏置扫描")
    root = runtime_root()
    scope_def = load_device_definitions(root).get(SCOPE_ID)
    mapping = load_mapping(root)
    lockin_key = next((key for key in LOCKIN_KEYS if key in mapping), None)
    if lockin_key is None:
        raise RuntimeError(f"映射缺少 Y 射频锁相键: {LOCKIN_KEYS}")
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
        if args.restore_standard:
            dev = lockin.device_id
            for value in (0.105, 0.105 - 0.25, 0.105 + 0.25):
                validate_safety_limit(safety_key, value, limits)
            lockin.set_int(f"/{dev}/sigouts/0/on", 0)
            lockin.set_double(f"/{dev}/sigouts/0/range", 1.0)
            lockin.set_double(f"/{dev}/sigouts/0/offset", 0.105)
            lockin.set_double(f"/{dev}/mods/0/carrier/amplitude", 0.25)
            lockin.set_int(f"/{dev}/mods/0/sidebands/0/enable", 0)
            lockin.set_int(f"/{dev}/mods/0/sidebands/1/enable", 0)
            lockin.set_int(f"/{dev}/mods/0/carrier/enable", 1)
            lockin.set_int(f"/{dev}/mods/0/output", 1)
            lockin.set_int(f"/{dev}/mods/0/enable", 1)
            lockin.set_int(f"/{dev}/sigouts/0/on", 1)
            lockin.sync()
        saved_scope = ms.snapshot(scope)
        saved_mfli = mfli_snapshot(lockin)
        if args.inspect_only:
            scope.write(":MEASure:ITEM VAVG,CHANnel4")
            average_v = float(scope.query(":MEASure:ITEM? VAVG,CHANnel4"))
            scope.write(":MEASure:ITEM VPP,CHANnel4")
            p2p_v = float(scope.query(":MEASure:ITEM? VPP,CHANnel4"))
            print(json.dumps({"mfli": saved_mfli, "scope": saved_scope,
                              "ch4_builtin_average_v": average_v, "ch4_builtin_p2p_v": p2p_v},
                             ensure_ascii=False, indent=2), flush=True)
            return 0
        dev = lockin.device_id
        validate_safety_limit(safety_key, 0.0, limits)
        lockin.set_int(f"/{dev}/sigouts/0/on", 0)
        lockin.set_double(f"/{dev}/sigouts/0/offset", 0.0)
        lockin.set_double(f"/{dev}/sigouts/0/range", 1.0)
        lockin.set_double(f"/{dev}/mods/0/carrier/amplitude", 0.0)
        lockin.set_int(f"/{dev}/mods/0/sidebands/0/enable", 0)
        lockin.set_int(f"/{dev}/mods/0/sidebands/1/enable", 0)
        lockin.set_int(f"/{dev}/mods/0/carrier/enable", 1)
        lockin.set_int(f"/{dev}/mods/0/output", 1)
        lockin.set_int(f"/{dev}/mods/0/enable", 1)
        lockin.sync()
        if not math.isclose(float(lockin.get_double(f"/{dev}/sigouts/0/offset")), 0.0, abs_tol=1e-9):
            raise RuntimeError("Y 偏置未回读为 0 V，拒绝扫描")

        ms.wait_stopped(scope)
        scope.set_channel_state(3, True)
        scope.set_channel_state(4, True)
        scope.set_channel_coupling(3, "DC")
        scope.set_channel_coupling(4, "DC")
        scope.set_channel_scale(3, 2.0)
        scope.set_channel_offset(3, 0.0)
        scope.set_channel_scale(4, 0.005)
        scope.set_channel_offset(4, 0.0)
        scope.set_timebase_scale(100e-6)
        scope.set_memory_depth(10000)
        ms.wait_stopped(scope)
        tdiv, rate = ms.wait_stable_depth(scope)
        scope.set_trigger_type("EDGE")
        scope.set_trigger_source("C3")
        scope.set_trigger_slope("RISING")
        scope.set_trigger_level(1.0)
        acq = create_scope_acquisition(scope, maximum_points=50_000_000)

        out = data_root(root) / "rf_phase_sensitivity" / "_studies" / "20261209_rf_offset_vs_amplitude" / time.strftime("%m%d_%H%M%S")
        out.mkdir(parents=True, exist_ok=True)
        results = []
        dev = lockin.device_id
        for vpp_mv in AMPLITUDES_MV:
            vpk = vpp_mv / 2000.0
            for value in (0.0, -vpk, vpk):
                validate_safety_limit(safety_key, value, limits)
            lockin.set_int(f"/{dev}/sigouts/0/on", 0)
            lockin.set_double(f"/{dev}/mods/0/carrier/amplitude", vpk)
            lockin.sync()
            actual = float(lockin.get_double(f"/{dev}/mods/0/carrier/amplitude"))
            if not math.isclose(actual, vpk, abs_tol=1e-6):
                raise RuntimeError(f"RF 幅度回读不符: 目标 {vpk:g} Vpk，实际 {actual:g} Vpk")
            lockin.set_int(f"/{dev}/sigouts/0/on", 1)
            time.sleep(args.settle_s)
            print(f"开始 {vpp_mv} mVpp（回读 {actual * 2000:g} mVpp）", flush=True)
            if args.fixed_scale_v_div is not None:
                scale_v_div = float(args.fixed_scale_v_div)
                scope.set_channel_scale(4, scale_v_div)
                time.sleep(0.3)
                result = measure_amplitude(scope, acq, tdiv, vpp_mv, args.frames, out, scale_v_div)
            else:
                scale_index = SCOPES.index(choose_scope_scale(vpp_mv))
                for _ in range(len(SCOPES) - scale_index):
                    scale_v_div = SCOPES[scale_index]
                    scope.set_channel_scale(4, scale_v_div)
                    time.sleep(0.3)
                    try:
                        result = measure_amplitude(scope, acq, tdiv, vpp_mv, args.frames, out, scale_v_div)
                        break
                    except ValueError as exc:
                        if "削顶" not in str(exc) or scale_index + 1 >= len(SCOPES):
                            raise
                        scale_index += 1
                        print(f"  CH4 增大量程到 {SCOPES[scale_index]:g} V/div 后重测", flush=True)
                else:
                    raise RuntimeError("CH4 量程重试耗尽")
            result["scope_scale_readback_v_div"] = float(scope.get_channel_scale(4))
            results.append(result)
            lockin.set_int(f"/{dev}/sigouts/0/on", 0)

        unique = results[:7]
        x = np.array([r["vpp_mv"] for r in unique], dtype=float)
        y = np.array([r["dc_mean_v"] for r in unique]) * 1000.0
        slope, intercept = np.polyfit(x, y, 1)
        zero_mean = float(results[0]["dc_mean_v"] * 1000.0)
        slope_zero = float(np.polyfit(x, y - zero_mean, 1)[0])
        summary = {
            "device": SCOPE_ID,
            "lockin_key": lockin_key,
            "lockin": lockin_cfg,
            "original_mfli": saved_mfli,
            "original_scope": saved_scope,
            "frames_per_amplitude": args.frames,
            "y_bias_set_v": 0.0,
            "results": results,
            "linear_fit": {
                "model": "DC_mV = intercept + slope * RF_mVpp",
                "slope_mv_per_mvpp": float(slope),
                "intercept_mv": float(intercept),
                "slope_through_zero_mv_per_mvpp": slope_zero,
                "zero_amplitude_dc_mv": zero_mean,
            },
            "repeat_300_difference_mv": float((results[7]["dc_mean_v"] - results[4]["dc_mean_v"]) * 1000.0),
            "repeat_zero_difference_mv": float((results[8]["dc_mean_v"] - results[0]["dc_mean_v"]) * 1000.0),
        }
        (out / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
        np.savetxt(out / "amplitude_scan.csv", np.array([[r["vpp_mv"], r["dc_mean_v"] * 1000, r["dc_sem_v"] * 1000, r["p2p_mean_v"] * 1000, r["scope_scale_v_div"]] for r in results]),
                   delimiter=",", header="RF_mVpp,DC_mV,DC_SEM_mV,p2p_mV,scope_scale_v_div", comments="")

        fig, axes = plt.subplots(1, 2, figsize=(11, 4.2), constrained_layout=True)
        axes[0].errorbar(x, y, yerr=[r["dc_sem_v"] * 1000 for r in unique], fmt="o", capsize=3)
        axes[0].plot(x, intercept + slope * x, "--", label=f"slope={slope:.5f} mV/mVpp")
        axes[0].set(xlabel="RF amplitude (mVpp)", ylabel="CH4 DC (mV)", title="DC offset vs RF amplitude")
        axes[0].grid(alpha=0.25)
        axes[0].legend()
        axes[1].errorbar(x, y - zero_mean, yerr=[r["dc_sem_v"] * 1000 for r in unique], fmt="o", capsize=3)
        axes[1].plot(x, slope_zero * x, "--", label=f"slope={slope_zero:.5f} mV/mVpp")
        axes[1].set(xlabel="RF amplitude (mVpp)", ylabel="DC - DC(0) (mV)", title="Amplitude-dependent offset")
        axes[1].grid(alpha=0.25)
        axes[1].legend()
        fig.savefig(out / "rf_offset_vs_amplitude.png", dpi=180)
        plt.close(fig)
        print(json.dumps({"output": str(out), "linear_fit": summary["linear_fit"],
                          "repeat_300_difference_mv": summary["repeat_300_difference_mv"],
                          "repeat_zero_difference_mv": summary["repeat_zero_difference_mv"]}, ensure_ascii=False), flush=True)
        return 0
    finally:
        errors = []
        if saved_mfli is not None and not args.inspect_only:
            errors.extend(restore_mfli(lockin, saved_mfli))
            restored = mfli_snapshot(lockin)
            if not math.isclose(restored["carrier_vpk"], saved_mfli["carrier_vpk"], abs_tol=1e-6):
                errors.extend(force_mfli_safe_off(lockin))
        if saved_scope is not None and not args.inspect_only:
            errors.extend(ms.restore(scope, saved_scope))
        lockin.disconnect()
        scope.disconnect()
        if errors:
            raise RuntimeError("收尾恢复失败: " + "; ".join(errors))


if __name__ == "__main__":
    raise SystemExit(main())
