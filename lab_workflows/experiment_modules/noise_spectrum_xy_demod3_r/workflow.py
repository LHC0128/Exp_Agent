"""完整运行与分步会话共用编排；设备配置、采集和科学算法分别内聚。"""
from __future__ import annotations

from typing import Any
from copy import deepcopy
from pathlib import Path
from uuid import uuid4
from ...common import WorkflowCancelled, find_project_root, load_safety_limits
from ...experiment_runtime import check_cancelled, load_runtime_params, report_runtime_progress
from ...instrument_config import instrument_config_snapshot
from ...steps import DeviceSession, configure_temperature_control, create_run_directory
from ...steps.safety_shutdown import disconnect_device_mapping
from lab_workflows.workflow_state import write_state
from . import acquisition, excitation, preparation, run_format
from .models import NoiseSpectrumXYDemod3RParams
from .scan import build_scan_axes, estimate_scan_duration_s
from .stages import ACQUISITION, FINISH_ID, invalidate, validate_selection
from ...steps.run_directory import require_run_directory
from lab_workflows.workflow_stages import initial_states
from lab_workflows.common import data_root

EXPERIMENT_ID = run_format.EXPERIMENT_ID
EXPERIMENT_TYPE = run_format.DATA_TYPE
PURPOSE = "noise_spectroscopy_demod3_r"
# 保留旧计算/采集工具导入兼容；业务实现只有一份。
_build_waveforms = excitation.build_waveforms
_save_raw_matrix = acquisition.save_matrix
_interruptible_sleep = excitation.sleep
AW_AMPLITUDE_FLOOR_VPP = excitation.AW_AMPLITUDE_FLOOR_VPP


class Workflow:
    stages = ACQUISITION

    def __init__(self, params, *, project_root=None, session_id=None):
        self.root = Path(project_root).resolve() if project_root else find_project_root()
        self.params, self.mapping = preparation.preflight(params, self.root)
        self.limits = load_safety_limits(self.root)
        self.config_revision = self._configuration_revision()
        self.session_id, self.revision = session_id or uuid4().hex, 0
        self.states = initial_states(self.stages)
        self.devices, self.channels = {}, {}
        # 线圈驱动（映射键 → FieldDrive）：连接时就地填充，初始化、收尾与运行状态快照共用。
        self.drives: dict[str, Any] = {}
        self.device_session = DeviceSession()
        self.directory = self.run_parameters = self.current_step = None
        self.closed = self.round_sealed = self.clock_failed = self.outputs_started = False
        self.xy_phase_deg = None
        self.state = self._initial_state()
        self.outputs = {key: "未知" for key in ("X", "Y", "Z", "双路外触发", "温控", "Pump")}

    def _initial_state(self) -> dict[str, Any]:
        control, envelope, frequencies = build_scan_axes(self.params)
        return dict(experiment_id=EXPERIMENT_ID, data_type=EXPERIMENT_TYPE, purpose=PURPOSE,
            execution_mode="typed_workflow", raw_format_version=run_format.RAW_FORMAT_VERSION,
            completion_status="running", data_files=["raw/" + run_format.RAW_FILE],
            scan=dict(control_frequency_Hz=control.tolist(), xy_envelope_voltage_V=envelope.tolist(),
                demod3_frequency_Hz=frequencies.tolist(), estimated_duration_s=estimate_scan_duration_s(self.params),
                temperature_batch_points=self.params.temp_recovery_batch_points,
                temperature_recovery_time_s=self.params.temp_recovery_time_s),
            xy_aw_output=dict(mode="auto_per_envelope", vpp_formula="2 * |V_env| per scan point",
                offset_V=0, amplitude_floor_vpp=AW_AMPLITUDE_FLOOR_VPP,
                zero_envelope_policy="upload zero waveform at floor amplitude, keep outputs OFF"))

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
            output_source="最近成功模块的写入结果；未额外回读物理输出", demod_mode="demod3_r",
            xy_phase_calibration=self.state.get("xy_phase_calibration"),
            demod_phase_deg=self.state.get("demod0_phase", {}).get("phase_shift_deg"),
            clock_sources=self.state.get("clock_sources", {}), daq_settings=self.state.get("actual_rates"),
            safety_shutdown=self.state.get("safety_shutdown"))

    def publish(self, message="等待选择下一模块"):
        value = self.snapshot()
        write_state(data_root(self.root) / ".gui_jobs" / self.session_id / "session.json", value)
        if self.directory and not self.round_sealed:
            write_state(self.directory.root / "acquisition_state.json", value)
        report_runtime_progress(self.current_step or "waiting", message, data={"workflow_session": value})

    def save(self):
        if self.directory and not self.round_sealed:
            self.directory.update_config(**self.state)

    def update_parameters(self, values):
        if self.current_step:
            raise ValueError("模块执行中不能应用参数")
        self.recheck()
        old = self.params.to_external()
        if unknown := values.keys() - old.keys():
            raise ValueError("未知参数：" + "、".join(sorted(unknown)))
        params, mapping = preparation.preflight(type(self.params).from_external(old | values), self.root)
        changed = {key for key, value in params.to_external().items() if value != old[key]}
        for stage in self.stages:
            if changed.intersection(stage.parameters):
                invalidate(self.stages, self.states, stage.id)
        self.params, self.mapping = params, mapping
        self.revision += 1
        self.publish("参数已应用；请显式重跑受影响模块，不会自动设置输出")

    def _new_directory(self):
        inherited = self.state
        if self.directory and not self.round_sealed:
            self.state.update(completion_status="failed", failure_reason="重跑替代本轮，已有数据保留")
            self.save()
        self.directory = create_run_directory(EXPERIMENT_TYPE, self.params.run_tag, self.params.to_external(),
            schema_version=self.params.schema_version, project_root=self.root)
        self.run_parameters, self.round_sealed = self.params.to_external(), False
        self.state = self._initial_state()
        for key in ("clock_sources", "temperature_control", "initial_temperature_c", "demod0_phase",
                    "xy_phase_calibration", "actual_rates", "hf2_snapshot", "drives"):
            if key in inherited:
                self.state[key] = deepcopy(inherited[key])
        self.save()

    def execute(self, selected):
        selected = validate_selection(self.stages, self.states, selected)
        if selected != [FINISH_ID]:
            self.recheck()
        if any(item not in ("A01", FINISH_ID) for item in selected) and (
                self.directory is None or self.round_sealed or self.run_parameters != self.params.to_external()
                or ("A11" in selected and self.states["A11"]["status"] != "pending")):
            self._new_directory()
        self.revision += 1
        for item in selected:
            if item == FINISH_ID:
                self.finish()
                break
            check_cancelled()
            if item != "A01":
                invalidate(self.stages, self.states, item)
            self.current_step = item
            self.states[item] = dict(status="running", error="")
            failure = None
            try:
                self.publish(next(s.title for s in self.stages if s.id == item))
                self._execute_step(item)
                self.states[item] = dict(status="completed", error="")
                if item == "A11":
                    self.states[item]["artifacts"] = ["raw/" + run_format.RAW_FILE]
            except BaseException as exc:
                failure = exc
                status = "cancelled" if isinstance(exc, (WorkflowCancelled, KeyboardInterrupt)) else (
                    "quality_failed" if isinstance(exc, ValueError) else "failed")
                self.states[item] = dict(status=status, error=str(exc))
                self.state.update(completion_status=status, failure_reason=str(exc))
                try:
                    self.save()
                except Exception as error:
                    self.state["state_save_error"] = str(error)
                raise
            finally:
                self.current_step = None
                try:
                    if item == "A11" and self.round_sealed and failure is None:
                        write_state(require_run_directory(self.directory).root / "acquisition_state.json", self.snapshot())
                    self.publish(f"{item} {self.states[item]['status']}")
                except Exception:
                    if failure is None:
                        raise
        return self.snapshot()

    def _execute_step(self, item):
        p, d = self.params, self.devices
        if item == "A01":
            self.recheck()
        elif item == "A02":
            if not d:
                try:
                    self.channels = preparation.connect(p, self.mapping, self.device_session, d,
                                                        self.drives, self.root)
                except BaseException:
                    self.device_session.cleanup_connection_failure()
                    d.clear()
                    self.drives.clear()
                    raise
                self.record_drives()
        elif item == "A03":
            try:
                self.state["clock_sources"] = preparation.clocks(d, self.mapping, self.drives)
                self.clock_failed = False
            except BaseException:
                self.clock_failed = True
                raise
        elif item == "A04":
            self.outputs_started = True
            preparation.initial_outputs(p, d, self.channels, self.mapping, self.root, self.drives)
            self.record_drives()
            excitation.set_temp(self, True)
            self.outputs.update(X="OFF", Y="OFF", Z="OFF", **{"双路外触发": "OFF", "温控": "ON"})
        elif item == "A05":
            status = configure_temperature_control(d.get("tec"), p.temperature, channel=1)
            self.state.update(temperature_control=status.to_dict(), initial_temperature_c=status.actual_temperature_c)
        elif item == "A06":
            excitation.pump_and_triggers(self)
            self.outputs.update(Pump="载波与门控 ON", **{"双路外触发": "连续 ON"})
        elif item == "A07":
            excitation.demod0(self)
        elif item == "A08":
            excitation.loopback(self)
        elif item == "A09":
            excitation.xy_phase(self)
            self.outputs.update(X="校相 AW ON", Y="校相 AW ON")
        elif item == "A10":
            if self.xy_phase_deg is None:
                raise RuntimeError("DirectAW 尚未校相，请先执行 A09")
            rate, _ = excitation.configure_demod3(self, p.demod3_freq_start_hz)
            self.state.setdefault("actual_rates", {})["demod3_Sa_s"] = float(rate)
            hfi = d["lockin"]
            base, aux = hfi.demod_path(p.demod3_idx), hfi.aux_out_path(p.auxout_index)
            self.state["hf2_snapshot"] = dict(demod0_phase_shift_deg=self.state["demod0_phase"]["phase_shift_deg"],
                direct_aw_phase_deg=float(self.xy_phase_deg), direct_aw_phase_converged=True,
                demod3_rate_Sa_s=float(hfi.get_double(base + "/rate")),
                demod3_time_constant_s=float(hfi.get_double(base + "/timeconstant")),
                demod3_adcselect=int(hfi.get_int(base + "/adcselect")),
                auxout_outputselect=int(hfi.get_int(aux + "/outputselect")),
                auxout_scale=float(hfi.get_double(aux + "/scale")), auxout_offset_V=float(hfi.get_double(aux + "/offset")))
        elif item == "A11":
            excitation.verify_ready(self)
            self.state.update(acquisition.acquire_scan(self))
            errors = self._shutdown(disconnect_tec=False)
            if errors:
                raise RuntimeError("安全收尾失败：" + "；".join(errors))
            self.state.update(completion_status="completed", failure_reason=None)
            self.save()
            self.round_sealed = True
            # 收尾已改变 XY/外触发模式，再采必须重新准备，不能复用旧相位凭据。
            invalidate(self.stages, self.states, "A04")
        self.save()

    def record_drives(self):
        """线圈驱动快照（后端、端点、线圈/回路、限值键、最后命令状态）写入运行状态。"""
        self.state["drives"] = {key: drive.snapshot() for key, drive in self.drives.items()}

    def _shutdown(self, *, disconnect_tec=True):
        errors = []
        if self.devices:
            if self.outputs_started:
                report = preparation.shutdown(self.devices, self.channels, drives=self.drives,
                                              disconnect_tec=disconnect_tec)
                self.record_drives()
                self.state["safety_shutdown"] = report.to_dict()
                errors.extend(report.errors)
                self.outputs.update({key: "未知" if errors else value for key, value in
                    {"X": "OFF", "Y": "OFF", "Z": "OFF", "双路外触发": "OFF", "温控": "ON"}.items()})
            if self.clock_failed or (not self.outputs_started and disconnect_tec):
                errors.extend(disconnect_device_mapping({str(i): device for i, device in
                    enumerate(self.device_session.unique_devices())}))
        return errors

    def finish(self, failure=None):
        if self.closed:
            return
        errors = list(disconnect_device_mapping({"TEC": self.devices.get("tec")})) if self.round_sealed else self._shutdown()
        self.closed, self.current_step = True, None
        self.revision += 1
        self.states[FINISH_ID] = dict(status="failed" if errors else "completed", error="；".join(errors))
        if not self.round_sealed:
            self.state.update(completion_status="cancelled" if isinstance(failure, (WorkflowCancelled, KeyboardInterrupt)) else "failed",
                failure_reason=str(failure) if failure else self.state.get("failure_reason", "本轮未完整采集"))
        if errors:
            self.state["safety_shutdown"] = dict(self.state.get("safety_shutdown") or {}, completed=False, errors=errors)
        try:
            self.save()
            self.publish("会话已结束")
            report_runtime_progress("finished", "采集会话已结束", 100, data={"estimated_remaining_seconds": None})
        except Exception:
            if failure is None and not errors:
                raise
        if errors and failure is None:
            raise RuntimeError("安全收尾失败：" + "；".join(errors))


def run(params: NoiseSpectrumXYDemod3RParams, *, project_root=None) -> Path:
    ctx = Workflow(params, project_root=project_root)
    failure = None
    try:
        ctx.execute([s.id for s in ACQUISITION if s.id != FINISH_ID])
        return require_run_directory(ctx.directory).root
    except BaseException as exc:
        failure = exc
        raise
    finally:
        ctx.finish(failure)


def main():
    run(load_runtime_params(NoiseSpectrumXYDemod3RParams))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
