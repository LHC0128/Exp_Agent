"""仪器监控看板后端：合并子进程上报的仪器状态，并按设备库/映射解析成可读标签。

只读：接口不取硬件锁、不连接仪器，数据全部来自实验子进程经进度协议上报的驱动调用记录。
任务结束后由 GUI 进程把该任务的记录存一次盘（``save_snapshot``），重启后没有新上报时用它显示；
实验子进程不写这份记录。
"""

from __future__ import annotations

import json
import logging
import re
import time
from collections import deque
from collections.abc import Callable
from contextlib import nullcontext
from pathlib import Path
from typing import TYPE_CHECKING, Any

from fastapi import APIRouter
from pydantic import BaseModel

from lab_workflows.common import atomic_write, find_project_root
from lab_workflows.instrument_config import load_device_definitions, public_physical_mappings
from lab_workflows.instrument_control.targets import canonical_mapping_items
from lab_workflows.instrument_monitor import STAGE
from lab_workflows.setups import DEFAULT_SETUP_ID, bound_setup

if TYPE_CHECKING:
    from .jobs import JobManager

MAX_CHANGES = 300
#: 锁相节点路径 → 映射端点类型：解调器节点对应 demod 端点，信号输出节点对应 signal_output 端点。
LOCKIN_NODE_PATHS = (
    (re.compile(r"/demods/(\d+)/"), "demod"),
    (re.compile(r"/sigouts/(\d+)/"), "signal_output"),
)
SCALAR = (bool, int, float, str, type(None))
logger = logging.getLogger(__name__)


def _scalar_or_dict(value: Any) -> Any:
    if isinstance(value, SCALAR):
        return value
    if isinstance(value, dict):
        return {str(k): v if isinstance(v, SCALAR) else str(v) for k, v in value.items()}
    return str(value)


def _stamp(record: Any, *fields: str) -> dict[str, Any] | None:
    if not isinstance(record, dict):
        return None
    out = {"value": _scalar_or_dict(record.get("value")),
           "method": str(record.get("method", "")),
           "timestamp": float(record.get("timestamp") or 0.0)}
    for name in fields:
        if isinstance(record.get(name), str):
            out[name] = record[name]
    return out


def _channel(value: Any) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) else None


class InstrumentSnapshot:
    """单个任务的仪器状态；``merge`` 接收子进程上报的增量（不可信输入，逐项校验）。"""

    def __init__(self) -> None:
        self.entries: dict[tuple, dict[str, Any]] = {}
        self.values: dict[str, dict[str, Any]] = {}
        self.changes: deque[dict[str, Any]] = deque(maxlen=MAX_CHANGES)
        self.phase = "run"
        self.final = False
        self.updated_at: float | None = None
        self.changes_dropped = 0
        self.journal_dropped = 0

    def merge(self, payload: Any) -> None:
        if not isinstance(payload, dict):
            return
        if isinstance(payload.get("phase"), str):
            self.phase = payload["phase"]
        self.final = self.final or payload.get("final") is True
        for raw in payload.get("entries") or ():
            if not isinstance(raw, dict) or not isinstance(raw.get("quantity"), str):
                continue
            resource = str(raw.get("resource") or "")
            device_id = raw.get("device_id") if isinstance(raw.get("device_id"), str) else None
            channel = _channel(raw.get("channel"))
            key = (resource, device_id, channel, raw["quantity"])
            self.entries[key] = {
                "device_type": str(raw.get("device_type") or ""), "resource": resource,
                "device_id": device_id, "channel": channel, "quantity": raw["quantity"],
                "set": _stamp(raw.get("set"), "phase"), "read": _stamp(raw.get("read")),
            }
        for raw in payload.get("values") or ():
            if isinstance(raw, dict) and isinstance(raw.get("key"), str):
                self.values[raw["key"]] = {
                    "key": raw["key"], "value": _scalar_or_dict(raw.get("value")),
                    "unit": raw.get("unit") if isinstance(raw.get("unit"), str) else None,
                    "label": raw.get("label") if isinstance(raw.get("label"), str) else None,
                    "timestamp": float(raw.get("timestamp") or 0.0),
                }
        for raw in payload.get("changes") or ():
            if isinstance(raw, dict) and isinstance(raw.get("quantity"), str):
                self.changes.append({
                    "timestamp": float(raw.get("timestamp") or 0.0),
                    "device_type": str(raw.get("device_type") or ""),
                    "resource": str(raw.get("resource") or ""),
                    "device_id": raw.get("device_id") if isinstance(raw.get("device_id"), str) else None,
                    "channel": _channel(raw.get("channel")), "quantity": raw["quantity"],
                    "value": _scalar_or_dict(raw.get("value")),
                    "phase": str(raw.get("phase") or "run"),
                })
        dropped, total = payload.get("changes_dropped"), payload.get("journal_dropped")
        if isinstance(dropped, int) and not isinstance(dropped, bool) and dropped > 0:
            self.changes_dropped += dropped  # 每次增量各自计数，累加
        if isinstance(total, int) and not isinstance(total, bool) and total >= 0:
            self.journal_dropped = total  # 子进程累计值，直接覆盖
        self.updated_at = time.time()

    def public(self) -> dict[str, Any]:
        return {
            "phase": self.phase, "final": self.final, "updated_at": self.updated_at,
            "entries": [dict(item) for item in self.entries.values()],
            "values": [dict(item) for item in self.values.values()],
            "changes": [dict(item) for item in self.changes],
            "changes_dropped": self.changes_dropped, "journal_dropped": self.journal_dropped,
        }


def merge_event(job: Any, data: dict[str, Any]) -> None:
    """``JobManager.event`` 的分流目标；调用方持有任务锁。"""
    if job.instrument is None:
        job.instrument = InstrumentSnapshot()
    job.instrument.merge(data.get(STAGE))


# ----- 存盘与恢复 -----
def snapshot_path(directory: Path, setup_id: str | None) -> Path:
    """每个装置一份，只留最近一次；未绑定装置的任务记在默认装置名下。"""
    return directory / f"{setup_id or DEFAULT_SETUP_ID}.json"


def save_snapshot(directory: Path, job: Any) -> None:
    """把任务的仪器记录与任务摘要写盘；在任务终态之后由 GUI 进程调用。"""
    payload = {"job": {name: getattr(job, name) for name in MonitorJob.model_fields}, "snapshot": job.instrument.public()}
    directory.mkdir(parents=True, exist_ok=True)
    atomic_write(snapshot_path(directory, job.setup_id), json.dumps(payload, ensure_ascii=False).encode("utf-8"))


def load_snapshot(path: Path) -> tuple[dict[str, Any], dict[str, Any]] | None:
    """读回（任务摘要，仪器记录）；内容按上报增量同样的规则逐项校验，损坏时记日志并按没有记录处理。"""
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
        job = MonitorJob.model_validate(payload["job"]).model_dump()
        snapshot = InstrumentSnapshot()
        snapshot.merge(payload["snapshot"])
        snapshot.updated_at = float(payload["snapshot"]["updated_at"])
    except (OSError, ValueError, KeyError, TypeError) as exc:
        logger.warning("仪器记录 %s 读取失败，按没有记录处理：%s", path, exc)
        return None
    return job, snapshot.public()


# ----- 标签解析 -----
class _Catalog:
    def __init__(self, root: Path) -> None:
        self.devices = load_device_definitions(root)
        # 别名（rf_coil）并入本名（Y_magnetic_field），看板只按本名标注。
        self.mapping = dict(canonical_mapping_items(public_physical_mappings(root)["mapping"]))
        self.by_resource: dict[str, str] = {}
        self.by_lockin: dict[str, str] = {}
        for key, device in self.devices.items():
            for value in (device.resource, device.connection.get("host")):
                if isinstance(value, str) and value:
                    self.by_resource.setdefault(value.strip().lower(), key)
            if device.instrument == "lockin_amplifier" and device.connection.get("device_id"):
                self.by_lockin[str(device.connection["device_id"]).lower()] = key

    def device_key(self, resource: str, device_id: str | None) -> str | None:
        if device_id and device_id.lower() in self.by_lockin:
            return self.by_lockin[device_id.lower()]
        return self.by_resource.get(resource.strip().lower())

    def mappings(self, device_key: str, channel: int | None, quantity: str) -> list[dict[str, str]]:
        index, kinds = channel, {"channel", "laser_channel"}
        for pattern, kind in LOCKIN_NODE_PATHS:
            if node := pattern.search(quantity):
                index, kinds = int(node.group(1)), {kind}
                break
        found = []
        for key, config in self.mapping.items():
            if str(config.get("device_id", "")).strip() != device_key:
                continue
            endpoint = config.get("endpoint")
            if isinstance(endpoint, dict):
                if index is None or endpoint.get("kind") not in kinds or endpoint.get("index") != index:
                    continue
            found.append({"key": key, "label": str(config.get("label", key))})
        return found

    def device_mappings(self, device_key: str) -> list[dict[str, str]]:
        return [{"key": key, "label": str(config.get("label", key))}
                for key, config in self.mapping.items()
                if str(config.get("device_id", "")).strip() == device_key]


def build_view(job: Any | None, snapshot: dict[str, Any] | None, root: Path) -> dict[str, Any]:
    """把任务快照整理成按设备分组的看板数据；映射读取失败时保留原始身份并报告原因。"""
    view: dict[str, Any] = {
        "job": None if job is None else {
            "id": job.id, "kind": job.kind, "status": job.status, "stage": job.stage,
            "setup_id": job.setup_id, "started_at": job.started_at, "finished_at": job.finished_at,
        },
        "phase": None, "final": False, "updated_at": None, "devices": [], "values": [],
        "changes": [], "changes_dropped": 0, "journal_dropped": 0, "mapping_error": None,
    }
    if snapshot is None:
        return view
    view.update({name: snapshot[name] for name in (
        "phase", "final", "updated_at", "values", "changes_dropped", "journal_dropped")})
    catalog: _Catalog | None = None
    try:
        with bound_setup(job.setup_id) if job is not None and job.setup_id else nullcontext():
            catalog = _Catalog(root)
    except Exception as exc:  # 配置文件属于外部输入，读取失败不影响看板显示原始记录。
        view["mapping_error"] = f"{type(exc).__name__}: {exc}"

    def identify(item: dict[str, Any]) -> tuple[str, str | None]:
        key = catalog.device_key(item["resource"], item["device_id"]) if catalog else None
        return key or f"{item['device_type']}@{item['resource'] or item['device_id'] or '?'}", key

    devices: dict[str, dict[str, Any]] = {}
    for item in sorted(snapshot["entries"], key=lambda e: (e["resource"], e["channel"] or 0, e["quantity"])):
        group_key, known = identify(item)
        device = devices.get(group_key)
        if device is None:
            definition = catalog.devices.get(known) if catalog and known else None
            device = devices[group_key] = {
                "key": group_key, "known": definition is not None,
                "label": definition.label if definition else item["device_type"],
                "model": definition.model if definition else None,
                "instrument": definition.instrument if definition else None,
                "device_type": item["device_type"], "resource": item["resource"],
                "device_id": item["device_id"],
                "mappings": catalog.device_mappings(known) if catalog and known else [],
                "entries": [],
            }
        device["entries"].append({
            **{name: item[name] for name in ("channel", "quantity", "set", "read")},
            "mappings": catalog.mappings(known, item["channel"], item["quantity"]) if catalog and known else [],
        })
    view["devices"] = list(devices.values())
    changes = []
    for change in snapshot["changes"]:
        group_key, known = identify(change)
        changes.append({**change, "device_key": group_key,
                        "device_label": devices.get(group_key, {}).get("label", change["device_type"]),
                        "mappings": catalog.mappings(known, change["channel"], change["quantity"])
                        if catalog and known else []})
    view["changes"] = changes
    return view


# ----- 接口 -----
class MappingRef(BaseModel):
    key: str
    label: str


class StampedValue(BaseModel):
    value: Any = None
    method: str
    timestamp: float
    phase: str | None = None


class MonitorEntry(BaseModel):
    channel: int | None
    quantity: str
    set: StampedValue | None
    read: StampedValue | None
    mappings: list[MappingRef]


class MonitorDevice(BaseModel):
    key: str
    known: bool
    label: str
    model: str | None
    instrument: str | None
    device_type: str
    resource: str
    device_id: str | None
    mappings: list[MappingRef]
    entries: list[MonitorEntry]


class MonitorValue(BaseModel):
    key: str
    value: Any = None
    unit: str | None
    label: str | None
    timestamp: float


class MonitorChange(BaseModel):
    timestamp: float
    device_key: str
    device_label: str
    device_type: str
    resource: str
    device_id: str | None
    channel: int | None
    quantity: str
    value: Any = None
    phase: str
    mappings: list[MappingRef]


class MonitorJob(BaseModel):
    id: str
    kind: str
    status: str
    stage: str
    setup_id: str | None
    started_at: str | None
    finished_at: str | None


class InstrumentMonitorResponse(BaseModel):
    """``restored`` 为真表示数据来自上次存盘的记录（GUI 重启后还没有新任务上报）。"""

    job: MonitorJob | None
    restored: bool = False
    phase: str | None
    final: bool
    updated_at: float | None
    devices: list[MonitorDevice]
    values: list[MonitorValue]
    changes: list[MonitorChange]
    changes_dropped: int
    journal_dropped: int
    mapping_error: str | None


def create_router(jobs: JobManager, root: Callable[[], Path] = find_project_root) -> APIRouter:
    router = APIRouter(prefix="/api")

    @router.get("/instrument-monitor", response_model=InstrumentMonitorResponse)
    def instrument_monitor():
        # 只读快照：不取硬件锁，实验运行中同样可用。
        job, snapshot = jobs.instrument_source()
        restored = False
        if snapshot is None:
            job, snapshot = jobs.restored_instrument_source()
            restored = snapshot is not None
        return build_view(job, snapshot, root()) | {"restored": restored}

    return router
