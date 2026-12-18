"""共享工作流的配置、安全校验、进度与取消工具。"""

from __future__ import annotations

from dataclasses import dataclass, field
import logging
import math
import os
import time
from pathlib import Path
from tempfile import NamedTemporaryFile
from threading import Event
from typing import IO, Any, Callable, Iterable, Protocol

import yaml

import hardware_gate


def find_project_root(start: Path | None = None) -> Path:
    """从任意子目录向上定位仓库根目录。"""
    current = (start or Path.cwd()).resolve()
    while current.parent != current:
        if (current / "params" / "mapping.yaml").exists():
            return current
        current = current.parent
    raise FileNotFoundError("无法定位包含 params/mapping.yaml 的项目根目录")


DATA_ROOT_ENV = "LAB_DATA_ROOT"


class DataRootNotConfigured(RuntimeError):
    """开发目录未配置数据根（.lab_dev.yaml data_root → LAB_DATA_ROOT），拒绝读写数据。"""


def _same_path(left: Path, right: Path) -> bool:
    return os.path.normcase(str(left.resolve())) == os.path.normcase(str(right.resolve()))


def data_root(root: Path | None = None) -> Path:
    """实验数据根目录。

    运行目录（有效 .lab_runtime）与其他项目根（如测试临时根、按运行目录推出的根）为 ``<根>/data``；
    开发目录本身没有 data/，数据根取启动器传入的 LAB_DATA_ROOT，未配置时拒绝，
    不在开发目录生成 data/。运行目录忽略 LAB_DATA_ROOT。
    """
    root = Path(root) if root is not None else find_project_root()
    if not _same_path(root, hardware_gate.runtime_root()) or hardware_gate.hardware_allowed():
        return root / "data"
    configured = os.environ.get(DATA_ROOT_ENV, "").strip()
    if not configured:
        raise DataRootNotConfigured(
            f"开发目录 {root} 未配置数据根：在 .lab_dev.yaml 写 data_root 并经 GUI 启动器启动"
            f"（环境变量 {DATA_ROOT_ENV}）")
    return Path(configured)


_logger = logging.getLogger(__name__)

# Windows 上杀毒/同步/预览程序可能短暂占用目标；替换遇 PermissionError 按 0.05·k s 退避，共约 1.4 s。
_REPLACE_RETRY_DELAYS_S = tuple(0.05 * (attempt + 1) for attempt in range(7))


def atomic_write(
    path: str | Path,
    content: bytes | str | Callable[[IO[Any]], object],
    *,
    overwrite: bool = True,
    text: bool | None = None,
    encoding: str = "utf-8",
    newline: str | None = None,
    fsync: bool = True,
) -> Path:
    """在同目录写临时文件再替换目标，失败时目标保持原样且不留临时文件。

    ``content`` 为 bytes 时按二进制写；为 str 时按文本写（``encoding``/``newline`` 语义同
    ``Path.write_text``，Windows 默认把 ``\n`` 写成 CRLF）；为可调用对象时以打开的流调用，
    默认二进制流，``text=True`` 时为文本流。``overwrite=False`` 时目标已存在即抛
    FileExistsError（Windows 上由 rename 原子保证）。``fsync`` 在替换前把数据刷到磁盘；
    逐帧高频写盘可关掉以保持采集节拍。目标被占用时按 ``_REPLACE_RETRY_DELAYS_S`` 重试替换。
    """
    path = Path(path)
    is_text = isinstance(content, str) if text is None else text
    temporary: Path | None = None
    try:
        options: dict[str, Any] = (dict(mode="w", encoding=encoding, newline=newline) if is_text
                                   else dict(mode="wb"))
        with NamedTemporaryFile(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp", delete=False,
                                **options) as stream:
            temporary = Path(stream.name)
            if callable(content):
                content(stream)
            else:
                stream.write(content)
            if fsync:
                stream.flush()
                os.fsync(stream.fileno())
        if not overwrite:
            if os.name == "nt":
                os.rename(temporary, path)
            else:
                _link_exclusive(temporary, path)
            return path
        for delay in (*_REPLACE_RETRY_DELAYS_S, None):
            try:
                temporary.replace(path)  # 经 Path.replace → os.replace，两层打桩都生效
                return path
            except PermissionError:
                if delay is None:
                    raise
                time.sleep(delay)
        raise AssertionError("unreachable")
    finally:
        if temporary is not None:
            try:
                temporary.unlink(missing_ok=True)
            except OSError:
                # 清理失败不掩盖写入/替换的原异常；残留的是带点前缀的 .tmp 文件。
                _logger.exception("清理原子写临时文件失败: %s", temporary)


def _link_exclusive(source: Path, target: Path) -> None:
    """POSIX 上 rename 会静默覆盖；用硬链接实现“已存在即失败”，源文件随后由调用方删除。"""
    os.link(source, target)


def load_yaml(path: Path) -> dict[str, Any]:
    # libyaml 的 CSafeLoader 与 SafeLoader 语义相同、约快 7 倍；无 libyaml 时回退纯 Python。
    loader = getattr(yaml, "CSafeLoader", yaml.SafeLoader)
    with path.open(encoding="utf-8") as stream:
        return yaml.load(stream, Loader=loader) or {}


def load_mapping(root: Path | None = None) -> dict[str, dict[str, Any]]:
    from .instrument_config import resolve_mapping

    return resolve_mapping(root)


def load_safety_limits(root: Path | None = None) -> dict[str, dict[str, Any]]:
    root = root or find_project_root()
    return load_yaml(root / "params" / "safety_limits.yaml").get(
        "safety_limits", {}
    )


def validate_safety_limit(
    name: str,
    value: float,
    limits: dict[str, dict[str, Any]] | None = None,
) -> float:
    """先拒绝非有限数值，再检查物理量是否落在仓库安全限值内。

    写输出前的门控：键在 ``params/safety_limits.yaml`` 没有完整的 min/max 即拒绝。
    安全收尾归零用 :func:`validate_zero_write`，不因缺限值而中断关断。
    """
    if not math.isfinite(value):
        raise ValueError(f"[安全拦截] {name}={value} 必须是有限数值")
    low, high = _registered_bounds(name, limits)
    if value < low:
        raise ValueError(f"[安全拦截] {name}={value} 低于下限 {low}")
    if value > high:
        raise ValueError(f"[安全拦截] {name}={value} 高于上限 {high}")
    return value


def validate_safety_limits(
    names: Iterable[str],
    value: float,
    limits: dict[str, dict[str, Any]] | None = None,
) -> float:
    """同一输出受多条限值约束（物理量键与仪器端口键）时逐条校验，取交集。"""
    limits = limits or load_safety_limits()
    for name in names:
        validate_safety_limit(name, value, limits)
    return value


def validate_zero_write(
    name: str,
    limits: dict[str, dict[str, Any]] | None = None,
) -> float:
    """安全收尾归零前的校验：已登记的键照常校验 0，未登记的键记日志后放行 0。

    挡住关断比放行 0 更危险，所以未登记不在这里拒绝；写非零输出仍走 :func:`validate_safety_limit`。
    """
    limits = limits or load_safety_limits()
    try:
        _registered_bounds(name, limits)
    except ValueError:
        _logger.warning("安全收尾归零：%s 未登记安全限值，按 0 照常归零", name)
        return 0.0
    return validate_safety_limit(name, 0.0, limits)


def _registered_bounds(
    name: str,
    limits: dict[str, dict[str, Any]] | None,
) -> tuple[float, float]:
    limits = limits or load_safety_limits()
    rule = limits.get(name) or {}
    low, high = rule.get("min"), rule.get("max")
    if low is None or high is None:
        raise ValueError(
            f"[安全拦截] {name} 未在 params/safety_limits.yaml 登记上下限，拒绝写入"
        )
    return low, high


@dataclass(slots=True)
class ProgressEvent:
    stage: str
    message: str
    percent: float | None = None
    level: str = "info"
    data: dict[str, Any] = field(default_factory=dict)


ProgressCallback = Callable[[ProgressEvent], None]


class WorkflowCancelled(RuntimeError):
    """工作流在安全检查点收到取消请求。"""


class CancellationToken:
    def __init__(self) -> None:
        self._event = Event()

    def cancel(self) -> None:
        self._event.set()

    @property
    def cancelled(self) -> bool:
        return self._event.is_set()

    def raise_if_cancelled(self) -> None:
        if self.cancelled:
            raise WorkflowCancelled("任务已取消")

    def wait(self, timeout: float | None = None) -> bool:
        """等待取消请求，供子进程监视线程使用。"""
        return self._event.wait(timeout)


class SupportsCancellationCheck(Protocol):
    """公共步骤的协作式取消接口：在检查点调用，已取消时抛出取消异常。"""

    def raise_if_cancelled(self) -> None: ...


def emit(
    callback: ProgressCallback | None,
    stage: str,
    message: str,
    percent: float | None = None,
    level: str = "info",
    **data: Any,
) -> None:
    if callback:
        callback(ProgressEvent(stage, message, percent, level, data))


def add_exception_note(error: BaseException, note: str) -> None:
    """给异常附加补充说明；运行在无 add_note 的 Python 3.10 时不附加，原异常照常上抛。"""
    add_note = getattr(error, "add_note", None)
    if add_note is not None:
        add_note(note)
