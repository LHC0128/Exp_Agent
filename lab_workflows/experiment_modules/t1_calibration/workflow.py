"""完整与分步共用编排；骨架来自 StagedWorkflow，设备配置、扫描和拟合均在职责模块。"""
import os
from pathlib import Path

from lab_workflows.staged_workflow import StagedWorkflow

from ...common import find_project_root, WorkflowCancelled
from ...experiment_runtime import check_cancelled, load_runtime_params, report_runtime_progress
from ...steps import DeviceSession, disconnect_device_mapping
from . import acquisition, preparation, run_format
from .models import T1CalibrationParams
from .stages import ACQUISITION, FINISH_ID, RUN_STEP_ID, invalidate, validate_selection


class Workflow(StagedWorkflow):
    stages = ACQUISITION
    finish_id, run_id = FINISH_ID, RUN_STEP_ID
    run_format = run_format
    output_keys = ("X", "Y", "Z", "Probe", "Pump", "门控", "温控", "示波器")
    inherited_state_keys = ("clock_sources", "temperature_control", "initial_temperature_c", "drives")
    output_source = "最近成功写入值；采样率与点数已回读，其余未经额外回读"
    applied_message = "参数已应用；请显式重跑失效步骤，不会自动写入仪器"
    shutdown_error_prefix = "收尾失败："
    replaced_reason = "本轮被重跑替代，保留已有数据"
    marks_failed_safety_shutdown = True
    finished_message = "会话已结束；X/Y/Z 归零关闭，Pump/Probe 与门控保持"

    def __init__(self, params, *, project_root=None, session_id=None):
        self.scope_config = None
        super().__init__(params, project_root=project_root, session_id=session_id)
        self.device_session = DeviceSession()
        # X/Y/Z 线圈驱动按映射键存放，由 steps.field_drive.resolve_drive 解析。
        self.drives = {}
        self.clock_failed = self.outputs_started = False

    def preflight(self, params):
        return preparation.preflight(params, self.root)

    def session_fields(self):
        return {"demod_mode": "SDS", "daq_settings": self.state.get("scope")}

    def validate(self, selected):
        return validate_selection(self.stages, self.states, selected)

    def on_new_directory(self, previous, old_state):
        # 只继承已回读的审计值，不能用上一轮请求值覆盖本轮参数快照。
        for key in ("actual_points", "actual_sample_rate_Hz"):
            if key in old_state.get("scope", {}):
                self.state["scope"][key] = old_state["scope"][key]

    def run_step(self, item):
        if item == "A02":
            if not self.devices:
                try:
                    preparation.connect(self)
                except BaseException:
                    self.device_session.cleanup_connection_failure()
                    self.devices.clear()
                    self.drives.clear()
                    raise
        elif item == "A03":
            try:
                self.state["clock_sources"] = preparation.clocks(self)
                self.clock_failed = False
            except BaseException:
                self.clock_failed = True
                raise
        elif item == "A04":
            self.outputs_started = True
            preparation.initial_outputs(self)
        elif item == "A05":
            preparation.pump(self)
        elif item == "A06":
            acquisition.prepare_scope(self)
        elif item == RUN_STEP_ID:
            self.state.update(acquisition.acquire_scan(self))
            self.seal_round(self._shutdown(disconnect_tec=False), error_prefix="收尾失败：")
            invalidate(self.stages, self.states, "A04")

    def after_step(self, item):
        if item == RUN_STEP_ID:
            self.states[item]["artifacts"] = self.state["data_files"]

    def _shutdown(self, *, disconnect_tec=True):
        errors = []
        if self.devices:
            report = preparation.shutdown(self, disconnect_tec=disconnect_tec)
            preparation.record_drives(self)
            self.state["safety_shutdown"] = report.to_dict()
            errors.extend(report.errors)
            self.outputs["温控"] = "未知" if errors else "5 V DC + ON"
            for key in ("X", "Y", "Z"):
                self.outputs[key] = "未知" if errors else "0 V + OFF"
            if self.clock_failed or (not self.outputs_started and disconnect_tec):
                errors.extend(disconnect_device_mapping({str(i): d for i, d in enumerate(self.device_session.unique_devices())}))
        return errors

    def shutdown(self, failure):
        return self._shutdown()


def run(params: T1CalibrationParams, *, project_root=None) -> Path:
    return Workflow.run(params, project_root=project_root)


def main():
    params = load_runtime_params(T1CalibrationParams) if "LAB_TYPED_PARAMETERS" in os.environ else T1CalibrationParams.from_yaml(
        find_project_root()/"params/experiments/t1-calibration.yaml")
    run(params)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
