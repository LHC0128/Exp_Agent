"""主磁场标定完整和分步运行共用的编排。

会话修订、发布、运行目录轮换与节点循环复用共享骨架；本模块保留本实验的初始状态、
节点动作、安全收尾和输出摘要。
"""
from typing import Any
from datetime import datetime
from pathlib import Path
from ...common import find_project_root
from ...experiment_runtime import check_cancelled, load_runtime_params, report_runtime_progress
from ...steps import (snapshot_main_field_state, restore_main_field_state, set_temperature_switch)
from ...steps.main_field import require_main_field_state
from ...steps.state import StateGuard
from ...experiments import mx_preparation
from ...experiments.session_workflow import SessionWorkflow
from . import acquisition, preparation, excitation, run_format
from .models import MFLI_CARRIER_OSC_IDX, RF_SOURCE_MFLI, MxMainFieldCalibrationParams
from .rf_source import resolve_rf_kind
from .stages import ACQUISITION, FINISH_ID, invalidate, invalidated_stages, validate_selection
# 旧导入继续可用，完整运行与分步运行共用下方业务编排。
from ._helpers import _sleep, _uncancellable_sleep, _RuntimeCancellation
from .preparation import (_identity, _connect_devices, _initial_state_snapshot,
    _configure_reference_clocks, _configure_outputs, safe_shutdown)
from .excitation import _set_pump_gate_on
from .acquisition import _save_point, _acquire_scan, acquire_r, summarize_r
from .scan import build_frequency_axis, build_main_field_axis, predicted_center_hz

EXPERIMENT_ID = run_format.EXPERIMENT_ID
DATA_TYPE = run_format.DATA_TYPE
EXECUTION_MODE = "typed_workflow"


def _temperature_gated_acquire(*args, **kwargs):
    return acquisition._temperature_gated_acquire(*args, **kwargs,
        switch=set_temperature_switch, wait=_sleep, recovery_wait=_uncancellable_sleep)


def _acquire_valid_r_point(*args, **kwargs):
    return acquisition._acquire_valid_r_point(*args, **kwargs,
        gated=_temperature_gated_acquire, reader=acquire_r)


class Workflow(SessionWorkflow):
    """同一设备会话可重复采集，每轮原始数据与参数快照独立。"""

    stages = ACQUISITION
    finish_id = FINISH_ID
    data_type = DATA_TYPE
    output_keys = ("GS200", "X", "Y RF", "Z", "温控", "Pump")
    output_source = "最近成功模块的写入结果；初态来自回读，后续未额外回读"
    quality_errors = (acquisition.RPointQualityError,)
    rerun_step_ids = ("A08",)
    inherited_state_keys = ("clock_sources", "device_snapshot", "temperature_control",
                            "actual_rates", "frequency_gate_fit")
    _invalidate = staticmethod(invalidate)
    _invalidated = staticmethod(invalidated_stages)
    _validate_selection = staticmethod(validate_selection)

    def _init_extra(self):
        self.pump_parameters = self.params
        self.rf_source = None
        self.main_field_guard = StateGuard()
        self.main_field_state = None

    def save(self):
        # 线圈驱动快照（后端、端点、线圈/回路、指令与回读）随每次保存刷新，收尾后反映关闭状态。
        if drives := mx_preparation.drive_snapshots(self.devices):
            self.state["drives"] = drives
        super().save()

    def _initial_state(self) -> dict[str, Any]:
        # kind 记实际射频源（RF_SOURCE=auto 时按 Y_magnetic_field 映射解析为 DG4000/MFLI）。
        kind = resolve_rf_kind(self.params.rf_source, self.mapping)
        return dict(experiment_id=EXPERIMENT_ID, data_type=DATA_TYPE, execution_mode=EXECUTION_MODE,
            raw_format_version=run_format.RAW_FORMAT_VERSION, completion_status="running",
            geometry={"main_field": "Z", "pump": "Z", "probe": "X", "rf_field": "Y",
                "main_field_scan": "single_pass_increasing_current", "z_auxiliary_field": "0_V_output_off"},
            rf_source={"kind": kind,
                "readout_demod_idx": self.params.demod_idx,
                "readout_osc_idx": self.params.demod_osc_idx,
                "carrier_osc_idx": MFLI_CARRIER_OSC_IDX if kind == RF_SOURCE_MFLI else None},
            analysis_during_acquisition=False, acquisition_signals=["R"],
            gyromagnetic_ratio_hz_per_nt=self.params.gyromagnetic_ratio_hz_per_nt,
            r_point_quality={"criterion": "std(R) <= threshold", "std_threshold_v": self.params.r_bad_point_std_threshold_v,
                "max_attempts": self.params.r_point_max_attempts},
            temperature_gating={"scope": "every_frequency_point", "off_voltage_v": 0.0, "on_voltage_v": 5.0,
                "combined_settle_time_s": self.params.system_settle_s, "on_lag_s": self.params.temp_switch_on_lag_s})

    def _snapshot_extra(self):
        return dict(rf_source=dict(self.state.get("rf_source") or {}),
                    rf_readback=self.state.get("rf_readback"))

    def _publish_payload(self, snapshot):
        return snapshot | {"parameters": self.run_parameters}

    def _validate_update(self, params, values):
        old = self.params.to_external()
        if "RF_SOURCE" in values and values["RF_SOURCE"] != old["RF_SOURCE"] and self.devices:
            raise ValueError("切换 Y 射频源需要结束当前会话后重新连接仪器")

    def _execute_step(self, item):
        params, devices, channels = self.params, self.devices, self.channels
        if item == "A01":
            self.recheck()
        elif item == "A02":
            if not devices:
                try:
                    self.devices, self.channels = preparation._connect_devices(
                        self.mapping, self.device_session, self.params.rf_source, self.params.demod_idx)
                except BaseException:
                    self.device_session.cleanup_connection_failure()
                    raise
                self.main_field_state = snapshot_main_field_state(self.devices["gs200"])
            self.rf_source = preparation.create_rf_source(
                self.params, self.mapping, self.devices, self.channels)
            self.state["rf_source"] = dict(self.rf_source.describe())
            self.state["device_snapshot"] = preparation._initial_state_snapshot(
                self.devices, self.channels, require_main_field_state(self.main_field_state))
        elif item == "A03":
            try:
                self.state["clock_sources"] = preparation._configure_reference_clocks(devices, self.mapping)
                self.clock_failed = False
            except BaseException:
                self.clock_failed = True
                raise
        elif item == "A04":
            self.main_field_guard.add("恢复 GS200 运行前状态",
                lambda: restore_main_field_state(devices["gs200"], require_main_field_state(self.main_field_state)))
            self.rf_source = preparation.create_rf_source(params, self.mapping, devices, channels)
            preparation.configure_initial_outputs(params, devices, channels, self.mapping, self.rf_source)
            self.outputs.update(X="OFF", Z="OFF", **{"温控": "ON"})
        elif item == "A05":
            status = preparation.configure_temperature_control(devices.get("tec"), params.temperature_c, channel=1)
            self.state.update(temperature_control=status.to_dict(), initial_temperature_c=status.actual_temperature_c)
        elif item == "A06":
            excitation.configure_pump(params, devices, channels)
            self.pump_parameters = params
            self.outputs["Pump"] = "ON"
        elif item == "A07":
            self.rf_source = preparation.create_rf_source(params, self.mapping, devices, channels)
            rate, rf_readback = excitation.configure_response(params, devices, channels, self.rf_source)
            self.state["actual_rates"] = {"response_sa_s": rate}
            self.state["rf_readback"] = rf_readback
            self.state["rf_source"] = dict(self.rf_source.describe())
            self.demod_mode = "response"
            self.outputs["Y RF"] = "OFF"
        elif item == "A08":
            self.state["data_files"] = acquisition._acquire_scan(params, self.directory, devices, channels,
                self.state["actual_rates"]["response_sa_s"], str(self.mapping["lockin_demod0"]["device_id"]), self.rf_source)
            self.outputs.update(GS200="最近扫描电流", **{"Y RF": "OFF", "温控": "ON"})
        elif item == "A09":
            report = preparation.safe_shutdown(devices, channels, self.pump_parameters, self.main_field_guard,
                disconnect_tec=False)
            self.state.update(safety_shutdown=report.to_dict(), main_field_restored=not self.main_field_guard.restore_errors)
            if not report.completed:
                raise RuntimeError("安全收尾失败：" + "；".join(report.errors))
            self.outputs.update(GS200="运行前状态", X="OFF", Z="OFF", **{"Y RF": "OFF", "温控": "ON"})
            self.state.update(completion_status="completed", failure_reason=None, finished_at=datetime.now().isoformat())
            self.save()
            self.round_sealed = True
            # 收尾恢复了 GS200 模式和量程，重采前重新设置初始条件。
            invalidate(self.stages, self.states, "A04")
        self.save()

    def _shutdown(self, *, disconnect_tec=True):
        return safe_shutdown(self.devices, self.channels, self.pump_parameters,
                             self.main_field_guard, disconnect_tec=disconnect_tec)

    def _final_outputs(self, errors):
        self.outputs.update(GS200="运行前状态" if not errors else "未知",
            X="OFF" if not errors else "未知", Z="OFF" if not errors else "未知",
            **{"Y RF": "OFF" if not errors else "未知", "温控": "ON" if not errors else "未知"})


def run(params: MxMainFieldCalibrationParams, *, project_root=None, workflow_type=Workflow) -> Path:
    return workflow_type.run(params, project_root=project_root)


def main():
    run(load_runtime_params(MxMainFieldCalibrationParams))


if __name__ == "__main__":
    raise SystemExit(main())
