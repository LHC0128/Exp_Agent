"""Mx Y RF 频率响应完整采集与串行分步会话共用的编排。

工作点配置、设备连接与安全停机复用 mx_y_rf_sensitivity 工作流的公共
函数；本模块只负责模式 1 风格的固定幅度扫频，并把幅度作为可选的外层
扫描轴。每个 (幅度, 频率) 点按“设置 Y RF → 温控关 → 等待稳定 → 采集
R → 温控开 → 等待”的顺序执行，std(R) 超过阈值时保存后重采。
"""
from __future__ import annotations

from typing import Any

from copy import deepcopy
from datetime import datetime
from pathlib import Path
from uuid import uuid4

from ...experiments import mx_preparation
from ...common import WorkflowCancelled, find_project_root
from ...experiment_runtime import check_cancelled, load_runtime_params, report_runtime_progress
from ...instrument_config import instrument_config_snapshot
from ...steps import DeviceSession, create_run_directory, set_temperature_switch
from ...steps.safety_shutdown import disconnect_device_mapping
from lab_workflows.workflow_state import write_state
from ..mx_y_rf_sensitivity import preparation as sensitivity_preparation
from ..mx_y_rf_sensitivity import excitation
from ..mx_y_rf_sensitivity.acquisition import acquire_r, summarize_r
from ..mx_y_rf_sensitivity.workflow import (
    RPointQualityError,
    configure_mx_y_rf_outputs,
    connect_mx_y_rf_devices,
    safe_shutdown,
    snapshot_mx_y_rf_state,
)
from . import acquisition_steps, preparation, run_format
from .models import MxYRFFrequencyResponseParams
from .stages import ACQUISITION, FINISH_ID, invalidate, invalidated_stages, validate_selection
from lab_workflows.workflow_stages import initial_states

# 保留旧调用与回归注入边界；业务实现归属准备与采集模块。
from .acquisition_steps import (
    _save_point,
    _set_frequency_point,
    build_frequency_axis,
    build_rf_amplitude_axis,
)
from ...steps.run_directory import require_run_directory
from lab_workflows.common import data_root

EXPERIMENT_ID = run_format.EXPERIMENT_ID
DATA_TYPE = run_format.DATA_TYPE
EXECUTION_MODE = "typed_workflow"


def _sleep(seconds):
    return acquisition_steps._sleep(seconds)


def _temperature_gated_acquire(*args, **kwargs):
    kwargs["switch"] = kwargs.get("switch") or set_temperature_switch
    kwargs["wait"] = kwargs.get("wait") or _sleep
    return acquisition_steps._temperature_gated_acquire(*args, **kwargs)


def _acquire_valid_r_point(*args, **kwargs):
    kwargs["reader"] = kwargs.get("reader") or acquire_r
    kwargs["gated_acquire"] = kwargs.get("gated_acquire") or _temperature_gated_acquire
    return acquisition_steps._acquire_valid_r_point(*args, **kwargs)


def _acquire_frequency_response(params, raw_dir, devices, channels, actual_rate, device_id):
    return acquisition_steps._acquire_frequency_response(
        params, raw_dir, devices, channels, actual_rate, device_id,
        amplitude_axis=build_rf_amplitude_axis(params), frequency_axis=build_frequency_axis(params),
        point_acquirer=_acquire_valid_r_point, gated_acquire=_temperature_gated_acquire)


class Workflow:
    """同一设备会话可重复采集，每轮原始数据与参数快照独立。"""

    stages = ACQUISITION

    def __init__(self, params, *, project_root=None, session_id=None):
        self.root = Path(project_root).resolve() if project_root else find_project_root()
        self.params, self.mapping = preparation.preflight(params, self.root)
        # 收尾只使用已执行配置，首次配置前沿用会话初始基线。
        self.pump_parameters = self.response_parameters = self.params
        self.config_revision = self._configuration_revision()
        self.session_id = session_id or uuid4().hex
        self.revision = 0
        self.states = initial_states(self.stages)
        self.devices, self.channels = {}, {}
        self.device_session = DeviceSession()
        self.directory = None
        self.run_parameters = None
        self.current_step = None
        self.closed = self.round_sealed = self.clock_failed = False
        self.quality_error = None
        self.demod_mode = "unknown"
        self.disconnect_errors: list[str] = []
        self.state = self._initial_state()
        self.outputs = {key: "未知" for key in ("X", "Y RF", "Z", "温控", "Pump")}

    def _initial_state(self) -> dict[str, Any]:
        return dict(experiment_id=EXPERIMENT_ID, data_type=DATA_TYPE, execution_mode=EXECUTION_MODE,
            raw_format_version=run_format.RAW_FORMAT_VERSION, completion_status="running",
            compatibility={"stable_data_type": DATA_TYPE, "schema_version": self.params.schema_version},
            acquisition_signals=["R"], demod_mode="response",
            geometry={"main_field": "Z", "pump": "Z", "probe": "X", "rf_field": "Y", "x_field_output": "OFF"},
            scan_mode=(
                "nested_scan" if self.params.rf_amplitude_points > 1 else "point_by_point"
            ),
            amplitude_axis={
                "start_vpp": self.params.rf_amplitude_start_vpp,
                "stop_vpp": self.params.rf_amplitude_stop_vpp,
                "points": self.params.rf_amplitude_points,
            },
            r_point_quality={"criterion": "std(R) <= threshold",
                "std_threshold_v": self.params.r_bad_point_std_threshold_v,
                "max_attempts": self.params.r_point_max_attempts})

    def _configuration_revision(self):
        config = instrument_config_snapshot(self.root)
        return (config["device_library_revision"], config["physical_mapping_revision"],
            (self.root / "params/safety_limits.yaml").read_bytes())

    def recheck(self):
        if self.closed:
            raise ValueError("会话已经结束，请新建会话")
        if self._configuration_revision() != self.config_revision:
            raise RuntimeError("设备库、映射或安全限值已改变，请结束会话后重新连接")
        self.params, self.mapping = preparation.preflight(self.params, self.root)

    def snapshot(self):
        return dict(session_id=self.session_id, revision=self.revision,
            status="closed" if self.closed else "running" if self.current_step else "waiting",
            parameters=self.params.to_external(), steps=deepcopy(self.states), current_step=self.current_step,
            run_id=self.directory.root.name if self.directory else None, outputs=dict(self.outputs),
            output_source="最近成功模块的写入结果；初态来自回读，后续未额外回读",
            demod_mode=self.demod_mode, safety_shutdown=self.state.get("safety_shutdown"),
            clock_sources=self.state.get("clock_sources", {}),
            daq_settings={"actual_response_rate_sa_s": self.state.get("actual_rates", {}).get("response_sa_s")})

    def publish(self, message="等待选择下一模块"):
        snapshot = self.snapshot()
        write_state(data_root(self.root) / ".gui_jobs" / self.session_id / "session.json", snapshot)
        if self.directory and not self.round_sealed:
            write_state(self.directory.root / "acquisition_state.json", snapshot)
        report_runtime_progress(self.current_step or "waiting", message, data={"workflow_session": snapshot})

    def save(self):
        # 线圈驱动快照（后端、端点、线圈/回路、指令与回读）随每次保存刷新，收尾后反映关闭状态。
        if drives := mx_preparation.drive_snapshots(self.devices):
            self.state["drives"] = drives
        if self.directory and not self.round_sealed:
            self.directory.update_config(**self.state)

    def update_parameters(self, values):
        self.recheck()
        old = self.params.to_external()
        if unknown := values.keys() - old.keys():
            raise ValueError("未知参数：" + "、".join(sorted(unknown)))
        params, mapping = preparation.preflight(
            MxYRFFrequencyResponseParams.from_external(old | values), self.root
        )
        changed = {name for name, value in params.to_external().items() if value != old[name]}
        for stage in self.stages:
            if changed.intersection(stage.parameters):
                invalidate(self.stages, self.states, stage.id)
        self.params, self.mapping = params, mapping
        self.revision += 1
        self.publish("参数已应用；请显式重跑受影响模块")

    def _new_directory(self, selected):
        previous, inherited = self.directory, deepcopy(self.state)
        if previous and not self.round_sealed:
            self.state.update(completion_status="failed", failure_reason="本轮被重跑替代，保留已有数据")
            self.save()
        suffix = 0
        while True:
            try:
                tag = self.params.run_tag if not suffix else f"{self.params.run_tag}_{suffix:02d}"
                self.directory = create_run_directory(DATA_TYPE, tag, self.params.to_external(),
                    schema_version=self.params.schema_version, project_root=self.root)
                break
            except FileExistsError:
                suffix += 1
        self.round_sealed = False
        self.state = self._initial_state()
        self.run_parameters = self.params.to_external()
        if previous:
            for key in ("clock_sources", "device_snapshot", "temperature_control", "actual_rates"):
                if key in inherited:
                    self.state[key] = inherited[key]
            self.state["source_run_id"] = previous.root.name
        self.save()

    def execute(self, selected):
        selected = validate_selection(self.stages, self.states, selected)
        if selected != [FINISH_ID]:
            self.recheck()
        hardware = [item for item in selected if item not in ("A01", "A09", FINISH_ID)]
        if hardware and (self.directory is None or self.round_sealed
                or self.run_parameters != self.params.to_external()
                or any(self.states[item]["status"] != "pending" for item in hardware if item in ("A08", "A09"))):
            self._new_directory(selected)
        self.revision += 1
        self.quality_error = None
        for item in selected:
            if item == FINISH_ID:
                self.finish()
                break
            check_cancelled()
            if item != "A01":
                invalidate(self.stages, self.states, item)
            self.current_step = item
            self.states[item] = {"status": "running", "error": ""}
            failure = None
            try:
                self.publish(next(stage.title for stage in self.stages if stage.id == item))
                self._execute_step(item)
                stage = next(stage for stage in self.stages if stage.id == item)
                artifacts = [path.relative_to(self.directory.root).as_posix()
                    for pattern in stage.artifacts for path in self.directory.root.glob(pattern)
                    if path.is_file()] if self.directory else []
                self.states[item] = {"status": "completed", "error": "", "artifacts": artifacts}
            except BaseException as exc:
                failure = exc
                quality = isinstance(exc, RPointQualityError)
                self.states[item] = {"status": "quality_failed" if quality else "failed", "error": str(exc)}
                if quality and self.directory:
                    stage = next(stage for stage in self.stages if stage.id == item)
                    self.states[item]["artifacts"] = [path.relative_to(self.directory.root).as_posix()
                        for pattern in stage.artifacts for path in sorted(self.directory.root.glob(pattern)) if path.is_file()]
                self.state["failure_reason"] = str(exc)
                try:
                    self.save()
                except Exception as save_error:
                    self.state["state_save_error"] = str(save_error)
                if quality:
                    self.quality_error = exc
                    break
                raise
            finally:
                self.current_step = None
                try:
                    self.publish(f"{item} {self.states[item]['status']}")
                except Exception:
                    if failure is None:
                        raise
        return self.snapshot()

    def _execute_step(self, item):
        params, devices, channels = self.params, self.devices, self.channels
        if item == "A01":
            self.recheck()
        elif item == "A02":
            if not devices:
                try:
                    self.devices, self.channels = sensitivity_preparation._connect_devices(
                        self.mapping, self.device_session
                    )
                except BaseException:
                    self.device_session.cleanup_connection_failure()
                    raise
            self.state["device_snapshot"] = sensitivity_preparation._initial_state_snapshot(
                self.devices, self.channels
            )
        elif item == "A03":
            try:
                self.state["clock_sources"] = sensitivity_preparation._configure_reference_clocks(
                    devices, self.mapping
                )
                self.clock_failed = False
            except BaseException:
                self.clock_failed = True
                raise
        elif item == "A04":
            sensitivity_preparation.configure_initial_outputs(params, devices, channels, self.mapping)
            self.outputs.update(X="OFF", Z="OFF", **{"Y RF": "OFF", "温控": "ON"})
        elif item == "A05":
            status = sensitivity_preparation.configure_temperature_control(
                devices.get("tec"), params.temperature_c, channel=1
            )
            self.state["temperature_control"] = status.to_dict()
        elif item == "A06":
            excitation.configure_pump(params, devices, channels)
            self.pump_parameters = params
            self.outputs["Pump"] = "ON"
        elif item == "A07":
            self.state.setdefault("actual_rates", {})["response_sa_s"] = excitation.configure_response(
                params, devices, channels
            )
            self.response_parameters = params
            self.demod_mode = "response"
            self.outputs["Y RF"] = "OFF"
        elif item == "A08":
            self.outputs["Y RF"] = "未知"
            self.state["actual_rates"]["response_sa_s"] = _acquire_frequency_response(
                params,
                require_run_directory(self.directory).raw,
                devices,
                channels,
                self.state["actual_rates"]["response_sa_s"],
                str(self.mapping["lockin_demod0"]["device_id"]),
            )
            self.response_parameters = params
            self.outputs["Y RF"] = "ON"
        elif item == "A09":
            report = preparation.safe_shutdown(devices, channels, self.pump_parameters, disconnect_tec=False)
            self.state["safety_shutdown"] = report.to_dict()
            if not report.completed:
                raise RuntimeError("安全收尾失败：" + "；".join(report.errors))
            self.outputs.update(X="OFF", Z="OFF", **{"Y RF": "OFF", "温控": "ON"})
            self.state.update(completion_status="completed", failure_reason=None,
                finished_at=datetime.now().isoformat())
            self.state["data_files"] = [path.relative_to(require_run_directory(self.directory).root).as_posix()
                for path in sorted(require_run_directory(self.directory).raw.glob("*.npz"))]
            self.save()
            self.round_sealed = True
            # 本轮收尾关闭 Y RF；重新采集必须显式重新准备解调与激励。
            invalidate(self.stages, self.states, "A07")
        self.save()

    def finish(self, failure=None):
        if self.closed:
            return
        errors = []
        if self.devices:
            try:
                if self.round_sealed:
                    self.disconnect_errors = list(
                        disconnect_device_mapping({"tec": self.devices.get("tec")})
                    )
                    errors.extend(self.disconnect_errors)
                else:
                    report = preparation.safe_shutdown(self.devices, self.channels, self.pump_parameters)
                    self.state["safety_shutdown"] = report.to_dict()
                    self.disconnect_errors = list(report.disconnect_errors)
                    errors.extend(report.errors)
                if self.clock_failed:
                    errors.extend(disconnect_device_mapping(self.devices))
            except Exception as exc:
                errors.append(str(exc))
        if errors:
            self.state["safety_shutdown"] = dict(self.state.get("safety_shutdown") or {},
                completed=False, errors=errors)
        if not self.round_sealed:
            reason = str(failure) if failure else self.state.get("failure_reason") or "本轮采集未完整完成"
            if errors:
                reason += "；安全恢复失败：" + "；".join(errors)
            self.state.update(completion_status="cancelled" if isinstance(failure, WorkflowCancelled) else "failed",
                failure_reason=reason, finished_at=datetime.now().isoformat())
            try:
                self.save()
            except Exception as exc:
                self.state["state_save_error"] = str(exc)
                if failure is None:
                    raise
        elif errors:
            # 已封存目录不改写采集参数；清理失败仍保留在会话快照并向调用者报告。
            self.state["cleanup_errors"] = list(errors)
        self.state["device_disconnect"] = {
            "tec_disconnected": not self.disconnect_errors,
            "other_devices_preserved": True,
            "errors": list(self.disconnect_errors),
        }
        if self.directory:
            try:
                self.directory.update_config(device_disconnect=self.state["device_disconnect"])
            except Exception as exc:
                self.state["state_save_error"] = str(exc)
                if failure is None:
                    raise
        self.closed = True
        self.current_step = None
        self.revision += 1
        self.states[FINISH_ID] = {"status": "failed" if errors else "completed", "error": "；".join(errors)}
        self.outputs.update(X="OFF" if not errors else "未知", Z="OFF" if not errors else "未知",
            **{"Y RF": "OFF" if not errors else "未知", "温控": "ON" if not errors else "未知"})
        try:
            self.publish("会话已结束")
            report_runtime_progress("finished", "采集会话已结束", 100)
        except Exception:
            if failure is None and not errors:
                raise
        if errors and failure is None:
            raise RuntimeError("安全收尾失败：" + "；".join(errors))


def run(params: MxYRFFrequencyResponseParams, *, project_root=None, workflow_type=Workflow) -> Path:
    ctx = workflow_type(params, project_root=project_root)
    failure = None
    try:
        ctx.execute([stage.id for stage in ctx.stages if stage.id != FINISH_ID])
        if ctx.quality_error:
            raise ctx.quality_error
        return require_run_directory(ctx.directory).root
    except BaseException as exc:
        failure = exc
        raise
    finally:
        ctx.finish(failure)


def main() -> int:
    params = load_runtime_params(MxYRFFrequencyResponseParams)
    run(params)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
