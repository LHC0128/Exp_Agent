"""原子磁力仪实验系统本地 FastAPI 入口。"""

from __future__ import annotations

import asyncio
import json
from typing import Any, Literal
from uuid import uuid4

from fastapi import FastAPI, HTTPException, Query, Request, Response
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from hardware_gate import hardware_allowed

from lab_workflows import agent_views
from lab_workflows.capabilities import discover
from lab_workflows.knowledge import knowledge
from lab_workflows.clock_sync import initialize_output_loads, synchronize_clocks
from lab_workflows.common import find_project_root, load_mapping
from lab_workflows.setups import (
    SetupConfigError, capture_setup, create_setup, load_setup_registry, set_active_setup, update_setup,
)
from lab_workflows.devices import discover_devices
from lab_workflows.device_ports import (
    DevicePortsStorageError,
    read_device_ports,
    save_device_ports,
)
from lab_workflows.wiring import (
    WiringComparison,
    WiringRevision,
    WiringStorageError,
    compare_wiring,
    read_wiring,
    read_wiring_revision,
    save_wiring,
)
from lab_workflows.instrument_control import (
    ControlRevisionConflict,
    apply_control_target_current_source,
    apply_control_target_emission,
    apply_control_target_generator,
    apply_control_target_laser,
    apply_control_target_scope,
    apply_control_target_tec,
    apply_control_target_lockin,
    capture_control_target_lockin,
    apply_current_source,
    apply_generator_channel,
    apply_laser_emission,
    apply_laser_settings,
    apply_scope,
    list_control_targets,
    read_control_target,
    read_control_targets,
    read_device,
)
from lab_workflows.instrument_config import (
    RevisionConflict,
    discover_visa_devices,
    public_device_library,
    public_physical_mappings,
    save_device_library,
    save_physical_mappings,
    select_lockin_device,
)
from lab_workflows.keithley_arb import (
    convert_frequency_source,
    parse_arbitrary_text,
    parse_calibration_text,
)
from lab_workflows.experiments import get_experiment, list_experiments
from lab_workflows.experiments.archived import ARCHIVED_EXPERIMENTS, ARCHIVE_PATH
from lab_workflows.experiment_modules.rf_sensitivity_direct_aw.run_format import EXPERIMENT_ID as RF_DIRECT_AW_ID
from lab_workflows.experiment_modules.rf_sensitivity_direct_aw.definition import comparison_runner as rf_direct_aw_comparison_runner
from lab_workflows.experiments.catalog import (
    add_tag,
    apply_parameter_layout,
    assign_tag,
    public_catalog,
    rename_tag,
    set_experiment_archived,
    set_experiment_description,
    set_experiment_metadata,
    set_parameter_layout,
    validate_parameter_layout,
)
from lab_workflows.phase_calibration import calibrate_demod0_safely
from lab_workflows.z_arbitrary_control import (
    ZArbitraryControlService, ZArbitrarySettings, list_sources, preview_source,
)

from .jobs import (
    DevHardwareDisabled, Job, RestartInProgressError, ShutdownInProgressError, manager,
)
from .job_ledger import validate_request_id
from .server_runtime import await_shutdown
from .workflow_sessions import WorkflowSessionService
from .run_paths import (
    Runtime,
    WORKFLOW_RUN_FORMATS,
    read_yaml as _read_yaml,
)
from .runs_api import (
    AnalysisBody,
    _create_analysis_job,
    analyze_run,
    create_router as runs_router,
)
from .legacy_history import create_router as legacy_history_router
from .legacy_history.bell_bloom_z import bell_bloom_z_runs, bell_bloom_z_summary
from .rf_aw_extra_api import _rf_direct_aw_comparison_dir, create_router as rf_aw_router
from .noise_spectrum_xy import XYSessionService, create_router as xy_router
from .updates import UpdatesService, create_router as updates_router
from .script_jobs import create_router as script_jobs_router
from .instrument_monitor import create_router as instrument_monitor_router
from .rf_sensitivity_direct_aw import RFSessionService, create_router as rf_workflow_router
from .rf_sensitivity_aw_known_noise import RFKnownNoiseSessionService
from .rf_control_scale_sensitivity import RFControlScaleSessionService
from .noise_spectrum_xy_known_noise import KnownNoiseSessionService
from .noise_spectrum_xy_probe_am import ProbeAMSessionService
from .static_sensitivity import StaticSessionService
from .detection_chain_frequency_response import DetectionChainFrequencyResponseSessionService
from .mx_y_rf_sensitivity import MxYRFSessionService
from .mx_y_rf_probe_detuning_optimization import MxYRFProbeDetuningSessionService
from .mx_y_rf_power_optimization import MxYRFPowerOptimizationSessionService
from .scope_capture import ScopeCaptureSessionService
from .mx_y_rf_frequency_response import MxYRFFrequencyResponseSessionService
from .mx_y_optimal_control_rf_frequency_response import MxYOptimalControlFrequencySessionService
from .mx_z_optimal_control_rf_sensitivity import MxZOptimalControlRFSessionService, create_router as mx_z_optimal_rf_router
from .mx_main_field_calibration import MxMainFieldCalibrationSessionService
from .mx_main_field_scope_noise_spectrum import MxMainFieldScopeNoiseSessionService, create_router as mx_main_field_scope_router
from .noise_spectrum_xy_demod3_r import NoiseSpectrumXYDemod3RSessionService, create_router as demod3_r_router
from .projection_noise import ProjectionNoiseSessionService, create_router as projection_noise_router
from .photon_shot_noise import PhotonShotNoiseSessionService, create_router as photon_router
from .rf_sensitivity_constxy_frequency import ConstXYSessionService, create_router as constxy_router
from .t1_calibration import T1SessionService, create_router as t1_router
from .t2_calibration import T2SessionService, create_router as t2_router
from .rf_sensitivity_direct_aw_frequency import RFDirectAWFrequencySessionService, create_router as rf_direct_frequency_router
from .xy_direct_aw_dc_calibration import XYDirectAWDCSessionService, create_router as xy_dc_router
from .bb_power_scan_burst import BBPowerScanBurstSessionService, create_router as bb_power_router
from .bb_duty_scan_burst import BBDutySessionService, create_router as bb_duty_router
from .coil_drive_characterization import CoilDriveSessionService, create_router as coil_drive_router
from .coil_constant_calibration import CoilConstantSessionService, create_router as coil_constant_router
from .z_chain_stability import ZChainStabilitySessionService, create_router as z_chain_stability_router
from .pi_pulse_calibration import PiPulseCalibrationSessionService, create_router as pi_pulse_calibration_router
from .pi_width_scan import PiWidthScanSessionService, create_router as pi_width_scan_router
from .rf_phase_response import RfPhaseResponseSessionService, create_router as rf_phase_response_router
from .rf_phase_sensitivity import RfPhaseSensitivitySessionService, create_router as rf_phase_sensitivity_router
from .mx_standard_rf_phase_sensitivity import (
    MxStandardRfPhaseSensitivitySessionService,
    create_router as mx_standard_rf_phase_sensitivity_router,
)
from .mx_sine_control_rf_phase_sensitivity import (
    MxSineControlRfPhaseSensitivitySessionService,
    create_router as mx_sine_control_rf_phase_sensitivity_router,
)
from .mx_rf_amplitude_sensitivity_scan import (
    MxRfAmplitudeSensitivityScanSessionService,
    create_router as mx_rf_amplitude_sensitivity_scan_router,
)
from .mx_sine_control_field_optimization import (
    MxSineControlFieldOptimizationSessionService,
    create_router as mx_sine_control_field_optimization_router,
)
from .rf_phase_sensitivity_main_field_scan import (
    RfPhaseSensitivityMainFieldScanSessionService,
    create_router as rf_phase_sensitivity_main_field_scan_router,
)
from .bperp_null import BperpNullSessionService, create_router as bperp_null_router
from .z_field_bandwidth import ZFieldBandwidthSessionService, create_router as z_bandwidth_router
from .mx_z_field_calibration import MxZFieldCalibrationSessionService
from .bell_bloom_z_field_calibration import BellBloomZFieldCalibrationSessionService
from .schemas import (
    ControlCurrentSourceBody,
    ControlEmissionBody,
    ControlGeneratorBody,
    ControlLaserBody,
    ControlRevisionBody,
    ControlScopeBody,
    ControlTargetCatalog,
    ControlTargetBulkResponse,
    ControlTargetResponse,
    ControlTecBody,
    ControlLockinBody,
    ControlLockinCaptureBody,
    LockinSelectionBody,
    CurrentSourceSettingsBody,
    DeviceSnapshot,
    DeviceSummary,
    DevicePortsBody,
    DevicePortsResponse,
    WiringBody,
    WiringDiffBody,
    ExperimentWiringDiff,
    WiringResponse,
    ExperimentArchiveBody,
    GeneratorChannelSettingsBody,
    LaserEmissionSettingsBody,
    LaserSettingsBody,
    ScopeSettingsBody,
    SetupActiveBody,
    SetupCreateBody,
    SetupUpdateBody,
    ZArbitraryActionBody,
    ZArbitraryPreview,
    ZArbitrarySourceItem,
    ZArbitraryStatus,
)


from contextlib import asynccontextmanager


@asynccontextmanager
async def lifespan(application):
    try:
        yield
    finally:
        manager.begin_shutdown()
        try:
            for service in _workflow_session_services():
                service.close_communication()
        finally:
            # 完成归属在全局任务管理器；不再只等待有会话对象的任务。
            await await_shutdown(asyncio.get_running_loop().run_in_executor(
                None, manager.wait_for_shutdown,
            ))


def _workflow_session_services():
    """返回所有已注册会话，供退出时统一关闭通信。"""
    return tuple(service for service in globals().values() if isinstance(service, WorkflowSessionService))


def _register_session(service_type, router, **options):
    """注册路由并返回公开实例，供调用方和退出流程共用。"""
    service = service_type(lambda: ROOT, manager)
    app.include_router(router(service, **options))
    return service


# 接线图线缆字段仅在序列化时省略 null，校验结构不变；合并输入/输出 schema 以保留既有公开类型名。
app = FastAPI(title="原子磁力仪实验控制台", version="0.1.0", lifespan=lifespan, separate_input_output_schemas=False)
app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://127.0.0.1:5173", "http://localhost:5173"],
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.middleware("http")
async def archived_experiment_card_only(request: Request, call_next):
    """归档代码没有运行入口；旧书签/API 同样不能绕过卡片限制。"""
    parts = request.url.path.strip("/").split("/")
    experiment_id = None
    metadata = False
    if parts[:2] == ["api", "experiments"] and len(parts) >= 3:
        experiment_id = parts[2]
        metadata = len(parts) == 3 or (len(parts) == 4 and parts[3] in {
            "archive", "tag", "description", "metadata",
        })
    elif parts[:2] == ["api", "runs"]:
        experiment_id = parts[2] if len(parts) >= 3 else request.query_params.get("experiment_id")
    if experiment_id in ARCHIVED_EXPERIMENTS and not metadata:
        return JSONResponse(status_code=410, content={
            "detail": f"实验已归档，GUI 仅保留卡片；代码位于 {ARCHIVE_PATH}，参数和历史数据仍保留。",
        })
    return await call_next(request)


@app.exception_handler(RestartInProgressError)
async def handle_restart_in_progress(request: Request, exc: RestartInProgressError):
    return JSONResponse(
        status_code=503,
        content={"detail": str(exc)},
        headers={"X-Error-Code": "restarting"},
    )


@app.exception_handler(DevHardwareDisabled)
async def handle_dev_hardware_disabled(request: Request, exc: DevHardwareDisabled):
    return JSONResponse(
        status_code=409,
        content={"detail": str(exc)},
        headers={"X-Error-Code": "dev_hardware_disabled"},
    )


@app.exception_handler(ShutdownInProgressError)
async def handle_shutdown_in_progress(request: Request, exc: ShutdownInProgressError):
    return JSONResponse(
        status_code=503,
        content={"detail": str(exc)},
        headers={"X-Error-Code": "shutting_down"},
    )


ROOT = find_project_root()
manager.setup_resolver = lambda: capture_setup(ROOT).id
INSTANCE_ID = uuid4().hex
z_arbitrary_service = ZArbitraryControlService(ROOT)
app.include_router(script_jobs_router(manager, lambda: ROOT))
app.include_router(instrument_monitor_router(manager, lambda: ROOT))
xy_sessions = _register_session(XYSessionService, xy_router)
known_noise_sessions = _register_session(KnownNoiseSessionService, xy_router)
probe_am_sessions = _register_session(ProbeAMSessionService, xy_router)
rf_sessions = _register_session(RFSessionService, rf_workflow_router)
rf_known_noise_sessions = _register_session(RFKnownNoiseSessionService, rf_workflow_router)
rf_control_scale_sessions = _register_session(RFControlScaleSessionService, rf_workflow_router, include_history=True)
static_sessions = _register_session(StaticSessionService, rf_workflow_router)
detection_chain_sessions = _register_session(DetectionChainFrequencyResponseSessionService, xy_router)
mx_y_rf_sessions = _register_session(MxYRFSessionService, xy_router, include_history=True)
mx_y_rf_probe_detuning_sessions = _register_session(MxYRFProbeDetuningSessionService, xy_router, include_history=True)
mx_y_rf_power_sessions = _register_session(MxYRFPowerOptimizationSessionService, xy_router, include_history=True)
mx_main_field_sessions = _register_session(MxMainFieldCalibrationSessionService, xy_router, include_history=True)
mx_main_field_scope_sessions = _register_session(MxMainFieldScopeNoiseSessionService, mx_main_field_scope_router)
demod3_r_sessions = _register_session(NoiseSpectrumXYDemod3RSessionService, demod3_r_router)
projection_noise_sessions = _register_session(ProjectionNoiseSessionService, projection_noise_router)
photon_sessions = _register_session(PhotonShotNoiseSessionService, photon_router)
constxy_sessions = _register_session(ConstXYSessionService, constxy_router)
t1_sessions = _register_session(T1SessionService, t1_router)
t2_sessions = _register_session(T2SessionService, t2_router)
rf_direct_frequency_sessions = _register_session(RFDirectAWFrequencySessionService, rf_direct_frequency_router)
xy_dc_sessions = _register_session(XYDirectAWDCSessionService, xy_dc_router)
bb_power_sessions = _register_session(BBPowerScanBurstSessionService, bb_power_router)
bb_duty_sessions = _register_session(BBDutySessionService, bb_duty_router)
coil_drive_sessions = _register_session(CoilDriveSessionService, coil_drive_router)
coil_constant_sessions = _register_session(CoilConstantSessionService, coil_constant_router)
z_chain_stability_sessions = _register_session(ZChainStabilitySessionService, z_chain_stability_router)
pi_pulse_calibration_sessions = _register_session(PiPulseCalibrationSessionService, pi_pulse_calibration_router)
pi_width_scan_sessions = _register_session(PiWidthScanSessionService, pi_width_scan_router)
rf_phase_response_sessions = _register_session(RfPhaseResponseSessionService, rf_phase_response_router)
rf_phase_sensitivity_sessions = _register_session(RfPhaseSensitivitySessionService, rf_phase_sensitivity_router)
mx_standard_rf_phase_sensitivity_sessions = _register_session(MxStandardRfPhaseSensitivitySessionService, mx_standard_rf_phase_sensitivity_router)
mx_sine_control_rf_phase_sensitivity_sessions = _register_session(MxSineControlRfPhaseSensitivitySessionService, mx_sine_control_rf_phase_sensitivity_router)
mx_rf_amplitude_sensitivity_scan_sessions = _register_session(MxRfAmplitudeSensitivityScanSessionService, mx_rf_amplitude_sensitivity_scan_router)
mx_sine_control_field_optimization_sessions = _register_session(MxSineControlFieldOptimizationSessionService, mx_sine_control_field_optimization_router)
rf_phase_sensitivity_main_field_scan_sessions = _register_session(RfPhaseSensitivityMainFieldScanSessionService, rf_phase_sensitivity_main_field_scan_router)
bperp_null_sessions = _register_session(BperpNullSessionService, bperp_null_router)
z_bandwidth_sessions = _register_session(ZFieldBandwidthSessionService, z_bandwidth_router)
mx_z_field_sessions = _register_session(MxZFieldCalibrationSessionService, xy_router, include_history=True)
bell_bloom_z_sessions = _register_session(BellBloomZFieldCalibrationSessionService, xy_router)
scope_capture_sessions = _register_session(ScopeCaptureSessionService, xy_router, include_history=True)
mx_y_rf_frequency_response_sessions = _register_session(MxYRFFrequencyResponseSessionService, xy_router, include_history=True)
mx_y_optimal_control_frequency_sessions = _register_session(MxYOptimalControlFrequencySessionService, xy_router)
mx_z_optimal_rf_sessions = _register_session(MxZOptimalControlRFSessionService, mx_z_optimal_rf_router)
updates_service = UpdatesService(lambda: ROOT, manager)
app.include_router(updates_router(updates_service))


@app.middleware("http")
async def disable_api_cache(request, call_next):
    """API 状态不能被浏览器缓存，避免后端升级后复用旧响应。"""
    response = await call_next(request)
    if request.url.path.startswith("/api/"):
        response.headers["Cache-Control"] = "no-store, max-age=0"
        response.headers["Pragma"] = "no-cache"
    return response


class PhaseBody(BaseModel):
    tolerance_deg: float = 1.0
    max_attempts: int = 5
    settle_time: float = 0.2


class KeithleyWaveformConvertBody(BaseModel):
    arbitrary_text: str = ""
    calibration_text: str | None = None


class ExperimentBody(BaseModel):
    parameters: dict[str, Any] = Field(default_factory=dict)


class ParameterLayoutBody(BaseModel):
    basic: list[str]
    advanced: list[str]


class ExperimentDefaultsBody(ExperimentBody):
    parameter_layout: ParameterLayoutBody | None = None


class TagBody(BaseModel):
    label: str


class TagAssignmentBody(BaseModel):
    tag_id: str


class ExperimentDescriptionBody(BaseModel):
    description: str


class ExperimentMetadataBody(BaseModel):
    title: str
    description: str


class DeviceLibraryBody(BaseModel):
    base_revision: str
    devices: dict[str, dict[str, Any]]
    network_resources: list[str] | None = None
    mapping: dict[str, dict[str, Any]] | None = None
    physical_mapping_revision: str | None = None


class PhysicalMappingsBody(BaseModel):
    base_revision: str
    mapping: dict[str, dict[str, Any]]
    constraints: dict[str, dict[str, list[str]]]


class HealthResponse(BaseModel):
    status: str
    instance_id: str
    hardware_busy: bool
    queued_hardware_jobs: int
    runtime_mode: Literal["lab", "dev"]
    active_data_types: list[str]
    agent_api_version: int
    agent_capabilities: list[str]


class RestartResponse(BaseModel):
    status: str


def _job_or_404(job_id: str) -> Job:
    try:
        return manager.get(job_id)
    except KeyError as exc:
        raise HTTPException(404, str(exc)) from exc


def _conflict(detail: str, code: str) -> HTTPException:
    """409 响应附加结构化错误码，前端按 code 分支处理。"""
    return HTTPException(409, detail, headers={"X-Error-Code": code})


def _with_short_hardware_lock(action):
    # 短时仪器操作与长任务共享同一把硬件锁和同一排队条件：
    # 存在排队任务时拒绝插队，返回 hardware_busy。开发目录在取锁前拒绝。
    manager.check_hardware_policy()
    if not manager.try_acquire_short_hardware():
        raise _conflict("其他硬件任务正在运行", "hardware_busy")
    try:
        return action()
    except ControlRevisionConflict as exc:
        raise _conflict(str(exc), "revision_conflict") from exc
    except (KeyError, ValueError, TypeError, PermissionError) as exc:
        raise HTTPException(400, str(exc)) from exc
    except Exception as exc:
        raise HTTPException(502, f"仪器操作失败: {exc}") from exc
    finally:
        manager.hardware_lock.release()


@app.get("/api/health", response_model=HealthResponse)
def health():
    return {
        "status": "ok",
        "instance_id": INSTANCE_ID,
        "hardware_busy": manager.hardware_lock.locked(),
        "queued_hardware_jobs": manager.queued_hardware_count(),
        "runtime_mode": "lab" if hardware_allowed() else "dev",
        "active_data_types": _active_acquisition_data_types(),
        "agent_api_version": agent_views.AGENT_API_VERSION,
        "agent_capabilities": list(agent_views.AGENT_CAPABILITIES),
    }


def _active_acquisition_data_types() -> list[str]:
    """正在采集（实验任务或采集会话）的数据类型；开发后端据此避开运行目录正在写入的数据。"""
    return sorted({
        definition.data_type for definition in list_experiments()
        if manager.has_active_kind(f"experiment:{definition.id}")
        or manager.has_active_kind(f"session:{definition.id}")
    })


LAB_HEALTH_URL = "http://127.0.0.1:8000/api/health"


def _dev_backend() -> bool:
    """经启动入口运行、且不在运行目录的后端（开发 GUI）。"""
    return manager.hardware_policy is not None and not hardware_allowed()


def _assert_not_dev_backend(action: str) -> None:
    if _dev_backend():
        raise HTTPException(403, f"开发目录不能{action}历史运行，请在运行目录 GUI 操作",
                            headers={"X-Error-Code": "dev_data_protected"})


def _lab_health() -> dict[str, Any] | None:
    """读取运行目录后端健康状态；8000 无响应视为运行 GUI 未启动。"""
    import urllib.request
    try:
        with urllib.request.urlopen(LAB_HEALTH_URL, timeout=2) as response:
            return json.loads(response.read().decode("utf-8"))
    except OSError:
        return None


def check_lab_data_idle(kind: str) -> None:
    """开发后端的分析/对比任务入队前检查：运行目录正在采集同类数据时拒绝。"""
    if not kind.startswith(("analysis:", "comparison:")):
        return
    definition = _experiment_or_404(kind.split(":")[1])
    health = _lab_health()
    if health is None:
        return
    if "active_data_types" not in health:
        # 旧版运行后端不报告采集类型：忙时保守拒绝。
        if health.get("hardware_busy"):
            raise _conflict("运行目录 GUI 正在执行硬件任务，暂不能在开发目录写入分析结果", "lab_run_busy")
        return
    if definition.data_type in health["active_data_types"]:
        raise _conflict("运行目录正在采集同类数据，暂不能在开发目录分析或对比", "lab_run_busy")


@app.post("/api/restart", response_model=RestartResponse, status_code=202)
def restart_backend(request: Request):
    server = getattr(request.app.state, "uvicorn_server", None)
    if server is None or not hasattr(server, "should_exit"):
        raise HTTPException(
            503,
            "当前后端不是由 GUI 启动入口运行，无法一键重启",
            headers={"X-Error-Code": "restart_unavailable"},
        )
    if not manager.begin_restart():
        raise _conflict("存在未结束的任务或硬件操作，完成后才能重启后端", "restart_busy")
    request.app.state.restart_requested = True
    server.should_exit = True
    return RestartResponse(status="restarting")


@app.get("/api/devices", response_model=list[DeviceSummary])
def devices():
    return [record.to_dict() for record in discover_devices()]


@app.get("/api/control-targets", response_model=ControlTargetCatalog)
def control_targets():
    return list_control_targets()


@app.post(
    "/api/control-targets/{mapping_key}/refresh",
    response_model=ControlTargetResponse,
)
def refresh_control_target(mapping_key: str, body: ControlRevisionBody):
    return _with_short_hardware_lock(lambda: read_control_target(
        mapping_key,
        body.device_library_revision,
        body.physical_mapping_revision,
    ))


@app.post("/api/control-targets/refresh-all", response_model=ControlTargetBulkResponse)
def refresh_all_control_targets(body: ControlRevisionBody):
    results = _with_short_hardware_lock(lambda: read_control_targets(
        body.device_library_revision,
        body.physical_mapping_revision,
    ))
    return {"results": results}


@app.put("/api/control-targets/{mapping_key}/generator", response_model=ControlTargetResponse)
def update_control_generator(mapping_key: str, body: ControlGeneratorBody):
    return _with_short_hardware_lock(lambda: apply_control_target_generator(
        mapping_key, body.device_library_revision, body.physical_mapping_revision,
        body.settings.model_dump(exclude_unset=True),
    ))


@app.put("/api/control-targets/{mapping_key}/current-source", response_model=ControlTargetResponse)
def update_control_current_source(mapping_key: str, body: ControlCurrentSourceBody):
    return _with_short_hardware_lock(lambda: apply_control_target_current_source(
        mapping_key, body.device_library_revision, body.physical_mapping_revision,
        body.settings.model_dump(exclude_unset=True),
    ))


@app.put("/api/control-targets/{mapping_key}/laser", response_model=ControlTargetResponse)
def update_control_laser(mapping_key: str, body: ControlLaserBody):
    return _with_short_hardware_lock(lambda: apply_control_target_laser(
        mapping_key, body.device_library_revision, body.physical_mapping_revision,
        body.settings.model_dump(exclude_unset=True),
    ))


@app.put("/api/control-targets/{mapping_key}/emission", response_model=ControlTargetResponse)
def update_control_emission(mapping_key: str, body: ControlEmissionBody):
    return _with_short_hardware_lock(lambda: apply_control_target_emission(
        mapping_key, body.device_library_revision, body.physical_mapping_revision,
        body.settings.model_dump(exclude_unset=True),
    ))


@app.put("/api/control-targets/{mapping_key}/scope", response_model=ControlTargetResponse)
def update_control_scope(mapping_key: str, body: ControlScopeBody):
    return _with_short_hardware_lock(lambda: apply_control_target_scope(
        mapping_key, body.device_library_revision, body.physical_mapping_revision,
        body.settings.model_dump(exclude_unset=True),
    ))


@app.put("/api/control-targets/{mapping_key}/tec", response_model=ControlTargetResponse)
def update_control_tec(mapping_key: str, body: ControlTecBody):
    return _with_short_hardware_lock(lambda: apply_control_target_tec(
        mapping_key, body.device_library_revision, body.physical_mapping_revision,
        body.settings.model_dump(exclude_unset=True),
    ))


@app.get("/api/device-library")
def device_library():
    return public_device_library(ROOT)


@app.get("/api/device-ports", response_model=DevicePortsResponse)
def device_ports() -> DevicePortsResponse:
    """端口档案只读人工元数据，不获取硬件锁或读取仪器。"""
    try:
        return read_device_ports(ROOT)
    except DevicePortsStorageError as exc:
        raise HTTPException(500, str(exc)) from exc


@app.put("/api/device-ports", response_model=DevicePortsResponse)
def update_device_ports(body: DevicePortsBody) -> DevicePortsResponse:
    """独立修订锁仅保护端口文件，不复用设备配置/硬件任务锁。"""
    try:
        return save_device_ports(ROOT, body)
    except RevisionConflict as exc:
        raise _conflict(str(exc), "revision_conflict") from exc
    except DevicePortsStorageError as exc:
        raise HTTPException(500, str(exc)) from exc


@app.get("/api/wiring", response_model=WiringResponse)
def wiring() -> WiringResponse:
    """只读解析当前接线与全部目标接线，不接触硬件或写入配置。"""
    try:
        return read_wiring(ROOT)
    except WiringStorageError as exc:
        raise HTTPException(500, str(exc)) from exc


@app.get("/api/wiring/revision", response_model=WiringRevision)
def wiring_revision() -> WiringRevision:
    """只读接线清单修订；不解析器件，不接触硬件。"""
    try:
        return read_wiring_revision(ROOT)
    except WiringStorageError as exc:
        raise HTTPException(500, str(exc)) from exc


@app.put("/api/wiring", response_model=WiringResponse)
def update_wiring(body: WiringBody) -> WiringResponse:
    """整份保存接线清单；存在未解析的器件、端口或设置时拒绝写入。"""
    try:
        return save_wiring(ROOT, body)
    except RevisionConflict as exc:
        raise _conflict(str(exc), "revision_conflict") from exc
    except WiringStorageError as exc:
        raise HTTPException(422, str(exc)) from exc


@app.post("/api/wiring/diff", response_model=WiringComparison)
def wiring_diff(body: WiringDiffBody) -> WiringComparison:
    """比较传入的两份接线并给出按仪器分组的清单；只读端口档案，不写磁盘。"""
    return compare_wiring(ROOT, body.objects, body.current, body.target)


@app.put("/api/lockin-selection")
def update_lockin_selection(body: LockinSelectionBody):
    return _with_configuration_lock(lambda: select_lockin_device(
        body.device_id, device_library_revision=body.device_library_revision,
        physical_mapping_revision=body.physical_mapping_revision, root=ROOT,
    ))


@app.put("/api/control-targets/{mapping_key}/lockin", response_model=ControlTargetResponse)
def update_control_lockin(mapping_key: str, body: ControlLockinBody):
    return _with_short_hardware_lock(lambda: apply_control_target_lockin(
        mapping_key, body.device_library_revision, body.physical_mapping_revision,
        body.settings.model_dump(exclude_unset=True),
    ))


@app.post("/api/control-targets/{mapping_key}/lockin-capture")
def acquire_control_lockin(mapping_key: str, body: ControlLockinCaptureBody):
    def runner(job: Job):
        job.cancellation.raise_if_cancelled()
        return capture_control_target_lockin(
            mapping_key, body.device_library_revision, body.physical_mapping_revision,
            body.settings.model_dump(exclude_none=True),
            cancellation_check=job.cancellation.raise_if_cancelled,
        )
    return manager.create("lockin-capture", runner).public()


def _with_configuration_lock(action):
    """设备库/物理映射写入：检查与写入在硬件锁内原子完成。

    仅做一次 lock 检查后直接写入会留下 TOCTOU 竞态（检查后排队
    任务可能立刻获得硬件锁并开始配置硬件），因此这里与硬件任务
    调度同步：存在排队任务或运行中任务时拒绝，通过后持锁完成写入。
    """
    if not manager.try_acquire_short_hardware():
        raise _conflict("硬件任务运行期间不能修改设备配置", "hardware_busy")
    try:
        return action()
    except RevisionConflict as exc:
        raise _conflict(str(exc), "revision_conflict") from exc
    except SetupConfigError as exc:
        raise HTTPException(422, str(exc)) from exc
    except (ValueError, TypeError) as exc:
        raise HTTPException(422, {"errors": [str(exc)]}) from exc
    finally:
        manager.hardware_lock.release()


def _switch_active_setup(setup_id: str, base_revision: str):
    """硬件空闲且没有排队任务时切换当前装置，复用配置写入互斥。"""
    registry = _with_configuration_lock(
        lambda: set_active_setup(setup_id, base_revision=base_revision, root=ROOT)
    )
    return registry.public()


@app.put("/api/device-library")
def update_device_library(body: DeviceLibraryBody):
    return _with_configuration_lock(
        lambda: save_device_library(
            body.devices,
            base_revision=body.base_revision,
            network_resources=body.network_resources,
            mapping=body.mapping,
            physical_mapping_revision=body.physical_mapping_revision,
            root=ROOT,
        )
    )


@app.post("/api/device-library/discover-visa")
def discover_device_library():
    return _with_short_hardware_lock(lambda: discover_visa_devices(ROOT))


@app.get("/api/setups")
def setups():
    try:
        return load_setup_registry(ROOT).public()
    except SetupConfigError as exc:
        raise HTTPException(422, str(exc)) from exc


@app.put("/api/setups/active")
def activate_setup(body: SetupActiveBody):
    return _switch_active_setup(body.setup_id, body.base_revision)


@app.post("/api/setups")
def add_setup(body: SetupCreateBody):
    registry = _with_configuration_lock(lambda: create_setup(
        body.label, copy_from=body.copy_from, base_revision=body.base_revision, root=ROOT,
    ))
    return registry.public()


@app.patch("/api/setups/{setup_id}")
def patch_setup(setup_id: str, body: SetupUpdateBody):
    registry = _with_configuration_lock(lambda: update_setup(
        setup_id, base_revision=body.base_revision, label=body.label, archived=body.archived, root=ROOT,
    ))
    return registry.public()


@app.get("/api/physical-mappings")
def physical_mappings():
    return public_physical_mappings(ROOT)


@app.put("/api/physical-mappings")
def update_physical_mappings(body: PhysicalMappingsBody):
    return _with_configuration_lock(
        lambda: save_physical_mappings(
            body.mapping,
            body.constraints,
            base_revision=body.base_revision,
            root=ROOT,
        )
    )


@app.post("/api/devices/{device_id}/refresh", response_model=DeviceSnapshot)
def refresh_device(device_id: str):
    return _with_short_hardware_lock(lambda: read_device(device_id))


@app.put(
    "/api/devices/{device_id}/channels/{channel}",
    response_model=DeviceSnapshot,
)
def update_channel(
    device_id: str,
    channel: int,
    body: GeneratorChannelSettingsBody,
):
    return _with_short_hardware_lock(
        lambda: apply_generator_channel(
            device_id,
            channel,
            body.settings.model_dump(exclude_unset=True),
        )
    )


@app.put("/api/devices/{device_id}/scope", response_model=DeviceSnapshot)
def update_scope(device_id: str, body: ScopeSettingsBody):
    return _with_short_hardware_lock(
        lambda: apply_scope(
            device_id,
            body.settings.model_dump(exclude_unset=True),
        )
    )


@app.put(
    "/api/devices/{device_id}/current-source",
    response_model=DeviceSnapshot,
)
def update_current_source(
    device_id: str,
    body: CurrentSourceSettingsBody,
):
    return _with_short_hardware_lock(
        lambda: apply_current_source(
            device_id,
            body.settings.model_dump(exclude_unset=True),
        )
    )


@app.put("/api/devices/{device_id}/laser", response_model=DeviceSnapshot)
def update_laser(device_id: str, body: LaserSettingsBody):
    return _with_short_hardware_lock(
        lambda: apply_laser_settings(
            device_id,
            body.settings.model_dump(exclude_unset=True),
        )
    )


@app.put(
    "/api/devices/{device_id}/emission",
    response_model=DeviceSnapshot,
)
def update_laser_emission(
    device_id: str,
    body: LaserEmissionSettingsBody,
):
    return _with_short_hardware_lock(
        lambda: apply_laser_emission(
            device_id,
            body.settings.model_dump(exclude_unset=True),
        )
    )


@app.post("/api/clocks/sync")
def sync_clocks():
    job = manager.create(
        "clock-sync",
        lambda current: [
            result.to_dict()
            for result in synchronize_clocks(progress=lambda event: manager.event(current, event))
        ],
    )
    return job.public()


@app.post("/api/tools/output-loads")
def init_output_loads():
    job = manager.create(
        "load-init",
        lambda current: [
            result.to_dict()
            for result in initialize_output_loads(progress=lambda event: manager.event(current, event))
        ],
    )
    return job.public()


@app.post("/api/tools/demod0-phase-calibration")
def phase_calibration(body: PhaseBody):
    job = manager.create(
        "phase-calibration",
        lambda current: calibrate_demod0_safely(
            body.tolerance_deg,
            body.max_attempts,
            body.settle_time,
            progress=lambda event: manager.event(current, event),
        ).to_dict(),
    )
    return job.public()


@app.get("/api/tools/z-arbitrary-control/sources", response_model=list[ZArbitrarySourceItem])
def z_arbitrary_sources():
    return list_sources(ROOT)


@app.get("/api/tools/z-arbitrary-control/preview/{run_name}", response_model=ZArbitraryPreview)
def z_arbitrary_preview(run_name: str):
    try:
        return preview_source(ROOT, run_name)
    except (ValueError, OSError) as exc:
        raise HTTPException(400, str(exc)) from exc


@app.get("/api/tools/z-arbitrary-control/state", response_model=ZArbitraryStatus)
def z_arbitrary_state():
    return z_arbitrary_service.status()


@app.post("/api/tools/z-arbitrary-control/actions")
def z_arbitrary_action(body: ZArbitraryActionBody):
    request = body.model_dump(exclude={"settings"})
    request["settings"] = ZArbitrarySettings(**body.settings.model_dump())
    try:
        # 入队前提供即时错误反馈；获得硬件锁后 execute 会再次完整预检。
        z_arbitrary_service.preflight(**request)
    except ControlRevisionConflict as exc:
        raise _conflict(str(exc), "revision_conflict") from exc
    except (ValueError, KeyError, OSError) as exc:
        raise HTTPException(400, str(exc)) from exc
    return manager.create(
        "z-arbitrary-control",
        lambda current: z_arbitrary_service.execute(
            **request, cancellation=current.cancellation,
            progress=lambda event: manager.event(current, event),
        ),
    ).public()


@app.post("/api/tools/keithley-waveform-convert")
def keithley_waveform_convert(body: KeithleyWaveformConvertBody):
    """纯计算接口：解析 6221 任意波与标定文本并换算电流包络，不连接硬件。"""
    try:
        calibration = (
            parse_calibration_text(body.calibration_text)
            if body.calibration_text else None
        )
        source = (
            parse_arbitrary_text(body.arbitrary_text)
            if body.arbitrary_text.strip() else None
        )
        converted = (
            convert_frequency_source(source, calibration)
            if source is not None else None
        )
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    return {
        "source": source.to_dict() if source else None,
        "calibration": calibration.to_dict() if calibration else None,
        "waveform": converted.to_dict() if converted else None,
    }


def _experiment_or_404(experiment_id: str):
    if experiment_id in ARCHIVED_EXPERIMENTS:
        return ARCHIVED_EXPERIMENTS[experiment_id]
    try:
        return get_experiment(experiment_id)
    except KeyError as exc:
        raise HTTPException(404, str(exc)) from exc


def _default_categories() -> dict[str, str]:
    return {definition.id: definition.category for definition in list_experiments(include_archived=True)}


def _experiment_schema(definition) -> dict[str, Any]:
    return apply_parameter_layout(
        definition.id,
        definition.schema(),
        _default_categories(),
    )


def _experiment_public(
    definition,
    catalog: dict[str, Any] | None = None,
    *,
    required_devices: list[str] | None = None,
):
    current = catalog or public_catalog(_default_categories())
    tag_id = current["assignments"].get(definition.id, definition.category)
    labels = {item["id"]: item["label"] for item in current["tags"]}
    return {
        **definition.public(required_devices=required_devices),
        "archived": definition.id in current["archived_experiments"],
        "archive_path": ARCHIVE_PATH if definition.id in ARCHIVED_EXPERIMENTS else None,
        "category": tag_id,
        "category_label": labels.get(tag_id, tag_id),
        "title": current["experiment_titles"].get(
            definition.id, definition.title
        ),
        "description": current["experiment_descriptions"].get(
            definition.id, definition.description
        ),
    }


@app.get("/api/experiment-tags")
def experiment_tags():
    return public_catalog(_default_categories())


@app.post("/api/experiment-tags")
def create_experiment_tag(body: TagBody):
    try:
        tag = add_tag(body.label, _default_categories())
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    return {"ok": True, "tag": tag, "catalog": public_catalog(_default_categories())}


@app.put("/api/experiment-tags/{tag_id}")
def update_experiment_tag(tag_id: str, body: TagBody):
    try:
        tag = rename_tag(tag_id, body.label, _default_categories())
    except KeyError as exc:
        raise HTTPException(404, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    return {"ok": True, "tag": tag, "catalog": public_catalog(_default_categories())}


@app.get("/api/experiments")
def experiments(
    view: Literal["default", "compact"] = "default",
    include_archived: bool = False,
    query: str | None = None,
):
    definitions = list_experiments(include_archived=True)
    catalog = public_catalog({item.id: item.category for item in definitions})
    try:
        mapping = load_mapping() if any(item.required_mapping_keys for item in definitions) else {}
    except Exception:
        mapping = None
    items = [
        _experiment_public(
            definition,
            catalog,
            required_devices=(
                definition._public_required_devices(mapping)
                if mapping is not None else list(definition.required_devices)
            ),
        )
        for definition in definitions
    ]
    if view != "compact":
        return items
    projected = agent_views.project_experiment_catalog(
        items, include_archived=include_archived, query=query
    )
    return {"experiments": projected, "total": len(projected)}


def _experiment_workflow(experiment_id: str) -> dict[str, Any] | None:
    for service in _workflow_session_services():
        if service.adapter.id == experiment_id:
            return service.stages.definition()
    return None


@app.get("/api/experiments/{experiment_id}")
def experiment(
    experiment_id: str,
    view: Literal["default", "compact"] = "default",
    full: bool = False,
):
    definition = _experiment_or_404(experiment_id)
    current = _experiment_public(definition)
    if view != "compact":
        return current
    if current["archived"]:
        raise HTTPException(
            410,
            f"实验已归档，GUI 仅保留卡片；代码位于 {ARCHIVE_PATH}，参数和历史数据仍保留。",
        )
    try:
        return agent_views.project_show(
            current,
            _experiment_schema(definition),
            _experiment_workflow(experiment_id),
            experiment_id=experiment_id,
            full=full,
        )
    except ValueError as exc:
        raise HTTPException(500, f"实验投影失败：{exc}") from exc


@app.get("/api/experiments/{experiment_id}/wiring-diff", response_model=ExperimentWiringDiff)
def experiment_wiring_diff(experiment_id: str) -> ExperimentWiringDiff:
    """实验目标接线与当前接线的差异；只读，给出清单而不阻断运行。"""
    definition = _experiment_or_404(experiment_id)
    target_id = getattr(definition, "wiring_target", None)
    if not target_id:
        return ExperimentWiringDiff(available=False, reason="该实验未声明目标接线")
    try:
        document = read_wiring(ROOT)
    except WiringStorageError as exc:
        return ExperimentWiringDiff(target_id=target_id, available=False, reason=str(exc))
    target = document.expanded.get(target_id)
    if target is None:
        return ExperimentWiringDiff(
            target_id=target_id, available=False, reason=f"接线清单中没有目标 {target_id}",
        )
    comparison = compare_wiring(ROOT, document.objects, document.current, target)
    return ExperimentWiringDiff(
        target_id=target_id, available=True, diff=comparison.diff, checklist=comparison.checklist,
    )


@app.put("/api/experiments/{experiment_id}/archive")
def update_experiment_archive(experiment_id: str, body: ExperimentArchiveBody):
    definition = _experiment_or_404(experiment_id)
    try:
        set_experiment_archived(experiment_id, body.archived, _default_categories())
    except KeyError as exc:
        raise HTTPException(404, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    except OSError as exc:
        raise HTTPException(500, f"保存归档状态失败：{exc}") from exc
    return {"ok": True, "experiment": _experiment_public(definition)}


@app.put("/api/experiments/{experiment_id}/tag")
def update_experiment_assignment(experiment_id: str, body: TagAssignmentBody):
    try:
        assign_tag(experiment_id, body.tag_id, _default_categories())
    except KeyError as exc:
        raise HTTPException(404, str(exc)) from exc
    return {
        "ok": True,
        "experiment": _experiment_public(_experiment_or_404(experiment_id)),
        "catalog": public_catalog(_default_categories()),
    }


@app.put("/api/experiments/{experiment_id}/description")
def update_experiment_description(
    experiment_id: str,
    body: ExperimentDescriptionBody,
):
    try:
        set_experiment_description(
            experiment_id, body.description, _default_categories()
        )
    except KeyError as exc:
        raise HTTPException(404, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    return {
        "ok": True,
        "experiment": _experiment_public(_experiment_or_404(experiment_id)),
    }


@app.put("/api/experiments/{experiment_id}/metadata")
def update_experiment_metadata(
    experiment_id: str,
    body: ExperimentMetadataBody,
):
    try:
        set_experiment_metadata(
            experiment_id,
            body.title,
            body.description,
            _default_categories(),
        )
    except KeyError as exc:
        raise HTTPException(404, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    return {
        "ok": True,
        "experiment": _experiment_public(_experiment_or_404(experiment_id)),
    }


@app.get("/api/experiments/{experiment_id}/schema")
def experiment_schema(experiment_id: str):
    return _experiment_schema(_experiment_or_404(experiment_id))


@app.put("/api/experiments/{experiment_id}/defaults")
def save_experiment_defaults(experiment_id: str, body: ExperimentDefaultsBody):
    definition = _experiment_or_404(experiment_id)
    schema = definition.schema()
    layout = None
    saved_schema = None
    try:
        if body.parameter_layout is not None:
            layout = validate_parameter_layout(
                {
                    "basic": body.parameter_layout.basic,
                    "advanced": body.parameter_layout.advanced,
                },
                schema.get("fields", []),
            )
        definition.save_defaults(body.parameters)
        if layout is not None:
            set_parameter_layout(
                experiment_id,
                layout,
                schema.get("fields", []),
                _default_categories(),
            )
        saved_schema = _experiment_schema(definition)
        if layout is not None and saved_schema.get("parameter_layout") != layout:
            raise RuntimeError("参数分类写入后回读不一致")
    except (ValueError, TypeError, RuntimeError) as exc:
        raise HTTPException(422, {"errors": [str(exc)]}) from exc
    return {
        "ok": True,
        "message": "当前参数及分类已保存为默认值" if layout is not None else "当前参数已保存为默认值",
        "schema": saved_schema,
    }


@app.post("/api/experiments/{experiment_id}/preflight")
def experiment_preflight(experiment_id: str, body: ExperimentBody):
    definition = _experiment_or_404(experiment_id)
    errors = definition.preflight(body.parameters)
    from lab_workflows.lockin_acquisition import experiment_acquisition_requests, acquisition_preflight
    acquisition = []
    if not errors:
        requests = experiment_acquisition_requests(experiment_id, body.parameters)
        if requests:
            try:
                mapping = load_mapping()
                acquisition = acquisition_preflight(mapping.get("lockin_demod0") or mapping["lockin_demod1"], requests)
            except (KeyError, TypeError, ValueError) as exc:
                errors.append(str(exc))
    return {"ok": not errors, "errors": errors, "acquisition": acquisition}


@app.post("/api/experiments/{experiment_id}/derive")
def experiment_derive(experiment_id: str, body: ExperimentBody) -> dict[str, Any]:
    try:
        values = _experiment_or_404(experiment_id).derive(body.parameters)
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(422, {"errors": [str(exc)]}) from exc
    return {"ok": True, "values": values}


@app.post("/api/experiments/{experiment_id}/runs")
def experiment_run(experiment_id: str, body: ExperimentBody):
    definition = _experiment_or_404(experiment_id)
    errors = definition.preflight(body.parameters)
    if errors:
        raise HTTPException(422, {"errors": errors})
    job = manager.create(
        f"experiment:{definition.id}",
        lambda current: definition.run(
            body.parameters,
            progress=lambda event: manager.event(current, event),
            cancellation=current.cancellation,
        ),
    )
    return job.public()


_JOB_STATUSES = ("queued", "running", "completed", "failed", "cancelled")


def _parse_job_statuses(status: str | None) -> list[str] | None:
    if status is None:
        return None
    values = [item.strip() for item in status.split(",")]
    if not values or any(not item or item not in _JOB_STATUSES for item in values):
        raise HTTPException(
            422,
            "status 必须为 queued、running、completed、failed、cancelled 的逗号分隔值",
        )
    return values


@app.get("/api/jobs")
def jobs(
    response: Response,
    request_id: str | None = None,
    experiment_id: str | None = None,
    status: str | None = None,
    kind: str | None = None,
    setup_id: str | None = None,
    limit: int | None = Query(default=None, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
):
    # 旧版服务会忽略查询参数，客户端凭此标记识别支持筛选的服务。
    response.headers["X-Lab-Job-Query"] = "1"
    statuses = _parse_job_statuses(status)
    if request_id is not None:
        try:
            validate_request_id(request_id)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
    return manager.list_summaries(
        request_id=request_id,
        experiment_id=experiment_id,
        statuses=statuses,
        kind=kind,
        setup_id=setup_id,
        limit=limit,
        offset=offset,
    )


@app.get("/api/jobs/{job_id}")
def job(
    job_id: str,
    compact: bool = False,
    view: Literal["default", "compact"] = "default",
):
    current = _job_or_404(job_id)
    if view == "compact":
        return agent_views.project_job_summary(current.public(), job_id=job_id, compact=compact)
    return current.compact() if compact else current.public()


@app.post("/api/jobs/{job_id}/cancel")
def cancel_job(job_id: str):
    try:
        return manager.cancel(job_id).public()
    except (KeyError, ValueError) as exc:
        raise HTTPException(400, str(exc)) from exc


@app.get("/api/jobs/{job_id}/events")
async def job_events(job_id: str, request: Request):
    current = _job_or_404(job_id)
    try:
        index = max(0, int(request.headers.get("last-event-id", "0")))
    except ValueError:
        index = 0

    async def stream():
        nonlocal index
        while True:
            events, status = manager.stream_state(current, index)
            for event in events:
                index = int(event["index"]) + 1
                payload = json.dumps(event, ensure_ascii=False)
                yield f"id: {index}\ndata: {payload}\n\n"
            if status in {"completed", "failed", "cancelled"}:
                payload = json.dumps(
                    {"done": True, "status": status},
                    ensure_ascii=False,
                )
                yield f"id: {index + 1}\ndata: {payload}\n\n"
                break
            if await request.is_disconnected():
                break
            await asyncio.sleep(0.25)

    return StreamingResponse(
        stream(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


def _build_api_runtime() -> Runtime:
    """新路由模块共用的依赖视图；字段在调用时读取本模块全局，保持测试 monkeypatch 生效。"""
    return Runtime(
        root=lambda: ROOT,
        manager=lambda: manager,
        experiment_or_404=lambda experiment_id: _experiment_or_404(experiment_id),
        read_yaml=lambda path: _read_yaml(path),
        conflict=lambda detail, code: _conflict(detail, code),
        workflow_session_services=lambda: _workflow_session_services(),
        assert_not_dev_backend=lambda action: _assert_not_dev_backend(action),
        comparison_runner=lambda: rf_direct_aw_comparison_runner,
    )


# 运行管理、旧路由实验历史与 RF DirectAW 路由在 main 之外装配，路径与行为不变。
_api_runtime = _build_api_runtime()
app.include_router(runs_router(_api_runtime))
app.include_router(legacy_history_router(_api_runtime))
app.include_router(rf_aw_router(_api_runtime))


@app.get("/api/capabilities")
def capabilities(
    category: str | None = None, query: str | None = None,
    limit: int = Query(10, ge=1, le=50), offset: int = Query(0, ge=0),
):
    """查看实验、驱动、共享步骤、开发入口与研究脚本。"""
    try:
        return discover(category=category, query=query, limit=limit, offset=offset)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc


@app.get("/api/knowledge")
def research_notes(
    query: str | None = None, experiment_id: str | None = None, topic: str | None = None,
    category: str | None = None, detail: bool = False,
    limit: int = Query(10, ge=1, le=50), offset: int = Query(0, ge=0),
):
    """检索核心物理图像、研究记录、分析口径与后续问题。"""
    try:
        return knowledge(ROOT, query=query, experiment_id=experiment_id, topic=topic, category=category,
                         detail=detail, limit=limit, offset=offset)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc


FRONTEND = ROOT / "GUI" / "frontend" / "dist"
if FRONTEND.exists():
    app.mount("/assets", StaticFiles(directory=FRONTEND / "assets"), name="assets")

    @app.get("/{path:path}")
    def frontend(path: str):
        if path == "api" or path.startswith("api/"):
            raise HTTPException(404, f"接口不存在: /{path}")
        candidate = (FRONTEND / path).resolve()
        if FRONTEND.resolve() in candidate.parents and candidate.is_file():
            return FileResponse(candidate)
        return FileResponse(FRONTEND / "index.html")
