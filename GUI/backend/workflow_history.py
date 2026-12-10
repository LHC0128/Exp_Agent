"""分步实验的只读运行列表和历史参数快照。"""

from contextvars import ContextVar
from dataclasses import dataclass
import hashlib
import json
import os
import re
from pathlib import Path
from threading import Lock
from types import SimpleNamespace
from typing import Any, Callable, Literal
from urllib.parse import quote
from uuid import uuid4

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
# 列表批量读取期间的有效数据目录：避免每个运行目录重算 data_root()（含硬件门控与路径解析）。
_LIST_BASE: ContextVar[Path | None] = ContextVar("history_list_base", default=None)
_HistoryFingerprint = tuple[tuple[str, int, int], ...]
# 落盘索引的结构版本；条目结构或落盘格式变化时递增，旧索引自动失效重建。
_HISTORY_INDEX_VERSION = 1
_HISTORY_INDEX_DIRECTORY = Path("tmp") / "history-index"


@dataclass
class _HistoryCacheEntry:
    fingerprint: _HistoryFingerprint
    items: dict[str, tuple[int, int, dict[str, str] | None]]


_HistoryCacheKey = tuple[Path, int, str]
_HISTORY_CACHE: dict[_HistoryCacheKey, _HistoryCacheEntry] = {}
_HISTORY_CACHE_GUARD = Lock()
_HISTORY_LOCKS: dict[Path, Lock] = {}
_HISTORY_INDEX_FILES: set[Path] = set()
HISTORY_REFRESH_HEADER = "X-History-Refresh"


def history_refresh_requested(request: Request) -> bool:
    return request.headers.get(HISTORY_REFRESH_HEADER) == "1"


def history_list_base() -> Path | None:
    """批量列表读取期间已解析的数据目录；其他调用返回 None。"""
    return _LIST_BASE.get()


def clear_history_cache(*, remove_index: bool = True) -> None:
    """清空内存快照；remove_index 为真时连落盘索引一起删除（测试与手工排查用）。"""
    with _HISTORY_CACHE_GUARD:
        _HISTORY_CACHE.clear()
        index_files = list(_HISTORY_INDEX_FILES)
        _HISTORY_INDEX_FILES.clear()
    if not remove_index:
        return
    for path in index_files:
        try:
            path.unlink()
        except OSError:
            pass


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


def _history_index_path(root: Path, base: Path, namespace: str = "") -> Path:
    """索引文件名包含缓存命名空间：同一数据目录可按实验并存多套限制不同的快照。"""
    key = os.path.normcase(str(base))
    if namespace:
        key += "\0" + namespace
    digest = hashlib.sha1(key.encode("utf-8")).hexdigest()[:16]
    return root / _HISTORY_INDEX_DIRECTORY / f"{digest}.json"


def _read_history_index(path: Path, base: Path) -> dict[str, tuple[int, int, dict[str, str] | None]] | None:
    """读取上次的运行摘要；版本、路径或结构不符时当作没有索引，按全量重建。"""
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if (not isinstance(payload, dict) or payload.get("version") != _HISTORY_INDEX_VERSION
            or payload.get("base") != str(base) or not isinstance(payload.get("entries"), dict)):
        return None
    previous = {}
    for name, value in payload["entries"].items():
        if not isinstance(value, list) or len(value) != 3:
            return None
        mtime_ns, size, item = value
        if type(mtime_ns) is not int or type(size) is not int:
            return None
        if item is not None and (not isinstance(item, dict)
                                 or not all(isinstance(item.get(key), str) for key in ("run_id", "timestamp", "run_tag", "completion_status"))):
            return None
        previous[name] = (mtime_ns, size, item)
    return previous


def _write_history_index(path: Path, base: Path, items) -> None:
    """原子写索引；写不成只是少了下次启动的加速，不影响列表正确性。"""
    payload = dict(version=_HISTORY_INDEX_VERSION, base=str(base),
                   entries={name: [mtime_ns, size, item] for name, (mtime_ns, size, item) in items.items()})
    temporary = path.with_name(f".{path.name}.{uuid4().hex}.tmp")
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        os.replace(temporary, path)
    except OSError:
        try:
            temporary.unlink()
        except OSError:
            pass


def _run_modified_at(run_path: Path) -> float:
    try:
        return run_path.stat().st_mtime
    except OSError:
        return 0.0


def _artifact_names(run_path: Path) -> list[str]:
    try:
        results = run_path / "results"
        if not results.is_dir():
            return []
        return [item.name for item in results.iterdir() if item.is_file()]
    except OSError:
        return []


def _history_config_reader(reader=None) -> Callable[[Path], dict[str, Any]]:
    """把各实验的配置读取函数统一成“读不到即 HTTPException”的列表读取器。"""
    if reader is None:
        return read_config

    def read(path: Path) -> dict[str, Any]:
        try:
            config = reader(path)
        except FileNotFoundError as exc:
            raise HTTPException(404, "运行配置不存在") from exc
        except (OSError, ValueError, yaml.YAMLError) as exc:
            raise HTTPException(422, "运行配置无法读取") from exc
        if not isinstance(config, dict):
            raise HTTPException(422, "运行配置无法读取")
        return config

    return read


@dataclass(frozen=True, slots=True)
class RunHistoryRules:
    """一个实验的运行历史资格：进入列表（原始格式）与可发起独立分析两级判定。"""

    list_reason: Callable[[Any], str]
    analysis_reason: Callable[[Any], str]
    config_reader: Callable[[Path], dict[str, Any]]

    def block_reason(self, config: Any, *, allow_running: bool) -> str:
        """列表只校验原始格式，详情与分析还要校验可分析性。"""
        return (self.list_reason if allow_running else self.analysis_reason)(config)

    @classmethod
    def from_run_format(cls, identity, config_reader=None) -> "RunHistoryRules":
        return cls(identity.format_block_reason, identity.analysis_block_reason,
                   _history_config_reader(config_reader))

    @classmethod
    def from_new_run_format(cls, identity) -> "RunHistoryRules":
        """新格式实验按 is_new_run 列入，旧格式仍可查看诊断但不进入列表。"""
        def list_reason(config):
            return "" if identity.is_new_run(config) else "不是当前格式的新运行"
        return cls(list_reason, identity.analysis_block_reason, _history_config_reader())

    @classmethod
    def from_analysis(cls, analysis_reason) -> "RunHistoryRules":
        """原始格式不设限、只用独立分析器自身判据的实验。"""
        return cls(lambda _config: "", analysis_reason, _history_config_reader())

    @classmethod
    def unconstrained(cls) -> "RunHistoryRules":
        return cls(lambda _config: "", lambda _config: "", _history_config_reader())


def _history_page(items, limit, offset, *, base: Path | None = None, by_modified: bool = False,
                  decorate: Callable[[Path, dict[str, Any]], dict[str, Any]] | None = None):
    valid = [item for _, _, item in items.values() if item is not None]
    if by_modified and base is not None:
        valid.sort(key=lambda item: _run_modified_at(base / item["run_id"]), reverse=True)
    else:
        valid.sort(key=lambda item: item["run_id"], reverse=True)
    page = valid[offset:offset + limit]
    if decorate is not None and base is not None:
        page = [decorate(base / item["run_id"], item) for item in page]
    return dict(runs=[dict(item) for item in page], total=len(valid))


_TOP_LEVEL_KEY = re.compile(rb"(?m)^([A-Za-z_][A-Za-z0-9_-]*):")


def _history_config_text(raw: bytes) -> str | None:
    """仅保留参数与顶层标量；旧格式、异常标签或非标准布局回退完整解析。"""
    matches = list(_TOP_LEVEL_KEY.finditer(raw))
    if not matches or matches[0].start() != 0:
        return None
    keys = {match.group(1) for match in matches}
    if b"raw_format_version" not in keys or b"!!python" in raw or re.search(rb":\s*!", raw):
        return None
    selected = []
    for index, match in enumerate(matches):
        end = matches[index + 1].start() if index + 1 < len(matches) else len(raw)
        block = raw[match.start():end]
        key, _, remainder = block.partition(b":")
        lines = remainder.split(b"\n", 3)
        value = lines[0].strip() if lines else b""
        nested = any(line.strip() for line in lines[1:3])
        if key == b"parameters" or not nested or value.startswith((b"|", b">")):
            selected.append(block)
    return b"".join(selected).decode("utf-8")


def read_config(path: Path, *, loader=None) -> dict[str, Any]:
    cached = _LIST_CONFIGS.get()
    key = (path, id(loader))
    if cached is not None and key in cached:
        return cached[key]
    try:
        raw = path.read_bytes()
        text = None
        # 列表资格只依赖身份、格式、状态与参数快照；大体积设备/接线/波形快照留到详情读取。
        if cached is not None and loader is None:
            text = _history_config_text(raw)
        yaml_loader = loader or getattr(yaml, "CSafeLoader", yaml.SafeLoader)
        if text is None:
            config = yaml.load(raw.decode("utf-8"), Loader=yaml_loader)
        else:
            try:
                config = yaml.load(text, Loader=yaml_loader)
            except yaml.YAMLError:
                # 标量引用到被跳过快照中的锚点时，完整格式仍然有效。
                config = yaml.load(raw.decode("utf-8"), Loader=yaml_loader)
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


class DefinitionHistoryService:
    """把实验定义适配成 list_runs 需要的只读来源；不启动会话、不持有任务。

    资格规则全部来自 RunHistoryRules，与按实验历史共用同一判定入口。
    """

    def __init__(self, root, definition, rules: RunHistoryRules):
        self._root = Path(root)
        self.definition = definition
        self.rules = rules
        self.adapter = SimpleNamespace(id=definition.id, data_type=definition.data_type)

    def root(self) -> Path:
        return self._root

    def run_directory(self, run_id: str, *, allow_running: bool = False) -> Path:
        base = history_list_base() or (data_root(self._root) / self.adapter.data_type).resolve()
        path = (base / str(run_id)).resolve()
        if path.parent != base or not path.is_dir():
            raise HTTPException(404, "运行目录不存在")
        config = self.rules.config_reader(path / "experiment_config.yaml")
        if config.get("experiment_id") not in (None, self.adapter.id):
            raise HTTPException(422, "运行目录与实验不匹配")
        if reason := self.rules.block_reason(config, allow_running=allow_running):
            raise HTTPException(422, reason)
        return path


def list_runs(service, limit: int, offset: int, *, config_reader=read_config, refresh: bool = False,
              namespace: str = "", by_modified: bool = False,
              decorate: Callable[[Path, dict[str, Any]], dict[str, Any]] | None = None):
    """运行列表：目录指纹是唯一有效性依据，未变化的运行一律复用摘要。

    内存快照与 tmp/history-index 落盘索引都按 (目录名, 配置 mtime, 配置大小) 校验，
    因此同一份未变化的运行只解析一次；进程重启后从索引直接装配列表，
    refresh 只跳过内存快照，仍复用落盘索引里未变化的条目。
    namespace 区分同一数据目录上限制不同的快照；by_modified/decorate 供通用运行列表
    在分页后补充修改时间排序与产物、分析资格，按实验历史保持原有顺序与响应。
    """
    root = Path(service.root())
    base = (data_root(root) / service.adapter.data_type).resolve()
    cache_key = (base, id(config_reader), namespace)
    fingerprint = _history_fingerprint(base)
    entry = _cached_history(cache_key)
    if not refresh and entry is not None and entry.fingerprint == fingerprint:
        return _history_page(entry.items, limit, offset, base=base, by_modified=by_modified, decorate=decorate)

    # 同一实验的并发未命中只更新一次；新增或变化的目录单独重读，未变化目录复用摘要。
    with _history_lock(base):
        fingerprint = _history_fingerprint(base)
        entry = _cached_history(cache_key)
        if not refresh and entry is not None and entry.fingerprint == fingerprint:
            return _history_page(entry.items, limit, offset, base=base, by_modified=by_modified, decorate=decorate)
        index_path = _history_index_path(root, base, namespace)
        previous = _read_history_index(index_path, base)
        base_token = _LIST_BASE.set(base)
        try:
            if previous is None:
                items = _load_history_items(service, base, config_reader, fingerprint)
            else:
                items = _reconcile_history_items(service, base, config_reader, previous, fingerprint)
        finally:
            _LIST_BASE.reset(base_token)
        with _HISTORY_CACHE_GUARD:
            _HISTORY_CACHE[cache_key] = _HistoryCacheEntry(fingerprint, items)
            _HISTORY_INDEX_FILES.add(index_path)
        _write_history_index(index_path, base, items)
    return _history_page(items, limit, offset, base=base, by_modified=by_modified, decorate=decorate)


def list_definition_runs(root, definition, rules: RunHistoryRules | None, limit: int, offset: int, *,
                         refresh: bool = False):
    """通用运行列表：与按实验历史共用 list_runs 缓存与资格判定。

    只对当前页补充结果文件、分析资格与修改时间；按修改时间倒序分页保持通用历史约定。
    """
    page_size = max(1, min(limit, 200))
    page_start = max(0, offset)
    if definition is None:
        return {"total": 0, "offset": page_start, "limit": page_size, "runs": []}
    rules = rules or RunHistoryRules.unconstrained()
    service = DefinitionHistoryService(root, definition, rules)

    def decorate(path: Path, item: dict[str, Any]) -> dict[str, Any]:
        can_analyze = definition.analysis_runner is not None
        if can_analyze:
            try:
                config = rules.config_reader(path / "experiment_config.yaml")
            except HTTPException:
                can_analyze = False
            else:
                can_analyze = not rules.analysis_reason(config)
        return {
            "id": item["run_id"],
            "experiment_id": definition.id,
            "experiment_title": definition.title,
            "path": str(path),
            "artifacts": _artifact_names(path),
            "can_analyze": can_analyze,
            "modified_at": _run_modified_at(path),
        }

    page = list_runs(service, page_size, page_start, config_reader=rules.config_reader, refresh=refresh,
                     namespace=f"api-runs:{definition.id}", by_modified=True, decorate=decorate)
    return {"total": page["total"], "offset": page_start, "limit": page_size, "runs": page["runs"]}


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
        rules = RunHistoryRules.from_run_format(self.run_history.run_format)
        if reason := rules.block_reason(config, allow_running=allow_running):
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
