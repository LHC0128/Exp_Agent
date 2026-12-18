"""主场扫描的会话骨架：一轮内一个硬件会话，逐点测量后按最优点决定主场结束状态。"""
from __future__ import annotations

from pathlib import Path
from dataclasses import asdict

from ...experiment_runtime import load_runtime_params, report_runtime_progress
from ...staged_workflow import StagedWorkflow
from ...steps import DeviceSession, DisconnectTarget, run_safety_shutdown
from ...steps.coil_drive_chain import SafetyAbort
from . import acquisition, analysis_steps, preparation, run_format
from .models import RfPhaseSensitivityMainFieldScanParams
from .stages import ACQUISITION, FINISH_ID, RUN_ID

OPTIMUM_ID = "A05"


class Workflow(StagedWorkflow):
    stages = ACQUISITION
    run_id, finish_id = RUN_ID, FINISH_ID
    run_format = run_format
    quality_errors = (SafetyAbort,)
    hardware_free = ("A01",)
    # 逐点测量完成后仍要按最优点决定主场结束状态，因此本轮不提前封存目录。
    seal_after_run = False
    inherited_state_keys = ("clock_sources", "optional_connection_errors")
    output_keys = ("Z 驱动", "Z 通道", "Y 射频", "X 偏置", "温控", "共同触发", "主磁场", "MFLI", "相位灵敏度", "最优点")
    output_source = "DG 直驱无放大器；Z/X 信号源、MFLI MF-MOD、GS200 与时钟有仪器回读，DC 设定不是独立物理测量"
    finished_message = "采集会话已结束；主场结束状态与安全收尾结果见回读和错误清单"

    def __init__(self, params, *, project_root=None, session_id=None):
        super().__init__(params, project_root=project_root, session_id=session_id)
        self.device_session = DeviceSession()
        self.active = False
        self.main_field_state = None
        self.carrier = None

    def preflight(self, params):
        return preparation.preflight(params, self.root)

    def validate_update(self, params):
        # 整轮硬件会话与逐点结果共享同一份参数快照；会话结束前不接受新参数。
        if self.active and not self.closed:
            raise ValueError("本轮硬件会话尚未结束；请先结束会话再改参数，或整链重跑 A03–A05")

    def extra_snapshot(self):
        points = list(self.state.get("points") or ())
        return {"daq_settings": {"completed_points": len(points), "optimum": self.state.get("optimum")},
                "main_field": self.state.get("main_field"),
                "scan_progress": {"completed": len(points),
                                  "configured": len(self.params.main_field_currents_ma),
                                  "points": [{key: item.get(key) for key in ("index", "current_ma", "accepted",
                                                                              "floor_urad_per_sqrt_hz")}
                                             for item in points]}}

    def run_step(self, item):
        if item == "A02":
            preparation.connect_and_synchronize(self)
            return
        # 设备和映射已冻结，但重跑前仍校验现用时钟；失败发生在启动激励之前。
        preparation.connect_and_synchronize(self)
        if item == "A03":
            if self.active:
                errors = preparation.park(self)
                if errors:
                    raise SafetyAbort("重跑前安全恢复未通过：" + "；".join(errors))
            acquisition.prepare(self)
        elif item == RUN_ID:
            if self.carrier is None or not self.active:
                raise SafetyAbort("缺少本轮已准备的硬件会话；请先执行 A03")
            acquisition.scan(self)
        else:
            self._select_optimum()

    def _select_optimum(self):
        optimum = analysis_steps.select_optimum(self.state.get("points") or ())
        self.state["optimum"] = optimum
        self.save()
        if optimum is None:
            self.outputs["最优点"] = "没有合格的主场点；收尾恢复运行前主场状态"
            report_runtime_progress(OPTIMUM_ID, self.outputs["最优点"], 95, estimated_remaining_seconds=None)
            return None
        self.outputs["最优点"] = (f"{optimum['current_ma']:+.3f} mA，底噪 "
                                 f"{optimum['floor_urad_per_sqrt_hz']:.3g} µrad/√Hz")
        report_runtime_progress(OPTIMUM_ID, f"底噪最低的主场工作点：{self.outputs['最优点']}", 95,
                                estimated_remaining_seconds=None)
        return optimum

    def shutdown(self, failure):
        before = self.main_field_state
        optimum = analysis_steps.select_optimum(self.state.get("points") or ())
        try:
            errors = _park_before_shutdown(self, optimum)
        except Exception as exc:
            errors = [f"执行安全恢复失败：{exc}"]
        self.state["optimum"] = optimum
        # 结束状态以整轮运行前快照为准，不被中途逐点写电流的记录覆盖。
        self.state["main_field"] = {
            **(self.state.get("main_field") or {}),
            "before": None if before is None else asdict(before),
            "target_ma": None if optimum is None else float(optimum["current_ma"]),
            "held": bool(optimum) and not errors,
        }
        devices = reversed(self.device_session.unique_devices())
        report = run_safety_shutdown(
            disconnect_targets=(DisconnectTarget(str(index), device) for index, device in enumerate(devices)))
        prior = self.state.get("safety_shutdown") or report.to_dict()
        self.state["safety_shutdown"] = {**prior, "completed": not (errors or report.errors),
                                        "errors": [*errors, *report.errors],
                                        "action_errors": errors,
                                        "disconnect_errors": list(report.disconnect_errors)}
        return self.state["safety_shutdown"]["errors"]


def _park_before_shutdown(ctx, optimum):
    """收尾时把主场停到最优点；没有最优点则恢复运行前快照。"""
    return preparation.park(ctx, hold_main_field_ma=None if optimum is None else float(optimum["current_ma"]))


def run(params: RfPhaseSensitivityMainFieldScanParams, *, project_root=None) -> Path:
    return Workflow.run(params, project_root=project_root)


def main():
    run(load_runtime_params(RfPhaseSensitivityMainFieldScanParams))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
