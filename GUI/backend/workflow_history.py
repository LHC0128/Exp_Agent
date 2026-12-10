"""分步实验的只读运行列表和历史参数快照。"""

from contextvars import ContextVar
from dataclasses import dataclass
import json
from pathlib import Path
import re
from threading import Lock
from time import monotonic
from typing import Any, Literal
from urllib.parse import quote

import yaml
from fastapi import APIRouter, HTTPException, Query, Request
from pydantic import Field
from lab_workflows.experiments.contracts import RunHistory
from lab_workflows.workflow_state import read_state

from .file_responses import artifact_response
from .schemas import StrictModel
from lab_workflows.common import data_root


class WorkflowRunItem(StrictModel):
    run_id: str
    timestamp: str
    run_tag: str
    completion_status: str


class WorkflowRuns(StrictModel):
    runs: list[WorkflowRunItem]
    total: int


class WorkflowChart(StrictModel):
    chart_id: str
    title: str
    option: dict[str, Any]
    static_name: str
    has_png: bool
    has_pdf: bool


class WorkflowRunSummary(WorkflowRunItem):
    analysis_status: str
    analysis_error: str
    parameters: dict[str, Any]
    artifacts: dict[str, str] = Field(default_factory=dict)
    charts: dict[str, WorkflowChart] = Field(default_factory=dict)


_MAX_CHART_JSON_BYTES = 2 * 1024 * 1024
_CHART_ID_PATTERN = re.compile(r"[A-Za-z0-9_-]+")
_CHART_SUFFIX = ".chart.json"


_LIST_CONFIGS: ContextVar[dict[tuple[Path, int], dict[str, Any]] | None] = ContextVar("history_list_configs", default=None)
_HISTORY_CACHE_TTL_SECONDS = 60.0
_HistoryFingerprint = tuple[tuple[str, int, int], ...]


@dataclass
class _HistoryCacheEntry:
    fingerprint: _HistoryFingerprint
    saved_at: float
    items: dict[str, tuple[int, int, dict[str, str] | None]]


_HISTORY_CACHE: dict[tuple[Path, int], _HistoryCacheEntry] = {}
_HISTORY_CACHE_GUARD = Lock()
_HISTORY_LOCKS: dict[Path, Lock] = {}
HISTORY_REFRESH_HEADER = "X-History-Refresh"


def history_refresh_requested(request: Request) -> bool:
    return request.headers.get(HISTORY_REFRESH_HEADER) == "1"


def clear_history_cache() -> None:
    with _HISTORY_CACHE_GUARD:
        _HISTORY_CACHE.clear()


def _history_fingerprint(base: Path) -> _HistoryFingerprint:
    if not base.is_dir():
        return ()
    entries = []
    for path in base.iterdir():
        if not path.is_dir():
            continue
        config = path / "experiment_config.yaml"
        try:
            stat = config.stat()
        except OSError:
            continue
        entries.append((path.name, stat.st_mtime_ns, stat.st_size))
    return tuple(sorted(entries, reverse=True))


def _history_lock(base: Path) -> Lock:
    with _HISTORY_CACHE_GUARD:
        return _HISTORY_LOCKS.setdefault(base, Lock())


def _cached_history(cache_key):
    with _HISTORY_CACHE_GUARD:
        return _HISTORY_CACHE.get(cache_key)


def _cache_is_fresh(entry: _HistoryCacheEntry, fingerprint: _HistoryFingerprint) -> bool:
    return entry.fingerprint == fingerprint and monotonic() - entry.saved_at < _HISTORY_CACHE_TTL_SECONDS


def _history_page(items, limit, offset):
    valid = [item for _, _, item in items.values() if item is not None]
    valid.sort(key=lambda item: item["run_id"], reverse=True)
    return dict(runs=[dict(item) for item in valid[offset:offset + limit]], total=len(valid))


def read_config(path: Path, *, loader=None) -> dict[str, Any]:
    cached = _LIST_CONFIGS.get()
    key = (path, id(loader))
    if cached is not None and key in cached:
        return cached[key]
    try:
        config = yaml.load(path.read_text(encoding="utf-8"), Loader=loader or getattr(yaml, "CSafeLoader", yaml.SafeLoader))
    except FileNotFoundError as exc:
        raise HTTPException(404, "运行配置不存在") from exc
    except (OSError, ValueError, yaml.YAMLError) as exc:
        raise HTTPException(422, "运行配置无法读取") from exc
    if not isinstance(config, dict):
        raise HTTPException(422, "运行配置必须为映射")
    if cached is not None:
        cached[key] = config
    return config


def run_item(path: Path, config: dict[str, Any]) -> dict[str, str]:
    return dict(
        run_id=path.name,
        timestamp=str(config.get("timestamp") or ""),
        run_tag=str(config.get("run_tag") or ""),
        completion_status=str(config.get("completion_status") or "unknown"),
    )


def _load_history_item(service, base: Path, name: str, config_reader) -> dict[str, str] | None:
    # 单个目录的资格校验与列表项共用配置快照；不跨目录缓存。
    token = _LIST_CONFIGS.set({})
    try:
        try:
            path = service.run_directory(name, allow_running=True)
            return run_item(path, config_reader(path / "experiment_config.yaml"))
        except HTTPException as exc:
            if exc.status_code not in (404, 422):
                raise
            return None
    finally:
        _LIST_CONFIGS.reset(token)


def _load_history_items(service, base: Path, config_reader, fingerprint: _HistoryFingerprint):
    return {name: (mtime_ns, size, _load_history_item(service, base, name, config_reader))
            for name, mtime_ns, size in fingerprint}


def _reconcile_history_items(service, base: Path, config_reader, previous, fingerprint: _HistoryFingerprint):
    items = {}
    for name, mtime_ns, size in fingerprint:
        old = previous.get(name)
        if old is not None and old[:2] == (mtime_ns, size):
            items[name] = old
        else:
            items[name] = (mtime_ns, size, _load_history_item(service, base, name, config_reader))
    return items


def list_runs(service, limit: int, offset: int, *, config_reader=read_config, refresh: bool = False):
    base = (data_root(service.root()) / service.adapter.data_type).resolve()
    cache_key = (base, id(config_reader))
    fingerprint = _history_fingerprint(base)
    entry = _cached_history(cache_key)
    if not refresh and entry is not None and _cache_is_fresh(entry, fingerprint):
        return _history_page(entry.items, limit, offset)

    # 同一实验的并发未命中只更新一次；新增或变化的目录单独重读，未变化目录复用摘要。
    with _history_lock(base):
        fingerprint = _history_fingerprint(base)
        entry = _cached_history(cache_key)
        if not refresh and entry is not None and _cache_is_fresh(entry, fingerprint):
            return _history_page(entry.items, limit, offset)
        if not refresh and entry is not None:
            if entry.fingerprint == fingerprint:
                items = _load_history_items(service, base, config_reader, fingerprint)
            else:
                items = _reconcile_history_items(service, base, config_reader, entry.items, fingerprint)
        else:
            items = _load_history_items(service, base, config_reader, fingerprint)
        entry = _HistoryCacheEntry(fingerprint, monotonic(), items)
        with _HISTORY_CACHE_GUARD:
            _HISTORY_CACHE[cache_key] = entry
    return _history_page(items, limit, offset)


def _chart_results_directory(run_path: Path) -> Path | None:
    try:
        results = (run_path / "results").resolve(strict=True)
    except (OSError, RuntimeError):
        return None
    return results if results.parent == run_path and results.is_dir() else None


def _chart_file(results: Path, name: str) -> Path | None:
    try:
        path = (results / name).resolve(strict=True)
    except (OSError, RuntimeError):
        return None
    return path if path.parent == results and path.is_file() else None


def _load_charts(run_path: Path) -> dict[str, dict[str, Any]]:
    results = _chart_results_directory(run_path)
    if results is None:
        return {}
    try:
        descriptors = sorted(results.glob(f"*{_CHART_SUFFIX}"))
    except (OSError, RuntimeError):
        return {}
    charts = {}
    for descriptor in descriptors:
        chart_id = descriptor.name[:-len(_CHART_SUFFIX)]
        if not _CHART_ID_PATTERN.fullmatch(chart_id):
            continue
        try:
            descriptor = descriptor.resolve(strict=True)
            if descriptor.parent != results or not descriptor.is_file():
                continue
            with descriptor.open("rb") as stream:
                raw = stream.read(_MAX_CHART_JSON_BYTES + 1)
            if len(raw) > _MAX_CHART_JSON_BYTES:
                continue
            payload = json.loads(raw.decode("utf-8"))
        except (OSError, ValueError, RuntimeError, RecursionError):
            continue
        if not isinstance(payload, dict):
            continue
        if type(payload.get("schema_version")) is not int or payload["schema_version"] != 1:
            continue
        if payload.get("chart_id") != chart_id:
            continue
        title = payload.get("title")
        option = payload.get("option")
        static_name = payload.get("static_name")
        if (not isinstance(title, str) or not isinstance(option, dict)
                or not isinstance(option.get("series"), list) or not option["series"]
                or static_name != f"{chart_id}.png"):
            continue
        charts[chart_id] = {
            "chart_id": chart_id,
            "title": title,
            "option": option,
            "static_name": static_name,
            "has_png": _chart_file(results, static_name) is not None,
            "has_pdf": _chart_file(results, f"{chart_id}.pdf") is not None,
        }
    return charts


def load_run_charts(run_path) -> dict[str, dict]:
    """历史摘要读取交互图；与 add_history_routes 的 summary 共用同一契约。

    只读 results/ 顶层 <stem>.chart.json，校验 schema、chart_id、static_name 与文件边界；
    旧路由据此补充 charts 字段，避免各实验自行解析 JSON。
    """
    return _load_charts(Path(run_path).resolve())


def chart_export_file(run_path, chart_id: str, format: Literal["png", "pdf"]) -> Path:
    """导出交互图对应的静态 PNG/PDF；不存在时抛 404，由调用方注册为下载路由。"""
    if not _CHART_ID_PATTERN.fullmatch(chart_id):
        raise HTTPException(404, "图表不存在")
    results = _chart_results_directory(Path(run_path).resolve())
    artifact = _chart_file(results, f"{chart_id}.{format}") if results is not None else None
    if artifact is None:
        raise HTTPException(404, "图表静态文件不存在，请先重新分析")
    return artifact


def run_summary(service, run_id: str, *, config_reader=read_config):
    path = service.run_directory(run_id, allow_running=True)
    config = config_reader(path / "experiment_config.yaml")
    parameters = config.get("parameters", {})
    if not isinstance(parameters, dict):
        raise HTTPException(422, "运行参数快照必须为映射")
    try:
        state = read_state(path / "analysis_state.json")
    except (OSError, ValueError) as exc:
        raise HTTPException(422, "分析阶段记录无法读取") from exc
    if state is not None and (not isinstance(state, dict) or not isinstance(state.get("summary", {}), dict)):
        raise HTTPException(422, "分析阶段记录必须为映射")
    summary = (state or {}).get("summary", {})
    analysis_status = summary.get("status") or config.get("analysis_status") or "not_started"
    analysis_error = summary.get("error", "") if summary.get("status") else config.get("analysis_error", "")
    artifacts = {}
    try:
        artifact_paths = sorted((path / "results").glob("*"))
    except (OSError, RuntimeError):
        artifact_paths = []
    for artifact in artifact_paths:
        try:
            resolved = artifact.resolve(strict=True)
            if not artifact.is_file() or path not in resolved.parents:
                continue
            name = artifact.relative_to(path).as_posix()
            modified = artifact.stat().st_mtime_ns
        except (OSError, RuntimeError):
            continue
        artifacts[name] = (
            f"/api/experiments/{service.adapter.id}/runs/{quote(run_id, safe='')}/files/"
            f"{quote(name, safe='/')}?v={modified}"
        )
    return {
        **run_item(path, config),
        "analysis_status": str(analysis_status),
        "analysis_error": str(analysis_error or ""),
        "parameters": parameters,
        "artifacts": artifacts,
        "charts": _load_charts(path),
    }


class RunHistoryGate:
    """按实验声明的 run_format 追加原始资格判定；须排在 WorkflowSessionService 之前。"""

    run_history: RunHistory | None = None

    def run_directory(self, run_id, *, allow_running=False):
        path = super().run_directory(run_id, allow_running=allow_running)
        if self.run_history is None:
            return path
        config = read_config(path / "experiment_config.yaml")
        identity = self.run_history.run_format
        reason = identity.format_block_reason(config) if allow_running else identity.analysis_block_reason(config)
        if reason:
            raise HTTPException(422, reason)
        return path


def add_history_routes(router: APIRouter, service) -> APIRouter:
    """只读历史路由；响应模型、分页上限与产物 URL 由公共实现统一保持。"""

    @router.get("/runs", response_model=WorkflowRuns)
    def runs(request: Request, limit: int = Query(50, ge=1, le=500), offset: int = Query(0, ge=0)):
        return list_runs(service, limit, offset, refresh=history_refresh_requested(request))

    @router.get("/runs/{run_id}/summary", response_model=WorkflowRunSummary)
    def summary(run_id: str):
        value = run_summary(service, run_id)
        history = getattr(service, "run_history", None)
        if history is not None and history.historical_parameters is not None:
            path = service.run_directory(run_id, allow_running=True)
            try:
                value["parameters"] = history.historical_parameters(read_config(path / "experiment_config.yaml"))
            except (OSError, KeyError, TypeError, ValueError) as exc:
                raise HTTPException(422, f"历史参数迁移失败：{exc}") from exc
        return value

    @router.get("/runs/{run_id}/charts/{chart_id}/export")
    def chart_export(run_id: str, chart_id: str, format: Literal["png", "pdf"]):
        path = service.run_directory(run_id, allow_running=True)
        return artifact_response(chart_export_file(path, chart_id, format))

    return router
