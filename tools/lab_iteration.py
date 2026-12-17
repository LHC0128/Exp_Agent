"""受授权、离散候选、目标区间和轮数约束的只读建议。

只复用 LabClient 的公开读取流程与参数校验，不直接访问后端、不猜物理含义、不提交任务。
"""
from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, NoReturn
from urllib.parse import quote

import httpx

if __package__:
    from . import lab_composition, lab_metrics
    from .lab_client import (
        CleanupUnconfirmed,
        LabApiError,
        LabClientError,
        WaitTimeout,
        _require_path_segment,
        _validate_request_id,
    )
else:
    import lab_composition
    import lab_metrics
    from lab_client import (
        CleanupUnconfirmed,
        LabApiError,
        LabClientError,
        WaitTimeout,
        _require_path_segment,
        _validate_request_id,
    )

__all__ = ["suggest"]

_CLIENT_ERRORS = (LabClientError, CleanupUnconfirmed, OSError, httpx.TransportError, WaitTimeout)
_agent_views = lab_metrics._agent_views


def _finite(value: Any, label: str) -> int | float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise LabClientError(f"{label} 必须为有限数值（非 bool）：{value!r}")
    try:
        finite = math.isfinite(value)
    except (TypeError, OverflowError):
        finite = False
    if not finite:
        raise LabClientError(f"{label} 必须为有限数值（非 bool）：{value!r}")
    return value


def _candidates(value: Any) -> list[int | float]:
    if isinstance(value, (str, bytes)) or not isinstance(value, Sequence) or not value:
        raise LabClientError("candidates 必须为非空、升序、唯一、有限且非 bool 的数值列表")
    result: list[int | float] = []
    for item in value:
        number = _finite(item, "candidates 候选值")
        if result and not result[-1] < number:
            raise LabClientError("candidates 必须严格升序且唯一")
        result.append(number)
    return result


def _request_id_and_keys(request_id: Any, max_rounds: int, candidate_count: int) -> None:
    if not isinstance(request_id, str) or not request_id:
        raise LabClientError("request_id 必须为 1-128 个可见 ASCII 字符（不含空白）")
    _validate_request_id(request_id)
    last_round = min(max_rounds, candidate_count)
    for key in _round_keys(request_id, last_round):
        _validate_request_id(key)


def _round_keys(request_id: str, round_no: int) -> tuple[str, str]:
    return f"{request_id}:{round_no}:session", f"{request_id}:{round_no}:analysis"


def _schema(
    client: Any,
    experiment_id: str,
    parameter: str,
    candidates: list[int | float],
    context: str,
) -> None:
    path = f"/api/experiments/{quote(experiment_id, safe='')}/schema"
    try:
        schema = client.get(path)
    except _CLIENT_ERRORS as exc:
        _raise_with_context(exc, context)
    try:
        lab_composition.validate_candidates(schema, parameter, candidates)
    except ValueError as exc:
        raise LabClientError(f"{exc}；{context}") from exc


def _context(request_id: str, entry: Mapping[str, Any] | None = None) -> str:
    parts = [f"request_id={request_id}"]
    for key in ("round", "session_request_id", "analysis_request_id", "job_id", "run_id", "analysis_job_id"):
        if entry and entry.get(key) is not None:
            parts.append(f"{key}={entry[key]}")
    return "，".join(parts)


def _raise_with_context(exc: BaseException, context: str) -> NoReturn:
    if isinstance(exc, CleanupUnconfirmed):
        raise CleanupUnconfirmed(f"{exc}；{context}") from exc
    if isinstance(exc, LabApiError):
        raise LabApiError(
            exc.method,
            exc.path,
            exc.status,
            exc.detail,
            error_code=exc.error_code,
            hint=context,
        ) from exc
    if isinstance(exc, LabClientError):
        raise LabClientError(f"{exc}；{context}") from exc
    if isinstance(exc, WaitTimeout):
        raise LabClientError(f"迭代中断（{type(exc).__name__}）；{context}") from exc
    raise LabClientError(f"迭代异常（{exc}）；{context}") from exc


def _evaluate_results(
    summary: Any, *, metric: str, unit: str
) -> tuple[int | float | None, str | None]:
    verdict = _agent_views.evaluate_run_quality(
        summary,
        require_metrics=True,
        check_markers=True,
        check_criteria=False,
        check_native_quality=False,
    )
    if verdict["status"] != "ok":
        return None, "；".join(verdict["reasons"])
    items = summary.get("metrics")
    if not isinstance(items, list):
        return None, "结果缺少 metrics 数组"
    matches = [
        item
        for item in items
        if isinstance(item, Mapping) and item.get("path") == metric
    ]
    if len(matches) != 1:
        return None, f"结果中指标 {metric} 缺失或重复（数量 {len(matches)}）"
    item = matches[0]
    if item.get("status") != "ok":
        return None, f"指标状态不可用（status={item.get('status')!r}）：{item.get('reason')}"
    if item.get("reason"):
        return None, f"指标存在显式原因：{item.get('reason')}"
    if item.get("stale") is True:
        return None, "指标已过期/stale"
    actual_unit = item.get("unit")
    if actual_unit != unit:
        return None, f"指标单位不符：期望 {unit!r}，实际 {actual_unit!r}"
    value = item.get("value")
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None, f"指标值非有限或非数值（非 bool）：{value!r}"
    try:
        finite = math.isfinite(value)
    except (TypeError, OverflowError):
        finite = False
    if not finite:
        return None, f"指标值非有限：{value!r}"
    quality = _agent_views.evaluate_run_quality(
        summary,
        require_metrics=True,
        check_criteria=True,
        check_native_quality=True,
        native_counts_as_positive=True,
        unknown_policy="reject",
    )
    if quality["status"] != "ok":
        return value, "；".join(quality["reasons"])
    return value, None


@dataclass
class _Search:
    """只读建议共享的候选区间与停止规则。"""

    candidates: list[int | float]
    parameter: str
    metric: str
    unit: str
    target_min: float
    target_max: float
    direction: str
    max_rounds: int
    low: int = 0
    high: int = field(init=False)
    observed: list[tuple[float, float]] = field(default_factory=list)

    def __post_init__(self):
        self.high = len(self.candidates) - 1

    @property
    def candidate(self):
        return self.candidates[(self.low + self.high) // 2]

    def observe(self, summary):
        value, error = _evaluate_results(summary, metric=self.metric, unit=self.unit)
        if error or value is None:
            return value, "stopped", error or "未取得指标值"
        recorded = summary.get("parameters")
        candidate = self.candidate
        if not (isinstance(recorded, list) and len(recorded) == 1
                and isinstance(recorded[0], Mapping) and recorded[0].get("name") == self.parameter
                and recorded[0].get("status") == "ok"
                and lab_composition.scalar_equal(recorded[0].get("value"), candidate)):
            return value, "stopped", "历史参数快照缺失或与本轮候选不符"
        increasing = self.direction == "increasing"
        for x, y in self.observed:
            if value != y and ((candidate > x) == (value > y)) != increasing:
                return value, "stopped", "实测结果与声明的单调方向冲突"
        self.observed.append((candidate, value))
        if self.target_min <= value <= self.target_max:
            return value, "target_reached", f"命中目标区间：{self.metric}={value} {self.unit}"
        mid = (self.low + self.high) // 2
        if (value < self.target_min) == increasing:
            self.low = mid + 1
        else:
            self.high = mid - 1
        if self.low > self.high:
            return value, "candidates_exhausted", "候选耗尽，未命中目标区间"
        if len(self.observed) >= self.max_rounds:
            return value, "budget_exhausted", "轮数预算耗尽，未命中目标区间"
        return value, None, None


def _search(experiment_id, parameter, candidates, metric, unit, target_min, target_max,
            direction, max_rounds, request_id):
    if direction not in ("increasing", "decreasing"):
        raise LabClientError("direction 必须明确为 'increasing' 或 'decreasing'")
    if not isinstance(parameter, str) or not parameter.strip():
        raise LabClientError("parameter 必须是非空参数名")
    if not isinstance(metric, str) or not metric:
        raise LabClientError("metric 必须是非空指标路径")
    if not isinstance(unit, str) or not unit.strip():
        raise LabClientError("unit 必须是非空字符串")
    if isinstance(max_rounds, bool) or not isinstance(max_rounds, int) or max_rounds <= 0:
        raise LabClientError(f"max_rounds 必须是正整数：{max_rounds!r}")
    raw_candidates = _candidates(candidates)
    target_min = _finite(target_min, "target_min")
    target_max = _finite(target_max, "target_max")
    if target_min > target_max:
        raise LabClientError("target_min 不能大于 target_max")
    try:
        lab_metrics.validate_metric_paths([metric])
    except (TypeError, ValueError) as exc:
        raise LabClientError(f"metric 路径无效：{exc}") from exc
    specs = {spec.path: spec for spec in lab_metrics.metric_specs(experiment_id)}
    spec = specs.get(metric)
    if spec is None:
        raise LabClientError(f"实验 {experiment_id} 未登记带单位的指标 {metric!r}")
    if spec.unit != unit:
        raise LabClientError(
            f"指标 {metric} 单位不符：登记单位为 {spec.unit!r}，收到 {unit!r}"
        )
    _request_id_and_keys(request_id, max_rounds, len(raw_candidates))
    return _Search(raw_candidates, parameter, metric, unit, target_min, target_max, direction, max_rounds)


def suggest(client, experiment_id: str, *, parameter: str, candidates: list[float],
            metric: str, unit: str, target_min: float, target_max: float, direction: str,
            max_rounds: int, request_id: str, run_ids: list[str] | None = None) -> dict[str, Any]:
    """仅按顺序读取已完成的历史运行，推导一个候选。调用方逐轮控制提交。"""
    experiment_id = _require_path_segment(experiment_id, "实验 ID")
    search = _search(experiment_id, parameter, candidates, metric, unit, target_min, target_max,
                     direction, max_rounds, request_id)
    runs = [] if run_ids is None else run_ids
    if not isinstance(runs, list) or len(runs) > min(max_rounds, len(search.candidates)):
        raise LabClientError("run_ids 须为轮数预算内的有序列表")
    runs = [_require_path_segment(run, "运行 ID") for run in runs]
    if len(set(runs)) != len(runs):
        raise LabClientError("历史运行编号不能重复")
    _schema(client, experiment_id, parameter, search.candidates, _context(request_id))
    for index, run in enumerate(runs, start=1):
        summary = client.results(experiment_id, run, metrics=[metric], parameters=[parameter])
        value, status, reason = search.observe(summary)
        if status:
            return dict(status=status, stop_reason=reason, round=index, run_id=run, value=value, unit=unit)
    number = len(runs) + 1
    session, analysis = _round_keys(request_id, number)
    return dict(status="suggested", round=number, overrides={parameter: search.candidate},
                session_request_id=session, analysis_request_id=analysis)
