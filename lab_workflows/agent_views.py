"""接入层共享的纯函数：质量判定、响应投影与错误映射。

本模块不读文件、不发网络请求、不连接仪器，也不导入 GUI 或 httpx，
由运行目录后端与 tools/ 下的客户端共同调用。
"""
from __future__ import annotations

import math
import re
from collections.abc import Mapping, Sequence
from copy import deepcopy
from dataclasses import dataclass
from typing import Any

EXIT_OK, EXIT_RUN_FAILED, EXIT_REFUSED, EXIT_CLEANUP_UNCONFIRMED = 0, 1, 2, 3

AGENT_API_VERSION = 1
AGENT_CAPABILITIES = ("compact_views",)

EXIT_CODE_HELP = "0 成功/预检通过；1 实验失败/取消/中断；2 拒绝/接口错误；3 安全收尾未确认"
CLEANUP_UNCONFIRMED_HELP = "安全收尾未确认：立即停止后续上机，请用户到 GUI 核查，不要重试。"
SHOW_HELP = "查看实验参数与步骤（默认旧紧凑字段；--full 查上下限/枚举/分析步骤/指标描述）"
SHOW_FULL_HELP = (
    "完整投影：含 description、字段上下限(0保留)、枚举 options、type/read_only、"
    "紧凑 analysis_steps 与指标描述 metrics"
)
JOB_COMPACT_HELP = "仅返回摘要投影，不含 events/result"
WAIT_READ_ONLY_HELP = "只读等待任务进入终态并返回摘要（不取消任务）"
WAIT_TIMEOUT_HELP = "等待上限（秒，正有限数），超时不取消任务"
METRICS_HELP = (
    "按需提取 /analysis.summary 点路径标量；状态未完成/过期/冲突时不返回值并给 "
    "metrics_status/metrics_reason"
)
PARAMETERS_HELP = "按需读取 /summary.parameters 历史参数快照键；缺键不填当前默认值"
BUDGET_HELP = "每唯一 RUN 一次 GET 的次数上限，超出在发请求前直接拒绝"
CANCEL_HELP = "请求取消自己启动的任务并等待安全收尾（写操作）"
OLD_GUI_MESSAGE = "运行目录 GUI 版本过旧，需要发布"


class LabClientError(Exception):
    """请求被拒绝或响应无法确认。提交失联时应先按请求编号查回。"""

    status: int
    detail: Any
    error_code: str | None
    hint: str | None


class CleanupUnconfirmed(Exception):
    """已请求取消，但未在时限内看到任务结束（安全收尾未确认）。"""


class WaitTimeout(Exception):
    """等待超过运行时限。"""


def exception_outcome(
    exc: BaseException, *, base_url: str, transport: bool = False
) -> tuple[int, str] | None:
    """把客户端异常映射为退出码与用户可见文案；未识别的异常返回 None。"""
    if isinstance(exc, CleanupUnconfirmed):
        return (
            EXIT_CLEANUP_UNCONFIRMED,
            f"安全收尾未确认：{exc}。立即停止后续上机，请用户到 GUI 核查，不要重试。",
        )
    if isinstance(exc, KeyboardInterrupt):
        return (
            EXIT_CLEANUP_UNCONFIRMED,
            "安全收尾未确认：等待安全收尾时再次中断，请用户到 GUI 核查，不要重试。",
        )
    if isinstance(exc, LabClientError):
        return EXIT_REFUSED, f"拒绝：{exc}"
    if transport:
        return EXIT_REFUSED, f"无法连接运行目录 GUI（{base_url}）：{exc}"
    return None


def wait_error_message(job_id: str, *, interrupted: bool = False) -> str:
    prefix = "等待已中断" if interrupted else "等待超时"
    return f"{prefix}：任务 {job_id} 未请求取消，可再次 wait 或 cancel"


# ---------------------------------------------------------------- 指标与参数投影

_MISSING = object()
_MK_X = "mx-standard-rf-phase-sensitivity"
_MK_SINE = "mx-sine-control-rf-phase-sensitivity"
_COIL = "coil-constant-calibration"

_METRIC_PATH_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_-]*(?:\.[A-Za-z_][A-Za-z0-9_-]*)*$")
_PARAMETER_NAME_RE = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9_.-]*$")


@dataclass(frozen=True, slots=True)
class MetricSpec:
    """一个已核实单位的指标字段描述。"""

    path: str
    unit: str
    unit_source: str
    uncertainty_path: str | None = None
    uncertainty_unit_source: str | None = None


_MX_CORE = "lab_workflows/experiment_modules/z_chain_common/mx_phase.py"
_MX_ANALYSIS = "lab_workflows/experiment_modules/z_chain_common/mx_phase_sensitivity_analysis.py"
_MX_TRANSFER = "lab_workflows/experiment_modules/z_chain_common/transfer.py"
_MX_TANGENT_SELECTION = "lab_workflows/experiment_modules/z_chain_common/mx_tangent_selection.py"
_SINE_TANGENT = "lab_workflows/experiment_modules/mx_sine_control_rf_phase_sensitivity/tangent_analysis.py"
_COIL_STEPS = "lab_workflows/experiment_modules/coil_constant_calibration/analysis_steps.py"

_MX_SHARED_SPECS = (
    MetricSpec("circle_fit.center_x_v", "V", f"{_MX_CORE}:131-133 (circle_fit)"),
    MetricSpec("circle_fit.center_y_v", "V", f"{_MX_CORE}:131-133 (circle_fit)"),
    MetricSpec("circle_fit.radius_v", "V", f"{_MX_CORE}:131-133 (circle_fit)"),
    MetricSpec("circle_fit.rms_residual_v", "V", f"{_MX_CORE}:131-133 (circle_fit)"),
    MetricSpec("circle_fit.max_abs_residual_v", "V", f"{_MX_CORE}:131-133 (circle_fit)"),
    MetricSpec("diagram.tangent_median_v_per_rad", "V/rad", f"{_MX_CORE}:179 (diagram_metrics)"),
    MetricSpec("diagram.tangent_relative_spread", "1", f"{_MX_CORE}:180-181 (无量纲比值)"),
    MetricSpec(
        "diagram.tangent_over_radius",
        "1",
        f"{_MX_ANALYSIS}:292 (tangent_median_v_per_rad / radius_v，无量纲)",
    ),
    MetricSpec("diagram.step_deg_median", "deg", f"{_MX_CORE}:160,178 (step_deg=degrees)"),
    MetricSpec("working_point.command_deg", "deg", f"{_MX_ANALYSIS}:655 (command_deg)"),
    MetricSpec(
        "working_point.coarse_phasor_angle_deg",
        "deg",
        f"{_MX_ANALYSIS}:657 (coarse phasor angle_deg)",
    ),
    MetricSpec(
        "working_point.noise_phasor_angle_deg",
        "deg",
        f"{_MX_ANALYSIS}:656 (noise phasor angle_deg)",
    ),
    MetricSpec(
        "working_point.noise_slope_v_per_rad",
        "V/rad",
        f"{_MX_ANALYSIS}:658 (noise_slope_v_per_rad)",
    ),
    MetricSpec(
        "working_point.first_point_drift_v",
        "V",
        f"{_MX_ANALYSIS}:661 (first_point_drift_v)",
    ),
    MetricSpec(
        "working_point.warmup_delta_v",
        "V",
        f"{_MX_ANALYSIS}:662 (warmup_delta_v)",
    ),
    MetricSpec(
        "band_3_50_hz.theta_rad_per_sqrt_hz",
        "rad/√Hz",
        f"{_MX_ANALYSIS}:712-718 (band_3_50_hz.*_rad_per_sqrt_hz)",
    ),
    MetricSpec(
        "band_3_50_hz.y_over_slope_rad_per_sqrt_hz",
        "rad/√Hz",
        f"{_MX_ANALYSIS}:712-718 (band_3_50_hz.*_rad_per_sqrt_hz)",
    ),
    MetricSpec(
        "band_3_50_hz.projected_rad_per_sqrt_hz",
        "rad/√Hz",
        f"{_MX_ANALYSIS}:712-718 (band_3_50_hz.*_rad_per_sqrt_hz)",
    ),
    MetricSpec(
        "band_3_50_hz.mains_theta_rad_per_sqrt_hz",
        "rad/√Hz",
        f"{_MX_ANALYSIS}:712-718 (band_3_50_hz.*_rad_per_sqrt_hz)",
    ),
    MetricSpec(
        "band_3_50_hz.theta_over_y_route_ratio",
        "1",
        f"{_MX_ANALYSIS}:712-718 (同量纲相位 ASD 比值，无量纲)",
    ),
    MetricSpec(
        "theta_diagnostic.wrap_spread_rad",
        "rad",
        f"{_MX_ANALYSIS}:695 (wrap_spread_rad)",
    ),
    MetricSpec(
        "theta_diagnostic.ratio_band",
        "1",
        f"{_MX_ANALYSIS}:696 (ratio_band，无量纲)",
    ),
    MetricSpec(
        "theta_diagnostic.lowpass_hz",
        "Hz",
        f"{_MX_ANALYSIS}:51,697 (NOISE_LOWPASS_HZ / lowpass_hz)",
    ),
    MetricSpec("rate_sa_s", "Sa/s", f"{_MX_ANALYSIS}:688 (rate_sa_s)"),
    MetricSpec(
        "response_fc_hz",
        "Hz",
        f"{_MX_ANALYSIS}:618,860 (response_fc_hz)",
    ),
    MetricSpec(
        "transfer.h0_v_per_rad",
        "V/rad",
        f"{_MX_ANALYSIS}:865-875; {_MX_TRANSFER}:62-74 (h0_v_per_rad)",
    ),
    MetricSpec(
        "transfer.fc_hz",
        "Hz",
        f"{_MX_ANALYSIS}:865-875; {_MX_TRANSFER}:62-74 (fc_hz)",
    ),
    MetricSpec(
        "transfer.h0_to_k0_ratio",
        "1",
        f"{_MX_ANALYSIS}:872; {_MX_TRANSFER}:73-74 (h0/|k0|，无量纲)",
    ),
    MetricSpec(
        "transfer.k0_closure.frequency_hz",
        "Hz",
        f"{_MX_ANALYSIS}:268-280 (_closure)",
    ),
    MetricSpec(
        "transfer.k0_closure.normalized_gain",
        "1",
        f"{_MX_ANALYSIS}:268-280 (_closure)",
    ),
)


def _band_specs(prefix: str) -> tuple[MetricSpec, ...]:
    source = f"{_SINE_TANGENT}:85-93,191-199 (band fields in tangent summary)"
    return (
        MetricSpec(f"{prefix}.min_hz", "Hz", source),
        MetricSpec(f"{prefix}.max_hz", "Hz", source),
        MetricSpec(f"{prefix}.output_v_sqrt_hz", "V/√Hz", source),
        MetricSpec(f"{prefix}.static_urad_sqrt_hz", "µrad/√Hz", source),
        MetricSpec(f"{prefix}.model_urad_sqrt_hz", "µrad/√Hz", source),
    )


_SINE_TANGENT_SPECS = (
    MetricSpec(
        "working_point.coarse_command_deg",
        "deg",
        f"{_MX_TANGENT_SELECTION}:35 (coarse_command_deg)",
    ),
    MetricSpec(
        "working_point.kx_v_per_rad",
        "V/rad",
        f"{_MX_TANGENT_SELECTION}:33-37 (kx_v_per_rad)",
    ),
    MetricSpec(
        "working_point.ky_v_per_rad",
        "V/rad",
        f"{_MX_TANGENT_SELECTION}:33-37 (ky_v_per_rad)",
    ),
    MetricSpec(
        "working_point.slope_v_per_rad",
        "V/rad",
        f"{_MX_TANGENT_SELECTION}:33-37 (slope_v_per_rad)",
    ),
    MetricSpec(
        "working_point.residual_v",
        "V",
        f"{_MX_TANGENT_SELECTION}:34-37 (residual_v)",
    ),
    MetricSpec(
        "working_point.center_drift_v",
        "V",
        f"{_SINE_TANGENT}:80 (center_drift_v)",
    ),
    MetricSpec(
        "working_point.tangent_x",
        "1",
        f"{_SINE_TANGENT}:79-81 (单位切向分量，无量纲)",
    ),
    MetricSpec(
        "working_point.tangent_y",
        "1",
        f"{_SINE_TANGENT}:79-81 (单位切向分量，无量纲)",
    ),
    MetricSpec(
        "resolution_hz",
        "Hz",
        f"{_SINE_TANGENT}:191-199 (resolution_hz)",
    ),
    MetricSpec(
        "segment_duration_s",
        "s",
        f"{_SINE_TANGENT}:191-199 (segment_duration_s)",
    ),
    *_band_specs("band_3_50_hz"),
    *_band_specs("band_3_49_hz_open"),
    *_band_specs("mains_50_hz"),
)


def _merge_specs(*groups: tuple[MetricSpec, ...]) -> tuple[MetricSpec, ...]:
    merged: list[MetricSpec] = []
    seen: set[str] = set()
    for group in groups:
        for spec in group:
            if spec.path not in seen:
                seen.add(spec.path)
                merged.append(spec)
    return tuple(merged)


METRIC_SPECS: dict[str, tuple[MetricSpec, ...]] = {
    _MK_X: _MX_SHARED_SPECS,
    _MK_SINE: _merge_specs(_MX_SHARED_SPECS, _SINE_TANGENT_SPECS),
    _COIL: (
        MetricSpec("K_Hz_per_mA", "Hz/mA", _COIL_STEPS, "K_uncertainty_Hz_per_mA"),
        MetricSpec("K_B_nT_per_mA", "nT/mA", _COIL_STEPS, "K_B_uncertainty_nT_per_mA"),
        MetricSpec("I0_ma", "mA", _COIL_STEPS, "I0_uncertainty_ma"),
    ),
}

_NATIVE_QUALITY_PATHS = ("quality_passed", "success", "phase_referral.quality")


def _validate_selection(
    value: Any, *, kind: str, pattern: re.Pattern[str], label: str
) -> list[str] | None:
    if value is None:
        return None
    if not isinstance(value, (list, tuple)):
        raise ValueError(f"{kind} 必须是字段列表：{value!r}")
    if not value:
        raise ValueError(f"{kind} 不能为空列表")
    selected: list[str] = []
    seen: set[str] = set()
    for item in value:
        if not isinstance(item, str) or not pattern.fullmatch(item):
            raise ValueError(f"{kind} 含非法{label}：{item!r}")
        if item in seen:
            raise ValueError(f"{kind} 不能包含重复{label}：{item}")
        seen.add(item)
        selected.append(item)
    return selected


def validate_metric_paths(metrics: Any) -> list[str] | None:
    """校验 metrics 字段列表（None 或非空、唯一、合法点路径的字符串列表）。"""
    return _validate_selection(metrics, kind="metrics", pattern=_METRIC_PATH_RE, label="指标点路径")


def validate_parameter_names(parameters: Any) -> list[str] | None:
    """校验 parameters 字段列表（None 或非空、唯一的参数名列表）。"""
    return _validate_selection(
        parameters, kind="parameters", pattern=_PARAMETER_NAME_RE, label="参数名"
    )


def metric_specs(experiment_id: str) -> tuple[MetricSpec, ...]:
    return METRIC_SPECS.get(experiment_id, ())


def describe_metrics(experiment_id: str) -> list[dict[str, Any]]:
    """返回 show --full 使用的指标描述（不修改原目录）。"""
    described: list[dict[str, Any]] = []
    for spec in metric_specs(experiment_id):
        item: dict[str, Any] = {
            "path": spec.path,
            "unit": spec.unit,
            "unit_source": spec.unit_source,
        }
        if experiment_id == _MK_SINE:
            item["tangent_mode"] = spec in _SINE_TANGENT_SPECS
        if spec.uncertainty_path is not None:
            item["uncertainty_path"] = spec.uncertainty_path
            item["uncertainty_unit_source"] = spec.uncertainty_unit_source or spec.unit_source
        described.append(item)
    return described


def _lookup(summary: Any, path: str) -> Any:
    current = summary
    for part in path.split("."):
        if not isinstance(current, Mapping) or part not in current:
            return _MISSING
        current = current[part]
    return current


def _scalar(value: Any) -> tuple[int | float | None, str | None]:
    if value is _MISSING:
        return None, "summary 缺少该路径"
    if isinstance(value, bool):
        return None, "布尔值按约定排除"
    if not isinstance(value, (int, float)):
        return None, f"值不是有限数值标量（{type(value).__name__}）"
    try:
        finite = math.isfinite(value)
    except (TypeError, OverflowError):
        finite = False
    if not finite:
        return None, "值不是有限数值"
    return value, None


def extract_metrics(
    experiment_id: str,
    summary: Mapping[str, Any],
    paths: Sequence[str],
    *,
    catalog: Mapping[str, Sequence[MetricSpec]] | None = None,
) -> list[dict[str, Any]]:
    """从已校验的 /analysis.summary 提取指定点路径；仅输出有限非布尔标量。"""
    specs = {spec.path: spec for spec in (catalog or METRIC_SPECS).get(experiment_id, ())}
    items: list[dict[str, Any]] = []
    for path in paths:
        spec = specs.get(path)
        value, reason = _scalar(_lookup(summary, path))
        item: dict[str, Any] = {
            "path": path,
            "value": value,
            "unit": spec.unit if spec is not None else None,
            "unit_source": spec.unit_source if spec is not None else None,
            "status": "ok" if reason is None else "unavailable",
        }
        if reason is not None:
            item["reason"] = reason
        elif spec is not None and spec.uncertainty_path is not None:
            uncertainty_value, uncertainty_reason = _scalar(_lookup(summary, spec.uncertainty_path))
            if (
                uncertainty_reason is None
                and uncertainty_value is not None
                and uncertainty_value >= 0
            ):
                item["uncertainty"] = {
                    "path": spec.uncertainty_path,
                    "value": uncertainty_value,
                    "unit": spec.unit,
                    "unit_source": spec.uncertainty_unit_source or spec.unit_source,
                }
        items.append(item)
    return items


def _blocked_metrics(
    experiment_id: str,
    paths: Sequence[str],
    reason: str,
    *,
    catalog: Mapping[str, Sequence[MetricSpec]] | None = None,
) -> list[dict[str, Any]]:
    specs = {spec.path: spec for spec in (catalog or METRIC_SPECS).get(experiment_id, ())}
    return [
        {
            "path": path,
            "value": None,
            "unit": specs[path].unit if path in specs else None,
            "unit_source": specs[path].unit_source if path in specs else None,
            "status": "blocked",
            "reason": reason,
        }
        for path in paths
    ]


def native_quality(summary: Mapping[str, Any]) -> dict[str, Any]:
    """读取 /analysis.summary 中已知原生质量字段，与 criteria_pass 严格分开。"""
    result: dict[str, Any] = {}
    if not isinstance(summary, Mapping):
        return result
    for path in _NATIVE_QUALITY_PATHS:
        value = _lookup(summary, path)
        if value is _MISSING:
            continue
        if path == "phase_referral.quality":
            if isinstance(value, str):
                result[path] = value
        elif isinstance(value, bool):
            result[path] = value
    return result


def project_parameters(
    parameters: Sequence[str], raw_summary: Mapping[str, Any]
) -> list[dict[str, Any]]:
    """只读取 /summary.parameters 历史快照，缺键不填当前默认值。"""
    raw = raw_summary.get("parameters", _MISSING) if isinstance(raw_summary, Mapping) else _MISSING
    if raw is _MISSING:
        reason = "历史摘要缺少 parameters 对象"
        return [
            {"name": name, "value": None, "status": "unavailable", "reason": reason}
            for name in parameters
        ]
    if not isinstance(raw, Mapping):
        reason = "历史摘要 parameters 不是对象"
        return [
            {"name": name, "value": None, "status": "unavailable", "reason": reason}
            for name in parameters
        ]
    items: list[dict[str, Any]] = []
    for name in parameters:
        if name in raw:
            items.append({"name": name, "value": deepcopy(raw[name]), "status": "ok"})
        else:
            items.append(
                {
                    "name": name,
                    "value": None,
                    "status": "missing",
                    "reason": "历史参数快照中缺少该键",
                }
            )
    return items


# ---------------------------------------------------------------- 运行摘要与质量判定

_INCOMPLETE_COMPLETION = frozenset(
    {
        "running",
        "queued",
        "starting",
        "waiting",
        "pending",
        "partial",
        "cancelled",
        "failed",
    }
)

_EXPLICIT_FAILURE_STATUSES = frozenset(
    {
        "failed",
        "error",
        "quality_failed",
        "cancelled",
        "canceled",
        "stale",
        "partial",
        "blocked",
        "invalid",
        "unavailable",
        "aborted",
        "timeout",
        "incomplete",
    }
)
_NEGATIVE_QUALITY = frozenset(
    {
        "failed",
        "fail",
        "failure",
        "quality_failed",
        "rejected",
        "invalid",
        "bad",
        "false",
        "error",
        "unusable",
        "stale",
        "cancelled",
        "canceled",
        "timeout",
        "incomplete",
        "partial",
        "blocked",
        "unavailable",
        "unknown",
        "not_available",
        "n/a",
        "no",
    }
)
_NATIVE_POSITIVE_KEYS = ("success", "quality_passed")


def _text(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    stripped = value.strip()
    return stripped or None


def _mapping(value: Any) -> Mapping[str, Any] | None:
    return value if isinstance(value, Mapping) else None


def _is_completed(value: Any) -> bool:
    return isinstance(value, str) and value.lower() == "completed"


def _criteria_pass(
    summary: Mapping[str, Any],
    quality: Mapping[str, Any] | None,
    analysis: Mapping[str, Any] | None,
) -> bool | None:
    """读取已知噪声判据；字段出现但不是严格布尔值时视为无效，不回退到其他位置。"""
    containers: list[Mapping[str, Any] | None] = []
    if quality is not None:
        containers.append(_mapping(quality.get("comparison")))
        containers.append(quality)
    containers.append(_mapping(summary.get("comparison")))
    if analysis is not None:
        containers.append(_mapping(analysis.get("comparison")))
        containers.append(analysis)
    containers.append(summary)
    for container in containers:
        if container is None or "criteria_pass" not in container:
            continue
        value = container["criteria_pass"]
        return value if type(value) is bool else None
    return None


def _artifact_count(summary: Mapping[str, Any]) -> int:
    artifacts = summary.get("artifacts")
    if isinstance(artifacts, Mapping) or isinstance(artifacts, (list, tuple, set, frozenset)):
        return len(artifacts)
    return 0


def validate_run_identity(experiment_id: str, run_id: str, summary: Mapping[str, Any]) -> None:
    """核对运行身份，兼容省略实验 ID 的历史接口。"""
    if not isinstance(experiment_id, str) or not experiment_id.strip():
        raise ValueError("experiment_id 必须是非空字符串")
    if not isinstance(run_id, str) or not run_id.strip():
        raise ValueError("run_id 必须是非空字符串")
    if not isinstance(summary, Mapping):
        raise ValueError("运行摘要必须是映射")

    reported_run = summary.get("run_id")
    if not isinstance(reported_run, str) or not reported_run.strip():
        raise ValueError("运行摘要缺少有效的 run_id")
    if reported_run != run_id:
        raise ValueError(f"运行摘要 run_id 与请求不一致：{reported_run!r} != {run_id!r}")
    reported_experiment = summary.get("experiment_id")
    if reported_experiment is not None and reported_experiment != experiment_id:
        raise ValueError(
            f"运行摘要 experiment_id 与请求不一致：{reported_experiment!r} != {experiment_id!r}"
        )


def summarize_run(experiment_id: str, run_id: str, summary: Mapping[str, Any]) -> dict[str, Any]:
    """核对运行身份并返回六字段摘要，无法确认的分析状态和判据返回 None。"""
    validate_run_identity(experiment_id, run_id, summary)
    completion_status = _text(summary.get("completion_status")) or "unknown"
    quality = _mapping(summary.get("analysis_quality"))
    analysis = _mapping(summary.get("analysis"))
    quality_status = _text(quality.get("status")) if quality is not None else None
    top_status = _text(summary.get("analysis_status"))
    inner_status = _text(analysis.get("status")) if analysis is not None else None
    # 噪声旧路由以 analysis_quality（真实 analysis_summary.json）的状态为准。
    analysis_status = quality_status or top_status or inner_status

    criteria_pass: bool | None = None
    statuses = [status for status in (quality_status, top_status, inner_status) if status is not None]
    if (
        _is_completed(analysis_status)
        and completion_status.lower() not in _INCOMPLETE_COMPLETION
        and all(_is_completed(status) for status in statuses)
    ):
        criteria_pass = _criteria_pass(summary, quality, analysis)

    return {
        "experiment_id": experiment_id,
        "run_id": run_id,
        "completion_status": completion_status,
        "analysis_status": analysis_status,
        "criteria_pass": criteria_pass,
        "artifact_count": _artifact_count(summary),
    }


def evaluate_run_quality(
    summary: Any,
    *,
    raw_summary: Mapping[str, Any] | None = None,
    analysis: Mapping[str, Any] | None = None,
    analysis_error: Mapping[str, Any] | None = None,
    require_analysis_completed: bool = True,
    require_metrics: bool = False,
    check_markers: bool = False,
    check_criteria: bool = True,
    check_native_quality: bool = True,
    native_counts_as_positive: bool = True,
    unknown_policy: str = "allow",
) -> dict[str, Any]:
    """统一判定运行结果质量，返回 ``status``（ok/failed/unknown）和 ``reasons``。

    - ``raw_summary``/``analysis``/``analysis_error`` 仅在提供时检查历史摘要冲突与当前分析状态。
    - ``require_analysis_completed=False`` 时分析未完成只影响是否可判 ok，显式失败状态仍拒绝。
    - ``check_criteria``/``check_native_quality`` 控制是否把判据和原生质量计入判定。
    - ``unknown_policy`` 显式决定质量未知时保持 ``unknown`` 还是按拒绝处理（``failed``）。
    """
    if unknown_policy not in ("allow", "reject"):
        raise ValueError("unknown_policy 必须为 'allow' 或 'reject'")
    if not isinstance(summary, Mapping):
        return {"status": "failed", "reasons": ["运行结果不是对象"]}
    failed: list[str] = []
    if check_markers:
        if summary.get("stale") is True:
            failed.append("结果已过期/stale")
        for key in ("error", "analysis_error"):
            value = summary.get(key)
            if isinstance(value, str) and value.strip():
                failed.append(f"结果存在显式错误（{key}={value!r}）")
        if summary.get("failed") is True:
            failed.append("结果显式标记失败")
    completion_status = summary.get("completion_status")
    if not _is_completed(completion_status):
        failed.append(f"采集状态未完成或已过期：completion_status={completion_status!r}")
    analysis_status = summary.get("analysis_status")
    analysis_completed = _is_completed(analysis_status)
    if require_analysis_completed:
        if not analysis_completed:
            failed.append(
                f"分析状态未完成或已过期/stale：analysis_status={analysis_status!r}"
            )
    else:
        if analysis_status is not None and not isinstance(analysis_status, str):
            failed.append("源运行结果 analysis_status 必须为字符串")
        elif (
            isinstance(analysis_status, str)
            and analysis_status.strip().lower() in _EXPLICIT_FAILURE_STATUSES
        ):
            failed.append(f"源运行质量明确失败：analysis_status={analysis_status!r}")
    if raw_summary is not None:
        if analysis_completed and isinstance(raw_summary, Mapping):
            for key in ("analysis_status", "analysis_quality.status", "analysis.status"):
                status = _lookup(raw_summary, key)
                if isinstance(status, str) and status.strip() and not _is_completed(status.strip()):
                    failed.append(f"历史摘要分析状态冲突：{key}={status!r}")
        raw_error = raw_summary.get("analysis_error") if isinstance(raw_summary, Mapping) else None
        if isinstance(raw_error, str) and raw_error.strip():
            failed.append(f"摘要含分析错误：analysis_error={raw_error!r}")
        if analysis_error is not None:
            status = analysis_error.get("status")
            detail = analysis_error.get("detail")
            suffix = f"：{detail}" if detail else ""
            failed.append(f"当前分析状态不可用：HTTP {status}{suffix}")
        elif not isinstance(analysis, Mapping):
            failed.append("当前分析状态不可用")
        else:
            state = analysis.get("state")
            if not isinstance(state, Mapping):
                failed.append("当前分析状态不可用")
            else:
                if state.get("error"):
                    failed.append(f"当前分析含错误：{state['error']}")
                current_status = state.get("status")
                if not _is_completed(current_status):
                    failed.append(f"当前分析状态未完成或已过期：status={current_status!r}")
                if (
                    isinstance(analysis_status, str)
                    and isinstance(current_status, str)
                    and analysis_status.lower() != current_status.lower()
                ):
                    failed.append(
                        f"摘要分析状态 analysis_status={analysis_status!r} 与当前分析 "
                        f"status={current_status!r} 冲突"
                    )
                steps = state.get("steps")
                if isinstance(steps, list):
                    incomplete = [
                        f"{step.get('id')}={step.get('status')}"
                        for step in steps
                        if isinstance(step, Mapping) and step.get("status") != "completed"
                    ]
                    if incomplete:
                        failed.append("当前分析步骤未全部完成：" + "、".join(incomplete))
    if require_metrics:
        metrics_status = summary.get("metrics_status")
        if metrics_status != "ok":
            failed.append(
                "指标不可用或已过期/stale（metrics_status="
                f"{metrics_status!r}）：{summary.get('metrics_reason')}"
            )
        else:
            reason = summary.get("metrics_reason")
            if isinstance(reason, str) and reason.strip():
                failed.append(f"指标不可用或已过期：{reason}")
    quality_checked = check_criteria or check_native_quality
    positive = False
    if check_criteria:
        criteria = summary.get("criteria_pass")
        if criteria is False:
            failed.append("质量显式失败：criteria_pass=False")
        elif criteria is True:
            positive = True
        elif criteria is not None:
            if isinstance(criteria, str) and criteria.strip().lower() in _NEGATIVE_QUALITY:
                failed.append(f"质量显式失败：criteria_pass={criteria!r}")
            else:
                failed.append(f"质量标志未知/无效：criteria_pass={criteria!r}")
    if check_native_quality:
        native = summary.get("native_quality")
        if native is None:
            native = {}
        elif not isinstance(native, Mapping):
            failed.append(f"质量标志无效：native_quality={native!r}")
            native = {}
        else:
            for key, value in native.items():
                if key == "phase_referral.quality":
                    if value is None:
                        continue
                    if not isinstance(value, str):
                        failed.append(f"质量标志无效：phase_referral.quality={value!r}")
                    elif value.strip().lower() != "ok":
                        failed.append(
                            f"质量存在显式负面：phase_referral.quality={value!r}"
                        )
                    continue
                if value is False:
                    failed.append(f"质量存在显式负面：native_quality.{key}=False")
                elif value is True:
                    if key in _NATIVE_POSITIVE_KEYS and native_counts_as_positive:
                        positive = True
                elif value is None:
                    continue
                elif key in _NATIVE_POSITIVE_KEYS:
                    if isinstance(value, str) and value.strip().lower() in _NEGATIVE_QUALITY:
                        failed.append(f"质量存在显式负面：{key}={value!r}")
                    else:
                        failed.append(f"质量标志无效：{key}={value!r}")
    if failed:
        return {"status": "failed", "reasons": failed}
    if not quality_checked:
        return {"status": "ok", "reasons": []}
    if positive and (require_analysis_completed or analysis_completed):
        return {"status": "ok", "reasons": []}
    if native_counts_as_positive:
        unknown_reason = (
            "质量未知：criteria_pass 非 True 且 native_quality.success/quality_passed 非 True"
        )
    else:
        unknown_reason = "质量未知：criteria_pass 非 True 或分析状态非 completed"
    if unknown_policy == "reject":
        return {"status": "failed", "reasons": [unknown_reason]}
    return {"status": "unknown", "reasons": [unknown_reason]}


def project_extensions(
    experiment_id: str,
    raw_summary: Mapping[str, Any],
    compact_summary: Mapping[str, Any],
    *,
    metrics: Any = None,
    parameters: Any = None,
    analysis: Mapping[str, Any] | None = None,
    analysis_error: Mapping[str, Any] | None = None,
    catalog: Mapping[str, Sequence[MetricSpec]] | None = None,
) -> dict[str, Any]:
    """results/compare 共用的可选字段投影；未请求任何字段时返回空字典。"""
    metric_paths = validate_metric_paths(metrics)
    parameter_names = validate_parameter_names(parameters)
    extras: dict[str, Any] = {}
    if parameter_names is not None:
        extras["parameters"] = project_parameters(parameter_names, raw_summary)
    if metric_paths is not None:
        verdict = evaluate_run_quality(
            compact_summary,
            raw_summary=raw_summary,
            analysis=analysis,
            analysis_error=analysis_error,
            check_criteria=False,
            check_native_quality=False,
        )
        block_reason = "；".join(verdict["reasons"]) if verdict["status"] != "ok" else None
        if block_reason is not None:
            extras["metrics"] = _blocked_metrics(
                experiment_id, metric_paths, block_reason, catalog=catalog
            )
            extras["metrics_status"] = "blocked"
            extras["metrics_reason"] = block_reason
        else:
            summary = analysis.get("summary") if isinstance(analysis, Mapping) else {}
            extras["metrics"] = extract_metrics(
                experiment_id, summary, metric_paths, catalog=catalog
            )
            extras["metrics_status"] = "ok"
            extras["metrics_reason"] = None
            extras["native_quality"] = native_quality(summary)
    return extras


def project_run_summary(
    experiment_id: str,
    run_id: str,
    payload: Any,
    *,
    metrics: Any = None,
    parameters: Any = None,
    analysis: Mapping[str, Any] | None = None,
    analysis_error: Mapping[str, Any] | None = None,
    catalog: Mapping[str, Sequence[MetricSpec]] | None = None,
) -> dict[str, Any]:
    """把单次运行原始摘要投影为紧凑结果（身份校验 + 可选 metrics/parameters）。"""
    summary = summarize_run(experiment_id, run_id, payload)
    extras = project_extensions(
        experiment_id,
        payload,
        summary,
        metrics=metrics,
        parameters=parameters,
        analysis=analysis,
        analysis_error=analysis_error,
        catalog=catalog,
    )
    return {**summary, **extras} if extras else summary


def project_compare_item(summary: Mapping[str, Any]) -> dict[str, Any]:
    """compare 单项投影：保留五个核心字段与按需出现的扩展字段。"""
    item = {
        "run_id": summary["run_id"],
        "completion_status": summary["completion_status"],
        "analysis_status": summary["analysis_status"],
        "criteria_pass": summary["criteria_pass"],
        "artifact_count": summary["artifact_count"],
    }
    for key in ("parameters", "metrics", "metrics_status", "metrics_reason", "native_quality"):
        if key in summary:
            item[key] = summary[key]
    return item


def _result_run_dir(result: Any) -> str | None:
    if isinstance(result, Mapping):
        for key in ("run_dir", "run_directory", "output_dir"):
            value = result.get(key)
            if isinstance(value, str):
                return value
    return None


def project_job_summary(
    payload: Any, *, job_id: str | None = None, compact: bool = False
) -> dict[str, Any]:
    """把任务详情投影为统一摘要；compact 时省略 result/run_dir。"""
    if not isinstance(payload, Mapping):
        raise ValueError("需要对象")
    stated = payload.get("id")
    if job_id is not None and stated != job_id:
        raise ValueError("任务 ID 与请求不一致")
    status = payload.get("status")
    if not isinstance(status, str):
        raise ValueError("缺少任务状态")
    report = {
        "job_id": stated,
        "kind": payload.get("kind"),
        "setup_id": payload.get("setup_id"),
        "status": status,
        "stage": payload.get("stage"),
        "percent": payload.get("percent"),
        "estimated_remaining_seconds": payload.get("estimated_remaining_seconds"),
        "message": payload.get("message"),
        "created_at": payload.get("created_at"),
        "started_at": payload.get("started_at"),
        "finished_at": payload.get("finished_at"),
        "error": payload.get("error"),
    }
    if not compact:
        result = payload.get("result")
        report["result"] = result
        report["run_dir"] = _result_run_dir(result)
    return report


def project_cancel_result(job_id: str, job: Any) -> dict[str, Any]:
    if not isinstance(job, Mapping):
        raise ValueError("任务结果必须是对象")
    return {"job_id": job_id, "status": job.get("status"), "message": job.get("message")}


def project_show(
    experiment: Any,
    schema: Any,
    flow: Any,
    *,
    experiment_id: str,
    full: bool = False,
) -> dict[str, Any]:
    """把实验详情、schema 与 workflow 投影为 show 输出（默认旧紧凑字段）。"""
    if not isinstance(experiment, Mapping) or not isinstance(schema, Mapping):
        raise ValueError("实验与 schema 必须是对象")
    if flow is not None and not isinstance(flow, Mapping):
        raise ValueError("workflow 必须是对象或空")
    raw_fields = schema.get("fields", [])
    if not isinstance(raw_fields, list):
        raise ValueError("schema.fields 必须是数组")
    fields: list[dict[str, Any]] = []
    keys = ("name", "default", "label", "unit", "min", "max")
    if full:
        keys += ("type", "read_only")
    for field in raw_fields:
        if not isinstance(field, Mapping):
            raise ValueError("schema 字段必须是对象")
        item = {key: field[key] for key in keys if key in field}
        if full:
            for key in ("minimum", "maximum"):
                if field.get(key) is not None:
                    item[key] = field[key]
            if "options" in field:
                item["options"] = field["options"]
        fields.append(item)
    result: dict[str, Any] = {"experiment_id": experiment_id, "title": experiment.get("title")}
    if full:
        result["description"] = experiment.get("description")
    result.update(
        {
            "data_type": experiment.get("data_type"),
            "mode": "session" if flow else "job",
            "fields": fields,
        }
    )
    if flow:
        acquisition = flow.get("acquisition") or []
        if not isinstance(acquisition, list):
            raise ValueError("workflow.acquisition 必须是数组")
        stages: list[dict[str, Any]] = []
        for stage in acquisition:
            if not isinstance(stage, Mapping) or "id" not in stage:
                raise ValueError("workflow 采集步骤缺少 id")
            stages.append(
                {
                    "id": stage["id"],
                    "title": stage.get("title"),
                    "dependencies": stage.get("dependencies", []),
                }
            )
        result["steps"] = stages
        result["finish_step_id"] = flow.get("finish_step_id")
        if full:
            analysis_list = flow.get("analysis") or []
            if not isinstance(analysis_list, list):
                raise ValueError("workflow.analysis 必须是数组")
            analysis_steps: list[dict[str, Any]] = []
            for stage in analysis_list:
                if not isinstance(stage, Mapping) or "id" not in stage:
                    raise ValueError("workflow 分析步骤缺少 id")
                analysis = {
                    "id": stage["id"],
                    "title": stage.get("title"),
                    "dependencies": stage.get("dependencies", []),
                }
                for key in ("artifacts", "quality_gates", "parameters", "display_parameters"):
                    if stage.get(key):
                        analysis[key] = stage[key]
                analysis_steps.append(analysis)
            result["analysis_steps"] = analysis_steps
    if full:
        result["metrics"] = describe_metrics(experiment_id)
    return result


def validate_show_projection(
    payload: Any, *, experiment_id: str, full: bool = False
) -> dict[str, Any]:
    """校验后端 show?view=compact 投影的结构与身份。"""
    if not isinstance(payload, Mapping):
        raise ValueError("需要对象")
    if payload.get("experiment_id") != experiment_id:
        raise ValueError("experiment_id 与请求不一致")
    mode = payload.get("mode")
    if mode not in ("session", "job"):
        raise ValueError("mode 必须是 session 或 job")
    fields = payload.get("fields")
    if not isinstance(fields, list) or any(not isinstance(field, Mapping) for field in fields):
        raise ValueError("fields 必须是对象数组")
    for key in ("steps", "analysis_steps"):
        if key in payload:
            value = payload[key]
            if not isinstance(value, list) or any(not isinstance(stage, Mapping) for stage in value):
                raise ValueError(f"{key} 必须是对象数组")
    if mode == "session":
        if "steps" not in payload or "finish_step_id" not in payload:
            raise ValueError("session 模式缺少 steps 或 finish_step_id")
        if full and "analysis_steps" not in payload:
            raise ValueError("full 投影缺少 analysis_steps")
    if full:
        if "description" not in payload or "metrics" not in payload:
            raise ValueError("full 投影缺少 description 或 metrics")
        if not isinstance(payload["metrics"], list) or any(
            not isinstance(item, Mapping) for item in payload["metrics"]
        ):
            raise ValueError("metrics 必须是对象数组")
    return deepcopy(dict(payload))


def validate_agent_health(payload: Any) -> None:
    """确认后端声明了接入层版本与 compact_views 能力；旧版本必须明确拒绝。"""
    if not isinstance(payload, Mapping):
        raise ValueError(f"{OLD_GUI_MESSAGE}：/api/health 返回格式无法确认")
    version = payload.get("agent_api_version")
    capabilities = payload.get("agent_capabilities")
    if (
        type(version) is not int
        or version < AGENT_API_VERSION
        or not isinstance(capabilities, (list, tuple))
        or any(not isinstance(item, str) for item in capabilities)
        or any(capability not in capabilities for capability in AGENT_CAPABILITIES)
    ):
        raise ValueError(
            f"{OLD_GUI_MESSAGE}：/api/health 需要 agent_api_version>={AGENT_API_VERSION} "
            f"且 agent_capabilities 含 {', '.join(AGENT_CAPABILITIES)}"
        )


def project_experiment_catalog(
    items: Any, *, include_archived: bool = False, query: str | None = None
) -> list[dict[str, Any]]:
    """校验并投影实验目录条目；query 在 id/title/description 上做不区分大小写子串筛选。"""
    if not isinstance(include_archived, bool):
        raise ValueError(f"include_archived 必须是布尔值：{include_archived!r}")
    if query is not None and not isinstance(query, str):
        raise ValueError(f"query 必须是字符串：{query!r}")
    if not isinstance(items, (list, tuple)):
        raise ValueError("experiments 需要数组")
    needle = query.casefold() if query else None
    experiments: list[dict[str, Any]] = []
    for index, item in enumerate(items, start=1):
        if not isinstance(item, Mapping):
            raise ValueError(f"第 {index} 项需要对象")
        missing = [
            key for key in ("id", "title", "category", "category_label", "data_type")
            if not isinstance(item.get(key), str)
        ]
        if missing:
            raise ValueError(f"第 {index} 项缺少字符串字段：{'、'.join(missing)}")
        for key in ("archived", "can_analyze"):
            if type(item.get(key)) is not bool:
                raise ValueError(f"第 {index} 项缺少布尔字段：{key}")
        description = item.get("description", "")
        if not isinstance(description, str):
            raise ValueError(f"第 {index} 项 description 必须是字符串")
        if not include_archived and item["archived"]:
            continue
        if needle is not None and not any(
            needle in value.casefold() for value in (item["id"], item["title"], description)
        ):
            continue
        experiments.append(
            {
                "id": item["id"],
                "title": item["title"],
                "category": item["category"],
                "category_label": item["category_label"],
                "data_type": item["data_type"],
                "archived": item["archived"],
                "can_analyze": item["can_analyze"],
            }
        )
    return experiments


def project_run_list_entry(entry: Any, *, index: int = 1) -> dict[str, Any]:
    """校验单个运行列表条目并只保留已知紧凑字段。"""
    if not isinstance(entry, Mapping):
        raise ValueError(f"第 {index} 个运行条目需要对象")
    run_id = entry.get("run_id")
    if not isinstance(run_id, str) or not run_id:
        raise ValueError(f"第 {index} 个运行条目缺少 run_id")
    projected: dict[str, Any] = {"run_id": run_id}
    for key in ("timestamp", "run_tag", "completion_status", "analysis_status"):
        if key not in entry:
            continue
        value = entry[key]
        if not isinstance(value, str):
            raise ValueError(f"第 {index} 个运行条目的 {key} 必须是字符串")
        projected[key] = value
    if "artifacts" in entry:
        artifacts = entry["artifacts"]
        if not isinstance(artifacts, (list, tuple)) or any(
            not isinstance(name, str) for name in artifacts
        ):
            raise ValueError(f"第 {index} 个运行条目的 artifacts 必须是字符串数组")
        projected["artifacts"] = deepcopy(list(artifacts))
    return projected


def project_run_list_response(
    payload: Any, *, experiment_id: str, limit: int, offset: int
) -> dict[str, Any]:
    """校验运行列表响应（原始或紧凑）并返回统一分页投影。"""
    if not isinstance(payload, Mapping):
        raise ValueError("需要对象")
    reported = payload.get("experiment_id")
    if reported is not None and reported != experiment_id:
        raise ValueError(f"experiment_id 与请求不一致：{reported!r} != {experiment_id!r}")
    runs = payload.get("runs")
    if not isinstance(runs, list):
        raise ValueError("runs 必须是数组")
    total = payload.get("total")
    if type(total) is not int or total < 0:
        raise ValueError("total 必须是非负整数")
    entries = [project_run_list_entry(item, index=index) for index, item in enumerate(runs, start=1)]
    return {
        "experiment_id": experiment_id,
        "total": total,
        "limit": limit,
        "offset": offset,
        "runs": entries,
    }


def project_analysis_payload(
    experiment_id: str, run_id: str, payload: Any
) -> tuple[dict[str, Any], dict[str, Any]]:
    """校验分析状态快照的身份和结构，返回精简投影与已校验的原始 summary。"""
    if not isinstance(payload, Mapping):
        raise ValueError("需要对象")
    if payload.get("run_id") != run_id:
        raise ValueError("run_id 与请求不一致")
    revision = payload.get("revision")
    if isinstance(revision, bool) or not isinstance(revision, int) or revision < 0:
        raise ValueError("revision 必须是非负整数")
    options = payload.get("options")
    if not isinstance(options, Mapping) or any(
        not isinstance(key, str)
        or (value is not None and not isinstance(value, (str, int, float, bool)))
        for key, value in options.items()
    ):
        raise ValueError("options 必须是标量对象")
    summary = payload.get("summary")
    if not isinstance(summary, Mapping):
        raise ValueError("summary 必须是对象")
    status = summary.get("status")
    error = summary.get("error")
    if status is not None and not isinstance(status, str):
        raise ValueError("summary.status 必须是字符串")
    if error is not None and not isinstance(error, str):
        raise ValueError("summary.error 必须是字符串")
    steps = payload.get("steps")
    if not isinstance(steps, Mapping):
        raise ValueError("steps 必须是对象")
    compact_steps: list[dict[str, Any]] = []
    for step_id, step in steps.items():
        if not isinstance(step_id, str) or not step_id or not isinstance(step, Mapping):
            raise ValueError("步骤条目必须是带 ID 的对象")
        step_status = step.get("status")
        step_error = step.get("error")
        artifacts = step.get("artifacts")
        if not isinstance(step_status, str):
            raise ValueError(f"步骤 {step_id} 缺少字符串状态")
        if not isinstance(step_error, str):
            raise ValueError(f"步骤 {step_id} 缺少字符串错误")
        if not isinstance(artifacts, list) or any(
            not isinstance(name, str) for name in artifacts
        ):
            raise ValueError(f"步骤 {step_id} 的 artifacts 必须是字符串数组")
        compact_steps.append(
            {
                "id": step_id,
                "status": step_status,
                "error": step_error,
                "artifact_count": len(artifacts),
            }
        )
    projected = {
        "experiment_id": experiment_id,
        "run_id": run_id,
        "revision": revision,
        "status": status,
        "error": error,
        "options": deepcopy(dict(options)),
        "steps": compact_steps,
    }
    return projected, dict(summary)


def _validate_metric_item(index: int, item: Any) -> dict[str, Any]:
    if not isinstance(item, Mapping):
        raise ValueError(f"metrics 第 {index} 项需要对象")
    path = item.get("path")
    if not isinstance(path, str) or not path:
        raise ValueError(f"metrics 第 {index} 项缺少 path")
    status = item.get("status")
    if not isinstance(status, str) or status not in ("ok", "unavailable", "blocked"):
        raise ValueError(f"metrics 第 {index} 项的 status 无效")
    for key in ("unit", "unit_source"):
        if key not in item:
            raise ValueError(f"metrics 第 {index} 项缺少 {key}")
        if item[key] is not None and not isinstance(item[key], str):
            raise ValueError(f"metrics 第 {index} 项的 {key} 必须是字符串或 null")
    value = item.get("value")
    if value is not None:
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise ValueError(f"metrics 第 {index} 项的 value 必须是有限数值或 null")
        try:
            finite = math.isfinite(value)
        except (TypeError, OverflowError):
            finite = False
        if not finite:
            raise ValueError(f"metrics 第 {index} 项的 value 必须是有限数值或 null")
    projected: dict[str, Any] = {
        "path": path,
        "value": value,
        "unit": item["unit"],
        "unit_source": item["unit_source"],
        "status": status,
    }
    if "reason" in item:
        if not isinstance(item["reason"], str):
            raise ValueError(f"metrics 第 {index} 项的 reason 必须是字符串")
        projected["reason"] = item["reason"]
    if "uncertainty" in item:
        uncertainty = item["uncertainty"]
        if not isinstance(uncertainty, Mapping):
            raise ValueError(f"metrics 第 {index} 项的 uncertainty 必须是对象")
        projected["uncertainty"] = deepcopy(dict(uncertainty))
    return projected


def _validate_parameter_item(index: int, item: Any) -> dict[str, Any]:
    if not isinstance(item, Mapping):
        raise ValueError(f"parameters 第 {index} 项需要对象")
    name = item.get("name")
    status = item.get("status")
    if not isinstance(name, str) or not name:
        raise ValueError(f"parameters 第 {index} 项缺少 name")
    if not isinstance(status, str) or status not in ("ok", "missing", "unavailable"):
        raise ValueError(f"parameters 第 {index} 项的 status 无效")
    if "value" not in item:
        raise ValueError(f"parameters 第 {index} 项缺少 value")
    projected: dict[str, Any] = {"name": name, "value": deepcopy(item["value"]), "status": status}
    if "reason" in item:
        if not isinstance(item["reason"], str):
            raise ValueError(f"parameters 第 {index} 项的 reason 必须是字符串")
        projected["reason"] = item["reason"]
    return projected


def validate_run_summary_projection(
    payload: Any,
    *,
    experiment_id: str,
    run_id: str,
    metrics_requested: bool = False,
    parameters_requested: bool = False,
) -> dict[str, Any]:
    """校验后端 results?view=compact 投影并只保留请求的扩展字段。"""
    if not isinstance(payload, Mapping):
        raise ValueError("需要对象")
    if payload.get("experiment_id") != experiment_id:
        raise ValueError("experiment_id 与请求不一致")
    if payload.get("run_id") != run_id:
        raise ValueError("run_id 与请求不一致")
    completion_status = payload.get("completion_status")
    if not isinstance(completion_status, str):
        raise ValueError("completion_status 必须是字符串")
    analysis_status = payload.get("analysis_status")
    if analysis_status is not None and not isinstance(analysis_status, str):
        raise ValueError("analysis_status 必须是字符串或 null")
    criteria_pass = payload.get("criteria_pass")
    if criteria_pass is not None and type(criteria_pass) is not bool:
        raise ValueError("criteria_pass 必须是布尔值或 null")
    artifact_count = payload.get("artifact_count")
    if type(artifact_count) is not int or artifact_count < 0:
        raise ValueError("artifact_count 必须是非负整数")
    result: dict[str, Any] = {
        "experiment_id": experiment_id,
        "run_id": run_id,
        "completion_status": completion_status,
        "analysis_status": analysis_status,
        "criteria_pass": criteria_pass,
        "artifact_count": artifact_count,
    }
    if parameters_requested:
        parameters = payload.get("parameters")
        if not isinstance(parameters, list):
            raise ValueError("parameters 必须是数组")
        result["parameters"] = [
            _validate_parameter_item(index, item)
            for index, item in enumerate(parameters, start=1)
        ]
    if metrics_requested:
        metrics_status = payload.get("metrics_status")
        if not isinstance(metrics_status, str) or metrics_status not in ("ok", "blocked"):
            raise ValueError("metrics_status 必须是 ok 或 blocked")
        metrics_reason = payload.get("metrics_reason")
        if metrics_reason is not None and not isinstance(metrics_reason, str):
            raise ValueError("metrics_reason 必须是字符串或 null")
        metrics = payload.get("metrics")
        if not isinstance(metrics, list):
            raise ValueError("metrics 必须是数组")
        result["metrics"] = [
            _validate_metric_item(index, item)
            for index, item in enumerate(metrics, start=1)
        ]
        result["metrics_status"] = metrics_status
        result["metrics_reason"] = metrics_reason
        if metrics_status == "ok":
            native = payload.get("native_quality")
            if not isinstance(native, Mapping):
                raise ValueError("metrics_status=ok 时 native_quality 必须是对象")
            result["native_quality"] = deepcopy(dict(native))
        elif "native_quality" in payload:
            raise ValueError("metrics_status=blocked 时不能包含 native_quality")
    return result


def validate_job_summary_projection(
    payload: Any, *, job_id: str, compact: bool = False
) -> dict[str, Any]:
    """校验后端 job?view=compact 投影的结构与身份。"""
    if not isinstance(payload, Mapping):
        raise ValueError("需要对象")
    if payload.get("job_id") != job_id:
        raise ValueError("任务 ID 与请求不一致")
    status = payload.get("status")
    if not isinstance(status, str):
        raise ValueError("缺少任务状态")
    if "events" in payload:
        raise ValueError("不能包含 events")
    keys = (
        "job_id",
        "kind",
        "setup_id",
        "status",
        "stage",
        "percent",
        "estimated_remaining_seconds",
        "message",
        "created_at",
        "started_at",
        "finished_at",
        "error",
    )
    report = {key: deepcopy(payload.get(key)) for key in keys}
    if compact:
        if "result" in payload or "run_dir" in payload:
            raise ValueError("compact 结果不能包含 result 或 run_dir")
    else:
        if "result" not in payload:
            raise ValueError("缺少 result")
        report["result"] = deepcopy(payload["result"])
        if "run_dir" in payload:
            run_dir = payload["run_dir"]
        else:
            run_dir = _result_run_dir(payload["result"])
        if run_dir is not None and not isinstance(run_dir, str):
            raise ValueError("run_dir 必须是字符串或 null")
        report["run_dir"] = run_dir
    return report
