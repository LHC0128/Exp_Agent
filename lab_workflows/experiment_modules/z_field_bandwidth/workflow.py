"""完整与分步运行共用业务步骤；骨架来自 StagedWorkflow，不在编排层复制仪器或扫描算法。"""
from pathlib import Path

from lab_workflows.staged_workflow import StagedWorkflow

from ...common import find_project_root, WorkflowCancelled
from ...experiment_runtime import check_cancelled, load_runtime_params, report_runtime_progress
from ...steps import DeviceSession, disconnect_device_mapping
from . import acquisition, excitation, preparation, run_format
from .models import ZFieldBandwidthParams
from .stages import ACQUISITION, FINISH_ID, invalidate, validate_selection

RUN_STEP_ID = "A09"
PHASE_STEP_ID = "A07"


class Workflow(StagedWorkflow):
    stages = ACQUISITION
    finish_id, run_id = FINISH_ID, RUN_STEP_ID
    run_format = run_format
    output_keys = ("主场", "光功率", "Pump", "XY", "Z", "温控", "锁相")
    inherited_state_keys = ("clock_sources", "temperature_control", "initial_temperature_c", "lockin_ready",
                            "measurement_ready", "demod_phase_calibration", "demod_phase_deg", "pump_modulation",
                            "hf2_demod0", "hf2_demod_r", "hf2_signal_input_2", "hf2_aux_out_2", "drives")
    output_source = "最近成功模块的写入结果；锁相设置经回读，其余未经额外回读"
    applied_message = "参数已应用；请显式重跑失效模块，不会自动修改输出"
    replaced_reason = "本轮被重跑替代，保留已有数据"
    quality_errors = (excitation.PhaseQualityError,)
    marks_failed_safety_shutdown = True
    finished_message = "会话已结束"

    def __init__(self, params, *, project_root=None, session_id=None):
        super().__init__(params, project_root=project_root, session_id=session_id)
        self.device_session = DeviceSession()
        # X/Y/Z 线圈驱动按映射键存放，由 steps.field_drive.resolve_drive 解析。
        self.drives = {}
        self.clock_failed = self.outputs_started = False
        self.stream_rate = None
        self.connection_errors = []

    def preflight(self, params):
        return preparation.preflight(params, self.root)

    def session_fields(self):
        return {"demod_mode": "daq" if self.stream_rate else "unknown",
                "daq_settings": self.state.get("measurement_ready"),
                "demod_phase_deg": self.state.get("demod_phase_deg")}

    def validate(self, selected):
        return validate_selection(self.stages, self.states, selected)

    def completion_status(self, status):
        # 会话尚未收尾，目录仍不可离线分析；终态由 finish() 写入。
        return "running"

    def on_step_failed(self, item, exc, status):
        if item == PHASE_STEP_ID and self.directory:
            self.states[item]["artifacts"] = ["experiment_config.yaml", "acquisition_state.json"]

    def run_step(self, item):
        if item == "A02":
            if not self.devices:
                try:
                    preparation.connect(self)
                except BaseException:
                    self.connection_errors = list(disconnect_device_mapping({str(i): device for i, device in enumerate(reversed(self.device_session.unique_devices()))}))
                    self.state["safety_shutdown"] = dict(completed=not self.connection_errors, errors=self.connection_errors)
                    self.device_session = DeviceSession()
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
            self.outputs.update(主场=f"{self.params.main_magnetic_field:g} mA + ON", 光功率="已设置 + ON", XY="0 V DC + OFF", Z="0 V DC + OFF")
        elif item == "A05":
            excitation.pump_and_trigger(self)
        elif item == "A06":
            preparation.prepare_lockin(self)
        elif item == PHASE_STEP_ID:
            excitation.main_phase(self)
        elif item == "A08":
            excitation.measurement_mode(self)
        elif item == RUN_STEP_ID:
            self.state.update(acquisition.acquire_scan(self))
            self.seal_round(self._shutdown(disconnect_tec=False))
            invalidate(self.stages, self.states, "A06")

    def after_step(self, item):
        if item == PHASE_STEP_ID:
            self.states[item]["artifacts"] = ["experiment_config.yaml", "acquisition_state.json"]
        if item == RUN_STEP_ID:
            self.states[item]["artifacts"] = self.state["data_files"]

    def _shutdown(self, *, disconnect_tec=True):
        errors = list(self.connection_errors)
        if self.devices:
            report = preparation.shutdown(self, disconnect_tec=disconnect_tec)
            preparation.record_drives(self)
            self.state["safety_shutdown"] = report.to_dict()
            errors.extend(report.errors)
            self.outputs.update(温控="未知" if errors else "5 V DC + ON", XY="未知" if errors else "0 V DC + OFF", Z="未知" if errors else "0 V DC + OFF")
            if self.clock_failed or (not self.outputs_started and disconnect_tec):
                errors.extend(disconnect_device_mapping({str(i): device for i, device in enumerate(self.device_session.unique_devices())}))
        return errors

    def shutdown(self, failure):
        return self._shutdown()


def run(params: ZFieldBandwidthParams, *, project_root=None) -> Path:
    return Workflow.run(params, project_root=project_root)


def main():
    run(load_runtime_params(ZFieldBandwidthParams))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
