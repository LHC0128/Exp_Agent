"""主磁场逐点测量：同一硬件会话内每点重做整点单点实验，并在点内立即算底噪。

单点采集（整周扫描与工作点、局部 K₀、基带频响、无调制噪声）直接调用
``rf-phase-sensitivity`` 的采集与准备函数：点目录是一份该实验形状的运行目录，因此共享步骤、
温控窗口、取消检查与数据抢救行为完全一致，本模块只增加主场写入、点循环与点内分析。
"""
from __future__ import annotations

import time

from ...common import WorkflowCancelled, add_exception_note
from ...experiment_runtime import check_cancelled, report_runtime_progress
from ...steps.coil_drive_chain import sleep
from ..rf_phase_sensitivity import acquisition as point_acquisition
from ..rf_phase_sensitivity import preparation as point_preparation
from . import analysis_steps, preparation, run_format


class PointContext:
    """把一个扫描点暴露成单点实验期望的 ctx：参数、状态与目录切到该点，硬件会话共享。

    运行前的主场快照只在整轮对象上；点内用 ``write_main_field_current`` 换电流，不改快照。
    """

    def __init__(self, base, params, directory, state):
        self._base = base
        self.params = params
        self.directory = directory
        self.state = state
        self.outputs = {key: "未知" for key in base.output_keys}

    def __getattr__(self, name):
        return getattr(self._base, name)

    def save(self):
        run_format.write_point_config(self.directory, self.params, self.state)


def prepare(ctx):
    """整轮硬件会话准备；主场先写到电流列表首点。"""
    carrier = preparation.prepare(ctx)
    ctx.carrier = carrier
    return carrier


def scan(ctx) -> list[dict]:
    """按电流列表逐点测量；某点失败即停止整轮，已完成的点保留。"""
    currents = [float(value) for value in ctx.params.main_field_currents_ma]
    records: list[dict] = []
    start = time.monotonic()
    for index, current_ma in enumerate(currents):
        check_cancelled()
        try:
            record = _measure_point(ctx, index, current_ma)
        except BaseException as exc:
            _record_failure(ctx, records, index, current_ma, exc)
            raise
        records.append(record)
        ctx.state["points"] = list(records)
        ctx.save()
        done = index + 1
        summary = "底噪不可用" if record.get("floor_urad_per_sqrt_hz") is None else (
            f"底噪 {record['floor_urad_per_sqrt_hz']:.3g} µrad/√Hz")
        report_runtime_progress("A04", f"主场点 {done}/{len(currents)}：{current_ma:+.3f} mA，{summary}",
                                5 + 90 * done / len(currents),
                                estimated_remaining_seconds=(time.monotonic() - start) / done * (len(currents) - done),
                                data={"eta_scope": "当前主场点"})
    ctx.outputs["相位灵敏度"] = f"{len(records)} 个主场点已完成，最优点见 A05"
    return records


def _record_failure(ctx, records, index: int, current_ma: float, exc: BaseException) -> None:
    """把失败点写进整轮状态；写盘失败只附加说明，不掩盖原始异常。"""
    ctx.state["points"] = [*records, dict(index=index, point_dir=f"{run_format.POINTS_PARENT}/p{index:02d}",
                                          current_ma=float(current_ma), accepted=False, result_status="failed",
                                          reasons=f"测量失败：{exc}")]
    try:
        ctx.save()
    except Exception as save_error:
        add_exception_note(exc, f"失败点状态写盘失败：{save_error}")


def _measure_point(ctx, index: int, current_ma: float) -> dict:
    """单点：写主场、复位静态滤波，再依次做整周扫描 → K₀ → 频响 → 噪声 → 点内底噪。"""
    directory = run_format.create_point_directory(ctx.directory.root, index)
    params = ctx.params.point_params(current_ma)
    point = PointContext(ctx, params, directory, run_format.point_state(ctx.params, current_ma))
    point.save()
    try:
        preparation.set_main_field(point, current_ma)
        ctx.outputs["主磁场"] = point.outputs["主磁场"]
        if ctx.params.main_field_settle_s > 0:
            sleep(float(ctx.params.main_field_settle_s))
        check_cancelled()
        # A05/A06 会把 Demod 4 切到高带宽，回到本点必须复位静态滤波与解调相位。
        point_preparation.apply_oscillator_layout(point)
        point_preparation.configure_static_lockin(point)
        point_acquisition.phase_response(point, ctx.carrier)
        point_acquisition.local_calibration(point, ctx.carrier)
        point_acquisition.frequency_response(point)
        point_acquisition.noise_measurement(point)
        point.state["completion_status"] = "completed"
        point.save()
    except BaseException as exc:
        point.state["completion_status"] = "cancelled" if isinstance(exc, WorkflowCancelled) else "failed"
        point.state["failure_reason"] = str(exc)
        try:
            point.save()
        except Exception as save_error:
            add_exception_note(exc, f"点配置写盘失败：{save_error}")
        raise
    record = analysis_steps.analyze_point(directory.root)
    record.update(index=index, point_dir=f"{run_format.POINTS_PARENT}/{directory.root.name}",
                  reasons="；".join(record.get("reasons") or ()))
    return record
