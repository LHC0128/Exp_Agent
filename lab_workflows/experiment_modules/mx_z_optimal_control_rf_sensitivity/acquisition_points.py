"""相位/幅度扫描点的通用采集与保存；温控恢复后才写盘。"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import numpy as np

from ...steps.acquisition_window import DeferredAcquisitionWrites
from ...steps.dispersion import save_scan
from ..mx_y_rf_sensitivity.acquisition import acquire_rxy, summarize_rxy
from ..mx_y_rf_sensitivity.workflow import RPointQualityError, _temperature_gated_acquire
from .models import MxZOptimalControlRFParams


def _save_rxy_point(
    path: Path,
    payload: dict[str, np.ndarray],
    metadata: dict[str, Any],
    actual_rate: float,
) -> dict[str, float]:
    """保存单个正交校相点的同步 R/X/Y 及质量统计。"""
    summary = summarize_rxy(payload)
    save_scan(path, dict(
        time_s=payload["time_s"],
        r_v=payload["r"],
        x_v=payload["x"],
        y_v=payload["y"],
        actual_rate_sa_s=payload.get("actual_rate_Sa_s", np.float64(actual_rate)),
        **metadata,
        **{
            key: np.float64(value) if isinstance(value, float) else value
            for key, value in summary.items()
        },
     **{key: value for key, value in payload.items() if key not in {"time_s", "r", "x", "y"}}))
    return summary


def _acquire_valid_rxy_point(
    params: MxZOptimalControlRFParams,
    run_dir: Any,
    devices: dict[str, Any],
    channels: dict[str, int],
    *,
    file_stem: str,
    metadata: dict[str, Any],
    set_y_rf: Any,
    settle_time_s: float,
    duration_s: float,
    actual_rate: float,
    device_id: str,
    reader=None, gated_acquire=None,
) -> tuple[dict[str, float], int, str]:
    """采集一个 R/X/Y 点；复噪声超限时完整保存并重采。"""
    reader = reader or acquire_rxy
    gated_acquire = gated_acquire or _temperature_gated_acquire
    hf2 = devices["hf2"]
    for attempt in range(params.r_point_max_attempts):
        checker = devices.get("_compliance_checker")
        if checker is not None:
            checker(f"{file_stem} 采集前")
        with DeferredAcquisitionWrites() as pending:
            def acquire_and_buffer():
                payload = reader(
                        hf2,
                        device_id=device_id,
                        demod_idx=params.demod_idx,
                        actual_rate_sa_s=actual_rate, requested_rate_sa_s=params.response_rate_sa_s,
                        duration_s=duration_s,
                    )
                summary = summarize_rxy(payload)
                accepted = (
                    summary["complex_std_v"]
                    <= params.r_bad_point_std_threshold_v
                )
                filename = f"{file_stem}_attempt_{attempt:02d}.npz"
                pending.add(_save_rxy_point,
                    run_dir.raw / filename,
                    payload,
                    {
                        **metadata,
                        "attempt_index": np.int64(attempt),
                        "quality_accepted": np.uint8(accepted),
                        "complex_std_threshold_v": np.float64(
                            params.r_bad_point_std_threshold_v
                        ),
                    },
                    actual_rate,
                )
                return payload
            payload = gated_acquire(
                params,
                devices,
                channels,
                set_y_rf=set_y_rf,
                settle_time_s=settle_time_s,
                acquire=acquire_and_buffer,
            )
        summary = summarize_rxy(payload)
        if checker is not None:
            checker(f"{file_stem} 采集后")
        accepted = (
            summary["complex_std_v"]
            <= params.r_bad_point_std_threshold_v
        )
        filename = f"{file_stem}_attempt_{attempt:02d}.npz"
        print(
            f"  X/Y 质量 {attempt + 1}/{params.r_point_max_attempts}: "
            f"complex_std={summary['complex_std_v']:.6g} V, "
            f"{'接受' if accepted else '拒绝并重采'}"
        )
        if accepted:
            return {**summary, "actual_rate_sa_s": float(payload.get("actual_rate_Sa_s", actual_rate))}, attempt, filename
    raise RPointQualityError(
        f"{file_stem} 连续 {params.r_point_max_attempts} 次 "
        f"复噪声超过 {params.r_bad_point_std_threshold_v:.6g} V"
    )


def _rxy_summary_arrays(
    summaries: list[dict[str, float]],
) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """提取跨相位检测所需的 X/Y 均值和复噪声。"""
    return (
        np.asarray([item["x_mean_v"] for item in summaries], dtype=float),
        np.asarray([item["y_mean_v"] for item in summaries], dtype=float),
        np.asarray(
            [item["complex_std_v"] for item in summaries],
            dtype=float,
        ),
    )
