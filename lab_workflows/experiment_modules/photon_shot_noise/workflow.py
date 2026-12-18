"""完整运行与串行分步会话共用编排；骨架来自 StagedWorkflow，仪器步骤和扫描逻辑不在此复制。"""
from typing import Any
from pathlib import Path

from lab_workflows.staged_workflow import StagedWorkflow

from ...common import find_project_root, WorkflowCancelled
from ...experiment_runtime import check_cancelled, load_runtime_params, report_runtime_progress
from ...steps import DeviceSession, configure_temperature_control, disconnect_device_mapping
from ...steps.temperature import tec_channel
from . import acquisition, preparation, run_format
from .models import PhotonShotNoiseParams
from .stages import ACQUISITION, FINISH_ID, invalidate, validate_selection

RUN_STEP_ID = "A07"


class Workflow(StagedWorkflow):
    stages = ACQUISITION
    finish_id, run_id = FINISH_ID, RUN_STEP_ID
    run_format = run_format
    output_keys = ("主场", "Pump", "Probe", "温控", "锁相")
    inherited_state_keys = ("clock_sources", "temperature_control", "initial_temperature_c", "daq_settings")
    output_source = "最近成功模块的写入结果；锁相准备已回读，其余未经额外回读"
    busy_message = "模块执行中不能应用参数"
    applied_message = "参数已应用；请显式重跑受影响模块，不会自动设置输出"
    replaced_reason = "本轮被重跑替代，保留已有数据"
    marks_failed_safety_shutdown = True
    finished_message = "会话已结束"

    def __init__(self, params, *, project_root=None, session_id=None):
        super().__init__(params, project_root=project_root, session_id=session_id)
        self.device_session = DeviceSession()
        self.clock_failed = self.outputs_started = False
        self.stream_rate = self.plan = self.grid_cols = None

    def preflight(self, params):
        return preparation.preflight(params, self.root)

    def initial_state(self) -> dict[str, Any]:
        return dict(experiment_id=run_format.EXPERIMENT_ID, data_type=run_format.DATA_TYPE,
            purpose="shot_noise_calibration", execution_mode="typed_workflow",
            raw_format_version=run_format.RAW_FORMAT_VERSION, completion_status="running",
            data_files=[], temperature_gating={"scope": "each_repeat", "off_voltage_v": 0, "on_voltage_v": 5},
            acquisition_signals=["sample.x", "sample.y"])

    def session_fields(self):
        return {"demod_mode": self.plan.module if self.plan else "unknown",
                "daq_settings": self.state.get("daq_settings")}

    def validate(self, selected):
        return validate_selection(self.stages, self.states, selected)

    def run_step(self, item):
        if item == "A02":
            if not self.devices:
                try:
                    preparation.connect(self)
                except BaseException:
                    self.device_session.cleanup_connection_failure()
                    self.devices.clear()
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
            self.outputs.update(主场=f"{self.params.shot_noise_field_ma:g} mA + ON",
                Pump="OFF", Probe=f"{self.params.probe_power_start:g} V DC + ON", 温控="5 V DC + ON")
        elif item == "A05":
            status = configure_temperature_control(self.devices.get("tec"), self.params.temperature,
                channel=tec_channel(self.mapping))
            self.state.update(temperature_control=status.to_dict(), initial_temperature_c=status.actual_temperature_c)
        elif item == "A06":
            preparation.prepare_demod(self)
        elif item == RUN_STEP_ID:
            self.state.update(acquisition.acquire_scan(self))
            self.seal_round(self._shutdown(disconnect_tec=False))
            invalidate(self.stages, self.states, "A06")

    def after_step(self, item):
        if item == RUN_STEP_ID:
            self.states[item]["artifacts"] = self.state["data_files"]

    def _shutdown(self, *, disconnect_tec=True):
        errors = []
        if self.devices:
            report = preparation.shutdown(self, disconnect_tec=disconnect_tec)
            self.state["safety_shutdown"] = report.to_dict()
            errors.extend(report.errors)
            self.outputs["温控"] = "未知" if errors else "5 V DC + ON"
            if self.clock_failed or (not self.outputs_started and disconnect_tec):
                errors.extend(disconnect_device_mapping({str(i): device for i, device in
                    enumerate(self.device_session.unique_devices())}))
        return errors

    def shutdown(self, failure):
        return self._shutdown()


def run(params: PhotonShotNoiseParams, *, project_root=None) -> Path:
    return Workflow.run(params, project_root=project_root)


def main():
    run(load_runtime_params(PhotonShotNoiseParams))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
