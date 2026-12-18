"""Z 磁场频率标定完整和分步运行共用的编排。

会话修订、发布、运行目录轮换与节点循环复用共享骨架；本模块保留本实验的初始状态、
节点动作、安全收尾和输出摘要，以及保留的旧完整运行入口。
"""
from datetime import datetime
from pathlib import Path
from typing import Any
from ...common import find_project_root, load_mapping
from ...experiment_runtime import check_cancelled, load_runtime_params, report_runtime_progress
from ...instrument_config import validate_mapping_usage  # noqa: F401  保留旧导入路径
from ...lockin_compatibility import require_lockin_compatibility
from ...steps import (create_run_directory, set_temperature_switch, DeviceSession)
from ...experiments import mx_preparation
from ...experiments.session_workflow import SessionWorkflow
from . import acquisition, preparation, excitation, run_format
from .models import MxZFieldCalibrationParams
from .stages import ACQUISITION, FINISH_ID, invalidate, invalidated_stages, validate_selection
# 旧导入继续可用，完整运行与分步运行共用下方业务编排。
from ._helpers import _sleep, _uncancellable_sleep, _RuntimeCancellation
from .preparation import (_identity, _connect_devices, _initial_state_snapshot,
    _configure_reference_clocks, _configure_outputs, safe_shutdown)
from .excitation import _set_pump_gate_on, _set_z_dc_bias
from .acquisition import (_save_point, _acquire_scan, acquire_r, summarize_r,
    _configure_sense_scope, _capture_sense_point)
from .scan import build_frequency_axis, build_z_axis, initial_rf_frequency_hz, predicted_center_hz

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
    inherited_state_keys = ("clock_sources", "device_snapshot", "temperature_control", "actual_rates")
    _invalidate = staticmethod(invalidate)
    _invalidated = staticmethod(invalidated_stages)
    _validate_selection = staticmethod(validate_selection)

    def _init_extra(self):
        self.pump_parameters = self.params

    def save(self):
        # 线圈驱动快照（后端、端点、线圈/回路、指令与回读）随每次保存刷新，收尾后反映关闭状态。
        if drives := mx_preparation.drive_snapshots(self.devices):
            self.state["drives"] = drives
        super().save()

    def _initial_state(self) -> dict[str, Any]:
        return dict(experiment_id=EXPERIMENT_ID, data_type=DATA_TYPE, execution_mode=EXECUTION_MODE,
            raw_format_version=run_format.RAW_FORMAT_VERSION, completion_status="running",
            geometry={"main_field": "Z", "pump": "Z", "probe": "X", "rf_field": "Y",
                "z_dc_scan": "single_pass_negative_to_positive"},
            analysis_during_acquisition=False, acquisition_signals=["R"],
            r_point_quality={"criterion": "std(R) <= threshold", "std_threshold_v": self.params.r_bad_point_std_threshold_v,
                "max_attempts": self.params.r_point_max_attempts},
            temperature_gating={"scope": "every_frequency_point", "off_voltage_v": 0.0, "on_voltage_v": 5.0,
                "combined_settle_time_s": self.params.system_settle_s, "on_lag_s": self.params.temp_switch_on_lag_s})

    def _execute_step(self, item):
        params, devices, channels = self.params, self.devices, self.channels
        if item == "A01":
            self.recheck()
        elif item == "A02":
            if not devices:
                try:
                    self.devices, self.channels = preparation._connect_devices(
                        self.mapping, self.device_session, drives=run_format.DRIVE_REQUIREMENTS)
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
            self.outputs.update(GS200="设置主场电流", X="OFF", Z="OFF", **{"温控": "ON"})
        elif item == "A05":
            status = preparation.configure_temperature_control(devices.get("tec"), params.temperature_c, channel=1)
            self.state.update(temperature_control=status.to_dict(), initial_temperature_c=status.actual_temperature_c)
        elif item == "A06":
            excitation.configure_pump(params, devices, channels)
            self.pump_parameters = params
            self.outputs["Pump"] = "ON"
        elif item == "A07":
            self.state["actual_rates"] = {"response_sa_s": excitation.configure_response(params, devices, channels)}
            self.demod_mode = "response"
            self.outputs["Y RF"] = "OFF"
        elif item == "A08":
            self.state["data_files"] = acquisition._acquire_scan(params, self.directory, devices, channels,
                self.state["actual_rates"]["response_sa_s"], str(self.mapping["lockin_demod0"]["device_id"]))
            self.outputs.update(Z="最近命令电压", **{"Y RF": "OFF", "温控": "ON"})
        elif item == "A09":
            report = preparation.safe_shutdown(devices, channels, self.pump_parameters, disconnect_tec=False)
            self.state.update(safety_shutdown=report.to_dict())
            if not report.completed:
                raise RuntimeError("安全收尾失败：" + "；".join(report.errors))
            self.outputs.update(GS200="保持本轮主场", X="OFF", Z="OFF", **{"Y RF": "OFF", "温控": "ON"})
            self.state.update(completion_status="completed", failure_reason=None, finished_at=datetime.now().isoformat())
            self.save()
            self.round_sealed = True
            # 收尾把 Y RF 切成零电压 DC，重采前显式恢复正弦与解调准备。
            invalidate(self.stages, self.states, "A07")
        self.save()

    def _shutdown(self, *, disconnect_tec=True):
        return preparation.safe_shutdown(self.devices, self.channels, self.pump_parameters, disconnect_tec=disconnect_tec)

    def _final_outputs(self, errors):
        self.outputs.update(GS200="保持本轮主场" if not errors else "未知",
            X="OFF" if not errors else "未知", Z="OFF" if not errors else "未知",
            **{"Y RF": "OFF" if not errors else "未知", "温控": "ON" if not errors else "未知"})


def run_calibration(
    params: MxZFieldCalibrationParams,
    *,
    experiment_id: str = EXPERIMENT_ID,
    data_type: str = DATA_TYPE,
    completion_label: str = "Mx 高主场 Z 标定",
    include_scope: bool = False,
) -> Path:
    if experiment_id == EXPERIMENT_ID and data_type == DATA_TYPE and not include_scope:
        return run(params)
    root = find_project_root()
    mapping = load_mapping(root)
    require_lockin_compatibility(experiment_id, params.to_external(), mapping=mapping)
    run_dir = create_run_directory(
        data_type,
        params.run_tag,
        params.to_external(),
        schema_version=params.schema_version,
        project_root=root,
    )
    run_dir.update_config(
        experiment_id=experiment_id,
        data_type=data_type,
        execution_mode=EXECUTION_MODE,
        geometry={
            "main_field": "Z",
            "pump": "Z",
            "probe": "X",
            "rf_field": "Y",
            "z_dc_scan": (
                "forward_then_reverse"
                if bool(getattr(params, "bidirectional_scan", False))
                else "single_pass_negative_to_positive"
            ),
        },
        analysis_during_acquisition=False,
        acquisition_signals=(
            ["R", "SDS CH3 low-side sense-resistor voltage"]
            if include_scope
            else ["R"]
        ),
        r_point_quality={
            "criterion": "std(R) <= threshold",
            "std_threshold_v": params.r_bad_point_std_threshold_v,
            "max_attempts": params.r_point_max_attempts,
        },
        temperature_gating={
            "scope": "every_frequency_point",
            "off_voltage_v": 0.0,
            "on_voltage_v": 5.0,
            "off_lead_s": params.system_settle_s,
            "on_lag_s": params.temp_switch_on_lag_s,
        },
    )
    session = DeviceSession()
    devices: dict[str, Any] = {}
    channels: dict[str, int] = {}
    completion_status = "failed"
    failure_reason: str | None = None
    try:
        check_cancelled()
        try:
            devices, channels = _connect_devices(
                mapping,
                session,
                include_scope=include_scope,
                drives=run_format.DRIVE_REQUIREMENTS,
            )
        except Exception:
            session.cleanup_connection_failure()
            raise
        run_dir.update_config(device_snapshot=_initial_state_snapshot(devices, channels))
        actual_rate, actual_temperature, clock_sources = _configure_outputs(
            params, devices, channels, mapping
        )
        run_dir.update_config(
            actual_rates={"response_sa_s": actual_rate},
            initial_temperature_c=actual_temperature,
            temperature_control={
                "target_temperature_c": params.temperature_c,
                "actual_temperature_c": actual_temperature,
                "controlled_by_experiment": devices.get("tec") is not None,
                "control_source": (
                    "tec103" if devices.get("tec") is not None else "external_software"
                ),
            },
            clock_sources=clock_sources,
        )
        sense_scope = _configure_sense_scope(params, devices) if include_scope else None
        if sense_scope is not None:
            # include_scope 只由归档的电流耦合标定传入，其参数子类另带采样电阻与示波器字段。
            scope_params: Any = params
            run_dir.update_config(
                sense_resistor={
                    "resistance_ohm": float(scope_params.sense_resistor_ohm),
                    "tolerance_percent": float(scope_params.sense_resistor_tolerance_percent),
                    "power_rating_w": float(scope_params.sense_resistor_power_rating_w),
                    "scope_channel": int(scope_params.sense_scope_channel),
                },
                sense_scope_configuration=sense_scope[3],
            )
        data_files = _acquire_scan(
            params,
            run_dir,
            devices,
            channels,
            actual_rate,
            str(mapping["lockin_demod0"]["device_id"]),
            sense_scope=sense_scope,
        )
        completion_status = "completed"
        run_dir.update_config(
            completion_status=completion_status,
            failure_reason=None,
            data_files=data_files,
        )
        print(f"{completion_label}采集完成: {run_dir.root}")
        return run_dir.root
    except Exception as exc:
        failure_reason = str(exc)
        if run_dir.config_path.exists():
            run_dir.update_config(
                completion_status="failed", failure_reason=failure_reason
            )
        raise
    finally:
        shutdown_report = safe_shutdown(devices, channels, params)
        if shutdown_report.errors:
            print("安全关闭警告: " + "；".join(shutdown_report.errors))
        if run_dir.config_path.exists():
            run_dir.update_config(
                completion_status=completion_status,
                failure_reason=failure_reason,
                safety_shutdown=shutdown_report.to_dict(),
                drives=mx_preparation.drive_snapshots(devices),
                device_disconnect={
                    "tec_disconnected": not shutdown_report.disconnect_errors,
                    "other_devices_preserved": True,
                    "errors": list(shutdown_report.disconnect_errors),
                },
            )


def run(params: MxZFieldCalibrationParams, *, project_root=None, workflow_type=Workflow) -> Path:
    return workflow_type.run(params, project_root=project_root)


def main():
    run(load_runtime_params(MxZFieldCalibrationParams))


if __name__ == "__main__":
    raise SystemExit(main())
