"""Z 剩磁相位扫描与 Y RF 正交校相的逐点采集。"""

from __future__ import annotations

from typing import Any

import numpy as np

from ...experiment_runtime import check_cancelled
from ...steps import configure_fixed_dc_field
from ...steps.mx_z_optimal_control import rearm_y_rf as _rearm_y_rf
from .models import MxZOptimalControlRFParams
from .phase import paired_phase_order


def _rearm_control(*args: Any, **kwargs: Any) -> Any:
    """运行时从门面解析，保留 acquisition._rearm_control 打桩语义。"""
    from . import acquisition

    return acquisition._rearm_control(*args, **kwargs)


def _phase_scan_axis(
    params: MxZOptimalControlRFParams,
) -> tuple[np.ndarray, bool, str, str]:
    """按校相幅度选择剩磁控制相位轴或 Y RF 正交校相轴。"""
    residual_mode = params.phase_cal_rf_amplitude_vpp == 0.0
    configured_axis = params.phase_axis_deg()
    axis = (
        configured_axis
        if residual_mode
        else paired_phase_order(configured_axis)
    )
    mode = (
        "residual_control_phase_scan"
        if residual_mode
        else "y_rf_quadrature_phase_calibration"
    )
    phase_target = "control_burst" if residual_mode else "y_rf_burst"
    return axis, residual_mode, mode, phase_target


def _phase_point_metadata(
    params: MxZOptimalControlRFParams,
    residual_mode: bool,
    phase_deg: float,
) -> dict[str, Any]:
    """单个相位点的原始元数据；剩磁模式记录 Z 控制相位。"""
    if residual_mode:
        return {
            "scanned_phase_deg": np.float64(phase_deg),
            "control_burst_phase_deg": np.float64(phase_deg),
            "y_rf_amplitude_vpp": np.float64(0.0),
            "y_rf_dc_offset_v": np.float64(params.y_rf_offset_v),
            "y_rf_output_on": np.uint8(params.y_rf_offset_v != 0.0),
        }
    return {
        "scanned_phase_deg": np.float64(phase_deg),
        "y_rf_burst_phase_deg": np.float64(phase_deg),
        "y_rf_amplitude_vpp": np.float64(
            params.phase_cal_rf_amplitude_vpp
        ),
        "y_rf_dc_offset_v": np.float64(params.y_rf_offset_v),
        "y_rf_output_on": np.uint8(True),
    }


def _phase_point_setter(
    params: MxZOptimalControlRFParams,
    devices: dict[str, Any],
    channels: dict[str, int],
    *,
    residual_mode: bool,
    phase_deg: float,
) -> Any:
    """构造把输出设置到指定相位的回调。"""
    rf = devices["xy_field"]
    resolved_phase = float(phase_deg)
    if residual_mode:
        control = devices.get("z_field")
        assert control is not None

        def set_phase(phase_deg: float = resolved_phase) -> None:
            configure_fixed_dc_field(
                rf,
                channels["y_rf"],
                "Y_magnetic_field",
                params.y_rf_offset_v,
            )
            _rearm_control(
                control,
                channels["z_field"],
                phase_deg=phase_deg,
            )
    else:

        def set_phase(phase_deg: float = resolved_phase) -> None:
            _rearm_y_rf(
                rf,
                channels["y_rf"],
                amplitude_vpp=params.phase_cal_rf_amplitude_vpp,
                phase_deg=phase_deg,
                offset_v=params.y_rf_offset_v,
            )
    return set_phase


def _acquire_phase_scan_point(
    params: MxZOptimalControlRFParams,
    run_dir: Any,
    devices: dict[str, Any],
    channels: dict[str, int],
    axis: np.ndarray,
    index: int,
    phase_deg: Any,
    *,
    residual_mode: bool,
    actual_rate: float,
    device_id: str,
    r_point_acquirer: Any,
    rxy_point_acquirer: Any,
) -> tuple[dict[str, float], int, str]:
    """采集单个相位点：剩磁模式采 R，Y RF 模式采 X/Y。"""
    check_cancelled()
    target_label = (
        "Z 控制剩磁响应"
        if residual_mode
        else "Y RF 正交校相"
    )
    print(
        f"{target_label} {index + 1}/{axis.size}: "
        f"phase={phase_deg:.3f} deg"
    )
    metadata = _phase_point_metadata(params, residual_mode, phase_deg)
    set_phase = _phase_point_setter(
        params,
        devices,
        channels,
        residual_mode=residual_mode,
        phase_deg=phase_deg,
    )
    acquire_point = (
        r_point_acquirer
        if residual_mode
        else rxy_point_acquirer
    )
    return acquire_point(
        params,
        run_dir,
        devices,
        channels,
        file_stem=f"phase_{index:04d}",
        metadata=metadata,
        set_y_rf=set_phase,
        settle_time_s=params.system_settle_s,
        duration_s=params.response_duration_s,
        actual_rate=actual_rate,
        device_id=device_id,
    )


def _acquire_phase_dummy_point(
    params: MxZOptimalControlRFParams,
    run_dir: Any,
    devices: dict[str, Any],
    channels: dict[str, int],
    actual_rate: float,
    device_id: str,
    *,
    axis: np.ndarray,
    rxy_point_acquirer: Any,
) -> str:
    """采集并丢弃一个 Y RF 正交校相 dummy 点，返回保存文件名。"""
    rf = devices["xy_field"]
    dummy_phase = float(axis[0])

    def set_dummy_phase() -> None:
        _rearm_y_rf(
            rf,
            channels["y_rf"],
            amplitude_vpp=params.phase_cal_rf_amplitude_vpp,
            phase_deg=dummy_phase,
            offset_v=params.y_rf_offset_v,
        )

    print(
        "Y RF 正交校相 dummy 点: "
        f"phase={dummy_phase:.3f} deg（采集后丢弃）"
    )
    _, _, dummy_file = rxy_point_acquirer(
        params,
        run_dir,
        devices,
        channels,
        file_stem="phase_dummy",
        metadata={
            "scanned_phase_deg": np.float64(dummy_phase),
            "y_rf_burst_phase_deg": np.float64(dummy_phase),
            "y_rf_amplitude_vpp": np.float64(
                params.phase_cal_rf_amplitude_vpp
            ),
            "y_rf_dc_offset_v": np.float64(params.y_rf_offset_v),
            "y_rf_output_on": np.uint8(True),
            "discarded_dummy": np.uint8(True),
        },
        set_y_rf=set_dummy_phase,
        settle_time_s=params.system_settle_s,
        duration_s=params.response_duration_s,
        actual_rate=actual_rate,
        device_id=device_id,
    )
    return dummy_file


def _restore_residual_phase_outputs(
    params: MxZOptimalControlRFParams,
    devices: dict[str, Any],
    channels: dict[str, int],
    failure: BaseException | None,
) -> None:
    """恢复剩磁扫描后的 Y RF 直流偏置与 Z 控制相位。"""
    rf = devices["xy_field"]
    control = devices.get("z_field")
    assert control is not None
    restore_errors = []
    for action in (
        lambda: configure_fixed_dc_field(rf, channels["y_rf"], "Y_magnetic_field", params.y_rf_offset_v),
        lambda: _rearm_control(control, channels["z_field"], phase_deg=params.control_burst_phase_deg),
    ):
        try:
            action()
        except Exception as exc:
            restore_errors.append(str(exc))
    if restore_errors:
        message = "恢复剩磁扫描输出失败：" + "；".join(restore_errors)
        if failure is None:
            raise RuntimeError(message)
        setattr(failure, "acquisition_cleanup_notes", [*getattr(failure, "acquisition_cleanup_notes", ()), message])
        getattr(failure, "add_note", print)(message)


def _acquire_phase_scan_points(
    params: MxZOptimalControlRFParams,
    run_dir: Any,
    devices: dict[str, Any],
    channels: dict[str, int],
    actual_rate: float,
    device_id: str,
    *,
    axis: np.ndarray,
    residual_mode: bool,
    r_point_acquirer: Any,
    rxy_point_acquirer: Any,
) -> tuple[list[dict[str, float]], list[int], list[str], str | None]:
    """采集整轮相位扫描点；剩磁模式保证结束后恢复输出。"""
    summaries: list[dict[str, float]] = []
    attempts: list[int] = []
    files: list[str] = []
    dummy_file: str | None = None
    rf = devices["xy_field"]
    control = devices.get("z_field")
    if residual_mode:
        if control is None:
            raise KeyError("剩磁响应模式缺少 Z 控制设备")
        configure_fixed_dc_field(
            rf,
            channels["y_rf"],
            "Y_magnetic_field",
            params.y_rf_offset_v,
        )
    failure = None
    try:
        if not residual_mode:
            dummy_file = _acquire_phase_dummy_point(
                params,
                run_dir,
                devices,
                channels,
                actual_rate,
                device_id,
                axis=axis,
                rxy_point_acquirer=rxy_point_acquirer,
            )
        for index, phase_deg in enumerate(axis):
            summary, attempt, filename = _acquire_phase_scan_point(
                params,
                run_dir,
                devices,
                channels,
                axis,
                index,
                phase_deg,
                residual_mode=residual_mode,
                actual_rate=actual_rate,
                device_id=device_id,
                r_point_acquirer=r_point_acquirer,
                rxy_point_acquirer=rxy_point_acquirer,
            )
            summaries.append(summary)
            attempts.append(attempt)
            files.append(filename)
    except BaseException as exc:
        failure = exc
        raise
    finally:
        if residual_mode:
            _restore_residual_phase_outputs(
                params,
                devices,
                channels,
                failure,
            )
    return summaries, attempts, files, dummy_file


def _phase_scan_arrays(
    params: MxZOptimalControlRFParams,
    axis: np.ndarray,
    residual_mode: bool,
    summaries: list[dict[str, float]],
    attempts: list[int],
    files: list[str],
    initial_attempts: list[int],
    initial_files: list[str],
    cross_phase_reacquired: np.ndarray,
    r_mean: np.ndarray,
    r_std: np.ndarray,
    actual_rate: float,
) -> dict[str, Any]:
    """组装相位扫描原始数组，保持回放键名与原顺序。"""
    return {
        "scanned_phase_deg": axis,
        (
            "control_burst_phase_deg"
            if residual_mode
            else "y_rf_burst_phase_deg"
        ): axis,
        "r_mean_v": r_mean,
        "r_std_v": r_std,
        "accepted_attempt_index": np.asarray(attempts, dtype=int),
        "accepted_file": np.asarray(files),
        "initial_accepted_attempt_index": np.asarray(
            initial_attempts,
            dtype=int,
        ),
        "initial_accepted_file": np.asarray(initial_files),
        "cross_phase_reacquired": cross_phase_reacquired,
        "actual_rate_sa_s": np.float64(summaries[0].get("actual_rate_sa_s", actual_rate)),
        "x_dc_field_v": np.float64(params.x_dc_field_v),
        "y_rf_dc_offset_v": np.float64(params.y_rf_offset_v),
    }
