"""跨实验总运行列表的配置门控缓存与落盘索引。

GET /api/runs 只按每个运行的 experiment_config.yaml 判定格式与分析资格：设备的接线、
映射、设备库、安全限值快照只在详情读取。因此列表按配置 (mtime_ns, size) 指纹缓存
门控结果，按 results 目录 mtime 缓存产物名单；未变化的运行不再解析 YAML。进程重启后
从 <根>/tmp/all-runs-index 装配列表，索引只损失加速、不影响结果。
"""

from __future__ import annotations

import hashlib
import inspect
import json
import os
import re
import stat
from pathlib import Path
from threading import Lock
from typing import Callable, NamedTuple
from uuid import uuid4

import yaml

from .workflow_history import _history_config_text

# 索引结构与门控语义版本；判定规则变化（新增门控、改变组合方式）时递增。
RUNS_INDEX_VERSION = 1
_RUNS_INDEX_DIRECTORY = Path("tmp") / "all-runs-index"
_RUNS_INDEX_PREFIX = "all-runs-"
_LOADER = getattr(yaml, "CSafeLoader", yaml.SafeLoader)
# 只写入运行目录、供详情读取的装置快照；运行资格判定从不读取它们。
_SNAPSHOT_KEYS = frozenset({
    b"wiring_snapshot", b"mapping_snapshot", b"device_library_snapshot",
    b"safety_limits_snapshot", b"physical_mapping_snapshot",
})
_YAML_TAG = re.compile(rb":\s*!")
_TOP_LEVEL_KEY = re.compile(rb"(?m)^([A-Za-z_][A-Za-z0-9_-]*):")


class RunEntry(NamedTuple):
    """一个运行在列表中的来源数据：门控结果与产物名单各自的指纹。"""

    config_fingerprint: tuple[int, int] | None
    listed: bool
    can_analyze: bool
    results_mtime_ns: int | None
    artifacts: tuple[str, ...]


def config_fingerprint(path: Path) -> tuple[int, int] | None:
    """运行配置的 (mtime_ns, size)；配置缺失时返回 None。"""
    try:
        info = os.stat(path)
    except OSError:
        return None
    return (info.st_mtime_ns, info.st_size)


def directory_mtime_ns(path: Path) -> int | None:
    """目录的 mtime_ns；不是目录或不可访问时返回 None。"""
    try:
        info = os.stat(path)
    except OSError:
        return None
    return info.st_mtime_ns if stat.S_ISDIR(info.st_mode) else None


def list_artifacts(results_dir: Path) -> tuple[str, ...]:
    """results 目录下的文件名，按目录遍历顺序；目录缺失或并发删除时为空。"""
    try:
        with os.scandir(results_dir) as scanned:
            return tuple(entry.name for entry in scanned if entry.is_file())
    except OSError:
        return ()


def _config_without_snapshots(raw: bytes) -> str | None:
    """去掉装置快照的整份配置文本；布局异常或含 Python 标签时返回 None。

    运行资格只依赖身份、版本、状态、结论、参数快照与少量结论块，装置快照由详情读取。
    保留除快照外的全部块，因此旧格式的分节配置与锚点引用仍按原语义解析。
    """
    matches = list(_TOP_LEVEL_KEY.finditer(raw))
    if (not matches or matches[0].start() != 0
            or b"!!python" in raw or _YAML_TAG.search(raw)):
        return None
    selected = []
    for index, match in enumerate(matches):
        if match.group(1) in _SNAPSHOT_KEYS:
            continue
        end = matches[index + 1].start() if index + 1 < len(matches) else len(raw)
        selected.append(raw[match.start():end])
    return b"".join(selected).decode("utf-8")


def _parse_config_text(text: str | None) -> dict | None:
    if text is None:
        return None
    try:
        loaded = yaml.load(text, Loader=_LOADER)
    except yaml.YAMLError:
        return None
    return loaded if isinstance(loaded, dict) else None


def _read_config_ladder(raw: bytes, path: Path, fallback_reader: Callable, *,
                         summary_first: bool) -> dict | None:
    if summary_first:
        loaded = _parse_config_text(_history_config_text(raw))
        if loaded is not None:
            return loaded
    loaded = _parse_config_text(_config_without_snapshots(raw))
    if loaded is not None:
        return loaded
    try:
        loaded = yaml.load(raw.decode("utf-8"), Loader=_LOADER)
    except (UnicodeError, yaml.YAMLError):
        return fallback_reader(path)
    return loaded if isinstance(loaded, dict) else fallback_reader(path)


def read_list_config(path: Path, fallback_reader: Callable) -> dict | None:
    """工作流格式的列表专用配置读取：逐级跳过装置快照，最终回退原读取器。

    1. 列表专用部分解析（只保留参数与顶层标量，最快）；旧格式或锚点引用失效时失败。
    2. 去掉装置快照的整份配置；保留旧格式分节与锚点，覆盖前一档失败的情况。
    3. libyaml 整份解析（与 SafeLoader 结果一致、约快一个数量级）。
    4. 原读取器，保留自定义 Loader 处理旧标签的语义。
    """
    try:
        raw = path.read_bytes()
    except OSError:
        return fallback_reader(path)
    return _read_config_ladder(raw, path, fallback_reader, summary_first=True)


def read_gate_config(path: Path, fallback_reader: Callable) -> dict | None:
    """RF、静磁场与噪声谱的列表读取：保留快照外的全部块，只跳过装置快照。"""
    try:
        raw = path.read_bytes()
    except OSError:
        return fallback_reader(path)
    return _read_config_ladder(raw, path, fallback_reader, summary_first=False)


def _function_token(function: Callable) -> str:
    name = f"{getattr(function, '__module__', '')}.{getattr(function, '__qualname__', repr(function))}"
    try:
        source = inspect.getsource(function)
    except (OSError, TypeError):
        return name
    return name + ":" + hashlib.sha1(source.encode("utf-8")).hexdigest()


def signature(definitions_token: str, gate_functions: tuple[Callable, ...]) -> str:
    """索引签名：实验清单、门控函数源码与本模块选择逻辑任一变化都使旧索引用不成。"""
    tokens = [
        str(RUNS_INDEX_VERSION),
        definitions_token,
        _function_token(read_list_config),
        _function_token(read_gate_config),
        _function_token(_read_config_ladder),
        _function_token(_config_without_snapshots),
        _function_token(_parse_config_text),
        _function_token(list_artifacts),
        _function_token(_history_config_text),
    ]
    tokens.extend(_function_token(function) for function in gate_functions)
    return hashlib.sha1("\x1f".join(tokens).encode("utf-8")).hexdigest()


_INDEXES: dict[tuple[str, str], "RunsIndex"] = {}
_INDEX_GUARD = Lock()


def _index_path(root: Path, data_root_path: Path) -> Path:
    digest = hashlib.sha1(os.path.normcase(str(data_root_path)).encode("utf-8")).hexdigest()[:16]
    return root / _RUNS_INDEX_DIRECTORY / f"{_RUNS_INDEX_PREFIX}{digest}.json"


class RunsIndex:
    """一个数据根上的门控与产物缓存；结构校验不通过时当作空索引整体重建。"""

    def __init__(self, path: Path, data_root_path: Path, signature_value: str):
        self.path = path
        self._data_root = os.path.normcase(str(data_root_path))
        self._signature = signature_value
        self._sections: dict[str, dict[str, dict[str, RunEntry]]] = {}
        self._dirty = False
        self._load()

    def section(self, data_type: str, experiment_id: str) -> dict[str, RunEntry]:
        return self._sections.get(data_type, {}).get(experiment_id, {})

    def replace(self, data_type: str, experiment_id: str, entries: dict[str, RunEntry]) -> None:
        """用本次扫描结果替换整段；同时剔除已删除的运行。"""
        by_experiment = self._sections.setdefault(data_type, {})
        if by_experiment.get(experiment_id) == entries:
            return
        by_experiment[experiment_id] = entries
        self._dirty = True

    def _load(self) -> None:
        try:
            payload = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return
        if (not isinstance(payload, dict) or payload.get("version") != RUNS_INDEX_VERSION
                or payload.get("data_root") != self._data_root
                or payload.get("signature") != self._signature
                or not isinstance(payload.get("sections"), dict)):
            return
        sections = {}
        for data_type, by_experiment in payload["sections"].items():
            if not isinstance(by_experiment, dict):
                return
            decoded_experiments = {}
            for experiment_id, runs in by_experiment.items():
                decoded = self._decode_section(runs)
                if decoded is None:
                    return
                decoded_experiments[experiment_id] = decoded
            sections[data_type] = decoded_experiments
        self._sections = sections

    @staticmethod
    def _decode_section(runs) -> dict[str, RunEntry] | None:
        if not isinstance(runs, dict):
            return None
        decoded = {}
        for name, value in runs.items():
            if (not isinstance(name, str) or not isinstance(value, list) or len(value) != 6
                    or type(value[2]) is not bool or type(value[3]) is not bool
                    or not isinstance(value[5], list)
                    or not all(isinstance(item, str) for item in value[5])):
                return None
            mtime_ns, size, listed, can_analyze, results_mtime_ns, artifacts = value
            if (mtime_ns is None) != (size is None):
                return None
            if mtime_ns is not None and (type(mtime_ns) is not int or type(size) is not int):
                return None
            if results_mtime_ns is not None and type(results_mtime_ns) is not int:
                return None
            fingerprint = None if mtime_ns is None else (mtime_ns, size)
            decoded[name] = RunEntry(fingerprint, listed, can_analyze, results_mtime_ns, tuple(artifacts))
        return decoded

    def save(self) -> None:
        """原子写索引；写不成只损失下次启动的加速，不影响列表结果。"""
        if not self._dirty:
            return
        payload = {
            "version": RUNS_INDEX_VERSION,
            "data_root": self._data_root,
            "signature": self._signature,
            "sections": {
                data_type: {
                    experiment_id: {
                        name: [
                            None if entry.config_fingerprint is None else entry.config_fingerprint[0],
                            None if entry.config_fingerprint is None else entry.config_fingerprint[1],
                            entry.listed,
                            entry.can_analyze,
                            entry.results_mtime_ns,
                            list(entry.artifacts),
                        ]
                        for name, entry in runs.items()
                    }
                    for experiment_id, runs in by_experiment.items()
                }
                for data_type, by_experiment in self._sections.items()
            },
        }
        temporary = self.path.with_name(f".{self.path.name}.{uuid4().hex}.tmp")
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            temporary.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
            os.replace(temporary, self.path)
        except OSError:
            try:
                temporary.unlink()
            except OSError:
                pass
            return
        self._dirty = False


def open_index(root: Path, data_root_path: Path, signature_value: str) -> RunsIndex:
    """取该数据根与签名对应的进程内索引；首次使用时从落盘索引装配。"""
    key = (os.path.normcase(str(data_root_path)), signature_value)
    with _INDEX_GUARD:
        index = _INDEXES.get(key)
        if index is None:
            index = RunsIndex(_index_path(Path(root), data_root_path), data_root_path, signature_value)
            _INDEXES[key] = index
        return index


def clear_runs_cache(*, remove_index: bool = True) -> None:
    """清空进程内索引；remove_index 为真时连落盘索引一起删除（测试与手工排查用）。"""
    with _INDEX_GUARD:
        indexes = list(_INDEXES.values())
        _INDEXES.clear()
    if not remove_index:
        return
    for index in indexes:
        try:
            index.path.unlink()
        except OSError:
            pass
