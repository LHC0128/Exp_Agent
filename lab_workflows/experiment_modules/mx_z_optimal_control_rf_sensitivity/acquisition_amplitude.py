"""带符号 Y RF 幅度扫描与扫描后的噪声采集。"""

from __future__ import annotations

from typing import Any

import numpy as np

from ...experiment_runtime import check_cancelled
from ...steps.dispersion import save_scan
from ...steps.mx_z_optimal_control import (
    rearm_y_rf as _rearm_y_rf,
    validate_y_rf_envelope as _validate_y_rf_envelope,
)
from ..mx_y_rf_sensitivity.scan import build_amplitude_axis
from ..mx_y_rf_sensitivity.workflow import _acquire_noise, _acquire_valid_r_point
from .models import MxZOptimalControlRFParams


def _build_amplitude_axis(params: MxZOptimalControlRFParams) -> Any:
    """运行时从门面解析，保留 acquisition.build_amplitude_axis 打桩语义。"""
    from . import acquisition

    return acquisition.build_amplitude_axis(params)


def _acquire_amplitude_scan(
    params: MxZOptimalControlRFParams,
    run_dir: Any,
    devices: dict[str, Any],
    channels: dict[str, int],
    actual_rate: float,
    device_id: str,
    selected_phase_deg: float,
    *, point_acquirer=None,
) -> None:
    """在选定触发相位上扫描带符号 Y RF 幅度。"""
    point_acquirer = point_acquirer or _acquire_valid_r_point
    axis = _build_amplitude_axis(params)
    summaries: list[dict[str, float]] = []
    hardware: list[dict[str, Any]] = []
    attempts: list[int] = []
    files: list[str] = []
    rf = devices["xy_field"]
    waveform_state = {"mode": "burst_sine"}
    for index, signed_amplitude in enumerate(axis):
        check_cancelled()
        phase_deg = (
            selected_phase_deg
            if signed_amplitude >= 0
            else (selected_phase_deg + 180.0) % 360.0
        )
        print(
            f"Y RF 幅度 {index + 1}/{axis.size}: "
            f"{signed_amplitude:+.6f} Vpp, phase={phase_deg:.3f} deg"
        )
        point_hardware = {
            "hardware_amplitude_vpp": abs(float(signed_amplitude)),
            "hardware_phase_deg": float(phase_deg),
            "dc_offset_v": float(params.y_rf_offset_v),
            "waveform_mode": (
                "dc" if signed_amplitude == 0.0 else "burst_sine"
            ),
            "output_on": bool(
                signed_amplitude != 0.0 or params.y_rf_offset_v != 0.0
            ),
        }
        summary, attempt, filename = point_acquirer(
            params,
            run_dir,
            devices,
            channels,
            file_stem=f"amplitude_{index:04d}",
            metadata={
                "signed_amplitude_vpp": np.float64(signed_amplitude),
                **point_hardware,
            },
            set_y_rf=lambda signed_amplitude=signed_amplitude, phase_deg=phase_deg: _rearm_y_rf(
                rf,
                channels["y_rf"],
                amplitude_vpp=float(signed_amplitude),
                phase_deg=float(phase_deg),
                frequency_hz=params.y_rf_frequency_hz,
                offset_v=params.y_rf_offset_v,
                waveform_state=waveform_state,
            ),
            settle_time_s=params.system_settle_s,
            duration_s=params.response_duration_s,
            actual_rate=actual_rate,
            device_id=device_id,
        )
        summaries.append(summary)
        hardware.append(point_hardware)
        attempts.append(attempt)
        files.append(filename)
    save_scan(run_dir.raw / "amplitude_scan.npz", dict(
        signed_amplitude_vpp=axis,
        hardware_amplitude_vpp=[
            item["hardware_amplitude_vpp"] for item in hardware
        ],
        hardware_phase_deg=[
            item["hardware_phase_deg"] for item in hardware
        ],
        output_on=[item["output_on"] for item in hardware],
        waveform_mode=[item["waveform_mode"] for item in hardware],
        y_rf_dc_offset_v=np.float64(params.y_rf_offset_v),
        x_dc_field_v=np.float64(params.x_dc_field_v),
        r_mean_v=[item["r_mean_v"] for item in summaries],
        r_scalar_mean_v=[
            item["r_scalar_mean_v"] for item in summaries
        ],
        r_std_v=[item["r_std_v"] for item in summaries],
        accepted_attempt_index=attempts,
        accepted_file=files,
        selected_y_rf_phase_deg=np.float64(selected_phase_deg),
        actual_rate_sa_s=np.float64(summaries[0].get("actual_rate_sa_s", actual_rate)),
    ))


def _acquire_control_noise(
    params: MxZOptimalControlRFParams,
    run_dir: Any,
    devices: dict[str, Any],
    channels: dict[str, int],
    device_id: str,
    selected_phase_deg: float,
    *, noise_acquirer=None,
) -> float:
    """在幅度扫描后，按配置采集带 RF 或纯 DC 补偿下的噪声。"""
    amplitude_vpp = (
        float(params.noise_rf_amplitude_vpp) if params.noise_rf_enabled else 0.0
    )
    if not np.isfinite(amplitude_vpp) or amplitude_vpp < 0.0:
        raise ValueError("NOISE_RF_AMPLITUDE_VPP 必须是非负有限数值")
    _validate_y_rf_envelope(params.y_rf_offset_v, amplitude_vpp)
    rf_enabled = amplitude_vpp > 0.0
    phase_deg = float(selected_phase_deg) % 360.0
    # 幅度扫描的末点决定当前是否需要从纯 DC 恢复 Burst 正弦。
    waveform_state = {
        "mode": "dc" if params.y_rf_amp_stop_vpp == 0.0 else "burst_sine"
    }
    metadata = {
        "y_rf_enabled": rf_enabled,
        "y_rf_amplitude_vpp": amplitude_vpp,
        "y_rf_frequency_hz": float(params.y_rf_frequency_hz),
        "y_rf_burst_phase_deg": phase_deg,
        "y_rf_dc_v": float(params.y_rf_offset_v),
        "y_rf_output_on": bool(rf_enabled or params.y_rf_offset_v != 0.0),
    }
    run_dir.update_config(noise_rf=metadata)

    def set_noise_rf() -> None:
        _rearm_y_rf(
            devices["xy_field"],
            channels["y_rf"],
            amplitude_vpp=amplitude_vpp,
            phase_deg=phase_deg,
            frequency_hz=params.y_rf_frequency_hz,
            offset_v=params.y_rf_offset_v,
            waveform_state=waveform_state,
        )

    return (noise_acquirer or _acquire_noise)(
        params,
        run_dir,
        devices,
        channels,
        device_id,
        set_y_rf_off_state=set_noise_rf,
        y_rf_dc_v=params.y_rf_offset_v,
        y_rf_output_on=metadata["y_rf_output_on"],
        noise_metadata=metadata,
        noise_label=(
            f"Y RF 开启噪声（{amplitude_vpp:g} Vpp）"
            if rf_enabled else "零 Y RF 噪声"
        ),
        settle_time_s=params.system_settle_s if rf_enabled else 0.0,
    )
