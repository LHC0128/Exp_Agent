"""代理经运行目录 GUI 后端接口做实验的命令行客户端。

只连接本机运行目录 GUI（``http://127.0.0.1:8000``），全程复用 GUI 的硬件队列/锁、
安全限值、温控时序、取消检查点与安全收尾；本工具不直接连接仪器，也不提供修改
安全限值、接线、映射、设备库或默认参数的能力。

用法（在开发目录运行）::

    python -m tools.lab_client status
    python -m tools.lab_client show <实验ID> [--full]
    python -m tools.lab_client doc <实验ID> [--section 标题]...
    python -m tools.lab_client topology [--experiment <实验ID>] [--full]
    python -m tools.lab_client list [--all] [--query TEXT]
    python -m tools.lab_client job <任务ID> [--compact]
    python -m tools.lab_client jobs [--request-id ID] [--experiment-id ID] [--status ...] [--limit N]
    python -m tools.lab_client wait <任务ID> [--timeout 秒] [--compact]
    python -m tools.lab_client results <实验ID> [运行ID] [--limit N] [--offset N] [--full] [--text]
        [--table 表名 [--columns a,b]]
    python -m tools.lab_client compare <实验ID> <运行ID> [<运行ID> ...] [--budget N]
    python -m tools.lab_client compose <源实验ID> <运行ID> <目标实验ID> [--metric 目标字段=源指标路径]... [--parameter 目标字段=源历史参数名]...
    python -m tools.lab_client analysis <实验ID> <运行ID> [--full | --table 表名 [--columns a,b] [--limit N] [--offset M]]
    python -m tools.lab_client analyze <实验ID> <运行ID> --revision N --steps B01,B02 [--param 名=值] [--request-id ID]
    python -m tools.lab_client run <实验ID> --allow <实验ID> \\
        --allow-param rf_amplitude=0.1:0.5 --param rf_amplitude=0.2 [--steps a,b] [--dry-run] [--full]
    python -m tools.lab_client submit <实验ID> --allow <实验ID> --steps a,b \\
        [--allow-param ...] [--param ...] [--dry-run] [--request-id ID]
    python -m tools.lab_client script-run scripts/<类型>/<脚本>.py \\
        --allow-script scripts/<类型>/<脚本>.py [--dry-run] -- --vpp 0.2
    python -m tools.lab_client cancel <任务ID>
    python -m tools.lab_client device-read <设备ID>

退出码：0 实验完成/命令成功；1 实验以失败或取消结束；2 开始前被拒绝或接口报错；
3 已请求取消但未在时限内确认安全收尾，需人工到 GUI 核查。
"""
from __future__ import annotations

import argparse
import json
import math
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable
from urllib.parse import quote, urlencode

import httpx

if __package__:
    from . import lab_composition, lab_metrics, lab_result_summary
else:
    import lab_composition
    import lab_metrics
    import lab_result_summary

BASE_URL = "http://127.0.0.1:8000"
RUN_ROOT = Path(r"D:\Code\exp_agent_run")
TERMINAL_STATUSES = frozenset({"completed", "failed", "cancelled"})
PROGRESS_LOG_STEP = 10  # 同一阶段内进度每跨 10 个百分点记一行，状态或阶段变化另记
FAILED_STEP_STATUSES = frozenset({"failed", "quality_failed", "cancelled"})
ACTIVE_STATUSES = frozenset({"queued", "running"})
JOB_STATUSES = ("queued", "running", "completed", "failed", "cancelled")
# 读分析状态要逐字节核对原始数据指纹：GUI 进程内首次读取大运行在系统文件缓存冷时实测
# 103 s（1216_162300，7780 个文件、2.4 GB）到约 230 s（1215_203941），之后约 1–10 s。
# analysis 与带 readout 的紧凑摘要都按此放宽读超时，留一倍余量。
ANALYSIS_TIMEOUT_S = 600.0

_agent_views = lab_metrics._agent_views
EXIT_OK = _agent_views.EXIT_OK
EXIT_RUN_FAILED = _agent_views.EXIT_RUN_FAILED
EXIT_REFUSED = _agent_views.EXIT_REFUSED
EXIT_CLEANUP_UNCONFIRMED = _agent_views.EXIT_CLEANUP_UNCONFIRMED
LabClientError = _agent_views.LabClientError
CleanupUnconfirmed = _agent_views.CleanupUnconfirmed
WaitTimeout = _agent_views.WaitTimeout


class LabApiError(LabClientError):
    def __init__(
        self,
        method: str,
        path: str,
        status: int,
        detail: Any,
        *,
        error_code: str | None = None,
        hint: str | None = None,
    ):
        suffix = f"（X-Error-Code: {error_code}）" if error_code else ""
        tail = f"；{hint}" if hint else ""
        super().__init__(f"{method} {path} 返回 {status}：{detail}{suffix}{tail}")
        self.method = method
        self.path = path
        self.status = status
        self.detail = detail
        self.error_code = error_code
        self.hint = hint


# ---------------------------------------------------------------- 授权与参数


def parse_value(text: str) -> Any:
    """命令行参数值按 JSON 解析（数字、布尔、列表），解析失败按字符串。"""
    try:
        return json.loads(text)
    except ValueError:
        return text


def _split_assignment(text: str, option: str) -> tuple[str, str]:
    name, sep, value = text.partition("=")
    if not sep or not name.strip():
        raise LabClientError(f"{option} 需要 名称=值 形式：{text!r}")
    return name.strip(), value


def _parse_named_values(items: list[str], option: str) -> dict[str, Any]:
    pairs = dict(_split_assignment(item, option) for item in items)
    return {name: parse_value(value) for name, value in pairs.items()}


def _parse_steps(text: str | None) -> list[str] | None:
    return [step.strip() for step in text.split(",") if step.strip()] if text else None


@dataclass(frozen=True)
class ParamBound:
    """用户当次授权的参数范围：数值区间或候选值。"""

    name: str
    minimum: float | None = None
    maximum: float | None = None
    choices: tuple[Any, ...] | None = None

    @classmethod
    def parse(cls, text: str) -> "ParamBound":
        name, spec = _split_assignment(text, "--allow-param")
        if "|" in spec:
            return cls(name, choices=tuple(parse_value(item) for item in spec.split("|")))
        if ":" in spec:
            low, _, high = spec.partition(":")
            try:
                minimum = float(low) if low.strip() else None
                maximum = float(high) if high.strip() else None
            except ValueError as exc:
                raise LabClientError(f"--allow-param 区间需为数值：{text!r}") from exc
            if minimum is not None and maximum is not None and minimum > maximum:
                raise LabClientError(f"--allow-param 下限大于上限：{text!r}")
            return cls(name, minimum=minimum, maximum=maximum)
        return cls(name, choices=(parse_value(spec),))

    def describe(self) -> str:
        if self.choices is not None:
            return "|".join(json.dumps(item, ensure_ascii=False) for item in self.choices)
        low = "" if self.minimum is None else f"{self.minimum:g}"
        high = "" if self.maximum is None else f"{self.maximum:g}"
        return f"{low}:{high}"

    def check(self, value: Any) -> None:
        if self.choices is not None:
            if value not in self.choices:
                raise LabClientError(f"参数 {self.name}={value!r} 不在授权候选 {self.describe()} 内")
            return
        items = value if isinstance(value, list) else [value]
        for item in items:
            if isinstance(item, bool) or not isinstance(item, (int, float)):
                raise LabClientError(f"参数 {self.name} 授权为数值区间，收到 {value!r}")
            if (self.minimum is not None and item < self.minimum) or (
                self.maximum is not None and item > self.maximum
            ):
                raise LabClientError(f"参数 {self.name}={value!r} 超出授权区间 {self.describe()}")


def resolve_parameters(
    fields: list[dict[str, Any]],
    overrides: dict[str, Any],
    bounds: dict[str, ParamBound],
) -> dict[str, Any]:
    """以 GUI 当前默认值为底，只允许在授权范围内覆盖 schema 字段。"""
    names = {field["name"] for field in fields}
    unknown = sorted((bounds.keys() | overrides.keys()) - names)
    if unknown:
        raise LabClientError("不是该实验 schema 内的参数：" + "、".join(unknown))
    unauthorized = sorted(overrides.keys() - bounds.keys())
    if unauthorized:
        raise LabClientError("参数未经 --allow-param 授权：" + "、".join(unauthorized))
    for name, value in overrides.items():
        bounds[name].check(value)
    values: dict[str, Any] = {field["name"]: field.get("default") for field in fields}
    values.update(overrides)
    return values


# ---------------------------------------------------------------- 客户端


def _stderr(message: str) -> None:
    print(message, file=sys.stderr, flush=True)


_result_run_dir = _agent_views._result_run_dir


def run_exit_code(report: dict[str, Any]) -> int:
    """CLI 与 MCP 共用实验终态、会话错误和步骤结果的判定。"""
    ok = (
        report.get("status") in ("completed", "dry_run")
        and not report.get("session_error")
        and not report.get("interrupted")
        and not any(
            step.get("status") in FAILED_STEP_STATUSES
            for step in (report.get("step_states") or {}).values()
        )
    )
    return EXIT_OK if ok else EXIT_RUN_FAILED


def _require_path_segment(value: Any, label: str) -> str:
    """校验单个 URL 路径段，拒绝空值、路径分隔符与查询/片段分隔符。"""
    if (
        not isinstance(value, str)
        or not value
        or value in {".", ".."}
        or value.endswith((".", " "))
        or any(ch in value for ch in "/\\:?#")
        or any(ord(ch) < 32 or ord(ch) == 127 for ch in value)
    ):
        raise LabClientError(f"{label} 必须是单个非空路径段：{value!r}")
    return value


def _validate_request_id(value: Any) -> str | None:
    """校验可选 request_id：仅传入时要求 1-128 个可见 ASCII（不含空白）。"""
    if value is None:
        return None
    if (
        not isinstance(value, str)
        or not 1 <= len(value) <= 128
        or any(not 0x21 <= ord(char) <= 0x7E for char in value)
    ):
        raise LabClientError("request_id 必须为 1-128 个可见 ASCII 字符（不含空白）")
    return value


def _request_id_hint(request_id: str) -> str:
    return (
        f"request_id={request_id}；请先查回（jobs --request-id {request_id} / "
        "GET /api/jobs?request_id=... 或 GUI）；旧服务可能不支持 request_id，"
        "不自动重试或自动回退，确认前勿直接重跑"
    )


def _normalize_job_statuses(value: Any) -> str | None:
    if value is None:
        return None
    if isinstance(value, str):
        values = [item.strip() for item in value.split(",")]
    elif isinstance(value, (list, tuple)):
        if any(not isinstance(item, str) for item in value):
            raise LabClientError("status 必须为 queued、running、completed、failed、cancelled 的逗号分隔值")
        values = [item.strip() for item in value]
    else:
        raise LabClientError("status 必须为 queued、running、completed、failed、cancelled 的逗号分隔值")
    if not values or any(not item or item not in JOB_STATUSES for item in values):
        raise LabClientError("status 必须为 queued、running、completed、failed、cancelled 的逗号分隔值")
    return ",".join(values)


def _normalize_selections(
    metrics: Any = None, parameters: Any = None
) -> tuple[list[str] | None, list[str] | None]:
    """校验可选的指标点路径/历史参数名列表；非法输入在发 HTTP 前拒绝。"""
    try:
        return lab_metrics.validate_metric_paths(metrics), lab_metrics.validate_parameter_names(
            parameters
        )
    except ValueError as exc:
        raise LabClientError(str(exc)) from exc


def _table_query(
    table: Any, columns: Any, limit: Any, offset: Any
) -> dict[str, Any]:
    """取表参数在发 HTTP 前按共享契约校验；limit/offset 缺省为 50/0。"""
    query = {
        "table": table,
        "columns": list(columns) if isinstance(columns, tuple) else columns,
        "limit": _agent_views.TABLE_LIMIT_DEFAULT if limit is None else limit,
        "offset": 0 if offset is None else offset,
    }
    try:
        _agent_views.validate_table_query(query["table"], query["columns"], query["limit"], query["offset"])
    except ValueError as exc:
        raise LabClientError(str(exc)) from exc
    return query


def _project_analysis_payload(
    experiment_id: str, run_id: str, path: str, payload: Any
) -> tuple[dict[str, Any], dict[str, Any]]:
    """复用共享校验，返回精简投影与已校验的原始 summary。"""
    try:
        return _agent_views.project_analysis_payload(experiment_id, run_id, payload)
    except ValueError as exc:
        text = str(exc)
        if "不一致" in text:
            raise LabClientError(f"GET {path} 返回的 {text}") from exc
        raise LabClientError(f"GET {path} 返回格式不符合预期：{text}") from exc


class LabClient:
    """GUI 接口的薄封装；http 为 httpx.Client 兼容对象（测试注入 TestClient）。"""

    def __init__(
        self,
        http: Any,
        *,
        poll_s: float = 2.0,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
        log: Callable[[str], None] = _stderr,
        run_root: Path = RUN_ROOT,
    ):
        self.http, self.poll_s, self.clock, self.sleep, self.log = http, poll_s, clock, sleep, log
        self.run_root = run_root
        self._agent_capabilities: tuple[str, ...] | None = None

    # -- HTTP

    def _request(self, method: str, path: str, body: Any = None, *, timeout: float | None = None) -> Any:
        payload, _ = self._request_with_headers(method, path, body, timeout=timeout)
        return payload

    def _request_with_headers(
        self, method: str, path: str, body: Any = None, *, timeout: float | None = None
    ) -> tuple[Any, Any]:
        # 只在需要时传 timeout，其余请求沿用客户端默认，兼容只接受 json 的替身。
        extra = {} if timeout is None else {"timeout": timeout}
        response = self.http.request(method, path, json=body, **extra)
        headers = getattr(response, "headers", None)
        if response.status_code >= 400:
            try:
                payload = response.json()
            except ValueError:
                detail = response.text
            else:
                detail = payload.get("detail", response.text) if isinstance(payload, dict) else response.text
            error_code = None
            if headers is not None:
                error_code = headers.get("X-Error-Code") or headers.get("x-error-code")
            raise LabApiError(method, path, response.status_code, detail, error_code=error_code)
        if not response.content:
            return None, headers
        try:
            return response.json(), headers
        except ValueError as exc:
            raise LabClientError(f"{method} {path} 返回非 JSON 响应") from exc

    def get(self, path: str, *, timeout: float | None = None) -> Any:
        return self._request("GET", path, timeout=timeout)

    def post(self, path: str, body: Any = None) -> Any:
        return self._request("POST", path, body if body is not None else {})

    def _negotiate_agent_api(self, *required: str) -> None:
        """首次请求紧凑视图前确认后端接入层版本；``required`` 为本次另需的能力。

        能力列表只取一次并缓存；旧版 GUI 或缺少所需能力时明确拒绝，不静默回退。
        """
        if self._agent_capabilities is None:
            health = self.get("/api/health")
            try:
                self._agent_capabilities = _agent_views.validate_agent_health(health)
            except ValueError as exc:
                raise LabClientError(str(exc)) from exc
        try:
            _agent_views.require_capabilities(self._agent_capabilities, required)
        except ValueError as exc:
            raise LabClientError(str(exc)) from exc

    # -- 只读查询

    def status(self) -> dict[str, Any]:
        return {"health": self.get("/api/health"), "jobs": self.get("/api/jobs")}

    def ensure_idle(self) -> dict[str, Any]:
        """确认连的是运行目录 GUI，且硬件空闲、无排队或未结束任务。"""
        state = self.status()
        health = state["health"]
        if health.get("runtime_mode") != "lab":
            raise LabClientError(f"8000 端口不是运行目录 GUI（runtime_mode={health.get('runtime_mode')!r}）")
        if health.get("hardware_busy"):
            raise LabClientError("GUI 硬件正忙，不开始")
        if health.get("queued_hardware_jobs"):
            raise LabClientError(f"GUI 有 {health['queued_hardware_jobs']} 个排队的硬件任务，不开始")
        active = [job for job in state["jobs"] if job.get("status") in ACTIVE_STATUSES]
        if active:
            listed = "、".join(f"{job['id']}({job.get('kind')})" for job in active)
            raise LabClientError(f"GUI 有未结束的任务：{listed}，不开始")
        return state

    def workflow(self, experiment_id: str) -> dict[str, Any] | None:
        """分步会话实验返回流程定义；一次性运行实验返回 None。"""
        experiment_id = _require_path_segment(experiment_id, "实验 ID")
        try:
            return self.get(f"/api/experiments/{experiment_id}/workflow")
        except LabApiError as exc:
            if exc.status == 404:
                return None
            raise

    def show(self, experiment_id: str, *, full: bool = False) -> dict[str, Any]:
        experiment_id = _require_path_segment(experiment_id, "实验 ID")
        if not isinstance(full, bool):
            raise LabClientError(f"full 必须是布尔值：{full!r}")
        self._negotiate_agent_api()
        params: list[tuple[str, str]] = [("view", "compact")]
        if full:
            params.append(("full", "true"))
        path = f"/api/experiments/{experiment_id}?{urlencode(params)}"
        payload = self.get(path)
        try:
            return _agent_views.validate_show_projection(
                payload, experiment_id=experiment_id, full=full
            )
        except ValueError as exc:
            text = str(exc)
            if "不一致" in text:
                raise LabClientError(f"GET {path} 返回的 {text}") from exc
            raise LabClientError(f"GET {path} 返回格式不符合预期：{text}") from exc

    def doc(self, experiment_id: str, *, sections: list[str] | None = None) -> dict[str, Any]:
        """实验说明文档：不给 sections 返回章节大纲（标题与字节数），给了只返回匹配章节的正文。"""
        experiment_id = _require_path_segment(experiment_id, "实验 ID")
        if sections is not None and (
            not isinstance(sections, list) or any(not isinstance(name, str) or not name.strip() for name in sections)
        ):
            raise LabClientError("section 须为非空字符串列表")
        query = f"?{urlencode([('section', name) for name in sections])}" if sections else ""
        path = f"/api/experiments/{quote(experiment_id, safe='')}/doc{query}"
        payload = self.get(path)
        if not isinstance(payload, dict) or payload.get("experiment_id") != experiment_id \
                or not isinstance(payload.get("sections"), list):
            raise LabClientError(f"GET {path} 返回格式不符合预期")
        return payload

    def topology(self, *, experiment_id: str | None = None, full: bool = False) -> dict[str, Any]:
        """装置拓扑：每个物理量由哪台仪器哪个端口驱动、接到哪个线圈与回路、接线核对状态，以及各实验能否运行。

        默认紧凑投影（见 :func:`project_topology`）；``experiment_id`` 只留该实验与它用到的物理量；
        ``full`` 返回接口原样。只读映射与接线文件，不占硬件锁。
        """
        if experiment_id is not None:
            experiment_id = _require_path_segment(experiment_id, "实验 ID")
        if not isinstance(full, bool):
            raise LabClientError(f"full 必须是布尔值：{full!r}")
        path = "/api/setup-topology"
        payload = self.get(path)
        if not isinstance(payload, dict) or not isinstance(payload.get("quantities"), list) \
                or not isinstance(payload.get("experiments"), list) \
                or any(not isinstance(item, dict) or not isinstance(item.get("key"), str)
                       or not isinstance(item.get("wiring"), dict) for item in payload["quantities"]) \
                or any(not isinstance(item, dict) or not isinstance(item.get("id"), str)
                       or not isinstance(item.get("runnable"), bool) for item in payload["experiments"]):
            raise LabClientError(f"GET {path} 返回格式不符合预期")
        if full and experiment_id is None:
            return payload
        try:
            return project_topology(payload, experiment_id=experiment_id, full=full)
        except KeyError as exc:
            raise LabClientError(str(exc.args[0])) from exc

    def _catalog(self, endpoint: str, limit: int, offset: int, **filters: str | None) -> dict[str, Any]:
        if type(limit) is not int or not 1 <= limit <= 50 or type(offset) is not int or offset < 0:
            raise LabClientError("limit 应为 1 到 50 的整数，offset 应为非负整数")
        params = {k: v for k, v in filters.items() if v is not None}
        if any(not isinstance(v, str) or not v.strip() for v in params.values()):
            raise LabClientError("检索条件须为非空字符串")
        overview = endpoint == "capabilities" and not params
        payload = self.get(f"/api/{endpoint}?" + urlencode(dict(params, limit=limit, offset=offset)))
        key = "categories" if overview else "items"
        rows = payload.get(key) if isinstance(payload, dict) else None
        if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
            raise LabClientError(f"{endpoint} 返回的 {key} 无效")
        if not overview and (type(payload.get("total")) is not int or payload["total"] < len(rows)
                             or len(rows) > limit or payload.get("limit") != limit or payload.get("offset") != offset):
            raise LabClientError(f"{endpoint} 分页无效")
        return payload

    def capabilities(
        self, *, category: str | None = None, query: str | None = None, limit: int = 10, offset: int = 0,
    ) -> dict[str, Any]:
        """无筛选时只返回能力概览。"""
        return self._catalog("capabilities", limit, offset, category=category, query=query)

    def knowledge(
        self, *, query: str | None = None, experiment_id: str | None = None, topic: str | None = None,
        category: str | None = None, detail: bool = False, with_card: bool = False,
        limit: int = 10, offset: int = 0,
    ) -> dict[str, Any]:
        """查询研究方法，按需返回选中段落与来源。历史值的装置归属需另行核对。

        指定 topic 时默认不附事实卡 ``current``，with_card=True 才附。
        """
        if not isinstance(detail, bool) or not isinstance(with_card, bool):
            raise LabClientError("detail、with_card 须为布尔值")
        return self._catalog("knowledge", limit, offset, query=query, experiment_id=experiment_id,
                             topic=topic, category=category, detail="true" if detail else None,
                             with_card="true" if with_card else None)

    def list_experiments(self, include_archived: bool = False, query: str | None = None) -> dict[str, Any]:
        """列出实验目录；query 在 id/title/description 上做不区分大小写子串筛选。"""
        if not isinstance(include_archived, bool):
            raise LabClientError(f"include_archived 必须是布尔值：{include_archived!r}")
        if query is not None and not isinstance(query, str):
            raise LabClientError(f"query 必须是字符串：{query!r}")
        self._negotiate_agent_api()
        params: list[tuple[str, str]] = [("view", "compact")]
        if include_archived:
            params.append(("include_archived", "true"))
        if query:
            params.append(("query", query))
        path = f"/api/experiments?{urlencode(params)}"
        payload = self.get(path)
        try:
            if not isinstance(payload, dict):
                raise ValueError("需要对象")
            raw_items = payload.get("experiments")
            if not isinstance(raw_items, list):
                raise ValueError("experiments 必须是数组")
            total = payload.get("total")
            if type(total) is not int or total < 0 or total != len(raw_items):
                raise ValueError("total 必须与 experiments 长度一致")
            experiments = _agent_views.project_experiment_catalog(
                raw_items, include_archived=True
            )
        except ValueError as exc:
            raise LabClientError(f"GET {path} 返回格式不符合预期：{exc}") from exc
        return {"experiments": experiments, "total": total}

    def find_jobs(
        self,
        *,
        request_id: str | None = None,
        experiment_id: str | None = None,
        status: str | list[str] | None = None,
        kind: str | None = None,
        setup_id: str | None = None,
        limit: int = 20,
        offset: int = 0,
    ) -> list[dict[str, Any]]:
        """只读按条件查询任务摘要；默认 limit=20，旧服务缺 X-Lab-Job-Query 头时拒绝采用。"""
        request_id = _validate_request_id(request_id)
        for name, value in (
            ("experiment_id", experiment_id),
            ("kind", kind),
            ("setup_id", setup_id),
        ):
            if value is not None and not isinstance(value, str):
                raise LabClientError(f"{name} 必须是字符串")
        normalized_status = _normalize_job_statuses(status)
        if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 500:
            raise LabClientError(f"limit 必须是 1 到 500 的整数：{limit!r}")
        if isinstance(offset, bool) or not isinstance(offset, int) or offset < 0:
            raise LabClientError(f"offset 必须是非负整数：{offset!r}")
        params: dict[str, Any] = {}
        if request_id is not None:
            params["request_id"] = request_id
        if experiment_id is not None:
            params["experiment_id"] = experiment_id
        if normalized_status is not None:
            params["status"] = normalized_status
        if kind is not None:
            params["kind"] = kind
        if setup_id is not None:
            params["setup_id"] = setup_id
        params["limit"] = limit
        params["offset"] = offset
        path = f"/api/jobs?{urlencode(params)}"
        payload, headers = self._request_with_headers("GET", path)
        header = None
        if headers is not None:
            header = headers.get("X-Lab-Job-Query") or headers.get("x-lab-job-query")
        if header != "1":
            raise LabClientError(
                "旧服务不支持任务筛选查询（缺少 X-Lab-Job-Query: 1 响应头）；"
                "未采用返回结果，请升级 GUI 或改用旧 status/job 查询"
            )
        if not isinstance(payload, list):
            raise LabClientError(f"GET {path} 返回格式不符合预期：需要数组")
        jobs: list[dict[str, Any]] = []
        for index, item in enumerate(payload, start=1):
            if not isinstance(item, dict):
                raise LabClientError(f"GET {path} 第 {index} 项返回格式不符合预期：需要对象")
            if not isinstance(item.get("id"), str) or not item["id"]:
                raise LabClientError(f"GET {path} 第 {index} 项返回格式不符合预期：缺少 id")
            if not isinstance(item.get("status"), str):
                raise LabClientError(f"GET {path} 第 {index} 项返回格式不符合预期：缺少字符串 status")
            jobs.append(dict(item))
        if request_id is not None and len(jobs) > 1:
            raise LabClientError(
                f"按 request_id 查询最多返回 1 条任务，实际返回 {len(jobs)} 条"
            )
        return jobs

    def job_summary(self, job_id: str, *, compact: bool = False) -> dict[str, Any]:
        """查询单个任务状态与结果摘要，省略 events；compact=True 时不返回 result/run_dir。"""
        job_id = _require_path_segment(job_id, "任务 ID")
        if not isinstance(compact, bool):
            raise LabClientError(f"compact 必须是布尔值：{compact!r}")
        self._negotiate_agent_api()
        params: list[tuple[str, str]] = [("view", "compact")]
        if compact:
            params.append(("compact", "true"))
        path = f"/api/jobs/{quote(job_id, safe='')}?{urlencode(params)}"
        payload = self.get(path)
        try:
            return _agent_views.validate_job_summary_projection(
                payload, job_id=job_id, compact=compact
            )
        except ValueError as exc:
            text = str(exc)
            if "不一致" in text:
                raise LabClientError(f"GET {path} 返回的{text}") from exc
            raise LabClientError(f"GET {path} 返回格式不符合预期：{text}") from exc

    def results(
        self,
        experiment_id: str,
        run_id: str | None = None,
        *,
        limit: int | None = None,
        offset: int | None = None,
        full: bool = False,
        metrics: list[str] | None = None,
        parameters: list[str] | None = None,
        table: str | None = None,
        columns: list[str] | None = None,
    ) -> dict[str, Any]:
        """查询实验历史运行列表或单个运行结果摘要；只读，不启动分析。

        默认请求后端 view=compact，由服务端完成摘要/指标/参数投影，实验声明了 readout 时
        响应带头条物理量；full=True 读取原始摘要且与 metrics/parameters/table 互斥。
        table 另发一次 analysis 紧凑视图取记录表（limit/offset 用于该表分页），放在 ``table`` 键。
        不带 run_id 时 parameters 给列表里每个运行附这些历史参数的取值（与摘要同源）。
        带 table 或 parameters 时 readout 用精简形（``_agent_views.brief_readout``）。
        """
        experiment_id = _require_path_segment(experiment_id, "实验 ID")
        base = f"/api/experiments/{quote(experiment_id, safe='')}/runs"
        if not isinstance(full, bool):
            raise LabClientError(f"full 必须是布尔值：{full!r}")
        metric_paths, parameter_names = _normalize_selections(metrics, parameters)
        if full and (metric_paths is not None or parameter_names is not None):
            raise LabClientError("--full 与 --metric/--parameter 互斥，不能同时请求")
        if run_id is not None:
            run_id = _require_path_segment(run_id, "运行 ID")
            if table is None:
                if columns is not None:
                    raise LabClientError("--columns 需要同时指定 --table")
                if limit is not None or offset is not None:
                    raise LabClientError("指定 RUN 时不能同时使用 --limit/--offset（取表分页需 --table）")
            elif full:
                raise LabClientError("--full 与 --table 互斥，不能同时请求")
            table_query = (
                None if table is None else _table_query(table, columns, limit, offset)
            )
            self._negotiate_agent_api()
            if full:
                path = f"{base}/{quote(run_id, safe='')}/summary"
                payload = self.get(path)
                if not isinstance(payload, dict):
                    raise LabClientError(f"GET {path} 返回格式不符合预期：需要对象")
                try:
                    lab_result_summary.validate_run_identity(experiment_id, run_id, payload)
                except ValueError as exc:
                    raise LabClientError(f"结果摘要生成失败：{exc}") from exc
                return payload
            params: list[tuple[str, str]] = [("view", "compact")]
            if metric_paths is not None:
                params.extend(("metrics", path) for path in metric_paths)
            if parameter_names is not None:
                params.extend(("parameters", name) for name in parameter_names)
            path = f"{base}/{quote(run_id, safe='')}/summary?{urlencode(params)}"
            payload = self.get(path, timeout=ANALYSIS_TIMEOUT_S)
            try:
                report = _agent_views.validate_run_summary_projection(
                    payload,
                    experiment_id=experiment_id,
                    run_id=run_id,
                    metrics_requested=metric_paths is not None,
                    parameters_requested=parameter_names is not None,
                )
            except ValueError as exc:
                text = str(exc)
                if "不一致" in text:
                    raise LabClientError(f"结果摘要生成失败：{text}") from exc
                raise LabClientError(f"GET {path} 返回格式不符合预期：{text}") from exc
            if table_query is not None:
                report["table"] = self.analysis_state(experiment_id, run_id, **table_query)["table"]
            if "readout" in report and (table_query is not None or parameter_names is not None):
                report["readout"] = _agent_views.brief_readout(report["readout"])
            return report
        if metric_paths is not None:
            raise LabClientError("--metric 只能与 RUN 一起使用；跨运行看参数取值用 --parameter")
        if table is not None or columns is not None:
            raise LabClientError("--table/--columns 只能与 RUN 一起使用")
        if full:
            raise LabClientError("--full 只能与 RUN 一起使用")
        if limit is None:
            limit = 20
        if offset is None:
            offset = 0
        if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 500:
            raise LabClientError(f"--limit 必须是 1 到 500 的整数：{limit!r}")
        if isinstance(offset, bool) or not isinstance(offset, int) or offset < 0:
            raise LabClientError(f"--offset 必须是非负整数：{offset!r}")
        self._negotiate_agent_api()
        list_params: list[tuple[str, Any]] = [("view", "compact"), ("limit", limit), ("offset", offset)]
        if parameter_names is not None:
            list_params.extend(("parameters", name) for name in parameter_names)
        path = f"{base}?{urlencode(list_params)}"
        payload = self.get(path)
        try:
            return _agent_views.project_run_list_response(
                payload, experiment_id=experiment_id, limit=limit, offset=offset
            )
        except ValueError as exc:
            raise LabClientError(f"GET {path} 返回格式不符合预期：{exc}") from exc

    def compare(
        self,
        experiment_id: str,
        run_ids: list[str] | tuple[str, ...],
        *,
        budget: int = 10,
        metrics: list[str] | None = None,
        parameters: list[str] | None = None,
    ) -> dict[str, Any]:
        """只读比较同一实验指定运行的精简状态；保序去重，每唯一 RUN 一次 GET 并在发请求前预拒。"""
        experiment_id = _require_path_segment(experiment_id, "实验 ID")
        if not isinstance(run_ids, (list, tuple)) or not run_ids:
            raise LabClientError("compare 需要显式非空运行 ID 列表")
        if isinstance(budget, bool) or not isinstance(budget, int) or budget <= 0:
            raise LabClientError(f"budget 必须是正整数：{budget!r}")
        ordered: list[str] = []
        for run_id in run_ids:
            run_id = _require_path_segment(run_id, "运行 ID")
            if run_id not in ordered:
                ordered.append(run_id)
        metric_paths, parameter_names = _normalize_selections(metrics, parameters)
        needed = len(ordered)
        if needed > budget:
            raise LabClientError(f"比较需要 {needed} 次 GET，超过 budget={budget}")
        runs: list[dict[str, Any]] = []
        for run_id in ordered:
            summary = self.results(
                experiment_id, run_id, metrics=metric_paths, parameters=parameter_names
            )
            runs.append(_agent_views.project_compare_item(summary))
        return {
            "experiment_id": experiment_id,
            "budget": budget,
            "total": len(runs),
            "runs": runs,
        }

    def compose(
        self,
        source_experiment_id: str,
        run_id: str,
        target_experiment_id: str,
        *,
        metrics: dict[str, str] | None = None,
        parameters: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        """只读聚合跨实验源值与 schema 事实；不做策略判断，不授权、不预检、不提交。"""
        source_experiment_id = _require_path_segment(source_experiment_id, "源实验 ID")
        run_id = _require_path_segment(run_id, "运行 ID")
        target_experiment_id = _require_path_segment(target_experiment_id, "目标实验 ID")
        try:
            metrics_norm, parameters_norm = lab_composition.validate_mapping_inputs(
                metrics, parameters
            )
        except ValueError as exc:
            raise LabClientError(str(exc)) from exc
        summary = self.results(
            source_experiment_id, run_id,
            metrics=list(dict.fromkeys(metrics_norm.values())) if metrics_norm else None,
            parameters=list(dict.fromkeys(parameters_norm.values())) if parameters_norm else None,
        )
        source_schema = None
        if parameters_norm:
            source_schema = self.get(f"/api/experiments/{quote(source_experiment_id, safe='')}/schema")
        if source_schema is not None and source_experiment_id == target_experiment_id:
            target_schema = source_schema
        else:
            target_schema = self.get(f"/api/experiments/{quote(target_experiment_id, safe='')}/schema")
        try:
            return lab_composition.build_plan(
                source_experiment_id,
                run_id,
                summary,
                source_schema,
                target_experiment_id,
                target_schema,
                metrics=metrics_norm,
                parameters=parameters_norm,
            )
        except ValueError as exc:
            raise LabClientError(str(exc)) from exc

    def analysis_state(
        self,
        experiment_id: str,
        run_id: str,
        *,
        full: bool = False,
        table: str | None = None,
        columns: list[str] | None = None,
        limit: int | None = None,
        offset: int | None = None,
    ) -> dict[str, Any]:
        """只读查询运行目录的离线分析状态；仅发一个 GET，不触发分析或写文件。

        默认 view=compact：身份、步骤、紧凑 summary（记录列表折成 ``{_table, columns}``）与声明的
        readout；``table`` 取一张记录表（``columns``、``limit`` 默认 50、``offset`` 默认 0）；
        ``full=True`` 返回原始分析状态（大运行可达数 MB，仅排查时用）。
        """
        experiment_id = _require_path_segment(experiment_id, "实验 ID")
        run_id = _require_path_segment(run_id, "运行 ID")
        if not isinstance(full, bool):
            raise LabClientError(f"full 必须是布尔值：{full!r}")
        path = (
            f"/api/experiments/{quote(experiment_id, safe='')}"
            f"/runs/{quote(run_id, safe='')}/analysis"
        )
        if full:
            if any(item is not None for item in (table, columns, limit, offset)):
                raise LabClientError("--full 与 --table/--columns/--limit/--offset 互斥")
            payload = self.get(path, timeout=ANALYSIS_TIMEOUT_S)
            _project_analysis_payload(experiment_id, run_id, path, payload)
            return payload
        params: list[tuple[str, str]] = [("view", "compact")]
        if table is None:
            if any(item is not None for item in (columns, limit, offset)):
                raise LabClientError("--columns/--limit/--offset 需要同时指定 --table")
        else:
            query = _table_query(table, columns, limit, offset)
            params.append(("table", query["table"]))
            params.extend(("columns", name) for name in query["columns"] or ())
            params.extend((("limit", str(query["limit"])), ("offset", str(query["offset"]))))
        self._negotiate_agent_api(_agent_views.READOUT_CAPABILITY)
        path = f"{path}?{urlencode(params)}"
        payload = self.get(path, timeout=ANALYSIS_TIMEOUT_S)
        try:
            return _agent_views.validate_analysis_compact(
                payload, experiment_id=experiment_id, run_id=run_id,
                table_requested=table is not None,
            )
        except ValueError as exc:
            text = str(exc)
            if "不一致" in text:
                raise LabClientError(f"GET {path} 返回的 {text}") from exc
            raise LabClientError(f"GET {path} 返回格式不符合预期：{text}") from exc

    def analyze(
        self,
        experiment_id: str,
        run_id: str,
        *,
        revision: int,
        steps: list[str],
        analysis_parameters: dict[str, Any] | None = None,
        request_id: str | None = None,
    ) -> dict[str, Any]:
        """提交一次离线分析任务并立即返回 job_id；不等待、不检查空闲、不重试不回退。"""
        experiment_id = _require_path_segment(experiment_id, "实验 ID")
        run_id = _require_path_segment(run_id, "运行 ID")
        request_id = _validate_request_id(request_id)
        hint = _request_id_hint(request_id) if request_id is not None else None
        suffix = f"；{hint}" if hint else ""
        if isinstance(revision, bool) or not isinstance(revision, int) or revision < 0:
            raise LabClientError(f"revision 必须是非负整数：{revision!r}")
        if not isinstance(steps, (list, tuple)) or not steps:
            raise LabClientError("分析必须显式指定非空步骤 --steps B01,B02（不会隐式全选）")
        if any(not isinstance(step, str) or not step.strip() for step in steps):
            raise LabClientError("分析步骤必须是非空字符串列表")
        if any(steps.count(step) > 1 for step in steps):
            duplicated = sorted({step for step in steps if steps.count(step) > 1})
            raise LabClientError("分析步骤不能重复：" + "、".join(duplicated))
        if analysis_parameters is None:
            parameters: dict[str, Any] = {}
        elif isinstance(analysis_parameters, dict) and all(
            isinstance(key, str) for key in analysis_parameters
        ):
            parameters = dict(analysis_parameters)
        else:
            raise LabClientError("analysis_parameters 必须是字符串键对象")
        step_ids = list(steps)
        path = (
            f"/api/experiments/{quote(experiment_id, safe='')}"
            f"/runs/{quote(run_id, safe='')}/analysis"
        )
        body: dict[str, Any] = {
            "revision": revision,
            "step_ids": step_ids,
            "analysis_parameters": parameters,
        }
        if request_id is not None:
            body["request_id"] = request_id
        try:
            payload = self.post(path, body)
        except LabApiError as exc:
            if request_id is None:
                raise
            raise LabApiError(
                "POST",
                path,
                exc.status,
                exc.detail,
                error_code=exc.error_code,
                hint=hint,
            ) from exc
        except (LabClientError, OSError, httpx.TransportError) as exc:
            raise LabClientError(
                f"分析提交结果未知（{exc}）：请先查状态（job/analysis）或 GUI 是否已创建分析任务，勿直接重跑{suffix}"
            ) from exc
        except KeyboardInterrupt as exc:
            raise LabClientError(
                f"分析提交结果未知（已中断）：请先查状态（job/analysis）或 GUI 是否已创建分析任务，勿直接重跑{suffix}"
            ) from exc
        if not isinstance(payload, dict):
            raise LabClientError(
                "分析提交结果未知（响应格式不符合预期）：请先查状态（job/analysis）或 GUI 是否已创建分析任务，勿直接重跑"
                f"{suffix}"
            )
        job_id = payload.get("id")
        if not isinstance(job_id, str) or not job_id:
            raise LabClientError(
                "分析提交结果未知（响应缺少有效 job_id）：请先查状态（job/analysis）或 GUI 是否已创建分析任务，勿直接重跑"
                f"{suffix}"
            )
        report: dict[str, Any] = {
            "experiment_id": experiment_id,
            "run_id": run_id,
            "revision": revision,
            "steps": step_ids,
            "analysis_parameters": parameters,
            "job_id": job_id,
        }
        if request_id is not None:
            report["request_id"] = request_id
        for key in ("status", "message", "error"):
            if isinstance(payload.get(key), str):
                report[key] = payload[key]
        return report

    def read_device(self, device_id: str) -> dict[str, Any]:
        """经 GUI 的“刷新设备状态”读取仪器设置；走 GUI 短时硬件锁，忙时被拒绝。"""
        device_id = _require_path_segment(device_id, "设备 ID")
        self.ensure_idle()
        return self.post(f"/api/devices/{device_id}/refresh")

    # -- 等待、取消

    def _progress_logger(self, job_id: str) -> Callable[[dict[str, Any]], None]:
        """返回任务进度记录器：状态或阶段变化必记一行，同一阶段内百分比按 PROGRESS_LOG_STEP 分档。"""
        last: list[Any] = [None]

        def record(job: dict[str, Any]) -> None:
            percent = job.get("percent")
            bucket = (
                int(percent // PROGRESS_LOG_STEP)
                if isinstance(percent, (int, float)) and not isinstance(percent, bool) and math.isfinite(percent)
                else percent
            )
            marker = (job.get("status"), job.get("stage"), bucket)
            if marker != last[0]:
                last[0] = marker
                self.log(
                    f"[{job_id}] {job.get('status')} {job.get('stage')} "
                    f"{percent}% {job.get('message', '')}"
                )

        return record

    def _wait(self, fetch: Callable[[], Any], done: Callable[[Any], bool], deadline: float) -> Any:
        while True:
            value = fetch()
            if done(value):
                return value
            if self.clock() >= deadline:
                raise WaitTimeout()
            self.sleep(self.poll_s)

    def job(self, job_id: str, *, compact: bool = False) -> dict[str, Any]:
        """兼容入口：与 job_summary 共用同一任务摘要投影。"""
        return self.job_summary(job_id, compact=compact)

    def wait_job_summary(
        self, job_id: str, timeout: float = 3600.0, *, compact: bool = False
    ) -> dict[str, Any]:
        """只读轮询任务直到终态并返回摘要；超时抛 WaitTimeout，不请求取消。"""
        job_id = _require_path_segment(job_id, "任务 ID")
        if not isinstance(compact, bool):
            raise LabClientError(f"compact 必须是布尔值：{compact!r}")
        if (
            isinstance(timeout, bool)
            or not isinstance(timeout, (int, float))
            or not math.isfinite(timeout)
            or timeout <= 0
        ):
            raise LabClientError(f"timeout 必须为正的有限秒数：{timeout!r}")
        progress = self._progress_logger(job_id)

        def fetch() -> dict[str, Any]:
            summary = self.job_summary(job_id, compact=True) if compact else self.job_summary(job_id)
            progress(summary)
            return summary

        return self._wait(
            fetch,
            lambda summary: summary.get("status") in TERMINAL_STATUSES,
            self.clock() + timeout,
        )

    def wait_job(self, job_id: str, deadline: float, *, compact: bool = False) -> dict[str, Any]:
        progress = self._progress_logger(job_id)

        def fetch():
            job = self.job(job_id, compact=True) if compact else self.job(job_id)
            progress(job)
            return job

        return self._wait(fetch, lambda job: job.get("status") in TERMINAL_STATUSES, deadline)

    def _raw_job(self, job_id: str) -> dict[str, Any]:
        """读取旧后端也支持的原始任务详情；不触发接入层版本协商。"""
        path = f"/api/jobs/{quote(job_id, safe='')}"
        payload = self.get(path)
        try:
            return _agent_views.project_job_summary(payload, job_id=job_id, compact=False)
        except ValueError as exc:
            raise LabClientError(f"GET {path} 返回格式不符合预期：{exc}") from exc

    def cancel_and_wait(self, job_id: str, cleanup_timeout: float) -> dict[str, Any]:
        """请求取消，并等待任务结束（GUI 只在安全收尾完成后才标记结束）。"""
        job_id = _require_path_segment(job_id, "任务 ID")
        self.log(f"[{job_id}] 请求取消，等待安全收尾")
        try:
            self.post(f"/api/jobs/{job_id}/cancel")
        except LabApiError as exc:
            if exc.status != 400:  # 400：任务已结束
                raise
        progress = self._progress_logger(job_id)

        def fetch() -> dict[str, Any]:
            job = self._raw_job(job_id)
            progress(job)
            return job

        try:
            return self._wait(
                fetch,
                lambda job: job.get("status") in TERMINAL_STATUSES,
                self.clock() + cleanup_timeout,
            )
        except WaitTimeout as exc:
            raise CleanupUnconfirmed(
                f"任务 {job_id} 在 {cleanup_timeout:g} s 内未结束，安全收尾未确认，请到 GUI 核查"
            ) from exc
        except LabClientError as exc:
            if _agent_views.OLD_GUI_MESSAGE in str(exc):
                raise CleanupUnconfirmed(
                    f"任务 {job_id} 等待安全收尾时遇到版本不符：{exc}；安全收尾未确认，请到 GUI 核查"
                ) from exc
            raise

    # -- 运行

    def _prepare_action(
        self,
        experiment_id: str,
        *,
        allowed_experiments: list[str],
        bounds: list[ParamBound],
        overrides: dict[str, Any],
        steps: list[str] | None,
        dry_run: bool,
        require_explicit_steps: bool = False,
    ) -> tuple[dict[str, Any], dict[str, Any] | None]:
        experiment_id = _require_path_segment(experiment_id, "实验 ID")
        if experiment_id not in allowed_experiments:
            raise LabClientError(f"实验 {experiment_id} 不在本次 --allow 授权清单内")
        bound_map = {bound.name: bound for bound in bounds}
        if len(bound_map) != len(bounds):
            raise LabClientError("--allow-param 重复授权同一参数")
        self._negotiate_agent_api()
        experiment = self.get(f"/api/experiments/{experiment_id}")
        if experiment.get("archived"):
            raise LabClientError(f"实验 {experiment_id} 已归档")
        schema = self.get(f"/api/experiments/{experiment_id}/schema")
        parameters = resolve_parameters(schema.get("fields", []), overrides, bound_map)
        flow = self.workflow(experiment_id)
        if require_explicit_steps:
            selected = self._select_submit_steps(flow, steps)
        else:
            selected = self._select_steps(flow, steps)
        report: dict[str, Any] = {
            "experiment_id": experiment_id,
            "mode": "session" if flow else "job",
            "authorized_params": {name: bound.describe() for name, bound in bound_map.items()},
            "overrides": overrides,
            "parameters": parameters,
            "steps": selected,
            "run_root": str(self.run_root),
            "data_type": experiment.get("data_type"),
        }
        self.ensure_idle()
        preflight = self.post(f"/api/experiments/{experiment_id}/preflight", {"parameters": parameters})
        report["preflight"] = preflight
        if not preflight.get("ok"):
            raise LabClientError("GUI 预检未通过：" + "；".join(map(str, preflight.get("errors", []))))
        if dry_run:
            report["status"] = "dry_run"
        return report, flow

    def run(
        self,
        experiment_id: str,
        *,
        allowed_experiments: list[str],
        bounds: list[ParamBound],
        overrides: dict[str, Any],
        steps: list[str] | None = None,
        timeout: float = 3600.0,
        cleanup_timeout: float = 600.0,
        dry_run: bool = False,
    ) -> dict[str, Any]:
        report, flow = self._prepare_action(
            experiment_id,
            allowed_experiments=allowed_experiments,
            bounds=bounds,
            overrides=overrides,
            steps=steps,
            dry_run=dry_run,
        )
        if dry_run:
            return report
        deadline = self.clock() + timeout
        selected = report["steps"]
        if flow and selected is not None:
            return self._run_session(
                experiment_id, flow, report["parameters"], selected, report, deadline, cleanup_timeout
            )
        job = self.post(
            f"/api/experiments/{experiment_id}/runs", {"parameters": report["parameters"]}
        )
        report["job_id"] = job["id"]
        self.log(f"已开始实验 {experiment_id}，任务 {job['id']}")
        final = self._guarded(lambda: self.wait_job(job["id"], deadline), job["id"], cleanup_timeout, report)
        return self._finish_job_report(report, final)

    def submit(
        self,
        experiment_id: str,
        *,
        allowed_experiments: list[str],
        bounds: list[ParamBound],
        overrides: dict[str, Any],
        steps: list[str] | None = None,
        dry_run: bool = False,
        request_id: str | None = None,
    ) -> dict[str, Any]:
        """按 run 同等授权/参数/空闲/预检一次提交后台会话，立即返回 session_id/job_id。"""
        request_id = _validate_request_id(request_id)
        hint = _request_id_hint(request_id) if request_id is not None else None
        suffix = f"；{hint}" if hint else ""
        report, _ = self._prepare_action(
            experiment_id,
            allowed_experiments=allowed_experiments,
            bounds=bounds,
            overrides=overrides,
            steps=steps,
            dry_run=dry_run,
            require_explicit_steps=True,
        )
        if request_id is not None:
            report["request_id"] = request_id
        if dry_run:
            return report
        path = f"/api/experiments/{report['experiment_id']}/sessions"
        body: dict[str, Any] = {
            "parameters": report["parameters"],
            "step_ids": report["steps"],
        }
        if request_id is not None:
            body["request_id"] = request_id
        try:
            session = self.post(path, body)
        except LabApiError as exc:
            if exc.status in (404, 405, 422):
                message = (
                    f"后台提交被拒绝（{exc.status}；旧服务不支持 "
                    f"{'request_id/step_ids' if request_id is not None else 'step_ids'} "
                    f"或步骤/参数校验失败）：{exc.detail}"
                )
                if exc.error_code:
                    message += f"（X-Error-Code: {exc.error_code}）"
                if hint:
                    message += f"；{hint}"
                error = LabClientError(message)
                error.status = exc.status
                error.detail = exc.detail
                error.error_code = exc.error_code
                error.hint = hint
                raise error from exc
            if hint:
                raise LabApiError(
                    "POST",
                    path,
                    exc.status,
                    exc.detail,
                    error_code=exc.error_code,
                    hint=hint,
                ) from exc
            raise
        except (LabClientError, OSError, httpx.TransportError) as exc:
            raise LabClientError(
                f"后台提交结果未知（{exc}）：请先查 status/job 或 GUI 是否已创建会话/任务，勿直接重跑{suffix}"
            ) from exc
        except KeyboardInterrupt as exc:
            raise LabClientError(
                f"后台提交结果未知（已中断）：请先查 status/job 或 GUI 是否已创建会话/任务，勿直接重跑{suffix}"
            ) from exc
        session_id = session.get("session_id") if isinstance(session, dict) else None
        job_id = session.get("job_id") if isinstance(session, dict) else None
        if not isinstance(session_id, str) or not session_id or not isinstance(job_id, str) or not job_id:
            raise LabClientError(
                "后台提交响应缺少有效 session_id/job_id：请先查 status/job 或 GUI 是否已创建会话/任务，"
                f"勿直接重跑{suffix}"
            )
        report["session_id"] = session_id
        report["job_id"] = job_id
        if isinstance(session.get("status"), str):
            report["status"] = session["status"]
        if isinstance(session.get("message"), str):
            report["message"] = session["message"]
        if isinstance(session.get("error"), str):
            report["error"] = session["error"]
        self.log(f"已提交后台会话 {session_id}（任务 {job_id}）")
        return report

    def script_run(
        self,
        path: str,
        *,
        allowed_scripts: list[str],
        argv: list[str],
        timeout: float = 3600.0,
        cleanup_timeout: float = 600.0,
        dry_run: bool = False,
    ) -> dict[str, Any]:
        """经 GUI 代跑运行目录 ``scripts/`` 下已发布的连仪器脚本（GUI 硬件队列内执行）。"""
        if path not in allowed_scripts:
            raise LabClientError(f"脚本 {path} 不在本次 --allow-script 授权清单内")
        report: dict[str, Any] = {"script": path, "argv": argv, "run_root": str(self.run_root)}
        self._negotiate_agent_api()
        self.ensure_idle()
        report["preflight"] = self.post("/api/scripts/preflight", {"path": path, "argv": argv})
        if dry_run:
            report["status"] = "dry_run"
            return report
        deadline = self.clock() + timeout
        job = self.post("/api/scripts/runs", {"path": path, "argv": argv})
        report["job_id"] = job["id"]
        self.log(f"已开始脚本 {path}，任务 {job['id']}")
        final = self._guarded(lambda: self.wait_job(job["id"], deadline), job["id"], cleanup_timeout, report)
        return self._finish_job_report(report, final)

    @staticmethod
    def _select_steps(flow: dict[str, Any] | None, steps: list[str] | None) -> list[str] | None:
        if flow is None:
            if steps:
                raise LabClientError("该实验是一次性运行，不支持 --steps")
            return None
        available = [stage["id"] for stage in flow["acquisition"] if stage["id"] != flow["finish_step_id"]]
        if not steps:
            return available
        unknown = [step for step in steps if step not in available]
        if unknown:
            raise LabClientError("未知或不可直接选择的步骤：" + "、".join(unknown) + "；可选：" + "、".join(available))
        return steps

    @staticmethod
    def _select_submit_steps(flow: dict[str, Any] | None, steps: list[str] | None) -> list[str]:
        if flow is None:
            raise LabClientError("该实验不支持后台提交：仅分步会话实验可 submit")
        if not isinstance(steps, list) or not steps:
            raise LabClientError("后台提交必须显式指定非空 --steps（不会隐式全选）")
        if any(not isinstance(step, str) or not step for step in steps):
            raise LabClientError("后台提交步骤必须是非空字符串列表")
        duplicated = sorted({step for step in steps if steps.count(step) > 1})
        if duplicated:
            raise LabClientError("后台提交步骤不能重复：" + "、".join(duplicated))
        finish_id = flow["finish_step_id"]
        if finish_id in steps:
            raise LabClientError(f"后台提交步骤不能包含结束节点：{finish_id}")
        available = [
            stage["id"] for stage in flow.get("acquisition") or []
            if stage["id"] != finish_id
        ]
        unknown = [step for step in steps if step not in available]
        if unknown:
            raise LabClientError("未知或不可提交的步骤：" + "、".join(unknown) + "；可选：" + "、".join(available))
        return list(steps)

    def _guarded(self, action: Callable[[], Any], job_id: str, cleanup_timeout: float, report: dict[str, Any]) -> Any:
        """任务开始后，超时、Ctrl+C 或接口异常都先取消任务，等安全收尾完成后再返回。"""
        try:
            return action()
        except (Exception, KeyboardInterrupt) as exc:
            if isinstance(exc, WaitTimeout):
                reason = "timeout"
            elif isinstance(exc, KeyboardInterrupt):
                reason = "keyboard_interrupt"
            else:
                reason = f"error: {exc}"
            report["interrupted"] = reason
            self.log(f"运行中断（{reason}），取消任务 {job_id}")
            try:
                return self.cancel_and_wait(job_id, cleanup_timeout)
            except CleanupUnconfirmed:
                raise
            except Exception as cancel_exc:
                raise CleanupUnconfirmed(
                    f"任务 {job_id} 运行中断（{reason}）后取消失败：{cancel_exc}；安全收尾未确认，请到 GUI 核查"
                ) from cancel_exc

    def _finish_job_report(self, report: dict[str, Any], job: dict[str, Any]) -> dict[str, Any]:
        report["status"] = job.get("status")
        report["message"] = job.get("message")
        report["error"] = job.get("error")
        report["started_at"] = job.get("started_at")
        report["finished_at"] = job.get("finished_at")
        result = job.get("result")
        report["result"] = result
        run_dir = _result_run_dir(result)
        if run_dir is not None:
            report["run_dir"] = run_dir
        return report

    def _run_session(
        self,
        experiment_id: str,
        flow: dict[str, Any],
        parameters: dict[str, Any],
        selected: list[str],
        report: dict[str, Any],
        deadline: float,
        cleanup_timeout: float,
    ) -> dict[str, Any]:
        base = f"/api/experiments/{experiment_id}/sessions"
        session = self.post(base, {"parameters": parameters})
        session_id, job_id = session["session_id"], session["job_id"]
        report.update(session_id=session_id, job_id=job_id)
        self.log(f"已建立会话 {session_id}（任务 {job_id}）")

        def fetch():
            return self.get(f"{base}/{session_id}")

        def idle(value):
            return value["status"] == "closed" or (value["status"] == "waiting" and not value.get("pending_request"))

        def body():
            state = self._wait(fetch, idle, deadline)
            if state["status"] == "waiting":
                self.log(f"运行步骤：{'、'.join(selected)}")
                self.post(f"{base}/{session_id}/steps", {"revision": state["revision"], "step_ids": selected})
                state = self._wait(fetch, idle, deadline)
            if state["status"] == "waiting":
                report["step_error"] = state.get("error")
                self.log("执行安全结束节点")
                self.post(f"{base}/{session_id}/finish", {"revision": state["revision"]})
            return self.wait_job(job_id, deadline)

        job = self._guarded(body, job_id, cleanup_timeout, report)
        self._finish_job_report(report, job)
        state = fetch()
        report["session_error"] = state.get("error")
        report["run_id"] = state.get("run_id")
        report["step_states"] = {
            step_id: {"status": value.get("status"), "error": value.get("error"), "artifacts": value.get("artifacts", [])}
            for step_id, value in state.get("steps", {}).items()
        }
        report["safety_shutdown"] = state.get("safety_shutdown")
        if state.get("run_id") and report.get("data_type"):
            report["run_dir"] = str(self.run_root / "data" / report["data_type"] / state["run_id"])
        return report


# ---------------------------------------------------------------- 命令行


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m tools.lab_client", description="经运行目录 GUI 接口做实验")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("status", help="查看 GUI 健康状态与任务列表")
    show = sub.add_parser("show", help=_agent_views.SHOW_HELP)
    show.add_argument("experiment_id")
    show.add_argument(
        "--full",
        action="store_true",
        help=_agent_views.SHOW_FULL_HELP,
    )
    doc = sub.add_parser("doc", help=_agent_views.DOC_HELP)
    doc.add_argument("experiment_id")
    doc.add_argument("--section", dest="sections", action="append",
                     help="章节标题子串，可重复；不带时返回章节大纲（标题与字节数）")
    topology = sub.add_parser(
        "topology", help="装置拓扑（只读）：物理量→仪器端口→线圈/回路、接线核对状态与各实验能否运行")
    topology.add_argument("--experiment", dest="experiment_id", metavar="EXP",
                          help="只看该实验：它用到的物理量与能否运行的完整原因")
    topology.add_argument("--full", action="store_true", help="返回接口原样（含路径、对端与线圈标签）")
    capabilities = sub.add_parser("capabilities", help="发现已有能力和新建入口")
    capabilities.add_argument("--category", help="experiments / instruments / components / development / scripts")
    knowledge = sub.add_parser("knowledge", help="返回当前装置事实卡（研究焦点、带来源参数、量级锚点）与判读方法 method（先估量级三步法），并按物理问题、实验或量名查研究笔记；--topic 只给笔记")
    knowledge.add_argument("--experiment-id")
    knowledge.add_argument("--topic", help="研究笔记 ID，例如 mx-phase；默认不附事实卡与 method")
    knowledge.add_argument("--category", choices=("theory", "evidence", "analysis", "questions"))
    knowledge.add_argument("--detail", action="store_true", help="附正文与来源，指定类别时只取该段")
    knowledge.add_argument("--with-card", action="store_true", help="带 --topic 时仍附事实卡 current")
    for catalog in (capabilities, knowledge):
        catalog.add_argument("--query")
        catalog.add_argument("--limit", type=int, default=10)
        catalog.add_argument("--offset", type=int, default=0)
    listing = sub.add_parser("list", help="列出实验目录（默认不含归档；hw 为离线硬件预检短字段）")
    listing.add_argument("--all", dest="include_archived", action="store_true", help="包含已归档实验")
    listing.add_argument("--query", metavar="TEXT", help="按 id/title/description 不区分大小写子串筛选")
    job = sub.add_parser("job", help="查询单个任务状态与结果（省略事件）")
    job.add_argument("job_id")
    job.add_argument("--compact", action="store_true", help=_agent_views.JOB_COMPACT_HELP)
    jobs = sub.add_parser("jobs", help="按条件查询任务摘要（只读，需服务支持任务筛选）")
    jobs.add_argument("--request-id", help="按幂等键筛选（1-128 可见 ASCII，不含空白）")
    jobs.add_argument("--experiment-id", help="按实验 ID 筛选")
    jobs.add_argument("--status", help="状态筛选：queued/running/completed/failed/cancelled，逗号分隔")
    jobs.add_argument("--kind", help="按任务 kind 筛选")
    jobs.add_argument("--setup-id", help="按 setup_id 筛选")
    jobs.add_argument("--limit", type=int, default=20, help="返回条数上限（1-500），默认 20")
    jobs.add_argument("--offset", type=int, default=0, help="偏移条数，默认 0")
    wait = sub.add_parser("wait", help=_agent_views.WAIT_READ_ONLY_HELP)
    wait.add_argument("job_id")
    wait.add_argument("--timeout", type=float, default=3600.0, help=_agent_views.WAIT_TIMEOUT_HELP)
    wait.add_argument("--compact", action="store_true", help=_agent_views.JOB_COMPACT_HELP)
    results = sub.add_parser("results", help="查询实验历史运行列表或结果摘要")
    results.add_argument("experiment_id")
    results.add_argument("run_id", nargs="?")
    results.add_argument("--limit", type=int, default=None, help="运行列表条数（1-500），默认 20")
    results.add_argument("--offset", type=int, default=None, help="运行列表偏移，默认 0")
    results.add_argument("--full", action="store_true", help="仅与 RUN 一起使用，返回原始摘要")
    results.add_argument(
        "--metric",
        dest="metrics",
        action="append",
        default=None,
        metavar="PATH",
        help=f"{_agent_views.METRICS_HELP}；可重复，仅与 RUN 一起使用且与 --full 互斥",
    )
    results.add_argument(
        "--parameter",
        dest="parameters",
        action="append",
        default=None,
        metavar="NAME",
        help=f"{_agent_views.PARAMETERS_HELP}；可重复，与 --full 互斥；不带 RUN 时给列表里每个运行附取值",
    )
    results.add_argument(
        "--table", metavar="NAME",
        help=f"{_agent_views.TABLE_HELP}；仅与 RUN 一起使用，--limit/--offset 此时用于表分页",
    )
    results.add_argument("--columns", metavar="A,B", help="取表的列，逗号分隔；需 --table")
    results.add_argument(
        "--text", action="store_true",
        help="仅与 RUN 一起使用：输出文本，每行一个头条物理量（名称 = 值 单位 (at 列=值)）",
    )
    compare = sub.add_parser("compare", help="只读比较同一实验多次运行的精简状态（每唯一 RUN 一次 GET）")
    compare.add_argument("experiment_id")
    compare.add_argument("run_ids", nargs="+", metavar="RUN")
    compare.add_argument("--budget", type=int, default=10, help=f"{_agent_views.BUDGET_HELP}，默认 10")
    compare.add_argument(
        "--metric",
        dest="metrics",
        action="append",
        default=None,
        metavar="PATH",
        help=f"{_agent_views.METRICS_HELP}；可重复（每 RUN 不额外发 GET）",
    )
    compare.add_argument(
        "--parameter",
        dest="parameters",
        action="append",
        default=None,
        metavar="NAME",
        help=f"{_agent_views.PARAMETERS_HELP}；可重复（每 RUN 不额外发 GET）",
    )
    compose = sub.add_parser(
        "compose",
        help="只读聚合跨实验源值与 schema 事实（不做单位/质量/约束策略判断，不授权、不预检、不提交）",
    )
    compose.add_argument("source_experiment_id")
    compose.add_argument("run_id")
    compose.add_argument("target_experiment_id")
    compose.add_argument(
        "--metric",
        dest="metrics",
        action="append",
        default=None,
        metavar="TARGET=PATH",
        help="将源运行指标点路径 PATH 映射到目标字段 TARGET，可重复；映射须非空且目标唯一",
    )
    compose.add_argument(
        "--parameter",
        dest="parameters",
        action="append",
        default=None,
        metavar="TARGET=NAME",
        help="将源运行历史参数快照键 NAME 映射到目标字段 TARGET，可重复；不使用 schema 默认值",
    )
    analysis = sub.add_parser(
        "analysis",
        help="只读查询离线分析状态（默认紧凑：步骤、紧凑 summary、readout；--table 取记录表）",
    )
    analysis.add_argument("experiment_id")
    analysis.add_argument("run_id")
    analysis.add_argument("--full", action="store_true", help="返回原始分析状态（大运行可达数 MB，仅排查时用）")
    analysis.add_argument("--table", metavar="NAME", help=_agent_views.TABLE_HELP)
    analysis.add_argument("--columns", metavar="A,B", help="取表的列，逗号分隔；需 --table")
    analysis.add_argument("--limit", type=int, default=None, help="取表行数（1-500），默认 50；需 --table")
    analysis.add_argument("--offset", type=int, default=None, help="取表起始行，默认 0；需 --table")
    analyze = sub.add_parser("analyze", help="提交离线分析任务（写分析产物，不等待；返回 job_id 后用 wait 跟踪）")
    analyze.add_argument("experiment_id")
    analyze.add_argument("run_id")
    analyze.add_argument("--revision", type=int, default=None, help="必填：分析状态修订号（非负整数）")
    analyze.add_argument("--steps", help="必填：显式分析步骤，逗号分隔（非空、唯一）")
    analyze.add_argument("--param", action="append", default=[], help="分析参数覆盖：名=值（JSON 解析），可重复")
    analyze.add_argument("--request-id", help="可选幂等键：1-128 个可见 ASCII 字符（不含空白）")

    def add_authorization_args(target: argparse.ArgumentParser) -> None:
        target.add_argument("experiment_id")
        target.add_argument("--allow", action="append", default=[], required=True, help="本次授权的实验 ID，可重复")
        target.add_argument("--allow-param", action="append", default=[], help="授权参数范围：名=下:上 或 名=a|b，可重复")
        target.add_argument("--param", action="append", default=[], help="覆盖参数：名=值（JSON 解析），可重复")

    run = sub.add_parser("run", help="在授权范围内运行实验")
    add_authorization_args(run)
    run.add_argument("--steps", help="分步实验要运行的采集步骤，逗号分隔；默认全部")
    run.add_argument("--timeout", type=float, default=3600.0, help="运行时限（秒），超时即取消")
    run.add_argument("--cleanup-timeout", type=float, default=600.0, help="取消后等待安全收尾的时限（秒）")
    run.add_argument("--dry-run", action="store_true", help="只做 GUI 预检，不开始实验")
    run.add_argument("--full", action="store_true", help=_agent_views.RUN_FULL_HELP)
    submit = sub.add_parser("submit", help="在授权范围内后台提交显式步骤并立即返回（不等待）")
    add_authorization_args(submit)
    submit.add_argument("--steps", help="必填：显式提交步骤，逗号分隔（非空、唯一、不含结束节点，不会隐式全选）")
    submit.add_argument("--dry-run", action="store_true", help="只做检查与 GUI 预检，不提交后台会话")
    submit.add_argument("--request-id", help="可选幂等键：1-128 个可见 ASCII 字符（不含空白）")
    script = sub.add_parser("script-run", help="在授权范围内经 GUI 代跑 scripts/ 下的连仪器脚本")
    script.add_argument("path", help="相对运行目录根、以 / 分隔，如 scripts/<类型>/<脚本>.py")
    script.add_argument("--allow-script", action="append", default=[], required=True,
                        help="本次授权的脚本路径（须与 path 完全一致），可重复")
    script.add_argument("--timeout", type=float, default=3600.0, help="运行时限（秒），超时即取消")
    script.add_argument("--cleanup-timeout", type=float, default=600.0, help="取消后等待安全收尾的时限（秒）")
    script.add_argument("--dry-run", action="store_true", help="只做 GUI 预检，不开始脚本")
    script.epilog = "脚本参数写在 -- 之后，原样传给脚本。"
    cancel = sub.add_parser("cancel", help=_agent_views.CANCEL_HELP)
    cancel.add_argument("job_id")
    cancel.add_argument("--cleanup-timeout", type=float, default=600.0)
    device = sub.add_parser("device-read", help="经 GUI 只读刷新设备状态")
    device.add_argument("device_id")
    return parser


def format_results_text(report: dict[str, Any]) -> str:
    """``results EXP RUN --text``：首行运行状态，其后每行一个头条物理量，再列指标、参数与表。"""
    lines = [
        f"{report['experiment_id']} {report['run_id']}: "
        f"completion={report['completion_status']} "
        f"analysis={json.dumps(report['analysis_status'], ensure_ascii=False)} "
        f"criteria_pass={json.dumps(report['criteria_pass'])} "
        f"artifacts={report['artifact_count']}"
    ]
    readout = report.get("readout")
    if readout is None:
        lines.append("（该实验未声明 readout；用 --metric PATH 或 analysis 查看 summary）")
    else:
        lines.extend(_agent_views.format_readout_line(item) for item in readout)
    for item in report.get("metrics", []):
        lines.append(_agent_views.format_readout_line({**item, "name": item["path"]}))
    for item in report.get("parameters", []):
        if item["status"] == "ok":
            lines.append(f"{item['name']} = {json.dumps(item['value'], ensure_ascii=False)}")
        else:
            lines.append(f"{item['name']}: {item['status']}（{item.get('reason') or '无原因'}）")
    if "table" in report:
        lines.extend(_agent_views.format_table_lines(report["table"]))
    return "\n".join(lines)


def _topology_line(item: dict[str, Any]) -> dict[str, Any]:
    """一个物理量一条：驱动端点与接线端口、能力、线圈与回路 ID、核对状态；已确认的不附原因。"""
    wiring = item["wiring"]
    line: dict[str, Any] = {"key": item["key"], "drive": item.get("endpoint_text")}
    port = wiring.get("port")
    if isinstance(port, dict):
        line["port"] = f"{port.get('device')} / {port.get('port')}"
    if item.get("capabilities") is not None:
        line["caps"] = item["capabilities"]
    coils = [coil.get("id") for coil in item.get("coils") or []]
    if coils:
        line["coils"] = coils
    if isinstance(item.get("loop"), dict):
        line["loop"] = item["loop"].get("id")
    line["wiring"] = wiring.get("status")
    if wiring.get("status") != "confirmed":
        line["reason"] = wiring.get("reason")
    return line


def project_topology(
    payload: dict[str, Any], *, experiment_id: str | None = None, full: bool = False,
) -> dict[str, Any]:
    """装置拓扑的紧凑投影。

    默认：物理量逐条一行，实验只给总数、能跑数与不能跑的实验及原因（警告多为接线未确认的重复，略去）。
    指定实验：只留该实验用到的物理量，附该实验完整的 errors、warnings 与驱动能力差；``full`` 时物理量保留原样。
    """
    head = {
        "setup": payload.get("setup_label") or payload.get("setup_id"),
        "wiring_confirmed_on": payload.get("wiring_confirmed_on"),
        "issues": payload.get("issues") or [],
    }
    quantities = payload["quantities"]
    if experiment_id is None:
        experiments = payload["experiments"]
        return {
            **head,
            "quantities": [_topology_line(item) for item in quantities],
            "experiments": {
                "total": len(experiments),
                "runnable": sum(item["runnable"] for item in experiments),
                "blocked": [{"id": item["id"], "errors": item.get("errors") or []}
                            for item in experiments if not item["runnable"]],
            },
        }
    found = next((item for item in payload["experiments"] if item["id"] == experiment_id), None)
    if found is None:
        raise KeyError(f"装置拓扑里没有实验 {experiment_id}（未登记或已归档）")
    keys = set(found.get("keys") or [])
    selected = [item for item in quantities if item["key"] in keys or keys & set(item.get("aliases") or [])]
    return {
        **head,
        "quantities": selected if full else [_topology_line(item) for item in selected],
        "experiment": found,
    }


def _authorization_request(args: argparse.Namespace) -> dict[str, Any]:
    return {
        "allowed_experiments": args.allow,
        "bounds": [ParamBound.parse(item) for item in args.allow_param],
        "overrides": _parse_named_values(args.param, "--param"),
        "steps": _parse_steps(args.steps),
    }


def execute(argv: list[str], client: LabClient) -> tuple[int, Any]:
    script_argv: list[str] = []
    if argv[:1] == ["script-run"] and "--" in argv:
        # 脚本参数可能以 - 开头，先在 -- 处切开，不交给 argparse 解析。
        split = argv.index("--")
        argv, script_argv = argv[:split], argv[split + 1:]
    args = build_parser().parse_args(argv)
    if args.command == "status":
        return EXIT_OK, client.status()
    if args.command == "show":
        return EXIT_OK, client.show(args.experiment_id, full=args.full)
    if args.command == "doc":
        return EXIT_OK, client.doc(args.experiment_id, sections=args.sections)
    if args.command == "topology":
        return EXIT_OK, client.topology(experiment_id=args.experiment_id, full=args.full)
    if args.command == "knowledge":
        return EXIT_OK, client.knowledge(
            query=args.query, experiment_id=args.experiment_id, topic=args.topic,
            category=args.category, detail=args.detail, with_card=args.with_card,
            limit=args.limit, offset=args.offset,
        )
    if args.command == "capabilities":
        return EXIT_OK, client.capabilities(category=args.category, query=args.query, limit=args.limit, offset=args.offset)
    if args.command == "list":
        return EXIT_OK, client.list_experiments(include_archived=args.include_archived, query=args.query)
    if args.command == "job":
        if args.compact:
            return EXIT_OK, client.job_summary(args.job_id, compact=True)
        return EXIT_OK, client.job_summary(args.job_id)
    if args.command == "jobs":
        return EXIT_OK, client.find_jobs(
            request_id=args.request_id,
            experiment_id=args.experiment_id,
            status=args.status,
            kind=args.kind,
            setup_id=args.setup_id,
            limit=args.limit,
            offset=args.offset,
        )
    if args.command == "wait":
        try:
            if args.compact:
                return EXIT_OK, client.wait_job_summary(
                    args.job_id, timeout=args.timeout, compact=True
                )
            return EXIT_OK, client.wait_job_summary(args.job_id, timeout=args.timeout)
        except WaitTimeout as exc:
            raise LabClientError(_agent_views.wait_error_message(args.job_id)) from exc
        except KeyboardInterrupt as exc:
            raise LabClientError(
                _agent_views.wait_error_message(args.job_id, interrupted=True)
            ) from exc
    if args.command == "results":
        if args.text and (args.run_id is None or args.full):
            raise LabClientError("--text 只能与 RUN 一起使用，且与 --full 互斥")
        report = client.results(
            args.experiment_id,
            args.run_id,
            limit=args.limit,
            offset=args.offset,
            full=args.full,
            metrics=args.metrics,
            parameters=args.parameters,
            table=args.table,
            columns=_parse_steps(args.columns),
        )
        return EXIT_OK, format_results_text(report) if args.text else report
    if args.command == "analysis":
        return EXIT_OK, client.analysis_state(
            args.experiment_id,
            args.run_id,
            full=args.full,
            table=args.table,
            columns=_parse_steps(args.columns),
            limit=args.limit,
            offset=args.offset,
        )
    if args.command == "analyze":
        kwargs: dict[str, Any] = {
            "revision": args.revision,
            "steps": _parse_steps(args.steps),
            "analysis_parameters": _parse_named_values(args.param, "--param"),
        }
        if args.request_id is not None:
            kwargs["request_id"] = args.request_id
        report = client.analyze(args.experiment_id, args.run_id, **kwargs)
        return EXIT_OK, report
    if args.command == "compare":
        return EXIT_OK, client.compare(
            args.experiment_id,
            args.run_ids,
            budget=args.budget,
            metrics=args.metrics,
            parameters=args.parameters,
        )
    if args.command == "compose":
        try:
            metrics = lab_composition.parse_mapping_items(args.metrics, "--metric")
            parameters = lab_composition.parse_mapping_items(args.parameters, "--parameter")
        except ValueError as exc:
            raise LabClientError(str(exc)) from exc
        return EXIT_OK, client.compose(
            args.source_experiment_id,
            args.run_id,
            args.target_experiment_id,
            metrics=metrics,
            parameters=parameters,
        )
    if args.command == "submit":
        kwargs = _authorization_request(args)
        if args.request_id is not None:
            kwargs["request_id"] = args.request_id
        report = client.submit(
            args.experiment_id,
            **kwargs,
            dry_run=args.dry_run,
        )
        return EXIT_OK, report
    if args.command == "device-read":
        return EXIT_OK, client.read_device(args.device_id)
    if args.command == "cancel":
        job = client.cancel_and_wait(args.job_id, args.cleanup_timeout)
        return EXIT_OK, _agent_views.project_cancel_result(args.job_id, job)
    if args.command == "script-run":
        report = client.script_run(
            args.path,
            allowed_scripts=args.allow_script,
            argv=script_argv,
            timeout=args.timeout,
            cleanup_timeout=args.cleanup_timeout,
            dry_run=args.dry_run,
        )
        ok = report["status"] in ("completed", "dry_run") and not report.get("interrupted")
        return (EXIT_OK if ok else EXIT_RUN_FAILED), report
    report = client.run(
        args.experiment_id,
        **_authorization_request(args),
        timeout=args.timeout,
        cleanup_timeout=args.cleanup_timeout,
        dry_run=args.dry_run,
    )
    return run_exit_code(report), (report if args.full else _agent_views.project_run_report(report))


def main(argv: list[str] | None = None, client: LabClient | None = None) -> int:
    if client is None:
        # trust_env=False：不经系统代理访问本机 GUI。
        client = LabClient(httpx.Client(base_url=BASE_URL, timeout=30.0, trust_env=False))
    try:
        code, payload = execute(sys.argv[1:] if argv is None else argv, client)
    except CleanupUnconfirmed as exc:
        outcome = _agent_views.exception_outcome(exc, base_url=BASE_URL)
        assert outcome is not None
        _stderr(outcome[1])
        return outcome[0]
    except LabClientError as exc:
        outcome = _agent_views.exception_outcome(exc, base_url=BASE_URL)
        assert outcome is not None
        _stderr(outcome[1])
        return outcome[0]
    except (OSError, httpx.TransportError) as exc:
        outcome = _agent_views.exception_outcome(exc, base_url=BASE_URL, transport=True)
        assert outcome is not None
        _stderr(outcome[1])
        return outcome[0]
    except KeyboardInterrupt:
        outcome = _agent_views.exception_outcome(KeyboardInterrupt(), base_url=BASE_URL)
        assert outcome is not None
        _stderr(outcome[1])
        return outcome[0]
    # 紧凑 JSON：缩进会让输出多约三成，读者主要是 agent；人看时管道给 python -m json.tool。
    print(payload if isinstance(payload, str) else json.dumps(payload, ensure_ascii=False, separators=(",", ":")))
    return code


if __name__ == "__main__":
    # 迭代模块回引客户端时复用入口中的异常类型和 ParamBound。
    sys.modules[__spec__.name if __spec__ else "lab_client"] = sys.modules[__name__]
    raise SystemExit(main())
