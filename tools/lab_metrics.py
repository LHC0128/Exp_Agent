"""按需物理量描述与提取（纯内存，不读文件、不发 HTTP）。

首批明确单位映射仅覆盖两个 MX 射频相位灵敏度实验与线圈常数标定，字段路径为
``GET /analysis`` 返回的 ``summary`` 中的原始键名（嵌套键用点路径）。其它实验可按
显式点路径提取有限数值标量，但单位/单位来源为 ``null``；不读取产物文件、不猜单位。

原生质量字段（如 ``quality_passed``、``success``、``phase_referral.quality``）与
``criteria_pass`` 分开返回，不互相换算，不引入阈值。仅当同一份 ``/analysis.summary``
中存在目录声明的明确不确定度路径且取到有限数值时才附带 uncertainty。
"""
from __future__ import annotations

import math
import re
from collections.abc import Mapping, Sequence
from copy import deepcopy
from dataclasses import dataclass
from typing import Any

__all__ = [
    "MetricSpec",
    "METRIC_SPECS",
    "describe_metrics",
    "extract_metrics",
    "metric_specs",
    "native_quality",
    "project_extensions",
    "project_parameters",
    "validate_metric_paths",
    "validate_parameter_names",
]

_MISSING = object()
_MK_X = "mx-standard-rf-phase-sensitivity"
_MK_SINE = "mx-sine-control-rf-phase-sensitivity"
_COIL = "coil-constant-calibration"

# 点路径只用于读取字典；拒绝空段、空白、URL/路径分隔符等明显非法输入。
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

# 两个 MX 实验共用（正弦实验非 TANGENT_MODE 时也走该形状）的 compact summary 字段。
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


# 正弦控制的 TANGENT_MODE 专用字段；非 TANGENT_MODE 仍复用上面的共享字段。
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


def _validate_selection(value: Any, *, kind: str, pattern: re.Pattern[str], label: str) -> list[str] | None:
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
            if uncertainty_reason is None and uncertainty_value is not None and uncertainty_value >= 0:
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


def _is_completed(value: Any) -> bool:
    return isinstance(value, str) and value.lower() == "completed"


def _metrics_block_reason(
    compact_summary: Mapping[str, Any],
    analysis: Mapping[str, Any] | None,
    analysis_error: Mapping[str, Any] | None,
    raw_summary: Mapping[str, Any],
) -> str | None:
    reasons: list[str] = []
    completion_status = compact_summary.get("completion_status")
    if not _is_completed(completion_status):
        reasons.append(f"采集未完成或未成功：completion_status={completion_status!r}")
    summary_analysis_status = compact_summary.get("analysis_status")
    if not _is_completed(summary_analysis_status):
        reasons.append(
            f"摘要分析状态未完成或已过期：analysis_status={summary_analysis_status!r}"
        )
    else:
        # 旧摘要可同时保留多个状态来源，优先级较低的过期标记同样有效。
        for key in ("analysis_status", "analysis_quality.status", "analysis.status"):
            status = _lookup(raw_summary, key)
            if isinstance(status, str) and status.strip() and not _is_completed(status.strip()):
                reasons.append(f"历史摘要分析状态冲突：{key}={status!r}")
    summary_error = raw_summary.get("analysis_error")
    if isinstance(summary_error, str) and summary_error.strip():
        reasons.append(f"摘要含分析错误：analysis_error={summary_error!r}")
    if analysis_error is not None:
        status = analysis_error.get("status")
        detail = analysis_error.get("detail")
        suffix = f"：{detail}" if detail else ""
        reasons.append(f"当前分析状态不可用：HTTP {status}{suffix}")
        return "；".join(reasons)
    if not isinstance(analysis, Mapping):
        reasons.append("当前分析状态不可用")
        return "；".join(reasons)
    state = analysis.get("state")
    if not isinstance(state, Mapping):
        reasons.append("当前分析状态不可用")
        return "；".join(reasons)
    if state.get("error"):
        reasons.append(f"当前分析含错误：{state['error']}")
    current_status = state.get("status")
    if not _is_completed(current_status):
        reasons.append(f"当前分析状态未完成或已过期：status={current_status!r}")
    if (
        isinstance(summary_analysis_status, str)
        and isinstance(current_status, str)
        and summary_analysis_status.lower() != current_status.lower()
    ):
        reasons.append(
            f"摘要分析状态 analysis_status={summary_analysis_status!r} 与当前分析 "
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
            reasons.append("当前分析步骤未全部完成：" + "、".join(incomplete))
    return "；".join(reasons) if reasons else None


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
        block_reason = _metrics_block_reason(compact_summary, analysis, analysis_error, raw_summary)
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
