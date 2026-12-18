"""分步实验的只读运行列表和历史参数快照。"""

from contextvars import ContextVar
from dataclasses import dataclass
from datetime import datetime
import hashlib
import json
import os
import re
from pathlib import Path
from threading import Lock
from typing import TYPE_CHECKING, Any, Callable, Literal
from urllib.parse import quote

import yaml
from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import JSONResponse
from pydantic import Field
from lab_workflows import agent_readout, agent_views
from lab_workflows.experiments import get_experiment
from lab_workflows.experiments.contracts import KEEP_HISTORY_PARAMETERS, AgentReadout, RunHistory
from lab_workflows.workflow_state import read_state

from .file_responses import artifact_response
from .schemas import StrictModel
from lab_workflows.common import DataRootNotConfigured, atomic_write, data_root


class WorkflowRunItem(StrictModel):
    run_id: str
    timestamp: str
    run_tag: str
    completion_status: str


class WorkflowRunListEntry(WorkflowRunItem):
    """按实验历史列表条目：结果文件顶层文件名，供前端判定可叠加与待分析。"""

    artifacts: list[str] = Field(default_factory=list)


class WorkflowRuns(StrictModel):
    runs: list[WorkflowRunListEntry]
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


@dataclass(frozen=True)
class CompactViewQuery:
    view: Literal["default", "compact"] = "default"


@dataclass(frozen=True)
class CompactRunListQuery(CompactViewQuery):
    parameters: list[str] | None = None


@dataclass(frozen=True)
class CompactSummaryQuery(CompactViewQuery):
    metrics: list[str] | None = None
    parameters: list[str] | None = None


@dataclass(frozen=True)
class CompactAnalysisQuery(CompactViewQuery):
    table: str | None = None
    columns: list[str] | None = None
    limit: int = agent_views.TABLE_LIMIT_DEFAULT
    offset: int = 0


def compact_view_query(
    view: Literal["default", "compact"] = "default",
) -> CompactViewQuery:
    return CompactViewQuery(view=view)


def compact_run_list_query(
    view: Literal["default", "compact"] = "default",
    parameters: list[str] | None = Query(
        default=None, description="view=compact 时给每个运行附这些历史参数的取值，可重复"
    ),
) -> CompactRunListQuery:
    return CompactRunListQuery(view=view, parameters=parameters)


def compact_analysis_query(
    view: Literal["default", "compact"] = "default",
    table: str | None = Query(
        default=None, description="view=compact 时按声明表名或 summary 点路径取一张记录表"
    ),
    columns: list[str] | None = Query(default=None, description="取表的列，可重复；省略取声明列或全部列"),
    limit: int = Query(agent_views.TABLE_LIMIT_DEFAULT, ge=1, le=agent_views.TABLE_LIMIT_MAX),
    offset: int = Query(0, ge=0),
) -> CompactAnalysisQuery:
    return CompactAnalysisQuery(view=view, table=table, columns=columns, limit=limit, offset=offset)


def compact_summary_query(
    view: Literal["default", "compact"] = "default",
    metrics: list[str] | None = Query(default=None),
    parameters: list[str] | None = Query(default=None),
) -> CompactSummaryQuery:
    return CompactSummaryQuery(view=view, metrics=metrics, parameters=parameters)


def compact_run_list_response(
    experiment_id: str,
    raw_payload: Any,
    query: CompactViewQuery,
    *,
    limit: int,
    offset: int,
    parameters_of: Callable[[str], Any] | None = None,
) -> JSONResponse | None:
    """view=compact 时返回共享投影的 JSONResponse；默认视图返回 None。

    实验 readout 声明了当前分析版本时顶层附 ``analysis_version_current``，与各运行的
    ``analysis_version`` 对照即可筛出要按当前版本重跑的运行。
    请求了 ``parameters`` 时经 ``parameters_of(run_id)`` 取各运行的历史参数快照（与 /summary 同源），
    附 ``parameters``（快照里有的键）、``parameters_missing``（快照里没有的键）；单个运行读不出时
    附 ``parameters_error``，不让整页失败。
    """
    if query.view != "compact":
        return None
    names = None
    if isinstance(query, CompactRunListQuery):
        try:
            names = agent_views.validate_parameter_names(query.parameters)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
        if names is not None and parameters_of is None:
            raise HTTPException(422, "该实验的运行列表不支持按参数列出，请逐个运行查询 summary 的 parameters")
    readout = _declared_readout(experiment_id)
    if readout is not None and readout.analysis_version is not None and isinstance(raw_payload, dict):
        raw_payload = {**raw_payload, "analysis_version_current": readout.analysis_version}
    try:
        content = agent_views.project_run_list_response(
            raw_payload, experiment_id=experiment_id, limit=limit, offset=offset
        )
    except ValueError as exc:
        raise HTTPException(500, f"运行列表投影失败：{exc}") from exc
    _attach_durations(experiment_id, content.get("runs") or [])
    if names is not None:
        _attach_parameters(content.get("runs") or [], names, parameters_of)
    return JSONResponse(content=content)


def _attach_parameters(runs: list[dict[str, Any]], names: list[str], parameters_of: Callable[[str], Any]) -> None:
    for entry in runs:
        try:
            values = parameters_of(entry["run_id"])
        except HTTPException as exc:
            entry["parameters_error"] = str(exc.detail)
            continue
        except (OSError, KeyError, TypeError, ValueError) as exc:
            entry["parameters_error"] = str(exc) or type(exc).__name__
            continue
        if not isinstance(values, dict):
            entry["parameters_error"] = "运行参数快照必须为映射"
            continue
        entry["parameters"] = {name: values[name] for name in names if name in values}
        if missing := [name for name in names if name not in values]:
            entry["parameters_missing"] = missing


def history_run_parameters(service, run_id: str, *, config_reader=None) -> dict[str, Any]:
    """单个运行的历史参数快照，取法与各 /summary 路由的 ``parameters`` 相同，不读产物与图表。

    实验声明了 ``run_history.historical_parameters`` 时按它从配置还原；会话工厂实验的
    ``summary_parameters`` 钩子返回迁移结果时用它；其余取配置里的 ``parameters``。最后按当前模型迁移。
    """
    reader = config_reader or read_config
    path = service.run_directory(run_id, allow_running=True)
    config = reader(path / "experiment_config.yaml") or {}
    history = getattr(service, "run_history", None)
    if history is not None and history.historical_parameters is not None:
        parameters = history.historical_parameters(config)
    else:
        parameters = config.get("parameters", {})
        hook = getattr(service, "summary_parameters", None)
        if hook is not None and (migrated := hook(path)) is not KEEP_HISTORY_PARAMETERS:
            parameters = migrated
    if not isinstance(parameters, dict):
        raise ValueError("运行参数快照必须为映射")
    return service_history_parameters(service, parameters, config.get("schema_version", 1))


_RUN_START = re.compile(r"(\d{4}_\d{6})")


def _attach_durations(experiment_id: str, runs: list[dict[str, Any]]) -> None:
    """给运行条目附 duration_s：运行目录名里的开始时刻到 acquisition_state.json 最后写入的秒数。

    采集会话在结束时写这份状态，间隔即采集耗时，供 agent 规划下一轮；没有状态文件的旧运行不附，
    未配置数据根（开发目录）时没有运行目录可读，也不附。
    """
    try:
        root = data_root() / get_experiment(experiment_id).data_type
    except (KeyError, DataRootNotConfigured):
        return
    for entry in runs:
        match = _RUN_START.match(entry["run_id"])
        state = root / entry["run_id"] / "acquisition_state.json"
        if match is None or not state.is_file():
            continue
        finished = datetime.fromtimestamp(state.stat().st_mtime)
        started = datetime.strptime(f"{finished.year}{match.group(1)}", "%Y%m%d_%H%M%S")
        seconds = (finished - started).total_seconds()
        if seconds >= 0:
            entry["duration_s"] = round(seconds)


def _declared_readout(experiment_id: str) -> AgentReadout | None:
    """实验在注册表里的 readout 声明；未知或无声明返回 None。"""
    try:
        return get_experiment(experiment_id).readout
    except KeyError:
        return None


def compact_analysis_response(
    service: Any, run_id: str, query: CompactAnalysisQuery,
) -> JSONResponse | None:
    """view=compact 时返回分析状态紧凑视图（含 readout 与可选取表）；默认视图返回 None。

    快照取自 ``service.analysis_view``（经默认视图响应模型补齐缺省字段），与默认视图同源。
    查询参数非法 422；表或列不存在 404（带可取表/现有列提示）；``analysis_state`` 的 409/422 原样透传。
    """
    if query.view != "compact":
        if query.table is not None or query.columns is not None:
            raise HTTPException(422, "table/columns 只能与 view=compact 一起使用")
        return None
    if query.table is None:
        if query.columns is not None:
            raise HTTPException(422, "columns 需要同时指定 table")
    else:
        try:
            agent_views.validate_table_query(query.table, query.columns, query.limit, query.offset)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
    experiment_id = service.adapter.id
    snapshot = service.analysis_view(run_id)
    try:
        projected, summary = agent_views.project_analysis_payload(experiment_id, run_id, snapshot)
    except ValueError as exc:
        raise HTTPException(500, f"分析状态投影失败：{exc}") from exc
    try:
        content = agent_readout.compact_analysis(
            projected, summary, readout=_declared_readout(experiment_id), table=query.table,
            columns=query.columns, limit=query.limit, offset=query.offset,
        )
    except LookupError as exc:
        raise HTTPException(404, str(exc.args[0] if exc.args else exc)) from exc
    return JSONResponse(content=content)


def _analysis_source_for_compact(service: Any, experiment_id: str, run_id: str):
    if service is None or getattr(service, "analysis_workflow", None) is None:
        raise HTTPException(404, "Not Found")
    try:
        snapshot = service.analysis_view(run_id)
    except HTTPException as exc:
        if exc.status_code in (409, 422):
            headers = exc.headers or {}
            error_code = headers.get("X-Error-Code") or headers.get("x-error-code")
            return None, {
                "status": exc.status_code,
                "detail": exc.detail,
                "error_code": error_code,
            }
        raise
    try:
        projected, summary = agent_views.project_analysis_payload(
            experiment_id, run_id, snapshot
        )
    except ValueError as exc:
        raise HTTPException(500, f"分析状态投影失败：{exc}") from exc
    return {"state": projected, "summary": summary}, None


def compact_run_summary_response(
    service: Any,
    experiment_id: str,
    run_id: str,
    raw_payload: Any,
    query: CompactSummaryQuery,
    *,
    runtime_services: tuple[Any, ...] | None = None,
) -> JSONResponse | None:
    """view=compact 时在服务端完成摘要/指标/参数投影；默认视图返回 None。

    实验声明了 readout 时附 ``readout``：取自同一分析快照，未通过 ``--metric`` 同款完整性检查时
    各项 ``status=blocked`` 并给原因；没有独立分析器的实验也按 blocked 返回，不让摘要失败。
    请求了历史参数时 readout 用精简形（去掉 meaning 与 source）。
    """
    if query.view != "compact":
        return None
    try:
        metric_paths = agent_views.validate_metric_paths(query.metrics)
        parameter_names = agent_views.validate_parameter_names(query.parameters)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    readout = _declared_readout(experiment_id)
    analysis = None
    analysis_error = None
    if metric_paths is not None or readout is not None:
        if service is None and runtime_services:
            service = next(
                (
                    item
                    for item in runtime_services
                    if getattr(getattr(item, "adapter", None), "id", None) == experiment_id
                ),
                None,
            )
        if metric_paths is None and getattr(service, "analysis_workflow", None) is None:
            analysis_error = {"status": 404, "detail": "该实验没有独立离线分析状态", "error_code": None}
        else:
            analysis, analysis_error = _analysis_source_for_compact(service, experiment_id, run_id)
    if hasattr(raw_payload, "model_dump"):
        raw_payload = raw_payload.model_dump()
    try:
        content = agent_views.project_run_summary(
            experiment_id,
            run_id,
            raw_payload,
            metrics=metric_paths,
            parameters=parameter_names,
            analysis=analysis,
            analysis_error=analysis_error,
        )
    except ValueError as exc:
        raise HTTPException(500, f"运行摘要投影失败：{exc}") from exc
    if readout is not None:
        items = agent_readout.run_readout(
            readout, content, raw_payload, analysis=analysis, analysis_error=analysis_error,
        )
        content["readout"] = items if parameter_names is None else agent_views.brief_readout(items)
    return JSONResponse(content=content)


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


_HistoryCacheKey = tuple[Path, int]
_HISTORY_CACHE: dict[_HistoryCacheKey, _HistoryCacheEntry] = {}
_HISTORY_CACHE_GUARD = Lock()
_HISTORY_LOCKS: dict[Path, Lock] = {}
_HISTORY_INDEX_FILES: set[Path] = set()
# 紧凑列表的分析记录：运行目录 → ((分析状态文件戳, 配置文件戳), 字段)；文件戳为 (mtime_ns, size)。
_ANALYSIS_FIELDS: dict[Path, tuple[tuple[tuple[int, int] | None, tuple[int, int] | None], dict[str, str]]] = {}
_ANALYSIS_FIELDS_LIMIT = 4096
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
        _ANALYSIS_FIELDS.clear()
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


def _history_index_path(root: Path, base: Path) -> Path:
    """按数据目录命名索引文件；同一目录的运行摘要只有一套。"""
    digest = hashlib.sha1(os.path.normcase(str(base)).encode("utf-8")).hexdigest()[:16]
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
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        atomic_write(path, json.dumps(payload, ensure_ascii=False), fsync=False)
    except OSError as exc:
        # 索引只是加速缓存；写失败时下次重新扫描目录，列表结果不变。
        print(f"[警告] 历史索引写入失败，下次将重新扫描：{exc}", flush=True)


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


def _history_page(items, limit, offset, *, base: Path | None = None,
                  decorate: Callable[[Path, dict[str, Any]], dict[str, Any]] | None = None):
    valid = [item for _, _, item in items.values() if item is not None]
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


def list_runs(service, limit: int, offset: int, *, config_reader=read_config, refresh: bool = False,
              decorate: Callable[[Path, dict[str, Any]], dict[str, Any]] | None = None):
    """运行列表：目录指纹是唯一有效性依据，未变化的运行一律复用摘要。

    内存快照与 tmp/history-index 落盘索引都按 (目录名, 配置 mtime, 配置大小) 校验，
    因此同一份未变化的运行只解析一次；进程重启后从索引直接装配列表，
    refresh 只跳过内存快照，仍复用落盘索引里未变化的条目。
    decorate 在分页后补充列表专属字段，按实验历史保持既有顺序与响应。
    """
    root = Path(service.root())
    base = (data_root(root) / service.adapter.data_type).resolve()
    cache_key = (base, id(config_reader))
    fingerprint = _history_fingerprint(base)
    entry = _cached_history(cache_key)
    if not refresh and entry is not None and entry.fingerprint == fingerprint:
        return _history_page(entry.items, limit, offset, base=base, decorate=decorate)

    # 同一实验的并发未命中只更新一次；新增或变化的目录单独重读，未变化目录复用摘要。
    with _history_lock(base):
        fingerprint = _history_fingerprint(base)
        entry = _cached_history(cache_key)
        if not refresh and entry is not None and entry.fingerprint == fingerprint:
            return _history_page(entry.items, limit, offset, base=base, decorate=decorate)
        index_path = _history_index_path(root, base)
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
    return _history_page(items, limit, offset, base=base, decorate=decorate)


def add_artifacts(path: Path, item: dict[str, Any]) -> dict[str, Any]:
    """按实验历史列表补充运行目录 results/ 顶层文件名；不改分页与其他字段。"""
    return {**item, "artifacts": _artifact_names(path)}


def _file_stamp(path: Path) -> tuple[int, int] | None:
    try:
        stat = path.stat()
    except OSError:
        return None
    return stat.st_mtime_ns, stat.st_size


def _read_analysis_fields(run_path: Path, config_reader) -> dict[str, str]:
    try:
        state = read_state(run_path / "analysis_state.json")
    except (OSError, ValueError):
        return {}
    if state is not None and not isinstance(state, dict):
        return {}
    summary = (state or {}).get("summary", {})
    if not isinstance(summary, dict):
        return {}
    status = summary.get("status")
    if not status:
        token = _LIST_CONFIGS.set({})
        try:
            status = config_reader(run_path / "experiment_config.yaml").get("analysis_status")
        except HTTPException:
            return {}
        finally:
            _LIST_CONFIGS.reset(token)
    fields = {"analysis_status": str(status or "not_started")}
    version = summary.get("analysis_version")
    if isinstance(version, str) and version:
        fields["analysis_version"] = version
    return fields


def run_analysis_fields(run_path: Path, config_reader=read_config) -> dict[str, str]:
    """运行列表用的分析记录：``analysis_status`` 与（有记录时）``analysis_version``。

    状态取 analysis_state.json 的 summary.status，缺失时回退配置里的 analysis_status，都没有为 not_started，
    与单运行摘要同一口径；版本取 summary.analysis_version。只读已落盘的记录、不核对输入指纹，
    按两个文件的 (mtime, size) 缓存；记录读不出时返回空字典，该运行在列表里不带这两个字段。
    """
    stamp = (_file_stamp(run_path / "analysis_state.json"), _file_stamp(run_path / "experiment_config.yaml"))
    with _HISTORY_CACHE_GUARD:
        cached = _ANALYSIS_FIELDS.get(run_path)
    if cached is not None and cached[0] == stamp:
        return cached[1]
    fields = _read_analysis_fields(run_path, config_reader)
    with _HISTORY_CACHE_GUARD:
        if len(_ANALYSIS_FIELDS) >= _ANALYSIS_FIELDS_LIMIT:
            _ANALYSIS_FIELDS.clear()
        _ANALYSIS_FIELDS[run_path] = (stamp, fields)
    return fields


def list_history_runs(service, limit: int, offset: int, *, config_reader=read_config, refresh: bool = False,
                      analysis: bool = False):
    """按实验历史列表：统一补充产物文件名，供前端判定可叠加与待分析。

    analysis 为真时（紧凑视图）分页后另补 ``run_analysis_fields``，默认视图的响应模型不变。
    """
    decorate = add_artifacts
    if analysis:
        def decorate(path: Path, item: dict[str, Any]) -> dict[str, Any]:
            return {**add_artifacts(path, item), **run_analysis_fields(path, config_reader)}
    return list_runs(service, limit, offset, config_reader=config_reader, refresh=refresh,
                     decorate=decorate)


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
        if (not isinstance(title, str) or not isinstance(option, dict) or not isinstance(static_name, str)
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


def migrate_history_parameters(params_type, parameters, schema_version=1):
    """按参数模型的兼容规则迁移历史快照；不读取当前默认值。"""
    if params_type is None or not hasattr(params_type, "migrate_history_external"):
        return parameters
    return params_type.migrate_history_external(parameters, schema_version)


def service_history_parameters(service, parameters, schema_version=1):
    """按会话服务当前实验模型迁移历史参数。"""
    adapter = getattr(service, "adapter", None)
    return migrate_history_parameters(getattr(adapter, "params_type", None), parameters, schema_version)


def run_summary(service, run_id: str, *, config_reader=read_config):
    path = service.run_directory(run_id, allow_running=True)
    config = config_reader(path / "experiment_config.yaml")
    parameters = config.get("parameters", {})
    if not isinstance(parameters, dict):
        raise HTTPException(422, "运行参数快照必须为映射")
    try:
        parameters = service_history_parameters(service, parameters, config.get("schema_version", 1))
    except (KeyError, TypeError, ValueError) as exc:
        raise HTTPException(422, f"历史参数迁移失败：{exc}") from exc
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


if TYPE_CHECKING:
    from .workflow_sessions import WorkflowSessionService

    # 资格门混入类只与 WorkflowSessionService 组合，类型检查时按其子类看待。
    _SessionBase = WorkflowSessionService
else:
    _SessionBase = object


class RunHistoryGate(_SessionBase):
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
    def runs(
        request: Request,
        limit: int = Query(50, ge=1, le=500),
        offset: int = Query(0, ge=0),
        query: CompactRunListQuery = Depends(compact_run_list_query),
    ):
        value = list_history_runs(service, limit, offset, refresh=history_refresh_requested(request),
                                  analysis=query.view == "compact")
        compact = compact_run_list_response(
            service.adapter.id, value, query, limit=limit, offset=offset,
            parameters_of=lambda run_id: history_run_parameters(service, run_id),
        )
        return compact if compact is not None else value

    @router.get("/runs/{run_id}/summary", response_model=WorkflowRunSummary)
    def summary(
        run_id: str,
        query: CompactSummaryQuery = Depends(compact_summary_query),
    ):
        value = run_summary(service, run_id)
        history = getattr(service, "run_history", None)
        if history is not None and history.historical_parameters is not None:
            path = service.run_directory(run_id, allow_running=True)
            try:
                config = read_config(path / "experiment_config.yaml")
                value["parameters"] = service_history_parameters(
                    service, history.historical_parameters(config), config.get("schema_version", 1))
            except (OSError, KeyError, TypeError, ValueError) as exc:
                raise HTTPException(422, f"历史参数迁移失败：{exc}") from exc
        compact = compact_run_summary_response(
            service, service.adapter.id, run_id, value, query
        )
        return compact if compact is not None else value

    @router.get("/runs/{run_id}/charts/{chart_id}/export")
    def chart_export(run_id: str, chart_id: str, format: Literal["png", "pdf"]):
        path = service.run_directory(run_id, allow_running=True)
        return artifact_response(chart_export_file(path, chart_id, format))

    return router
