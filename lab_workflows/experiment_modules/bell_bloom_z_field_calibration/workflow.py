"""Bell Bloom Z 完整与分步运行只编排同一组职责函数。

会话修订、发布、运行目录轮换与节点循环复用共享骨架；本模块保留本实验的初始状态、
节点动作、安全收尾和输出摘要。
"""
from typing import Any
from datetime import datetime
from pathlib import Path
from ...common import find_project_root
from ...experiment_runtime import check_cancelled, load_runtime_params, report_runtime_progress
from ...steps import set_temperature_switch
from lab_workflows.workflow_state import write_state
from ...experiments.session_workflow import SessionWorkflow
from ...steps.temperature import tec_channel
from . import acquisition, preparation, excitation, run_format
from .models import BellBloomZFieldCalibrationParams
from .stages import ACQUISITION, FINISH_ID, invalidate, invalidated_stages, validate_selection
# 旧导入和测试注入边界继续委派实际业务。
from ._helpers import RuntimeCancellation, sleep
from .preparation import connect_devices, configure_outputs, safe_shutdown
from .excitation import set_gate_frequency, set_demod_frequency
from .acquisition import acquire_r, summarize_r
from ...steps.run_directory import require_run_directory

EXPERIMENT_ID = run_format.EXPERIMENT_ID
DATA_TYPE = run_format.DATA_TYPE
DG_KEYS, OFF_KEYS = run_format.DG_KEYS, run_format.OFF_KEYS
EXECUTION_MODE = "typed_workflow"


def acquire_point(*args, **kwargs):
    return acquisition.acquire_point(*args, **kwargs, switch=set_temperature_switch, wait=sleep, reader=acquire_r)


def acquire_scan(*args, **kwargs):
    return acquisition.acquire_scan(*args, **kwargs, point_reader=acquire_point)


class Workflow(SessionWorkflow):
    """同一设备会话可重复采集，每轮原始数据与参数快照独立。"""

    stages = ACQUISITION
    finish_id = FINISH_ID
    data_type = DATA_TYPE
    output_keys = ("GS200", "X", "Pump 脉冲", "Z", "温控", "Pump")
    output_source = "最近成功模块的写入结果；未配置输出为未知，后续未额外回读"
    quality_errors = (acquisition.RPointQualityError,)
    hardware_excluded = ("A09",)
    rerun_step_ids = ("A08",)
    inherited_state_keys = ("clock_sources", "temperature_control", "actual_rates", "hf2_configuration",
                            "response_config", "optional_connection_errors", "drives")
    _invalidate = staticmethod(invalidate)
    _invalidated = staticmethod(invalidated_stages)
    _validate_selection = staticmethod(validate_selection)

    def _init_extra(self):
        self.pump_parameters = self.response_parameters = None
        # X/Y/Z 线圈驱动按映射键存放，由 steps.field_drive.resolve_drive 解析。
        self.drives = {}

    def _record_drives(self):
        self.state["drives"] = {key: drive.snapshot() for key, drive in self.drives.items()}

    def _initial_state(self) -> dict[str, Any]:
        return dict(experiment_id=EXPERIMENT_ID, data_type=DATA_TYPE, execution_mode=EXECUTION_MODE,
            raw_format_version=run_format.RAW_FORMAT_VERSION, completion_status="running",
            started_at=datetime.now().astimezone().isoformat(), analysis_status="not_started",
            geometry={"main_field": "Z", "pump": "Z", "probe": "X", "pump_modulation": "external_gated",
                "z_dc_scan": "single_pass_negative_to_positive"},
            analysis_during_acquisition=False, acquisition_signals=["R"],
            r_point_quality={"criterion": "std(R) <= threshold", "std_threshold_v": self.params.r_bad_point_std_threshold_v,
                "max_attempts": self.params.r_point_max_attempts},
            temperature_gating={"scope": "every_frequency_point", "off_voltage_v": 0.0, "on_voltage_v": 5.0,
                "combined_settle_time_s": self.params.system_settle_s, "on_lag_s": self.params.temp_switch_on_lag_s})

    def _publish_payload(self, snapshot):
        return snapshot | {"parameters": self.run_parameters}

    def _step_completed(self, item):
        if item == "A09":
            write_state(require_run_directory(self.directory).root / "acquisition_state.json",
                        self.snapshot() | {"parameters": self.run_parameters, "current_step": None, "status": "waiting"})

    def _step_failed(self, item, exc):
        if self.directory:
            self.state["data_files"] = [path.relative_to(self.directory.root).as_posix()
                                        for path in self.directory.raw.rglob("*.npz")]

    def _execute_step(self, item):
        params, devices, channels = self.params, self.devices, self.channels
        if item == "A01":
            self.recheck()
        elif item == "A02":
            if not devices:
                try:
                    connected = preparation.connect_devices(self.device_session, self.mapping)
                    drives = preparation.resolve_field_drives(self.device_session, self.mapping, self.root)
                    self.channels = {key: int(self.mapping[key]["channel"]) for key in run_format.DG_KEYS}
                except BaseException:
                    self.device_session.cleanup_connection_failure()
                    raise
                # 场驱动所在设备按映射键并入，时钟同步与时钟失败断开都覆盖它们。
                self.devices = connected | {key: drive.device for key, drive in drives.items()}
                self.drives = drives
                self._record_drives()
            self.state["optional_connection_errors"] = self.device_session.optional_connection_errors()
        elif item == "A03":
            try:
                self.state["clock_sources"] = preparation.configure_clocks(devices, self.mapping)
                self.clock_failed = False
            except BaseException:
                self.clock_failed = True
                raise
        elif item == "A04":
            preparation.configure_initial_outputs(params, devices, channels, self.mapping, drives=self.drives)
            self._record_drives()
            self.outputs.update(GS200="设置主场电流", X="OFF", Z="OFF", **{"温控": "ON"})
        elif item == "A05":
            status = preparation.configure_temperature_control(devices.get("tec"), params.temperature_c, channel=tec_channel(self.mapping))
            self.state.update(temperature_control=status.to_dict(), initial_temperature_c=status.actual_temperature_c)
        elif item == "A06":
            excitation.configure_pump(params, devices, channels)
            self.pump_parameters = params
            self.outputs["Pump"] = "ON"
        elif item == "A07":
            actual_rate, response_config = excitation.configure_response(params, devices)
            self.response_parameters = params
            self.state.update(actual_rates={"response_sa_s": actual_rate}, hf2_configuration=response_config)
            self.state["response_config"] = {"parameters": params.to_external(), "actual_rate_sa_s": actual_rate,
                "demod_index": 0, "oscillator_index": 0, "acquisition_signals": ["R"]}
            self.demod_mode = "response"
            self.outputs["Pump 脉冲"] = "ON"
        elif item == "A08":
            self.state["data_files"] = acquisition.acquire_scan(params, devices, channels, self.directory,
                self.state["actual_rates"]["response_sa_s"], str(self.mapping["lockin_demod0"]["device_id"]), drives=self.drives)
            self._record_drives()
            self.outputs.update(Z="最近命令电压", **{"Pump 脉冲": "ON", "温控": "ON"})
        elif item == "A09":
            report = self._shutdown(disconnect_tec=False)
            self.state.update(safety_shutdown=report.to_dict())
            if not report.completed:
                raise RuntimeError("安全收尾失败：" + "；".join(report.errors))
            self.outputs.update(GS200="保持本轮主场", X="OFF", Z="OFF", **{"Pump 脉冲": "参考脉冲 ON", "温控": "ON"})
            self.state.update(completion_status="completed", failure_reason=None, finished_at=datetime.now().isoformat())
            self.save()
            self.round_sealed = True
            # 收尾恢复零偏参考；重扫需显式恢复本轮首频点与解调准备。
            invalidate(self.stages, self.states, "A07")
        self.save()

    def _shutdown(self, *, disconnect_tec=True):
        report = preparation.safe_shutdown(self.pump_parameters or self.params, self.devices, self.channels,
            drives=self.drives, demod_params=self.response_parameters, disconnect_tec=disconnect_tec,
            restore_pump=self.pump_parameters is not None, restore_demod=self.response_parameters is not None)
        self._record_drives()
        return report

    # 旧公开名继续指向同一收尾实现。
    shutdown = _shutdown

    def _final_outputs(self, errors):
        self.outputs.update(GS200="保持本轮主场" if not errors else "未知",
            X="OFF" if not errors else "未知", Z="OFF" if not errors else "未知",
            **{"Pump 脉冲": "参考脉冲 ON" if not errors and self.pump_parameters else "未知",
               "温控": "ON" if not errors else "未知"})


def run(params: BellBloomZFieldCalibrationParams, *, project_root=None, workflow_type=Workflow) -> Path:
    return workflow_type.run(params, project_root=project_root)


def main() -> int:
    run(load_runtime_params(BellBloomZFieldCalibrationParams))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
