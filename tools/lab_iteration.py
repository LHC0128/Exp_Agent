"""受授权、离散候选、目标区间和轮数约束的自主二分迭代与只读建议。

只复用 LabClient 的公开流程与参数校验，不直接访问后端、不猜物理含义。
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
        ParamBound,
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
        ParamBound,
        WaitTimeout,
        _require_path_segment,
        _validate_request_id,
    )

__all__ = ["iterate", "suggest"]

_CLIENT_ERRORS = (LabClientError, CleanupUnconfirmed, OSError, httpx.TransportError, WaitTimeout)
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


def _positive_finite(value: Any, label: str) -> int | float:
    value = _finite(value, label)
    if value <= 0:
        raise LabClientError(f"{label} 必须为正的有限数值：{value!r}")
    return value


def _steps(value: Any, label: str) -> list[str]:
    if isinstance(value, (str, bytes)) or not isinstance(value, Sequence) or not value:
        raise LabClientError(f"{label} 必须是非空且唯一的步骤列表")
    result: list[str] = []
    for item in value:
        if not isinstance(item, str) or not item.strip():
            raise LabClientError(f"{label} 只能包含非空字符串：{item!r}")
        if item in result:
            raise LabClientError(f"{label} 不能重复：{item}")
        result.append(item)
    return result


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


def _bounds(value: Any, parameter: str, overrides: Any, candidates: list[int | float]):
    if isinstance(value, (str, bytes)) or not isinstance(value, Sequence):
        raise LabClientError("bounds 必须是 ParamBound 列表")
    normalized: list[ParamBound] = []
    by_name: dict[str, ParamBound] = {}
    for item in value:
        if isinstance(item, str):
            try:
                bound = ParamBound.parse(item)
            except (LabClientError, ValueError, TypeError) as exc:
                raise LabClientError(f"bounds 条目无效：{item!r}") from exc
        else:
            bound = item
        if not isinstance(bound, ParamBound):
            raise LabClientError(f"bounds 条目必须是 ParamBound：{item!r}")
        if not isinstance(bound.name, str) or not bound.name.strip():
            raise LabClientError("bounds 参数名必须是非空字符串")
        if bound.name in by_name:
            raise LabClientError(f"bounds 参数重复：{bound.name}")
        by_name[bound.name] = bound
        normalized.append(bound)
    if not isinstance(overrides, Mapping):
        raise LabClientError("overrides 必须是参数对象")
    normalized_overrides: dict[str, Any] = {}
    for name, item in overrides.items():
        if not isinstance(name, str) or not name.strip():
            raise LabClientError(f"overrides 参数名必须是非空字符串：{name!r}")
        normalized_overrides[name] = item
    if parameter not in by_name:
        raise LabClientError(f"参数 {parameter!r} 未经 bounds 明确授权")
    if parameter in normalized_overrides:
        raise LabClientError(f"参数 {parameter} 同时在 overrides 中重复覆盖")
    unauthorized = sorted(set(normalized_overrides) - set(by_name))
    if unauthorized:
        raise LabClientError("覆盖参数未经 bounds 授权：" + "、".join(unauthorized))
    for name, item in normalized_overrides.items():
        by_name[name].check(item)
    bound = by_name[parameter]
    for item in (bound.minimum, bound.maximum):
        if item is not None:
            _finite(item, "授权范围")
    if bound.choices is not None:
        for item in bound.choices:
            _finite(item, "授权候选")
    for candidate in candidates:
        bound.check(candidate)
    return normalized, normalized_overrides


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


def _quality_stop(summary: Mapping[str, Any]) -> str | None:
    criteria = summary.get("criteria_pass")
    if criteria is False:
        return "质量显式失败：criteria_pass=False"
    if criteria is not None and not isinstance(criteria, bool):
        if isinstance(criteria, str) and criteria.strip().lower() in _NEGATIVE_QUALITY:
            return f"质量显式失败：criteria_pass={criteria!r}"
        return f"质量标志未知/无效：criteria_pass={criteria!r}"
    native = summary.get("native_quality")
    if native is None:
        native = {}
    if not isinstance(native, Mapping):
        return f"质量标志无效：native_quality={native!r}"
    positive = criteria is True
    negative: list[str] = []
    for key in ("success", "quality_passed"):
        if key not in native:
            continue
        value = native.get(key)
        if value is True:
            positive = True
        elif value is False:
            negative.append(f"{key}=False")
        elif value is not None:
            if isinstance(value, str) and value.strip().lower() in _NEGATIVE_QUALITY:
                negative.append(f"{key}={value!r}")
            else:
                return f"质量标志无效：{key}={value!r}"
    phase = native.get("phase_referral.quality")
    if phase is not None:
        if not isinstance(phase, str):
            return f"质量标志无效：phase_referral.quality={phase!r}"
        if phase.strip().lower() != "ok":
            negative.append(f"phase_referral.quality={phase!r}")
    if negative:
        return "质量存在显式负面：" + "、".join(negative)
    if not positive:
        return "质量未知：criteria_pass 非 True 且 native_quality.success/quality_passed 非 True"
    return None


def _evaluate_results(
    summary: Any, *, metric: str, unit: str
) -> tuple[int | float | None, str | None]:
    if not isinstance(summary, Mapping):
        return None, "结果响应不是对象"
    if summary.get("stale") is True:
        return None, "结果已过期/stale"
    for key in ("error", "analysis_error"):
        value = summary.get(key)
        if isinstance(value, str) and value.strip():
            return None, f"结果存在显式错误（{key}={value!r}）"
    if summary.get("failed") is True:
        return None, "结果显式标记失败"
    for key, label in (
        ("completion_status", "采集"),
        ("analysis_status", "分析"),
    ):
        value = summary.get(key)
        if not isinstance(value, str) or value.strip().lower() != "completed":
            return None, f"{label}状态未完成或已过期/stale：{key}={value!r}"
    if summary.get("metrics_status") != "ok":
        return None, (
            f"指标不可用或已过期/stale（metrics_status={summary.get('metrics_status')!r}）："
            f"{summary.get('metrics_reason')}"
        )
    reason = summary.get("metrics_reason")
    if isinstance(reason, str) and reason.strip():
        return None, f"指标不可用或已过期：{reason}"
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
    quality = _quality_stop(summary)
    if quality is not None:
        return value, quality
    return value, None


def _session_result(result: Any, context: str) -> tuple[str | None, str | None]:
    """返回 (run_id, 停止原因)；安全收尾未确认直接抛 CleanupUnconfirmed。"""
    if not isinstance(result, Mapping):
        raise CleanupUnconfirmed(f"缺少采集结果，安全收尾未确认；{context}")
    if result.get("status") != "closed":
        return None, f"会话未确认结束（status={result.get('status')!r}），不进入分析"
    if result.get("error"):
        return None, f"会话报告错误（{result.get('error')}），不进入分析"
    raw_run_id = result.get("run_id")
    try:
        run_id = _require_path_segment(raw_run_id, "运行 ID")
    except LabClientError:
        return None, f"run_id 不合法（{raw_run_id!r}），不进入分析"
    shutdown = result.get("safety_shutdown")
    if not isinstance(shutdown, Mapping) or shutdown.get("completed") is not True:
        run_label = raw_run_id if isinstance(raw_run_id, str) and raw_run_id else repr(raw_run_id)
        raise CleanupUnconfirmed(
            f"采集任务已完成但安全收尾未确认（safety_shutdown={shutdown!r}，"
            f"run_id={run_label}）；{context}"
        )
    return run_id, None


@dataclass
class _Search:
    """只读建议和实测循环共享的候选区间与停止规则。"""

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


def _wait_for_task(client, job_id, *, analysis, timeout, cleanup_timeout):
    label = "分析" if analysis else "采集"
    guard = {}
    task = client._guarded(
        lambda: client.wait_job_summary(job_id, timeout=timeout, compact=analysis),
        job_id, cleanup_timeout, guard,
    )
    if not isinstance(task, Mapping) or not isinstance(task.get("status"), str):
        raise LabClientError(f"{label}等待响应无法确认")
    status = task["status"]
    if guard.get("interrupted"):
        return None, f"{label}等待中断（{guard['interrupted']}），已请求取消并等待收尾：status={status}"
    if status != "completed" or task.get("error"):
        return None, f"{label}任务未完成（status={status}）"
    return task.get("result"), None


def _existing_jobs(client, entry):
    matches = []
    for kind, field_name in (("session", "job_id"), ("analysis", "analysis_job_id")):
        key = entry[f"{kind}_request_id"]
        records = client.find_jobs(request_id=key, limit=1)
        if not isinstance(records, list):
            raise LabClientError(f"find_jobs({key}) 响应必须为数组")
        if records:
            record = records[0]
            entry[field_name] = record["id"]
            matches.append(f"{kind}_request_id={key} 已有 {field_name}={record['id']} status={record.get('status')}")
    if matches:
        return "发现已有任务记录（同键回放），停止并保留原任务。" + "；".join(matches)
    return None


def _receipt_id(receipt, label):
    job_id = receipt.get("job_id") if isinstance(receipt, Mapping) else None
    if not isinstance(job_id, str) or not job_id:
        raise LabClientError(f"{label}提交响应无法确认且不重发")
    return job_id


def iterate(
    client: Any,
    experiment_id: str,
    *,
    allowed_experiments: Sequence[str],
    bounds: Sequence[ParamBound | str],
    overrides: Mapping[str, Any],
    steps: Sequence[str],
    analysis_steps: Sequence[str],
    request_id: str,
    parameter: str,
    candidates: Sequence[int | float],
    metric: str,
    unit: str,
    target_min: int | float,
    target_max: int | float,
    direction: str,
    max_rounds: int,
    timeout: float = 3600.0,
    cleanup_timeout: float = 600.0,
) -> dict[str, Any]:
    """在明确授权的离散数值候选上做一轮有界二分搜索，异常停止且不接管旧任务。"""
    experiment_id = _require_path_segment(experiment_id, "实验 ID")
    if isinstance(allowed_experiments, (str, bytes)) or not isinstance(
        allowed_experiments, Sequence
    ) or not allowed_experiments:
        raise LabClientError("allowed_experiments 必须是非空实验授权列表")
    if any(not isinstance(item, str) or not item.strip() for item in allowed_experiments):
        raise LabClientError("allowed_experiments 只能包含非空字符串")
    if experiment_id not in allowed_experiments:
        raise LabClientError(f"实验 {experiment_id} 不在 allowed_experiments 授权清单内")
    timeout = _positive_finite(timeout, "timeout")
    cleanup_timeout = _positive_finite(cleanup_timeout, "cleanup_timeout")
    search = _search(experiment_id, parameter, candidates, metric, unit, target_min, target_max,
                     direction, max_rounds, request_id)
    raw_candidates = search.candidates
    normalized_bounds, normalized_overrides = _bounds(
        bounds, parameter, overrides, raw_candidates
    )
    normalized_steps = _steps(steps, "steps")
    normalized_analysis_steps = _steps(analysis_steps, "analysis_steps")

    base_context = _context(request_id)
    _schema(client, experiment_id, parameter, raw_candidates, base_context)

    rounds: list[dict[str, Any]] = []
    stop_status: str | None = None
    stop_reason: str | None = None

    while stop_status is None:
        round_no = len(rounds) + 1
        candidate = search.candidate
        session_key, analysis_key = _round_keys(request_id, round_no)
        entry: dict[str, Any] = {
            "round": round_no,
            "parameter": candidate,
            "job_id": None,
            "run_id": None,
            "analysis_job_id": None,
            "value": None,
            "unit": unit,
            "session_request_id": session_key,
            "analysis_request_id": analysis_key,
            "stop_reason": None,
        }

        rounds.append(entry)
        try:
            reason = _existing_jobs(client, entry)
            if not reason:
                submission = client.submit(
                    experiment_id, allowed_experiments=list(allowed_experiments),
                    bounds=normalized_bounds, overrides={**normalized_overrides, parameter: candidate},
                    steps=normalized_steps, dry_run=False, request_id=session_key,
                )
                entry["job_id"] = _receipt_id(submission, "采集")
                result, reason = _wait_for_task(
                    client, entry["job_id"], analysis=False, timeout=timeout, cleanup_timeout=cleanup_timeout,
                )
                if not reason:
                    entry["run_id"], reason = _session_result(result, _context(request_id, entry))
            if not reason:
                run_id = entry["run_id"]
                state = client.analysis_state(experiment_id, run_id)
                revision = state.get("revision") if isinstance(state, Mapping) else None
                if type(revision) is not int or revision < 0:
                    raise LabClientError(f"分析状态 revision 无效（{revision!r}）")
                submission = client.analyze(
                    experiment_id, run_id, revision=revision,
                    steps=normalized_analysis_steps, request_id=analysis_key,
                )
                entry["analysis_job_id"] = _receipt_id(submission, "分析")
                _, reason = _wait_for_task(
                    client, entry["analysis_job_id"], analysis=True,
                    timeout=timeout, cleanup_timeout=cleanup_timeout,
                )
            if reason:
                stop_status, stop_reason = "stopped", reason
            else:
                summary = client.results(experiment_id, entry["run_id"], metrics=[metric], parameters=[parameter])
                entry["value"], stop_status, stop_reason = search.observe(summary)
            entry["stop_reason"] = stop_reason
        except _CLIENT_ERRORS as exc:
            _raise_with_context(exc, _context(request_id, entry))

    return {
        "experiment_id": experiment_id,
        "parameter": parameter,
        "metric": metric,
        "unit": unit,
        "direction": direction,
        "target_min": target_min,
        "target_max": target_max,
        "request_id": request_id,
        "max_rounds": max_rounds,
        "status": stop_status,
        "stop_reason": stop_reason,
        "rounds": rounds,
    }
