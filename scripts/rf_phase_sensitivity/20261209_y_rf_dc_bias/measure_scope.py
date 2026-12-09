"""用 DHO900 CH4 测 Y 射频场直流偏置，CH3 仅作采集同步触发。"""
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

ROOT = Path(__file__).resolve().parents[3]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from hardware_gate import require_hardware_access, runtime_root  # noqa: E402
from oscilloscope import create_oscilloscope, create_scope_acquisition  # noqa: E402
from lab_workflows.common import data_root  # noqa: E402
from lab_workflows.instrument_config import load_device_definitions  # noqa: E402

DEVICE_ID = "rigol_dho900_192_168_124_21"
READ_DELAY_S = 1.5  # 与线圈驱动链路实验一致：STOP 后等待波形缓冲可读
SCALES = (0.0005, 0.001, 0.002, 0.005, 0.01, 0.02, 0.05, 0.1, 0.2, 0.5, 1.0, 2.0, 5.0, 10.0, 20.0)


def snapshot(scope) -> dict:
    return {
        "timebase": scope.get_timebase_scale(),
        "depth": scope.get_memory_depth(),
        "trigger_mode": scope.get_trigger_mode(),
        "trigger_type": scope.get_trigger_type(),
        "trigger_source": scope.get_trigger_source(),
        "trigger_slope": scope.get_trigger_slope(),
        "trigger_level": scope.get_trigger_level(),
        "channels": {
            ch: {
                "state": scope.get_channel_state(ch),
                "scale": scope.get_channel_scale(ch),
                "offset": scope.get_channel_offset(ch),
                "coupling": scope.get_channel_coupling(ch),
                "impedance": scope.get_channel_impedance(ch),
                "probe": scope.get_channel_probe(ch),
            }
            for ch in (3, 4)
        },
    }


def restore(scope, saved: dict) -> list[str]:
    errors = []
    for ch, values in saved.get("channels", {}).items():
        for key, value in values.items():
            try:
                getattr(scope, f"set_channel_{key}")(ch, value)
            except Exception as exc:  # noqa: BLE001 - 恢复必须逐项尝试
                errors.append(f"CH{ch} {key}: {exc}")
    setters = {
        "timebase": scope.set_timebase_scale,
        "depth": scope.set_memory_depth,
        "trigger_mode": scope.set_trigger_mode,
        "trigger_type": scope.set_trigger_type,
        "trigger_source": scope.set_trigger_source,
        "trigger_slope": scope.set_trigger_slope,
        "trigger_level": scope.set_trigger_level,
    }
    for key, value in saved.items():
        if key == "channels":
            continue
        try:
            setters[key](value)
        except Exception as exc:  # noqa: BLE001
            errors.append(f"{key}: {exc}")
    return errors


def wait_stopped(scope, timeout_s: float = 3.0) -> None:
    """先发 STOP，再确认仪器确实停止；RUN 状态不会自行停下。"""
    scope.trigger_stop()
    deadline = time.monotonic() + timeout_s
    while scope.trigger_status() != "Stop":
        if time.monotonic() > deadline:
            raise TimeoutError("示波器 STOP 状态确认超时")
        time.sleep(0.05)


def read_frozen(acq, tdiv: float, channels: list[int], attempts: int = 3) -> dict:
    """读取同一冻结帧；ASCII 分块偶发只回 1 点时重读，不重新触发。"""
    last_error = None
    for _ in range(attempts):
        try:
            return {ch: acq.acquire_channel(ch, tdiv) for ch in channels}
        except (ValueError, TimeoutError, OSError) as exc:
            last_error = exc
            time.sleep(0.2)
    raise last_error if last_error else RuntimeError("冻结帧读取失败")


def freeze_once(scope, acq, tdiv: float, channels: list[int]) -> dict:
    """SINGle 布防后等整帧 STOP；Trig'd 只是触发沿，不是帧完成。"""
    scope.set_trigger_mode("SINGle")
    scope.trigger_run()
    deadline = time.monotonic() + 5.0
    while scope.trigger_status() != "Stop":
        if time.monotonic() > deadline:
            # 始终没有同步沿时才强制触发；触发后继续等 STOP，不提前停止。
            scope.set_trigger_mode("SINGle")
            scope.write(":TFORce")
            deadline = time.monotonic() + 5.0
            while scope.trigger_status() != "Stop":
                if time.monotonic() > deadline:
                    raise TimeoutError("SINGle 强制触发后等待 STOP 超时")
                time.sleep(0.02)
            break
        time.sleep(0.02)
    wait_stopped(scope)
    time.sleep(READ_DELAY_S)
    return read_frozen(acq, tdiv, channels)


def freeze_frame(scope, acq, tdiv: float, channels: list[int], attempts: int = 3) -> dict:
    """冻结并读取一帧；读取失败时重新拍帧，最多尝试三次。"""
    last_error = None
    for _ in range(attempts):
        try:
            return freeze_once(scope, acq, tdiv, channels)
        except (ValueError, TimeoutError, OSError) as exc:
            last_error = exc
            wait_stopped(scope)
            time.sleep(0.2)
    raise last_error if last_error else RuntimeError("冻结帧采集失败")


def wait_stable_depth(scope) -> tuple[float, float]:
    """等待时基/深度改写后固件重算稳定，避免读到旧帧。"""
    previous = None
    stable = 0
    for _ in range(20):
        current = (scope.get_memory_depth().strip(), float(scope.get_sampling_rate()))
        stable = stable + 1 if current == previous else 0
        if stable >= 3:
            return float(scope.get_timebase_scale()), current[1]
        previous = current
        time.sleep(0.2)
    raise TimeoutError("示波器深度/采样率未稳定")


def validate_trigger(values: np.ndarray, label: str) -> None:
    low, high = float(np.min(values)), float(np.max(values))
    p2p = high - low
    if not (-5.0 <= low <= high <= 6.0 and 0.1 <= p2p <= 5.5):
        raise ValueError(f"{label} CH3 幅值异常：{low:g}…{high:g} V")


def validate_ch4(values: np.ndarray, label: str) -> None:
    low, high = float(np.min(values)), float(np.max(values))
    if not (-5.0 <= low <= high <= 5.0 and 0.001 <= high - low <= 5.0):
        raise ValueError(f"{label} CH4 幅值异常：{low:g}…{high:g} V")


def choose_scale(values: np.ndarray) -> float:
    low, high = float(np.min(values)), float(np.max(values))
    p2p = high - low
    required = max(p2p / 6.0, max(abs(low), abs(high)) / 4.5)
    for scale in SCALES:
        if scale >= required:
            return scale
    raise ValueError(f"CH4 信号幅度 {low:g}…{high:g} V 超出示波器量程")


def fit_dc(time_s: np.ndarray, voltage_v: np.ndarray, frequency_hz: float) -> tuple[float, float]:
    columns = [np.ones_like(time_s)]
    for harmonic in (1, 2, 3):
        angle = 2 * np.pi * frequency_hz * harmonic * time_s
        columns.extend((np.sin(angle), np.cos(angle)))
    design = np.column_stack(columns)
    coefficients, _, _, _ = np.linalg.lstsq(design, voltage_v, rcond=None)
    residual = voltage_v - design @ coefficients
    return float(coefficients[0]), float(np.sqrt(np.mean(residual ** 2)))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="DHO900 CH4 直流偏置测量，CH3 同步触发")
    parser.add_argument("--frames", type=int, default=20)
    parser.add_argument("--rf-frequency-hz", type=float, default=5000.0)
    parser.add_argument("--timebase-us-div", type=float, default=100.0)
    parser.add_argument("--depth", type=int, default=10000)
    parser.add_argument("--wait-s", type=float, default=0.01, help="NORMal 触发等待时间，默认 10 ms")
    args = parser.parse_args(argv)
    if args.frames < 3:
        raise ValueError("至少采集 3 帧")

    require_hardware_access("DHO900 CH4 Y 射频直流偏置测量")
    root = runtime_root()
    definition = load_device_definitions(root).get(DEVICE_ID)
    if definition is None:
        raise SystemExit(f"设备库缺少 {DEVICE_ID}")
    scope = create_oscilloscope(definition.to_config())
    saved = None
    scope.connect()
    try:
        saved = snapshot(scope)
        wait_stopped(scope)
        scope.set_channel_state(3, True)
        scope.set_channel_state(4, True)
        scope.set_channel_coupling(3, "DC")
        scope.set_channel_coupling(4, "DC")
        scope.set_channel_scale(3, 2.0)
        scope.set_channel_offset(3, 0.0)
        scope.set_channel_scale(4, 0.05)
        scope.set_channel_offset(4, 0.0)
        scope.set_timebase_scale(args.timebase_us_div * 1e-6)
        scope.set_memory_depth(args.depth)
        wait_stopped(scope)
        tdiv, rate = wait_stable_depth(scope)
        acq = create_scope_acquisition(scope, maximum_points=50_000_000)

        scope.set_trigger_type("EDGE")
        scope.set_trigger_source("C3")
        scope.set_trigger_slope("RISING")
        scope.set_trigger_level(1.0)
        initial = freeze_frame(scope, acq, tdiv, [4])
        # CH3 仅由示波器硬件用于触发，不读取其波形，避免量程切换后的缩放误读。
        trigger_level = 1.0
        ch4_scale = 0.05

        out = data_root(root) / "rf_phase_sensitivity" / "_studies" / "20261209_y_rf_dc_bias_scope" / time.strftime("%m%d_%H%M%S")
        out.mkdir(parents=True, exist_ok=True)
        records = []
        first = None
        for index in range(args.frames):
            frame = freeze_frame(scope, acq, tdiv, [4])
            validate_ch4(frame[4].voltage, f"第 {index + 1} 帧")
            if np.min(frame[4].voltage) <= -4.8 * ch4_scale or np.max(frame[4].voltage) >= 4.8 * ch4_scale:
                raise ValueError(f"第 {index + 1} 帧 CH4 疑似削顶，请增大 {ch4_scale:g} V/div 量程")
            if first is not None and np.array_equal(frame[4].voltage, first[4].voltage):
                raise ValueError(f"第 {index + 1} 帧与首帧完全相同，拒绝把旧帧当新数据")
            ch4 = frame[4]
            dc, residual = fit_dc(ch4.time, ch4.voltage, args.rf_frequency_hz)
            if residual > 0.02:
                raise ValueError(f"第 {index + 1} 帧拟合残差过大：{residual:g} V")
            record = {
                "frame": index,
                "dc_fit_v": dc,
                "mean_v": float(np.mean(ch4.voltage)),
                "median_v": float(np.median(ch4.voltage)),
                "min_v": float(np.min(ch4.voltage)),
                "max_v": float(np.max(ch4.voltage)),
                "p2p_v": float(np.ptp(ch4.voltage)),
                "ac_rms_v": float(np.sqrt(np.mean((ch4.voltage - dc) ** 2))),
                "fit_residual_rms_v": residual,
                "ch3_mean_v": None,
                "ch3_p2p_v": None,
            }
            records.append(record)
            if first is None:
                first = frame
            np.savez_compressed(out / f"frame{index:02d}.npz", t4=ch4.time, v4=ch4.voltage)
            print(f"frame {index + 1}/{args.frames}: DC={dc * 1000:+.3f} mV, p2p={record['p2p_v'] * 1000:.1f} mV", flush=True)

        dc_values = np.array([r["dc_fit_v"] for r in records])
        summary = {
            "device": DEVICE_ID,
            "idn": scope.idn().strip(),
            "frames": args.frames,
            "rf_frequency_hz": args.rf_frequency_hz,
            "timebase_s_div": tdiv,
            "memory_depth": scope.get_memory_depth(),
            "sample_rate_sa_s": rate,
            "ch4_scale_v_div": ch4_scale,
            "ch4_coupling": scope.get_channel_coupling(4),
            "ch4_probe": scope.get_channel_probe(4),
            "ch4_impedance": scope.get_channel_impedance(4),
            "trigger_source": scope.get_trigger_source(),
            "trigger_slope": scope.get_trigger_slope(),
            "trigger_level_v": trigger_level,
            "dc_mean_v": float(np.mean(dc_values)),
            "dc_sem_v": float(np.std(dc_values, ddof=1) / math.sqrt(len(dc_values))),
            "dc_std_v": float(np.std(dc_values, ddof=1)),
            "dc_min_v": float(np.min(dc_values)),
            "dc_max_v": float(np.max(dc_values)),
            "p2p_mean_v": float(np.mean([r["p2p_v"] for r in records])),
            "fit_residual_rms_mean_v": float(np.mean([r["fit_residual_rms_v"] for r in records])),
            "records": records,
            "original_scope_settings": saved,
        }
        (out / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
        np.savetxt(out / "frames.csv", np.array([[r["frame"], r["dc_fit_v"], r["mean_v"], r["p2p_v"], r["fit_residual_rms_v"]] for r in records]),
                   delimiter=",", header="frame,dc_fit_v,mean_v,p2p_v,fit_residual_rms_v", comments="")

        fig, axes = plt.subplots(1, 2, figsize=(11, 4.2), constrained_layout=True)
        axes[0].plot(first[4].time * 1e3, first[4].voltage * 1e3, lw=1)
        axes[0].set(xlabel="Time (ms)", ylabel="CH4 voltage (mV)", title="Y RF field: first frame")
        axes[0].grid(alpha=0.25)
        axes[1].errorbar(np.arange(1, len(dc_values) + 1), dc_values * 1e3,
                         yerr=np.full_like(dc_values, summary["dc_sem_v"] * 1e3), fmt="o", capsize=3)
        axes[1].set(xlabel="Frame", ylabel="Fitted DC (mV)", title=f"DC = {summary['dc_mean_v'] * 1000:+.3f} mV")
        axes[1].grid(alpha=0.25)
        fig.savefig(out / "dc_bias.png", dpi=180)
        plt.close(fig)
        print(json.dumps({"output": str(out), "dc_mean_v": summary["dc_mean_v"], "dc_sem_v": summary["dc_sem_v"],
                          "p2p_mean_v": summary["p2p_mean_v"], "ch4_scale_v_div": ch4_scale}, ensure_ascii=False), flush=True)
        return 0
    finally:
        restore_errors = []
        if saved is not None:
            restore_errors = restore(scope, saved)
        scope.disconnect()
        if restore_errors:
            raise RuntimeError("示波器设置恢复失败: " + "; ".join(restore_errors))


if __name__ == "__main__":
    raise SystemExit(main())
