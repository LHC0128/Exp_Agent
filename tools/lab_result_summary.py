"""把实验历史摘要投影为低上下文的只读结果摘要（纯内存函数，不读文件）。

真实摘要来源（GUI 历史接口）：
- 通用会话摘要：``run_id``、``completion_status``、``analysis_status``、``artifacts`` 等；
- 噪声旧路由摘要：附带 ``analysis_quality``（整份 ``analysis_summary.json``），
  已知噪声判据位于 ``analysis_quality.comparison.criteria_pass``；
- 静磁场、Bell-Bloom、RF AW 等旧摘要可能缺 ``analysis_status`` 或使用 ``analysis`` 映射。

本模块不读取运行目录、不访问网络或硬件、不依赖第三方库；字段缺失或状态矛盾时
返回 ``None`` 或保守值，不把 ``completed`` 等同于科学判据通过。
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

__all__ = ["summarize_run", "validate_run_identity"]

# 运行尚未结束或已异常结束时，不把遗留判据字段当作有效结论。
_INCOMPLETE_COMPLETION = frozenset({
    "running", "queued", "starting", "waiting", "pending",
    "partial", "cancelled", "failed",
})


def _text(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    stripped = value.strip()
    return stripped or None


def _mapping(value: Any) -> Mapping[str, Any] | None:
    return value if isinstance(value, Mapping) else None


def _completed(value: str | None) -> bool:
    return value is not None and value.lower() == "completed"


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
        _completed(analysis_status)
        and completion_status.lower() not in _INCOMPLETE_COMPLETION
        and all(_completed(status) for status in statuses)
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
