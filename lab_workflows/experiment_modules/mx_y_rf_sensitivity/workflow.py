"""Mx Y RF 完整采集与串行分步会话共用的编排。

会话修订、发布、运行目录轮换与节点循环复用共享骨架；本模块保留本实验的初始状态、
节点动作、安全收尾和输出摘要。
"""
from typing import Any
from datetime import datetime

import numpy as np
from pathlib import Path

from ...common import find_project_root
from ...experiment_runtime import check_cancelled, load_runtime_params, report_runtime_progress
from ...steps import set_temperature_switch
from ...experiments import mx_preparation
from ...experiments.session_workflow import SessionWorkflow
from . import preparation, excitation, acquisition_steps, run_format
from .models import MxYRFParams
from ._helpers import _sleep, _uncancellable_sleep, _RuntimeCancellation
from .acquisition import acquire_r, summarize_r
from .stages import ACQUISITION, FINISH_ID, invalidate, invalidated_stages, validate_selection

# 保留变体和原有回归使用的导出名，业务实现分别归属准备、激励和采集模块。
from .preparation import (_connect_devices, _initial_state_snapshot, _configure_outputs,
    _configure_reference_clocks, _configure_temperature_control, safe_shutdown)
from .excitation import (_set_pump_gate_on, _configure_y_rf_sine_source, _configure_response_demodulator,
    _restore_response_acquisition_state, _set_signed_rf, _set_y_rf_zero_off,
    _set_y_rf_zero_off_with_temperature_sequence, restore_mx_y_rf_laser_powers)
from .acquisition_steps import (RPointQualityError, _save_point, _acquire_frequency_scan,
    _acquire_amplitude_scan, _acquire_noise, acquire_mx_y_rf_point)
from ...steps.run_directory import require_run_directory

EXPERIMENT_ID = run_format.EXPERIMENT_ID
DATA_TYPE = run_format.DATA_TYPE
EXECUTION_MODE = "typed_workflow"


def _temperature_gated_acquire(*args, **kwargs):
    kwargs.setdefault("switch", set_temperature_switch)
    kwargs.setdefault("wait", _sleep)
    return acquisition_steps._temperature_gated_acquire(*args, **kwargs)


def _acquire_valid_r_point(*args, **kwargs):
    return acquisition_steps._acquire_valid_r_point(*args, **kwargs,
        reader=acquire_r, switch=set_temperature_switch, wait=_sleep,
        gated_acquire=_temperature_gated_acquire)


connect_mx_y_rf_devices = _connect_devices
snapshot_mx_y_rf_state = _initial_state_snapshot
configure_mx_y_rf_outputs = _configure_outputs


class Workflow(SessionWorkflow):
    """同一设备会话可重复采集，每轮原始数据与参数快照独立。"""

    stages = ACQUISITION
    finish_id = FINISH_ID
    data_type = DATA_TYPE
    output_keys = ("X", "Y RF", "Z", "温控", "Pump")
    output_source = "最近成功模块的写入结果；初态来自回读，后续未额外回读"
    quality_errors = (acquisition_steps.RPointQualityError,)
    quality_raises = False
    rerun_step_ids = ("A08", "A09", "A10")
    inherited_state_keys = ("clock_sources", "device_snapshot", "temperature_control",
                            "actual_rates", "frequency_gate_fit")
    _invalidate = staticmethod(invalidate)
    _invalidated = staticmethod(invalidated_stages)
    _validate_selection = staticmethod(validate_selection)

    def _init_extra(self):
        # 收尾只使用已执行配置，首次配置前沿用会话初始基线。
        self.pump_parameters = self.response_parameters = self.params

    def save(self):
        # 线圈驱动快照（后端、端点、线圈/回路、指令与回读）随每次保存刷新，收尾后反映关闭状态。
        if drives := mx_preparation.drive_snapshots(self.devices):
            self.state["drives"] = drives
        super().save()

    def _initial_state(self) -> dict[str, Any]:
        return dict(experiment_id=EXPERIMENT_ID, data_type=DATA_TYPE, execution_mode=EXECUTION_MODE,
            raw_format_version=run_format.RAW_FORMAT_VERSION, completion_status="running",
            compatibility={"stable_data_type": DATA_TYPE, "schema_version": self.params.schema_version},
            linewidth_mode=self.params.linewidth_mode, acquisition_signals=["R"],
            phase_calibration_status="not_applicable", geometry={"main_field": "Z", "pump": "Z", "probe": "X", "rf_field": "Y", "x_field_output": "OFF"},
            r_point_quality={"criterion": "std(R) <= threshold", "std_threshold_v": self.params.r_bad_point_std_threshold_v,
                "max_attempts": self.params.r_point_max_attempts})

    def _before_execute(self, selected):
        if self.demod_mode == "noise" and set(selected).intersection(("A08", "A09")) and "A07" not in selected:
            raise ValueError("当前为噪声模式，请显式选择 A07 重新准备响应解调")

    def _execute_step(self, item):
        params, devices, channels = self.params, self.devices, self.channels
        if item == "A01":
            self.recheck()
        elif item == "A02":
            if not devices:
                try:
                    self.devices, self.channels = preparation._connect_devices(self.mapping, self.device_session)
                except BaseException:
                    self.device_session.cleanup_connection_failure()
                    raise
            self.state["device_snapshot"] = preparation._initial_state_snapshot(self.devices, self.channels)
        elif item == "A03":
            try:
                self.state["clock_sources"] = preparation._configure_reference_clocks(devices, self.mapping)
                self.clock_failed = False
            except BaseException:
                self.clock_failed = True
                raise
        elif item == "A04":
            preparation.configure_initial_outputs(params, devices, channels, self.mapping)
            self.outputs.update(X="OFF", Z="OFF", **{"Y RF": "OFF", "温控": "ON"})
        elif item == "A05":
            status = preparation.configure_temperature_control(devices.get("tec"), params.temperature_c, channel=1)
            self.state["temperature_control"] = status.to_dict()
        elif item == "A06":
            excitation.configure_pump(params, devices, channels)
            self.pump_parameters = params
            self.outputs["Pump"] = "ON"
        elif item == "A07":
            self.state.setdefault("actual_rates", {})["response_sa_s"] = excitation.configure_response(params, devices, channels)
            self.response_parameters = params
            self.demod_mode = "response"
        elif item == "A08":
            if params.linewidth_mode == "frequency_sweep":
                self.state["frequency_gate_fit"] = acquisition_steps._acquire_frequency_scan(params, self.directory,
                    devices, channels, self.state["actual_rates"]["response_sa_s"], str(self.mapping["lockin_demod0"]["device_id"]))
            else:
                self.state["frequency_gate_fit"] = None
        elif item == "A09":
            self.state["actual_rates"]["response_sa_s"] = acquisition_steps._acquire_amplitude_scan(params,
                self.directory, devices, channels, self.state["actual_rates"]["response_sa_s"],
                str(self.mapping["lockin_demod0"]["device_id"]))
            self.response_parameters = params
            self.demod_mode = "response"
        elif item == "A10":
            self.demod_mode = "noise"
            self.state["actual_rates"]["noise_sa_s"] = acquisition_steps._acquire_noise(params,
                self.directory, devices, channels, str(self.mapping["lockin_demod0"]["device_id"]))
            self.outputs.update(**{"Y RF": "OFF", "温控": "ON"})
        elif item == "A11":
            self.state["actual_rates"]["response_sa_s"] = excitation._restore_response_acquisition_state(self.response_parameters, devices, channels)
            self.demod_mode = "response"
            report = preparation.safe_shutdown(devices, channels, self.pump_parameters, disconnect_tec=False)
            self.state["safety_shutdown"] = report.to_dict()
            if not report.completed:
                raise RuntimeError("安全收尾失败：" + "；".join(report.errors))
            self.outputs.update(X="OFF", Z="OFF", **{"Y RF": "OFF", "温控": "ON"})
            self.state.update(completion_status="completed", failure_reason=None, finished_at=datetime.now().isoformat())
            self.state["data_files"] = [path.relative_to(require_run_directory(self.directory).root).as_posix() for path in sorted(require_run_directory(self.directory).raw.glob("*.npz"))]
            self.save()
            self.round_sealed = True
            # 本轮收尾关闭 Y RF；重新采集必须显式重新准备解调与激励。
            invalidate(self.stages, self.states, "A07")
        self.save()

    def _pre_shutdown(self, errors):
        if self.demod_mode == "noise":
            try:
                excitation._restore_response_acquisition_state(self.response_parameters, self.devices, self.channels)
                self.demod_mode = "response"
            except Exception as exc:
                errors.append("响应模式恢复失败：" + str(exc))

    def _shutdown(self, *, disconnect_tec=True):
        return preparation.safe_shutdown(self.devices, self.channels, self.pump_parameters, disconnect_tec=disconnect_tec)

    def _final_outputs(self, errors):
        self.outputs.update(X="OFF" if not errors else "未知", Z="OFF" if not errors else "未知",
            **{"Y RF": "OFF" if not errors else "未知", "温控": "ON" if not errors else "未知"})


def run(params: MxYRFParams, *, project_root=None, workflow_type=Workflow) -> Path:
    return workflow_type.run(params, project_root=project_root)


def main():
    run(load_runtime_params(MxYRFParams))


if __name__ == "__main__":
    main()
