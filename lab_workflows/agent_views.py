"""接入层共享的纯函数：运行质量判定、响应投影与退出码映射。

本模块不读文件、不发网络请求、不连接仪器，也不导入 GUI 或 httpx，
由运行目录后端与 tools/ 下的客户端共同调用。
"""
from __future__ import annotations

from collections.abc import Mapping
from typing import Any

_MISSING = object()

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


def _is_completed(value: Any) -> bool:
    return isinstance(value, str) and value.lower() == "completed"


def _lookup(summary: Any, path: str) -> Any:
    current = summary
    for part in path.split("."):
        if not isinstance(current, Mapping) or part not in current:
            return _MISSING
        current = current[part]
    return current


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
