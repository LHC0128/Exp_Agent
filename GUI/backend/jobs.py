"""本地单任务管理与事件记录。"""

from __future__ import annotations

import hashlib
import json
import logging
import time
from collections import deque
from contextlib import nullcontext
from dataclasses import asdict, dataclass, field
from datetime import datetime
from pathlib import Path
from threading import Condition, Lock, RLock, Thread
from typing import Any, Callable
from uuid import uuid4

import hardware_gate

from lab_workflows.common import CancellationToken, ProgressEvent, WorkflowCancelled, find_project_root
from lab_workflows.setups import bound_setup, capture_setup

from .job_ledger import JobLedger, validate_request_id
from .instrument_monitor import (
    STAGE as INSTRUMENT_STAGE, load_snapshot, merge_event as merge_instrument_event, save_snapshot, snapshot_path,
)


TERMINAL_STATUSES = frozenset({"completed", "failed", "cancelled"})
DEFAULT_MAX_TERMINAL_JOBS = 100
SHUTDOWN_POLL_INTERVAL_S = 0.1
SHUTDOWN_WARNING_INTERVAL_S = 5.0
logger = logging.getLogger(__name__)


class RestartInProgressError(RuntimeError):
    """后端已进入重启阶段，拒绝创建新的任务。"""


class ShutdownInProgressError(RuntimeError):
    """后端正在等待任务收尾，拒绝接纳新的工作。"""


class DevHardwareDisabled(RuntimeError):
    """开发目录后端：需要硬件的任务在入队前拒绝，不建运行目录、不写取消标记。"""


class IdempotencyConflict(RuntimeError):
    """同一 request_id 绑定到不同请求，或原任务上下文已不可用。"""

    def __init__(
        self,
        message: str,
        *,
        original_job_id: str,
        code: str = "idempotency_conflict",
    ) -> None:
        super().__init__(message)
        self.original_job_id = original_job_id
        self.code = code


def require_hardware_mode() -> None:
    """非运行目录时拒绝硬件任务；运行目录直接返回。"""
    reason = hardware_gate.denial_reason()
    if reason is not None:
        raise DevHardwareDisabled(f"开发目录不能采集或连接仪器：{reason}")


def _json_safe(value: Any) -> Any:
    """将任务结果中的 NumPy 等第三方标量转换为 JSON 原生类型。"""
    if isinstance(value, dict):
        return {str(key): _json_safe(item) for key, item in value.items()}
    if isinstance(value, (list, tuple, set)):
        return [_json_safe(item) for item in value]
    if hasattr(value, "tolist"):
        return _json_safe(value.tolist())
    if hasattr(value, "item"):
        return _json_safe(value.item())
    return value


def _experiment_id_from_kind(kind: str) -> str | None:
    parts = kind.split(":")
    if len(parts) >= 2 and parts[0] in {"experiment", "session", "analysis", "comparison"}:
        return parts[1] or None
    return None


def _extract_run_dir(result: Any) -> str | None:
    if not isinstance(result, dict):
        return None
    for key in ("run_dir", "output_dir", "run_directory"):
        value = result.get(key)
        if isinstance(value, str) and value:
            return value
        if isinstance(value, dict):
            path = value.get("path")
            if isinstance(path, str) and path:
                return path
    return None


def _compact_text(value: Any, limit: int = 2000) -> str | None:
    if value is None:
        return None
    text = str(value)
    return text if len(text) <= limit else text[: limit - 1] + "…"


@dataclass
class Job:
    id: str
    kind: str
    status: str = "queued"
    stage: str = "queued"
    percent: float | None = 0
    estimated_remaining_seconds: float | None = None
    message: str = "等待执行"
    created_at: str = field(default_factory=lambda: datetime.now().isoformat(timespec="seconds"))
    started_at: str | None = None
    finished_at: str | None = None
    result: Any = None
    error: str | None = None
    events: list[dict[str, Any]] = field(default_factory=list)
    cancellation: CancellationToken = field(default_factory=CancellationToken, repr=False)
    finished_order: int | None = field(default=None, repr=False)
    setup_id: str | None = None
    #: 子进程上报的仪器状态（InstrumentSnapshot）；不进 events，也不改 stage/message。
    instrument: Any = field(default=None, repr=False)
    #: 任务台账与幂等键，仅内部使用，不进入既有 public/summary 载荷。
    request_id: str | None = field(default=None, repr=False)
    request_fingerprint: str | None = field(default=None, repr=False)
    session_id: str | None = field(default=None, repr=False)
    tracked: bool = field(default=False, repr=False)
    created_order: int = field(default=0, repr=False)

    def public(self) -> dict[str, Any]:
        return self.compact() | {"result": _json_safe(self.result), "events": _json_safe(self.events)}

    def summary(self) -> dict[str, Any]:
        """不含 events/result 的轻量摘要，供任务列表使用。"""
        return {
            "id": self.id,
            "kind": self.kind,
            "setup_id": self.setup_id,
            "status": self.status,
            "stage": self.stage,
            "percent": self.percent,
            "estimated_remaining_seconds": self.estimated_remaining_seconds,
            "message": self.message,
            "created_at": self.created_at,
            "started_at": self.started_at,
            "finished_at": self.finished_at,
        }

    def compact(self) -> dict[str, Any]:
        """任务详情紧凑视图：省略 events/result 大载荷，保留错误与终态信息。"""
        return self.summary() | {"error": self.error}


class JobManager:
    def __init__(
        self,
        max_terminal_jobs: int = DEFAULT_MAX_TERMINAL_JOBS,
        *,
        setup_resolver: Callable[[], str] | None = None,
        ledger: JobLedger | None = None,
    ) -> None:
        if max_terminal_jobs < 0:
            raise ValueError("max_terminal_jobs 不能小于 0")
        self.jobs: dict[str, Job] = {}
        self.hardware_lock = Lock()
        self.jobs_lock = RLock()
        self._hardware_queue: deque[Job] = deque()
        # 分析调用方会持 jobs_lock 创建任务；接纳、队列和终态共用此可重入锁，避免锁序反转。
        self._hardware_condition = Condition(self.jobs_lock)
        self.max_terminal_jobs = max_terminal_jobs
        self.setup_resolver = setup_resolver
        # GUI 启动入口挂 require_hardware_mode；直接导入 app 的测试不挂，行为不变。
        self.hardware_policy: Callable[[], None] | None = None
        # 开发目录后端挂运行目录忙检查：分析/对比等写数据任务在入队前按任务类型检查。
        self.data_write_policy: Callable[[str], None] | None = None
        self._finished_sequence = 0
        self._restart_pending = False
        self._shutdown_pending = False
        self._workers: dict[Thread, Job] = {}
        self.ledger: JobLedger | None = None
        self._local_records: dict[str, dict[str, Any]] = {}
        self._local_requests: dict[str, dict[str, Any]] = {}
        self._order_counter = 0
        # 上次存盘的仪器记录，按（路径，修改时间）缓存：看板轮询时不重复解析，损坏文件只记一次日志。
        self._restored_instrument: tuple[tuple[Path, int], Any] | None = None
        if ledger is not None:
            self.attach_ledger(ledger)

    def attach_ledger(self, ledger: JobLedger | None) -> None:
        """挂接或卸载持久台账；不会因挂接空路径而创建数据库。"""
        with self.jobs_lock:
            self.ledger = ledger
            if ledger is not None:
                try:
                    self._order_counter = max(self._order_counter, ledger.max_order())
                except Exception:
                    logger.warning("读取任务台账序号失败，继续使用内存序号", exc_info=True)

    def recover_from_ledger(self, *, now: str | None = None) -> list[str]:
        """启动恢复：只把上次未结束的轻量记录标为中断失败，不建线程、不取锁、不重跑。"""
        with self.jobs_lock:
            if self.ledger is None:
                return []
            try:
                recovered = self.ledger.recover_incomplete(now=now)
            except Exception:
                logger.exception("恢复任务台账失败；启动继续，旧任务不会自动续跑/重跑")
                return []
            if recovered:
                logger.warning(
                    "后台重启：%d 个未结束任务已标记为中断待核查（未自动续跑/重跑）",
                    len(recovered),
                )
            return recovered

    def create(
        self,
        kind: str,
        runner: Callable[[Job], Any],
        *,
        hardware_required: bool = True,
        setup_id: str | None = None,
        request_id: str | None = None,
        request_binding: Any = None,
        record: bool = False,
        session_id: str | None = None,
    ) -> Job:
        job, _ = self._create(
            kind,
            runner,
            hardware_required=hardware_required,
            setup_id=setup_id,
            request_id=request_id,
            request_binding=request_binding,
            record=record,
            session_id=session_id,
        )
        return job

    def create_tracked(
        self,
        kind: str,
        runner: Callable[[Job], Any],
        *,
        hardware_required: bool = True,
        setup_id: str | None = None,
        request_id: str | None = None,
        request_binding: Any = None,
        record: bool = False,
        session_id: str | None = None,
    ) -> tuple[Job, bool]:
        """原子幂等创建并登记轻量台账；返回 (job, 是否本次新建)。"""
        return self._create(
            kind,
            runner,
            hardware_required=hardware_required,
            setup_id=setup_id,
            request_id=request_id,
            request_binding=request_binding,
            record=record,
            session_id=session_id,
        )

    def _create(
        self,
        kind: str,
        runner: Callable[[Job], Any],
        *,
        hardware_required: bool,
        setup_id: str | None,
        request_id: str | None,
        request_binding: Any,
        record: bool,
        session_id: str | None,
    ) -> tuple[Job, bool]:
        tracked = bool(record or request_id is not None)
        if request_id is not None:
            validate_request_id(request_id)
        if hardware_required:
            self.check_hardware_policy()
        elif self.data_write_policy is not None:
            self.data_write_policy(kind)
        if setup_id is None and self.setup_resolver is not None:
            setup_id = self.setup_resolver()
        with self._hardware_condition:
            self._ensure_accepting_locked()
            self._prune_workers_locked()
            fingerprint = (
                self._request_fingerprint(kind, setup_id, request_binding)
                if tracked
                else None
            )
            if request_id is not None:
                existing = self._find_request_record_locked(request_id)
                if existing is not None:
                    if existing.get("request_fingerprint") != fingerprint:
                        raise IdempotencyConflict(
                            f"request_id 已绑定到其他请求（原任务 job_id={existing['id']}）；未创建新任务",
                            original_job_id=existing["id"],
                        )
                    live = self.jobs.get(existing["id"])
                    if live is not None:
                        return live, False
                    if existing.get("status") in {"queued", "running"}:
                        raise IdempotencyConflict(
                            f"request_id 对应的原任务 job_id={existing['id']} 当前不在本进程且状态未确认"
                            f"（记录为 {existing.get('status')}）；禁止重跑，请核查",
                            original_job_id=existing["id"],
                            code="idempotency_replay_unavailable",
                        )
                    return self._job_from_record(existing), False
            self._order_counter += 1
            job = Job(
                id=uuid4().hex,
                kind=kind,
                setup_id=setup_id,
                request_id=request_id,
                request_fingerprint=fingerprint,
                session_id=session_id,
                tracked=tracked,
                created_order=self._order_counter,
            )
            if tracked:
                self._save_new_record_locked(self._queued_record(job))
            self.jobs[job.id] = job
            worker = Thread(
                target=self._run,
                args=(job, runner, hardware_required),
                daemon=True,
            )
            # 登记和 start 与退出封口原子互斥，不能留下已接纳但尚不可等待的任务。
            self._workers[worker] = job
            try:
                worker.start()
            except BaseException:
                self._workers.pop(worker, None)
                self.jobs.pop(job.id, None)
                if tracked:
                    self._rollback_record_locked(job)
                raise
            return job, True

    @staticmethod
    def _request_fingerprint(kind: str, setup_id: str | None, binding: Any) -> str:
        payload = {
            "kind": kind,
            "setup_id": setup_id,
            "binding": binding if binding is not None else {},
        }
        try:
            encoded = json.dumps(
                payload,
                ensure_ascii=False,
                sort_keys=True,
                separators=(",", ":"),
                allow_nan=False,
            )
        except (TypeError, ValueError) as exc:
            raise ValueError(f"request_id 绑定参数无法规范化: {exc}") from exc
        return hashlib.sha256(encoded.encode("utf-8")).hexdigest()

    def lookup_idempotent(
        self,
        kind: str,
        request_id: str,
        request_binding: Any = None,
    ) -> dict[str, Any] | None:
        """按 request_id 查已有记录；同键不同规范请求抛 409 语义冲突。"""
        validate_request_id(request_id)
        setup_id = self.setup_resolver() if self.setup_resolver is not None else None
        fingerprint = self._request_fingerprint(kind, setup_id, request_binding)
        with self.jobs_lock:
            record = self._find_request_record_locked(request_id)
            if record is None:
                return None
            if record.get("request_fingerprint") != fingerprint:
                raise IdempotencyConflict(
                    f"request_id 已绑定到其他请求（原任务 job_id={record['id']}）；未创建新任务",
                    original_job_id=record["id"],
                )
            return record

    def _find_request_record_locked(self, request_id: str) -> dict[str, Any] | None:
        if self.ledger is None or request_id in self._local_requests:
            return self._local_requests.get(request_id)
        return self.ledger.find_by_request_id(request_id)

    def _find_record_by_id_locked(self, job_id: str) -> dict[str, Any] | None:
        if self.ledger is None or job_id in self._local_records:
            return self._local_records.get(job_id)
        return self.ledger.get(job_id)

    def _queued_record(self, job: Job) -> dict[str, Any]:
        return {
            "id": job.id,
            "request_id": job.request_id,
            "request_fingerprint": job.request_fingerprint,
            "kind": job.kind,
            "experiment_id": _experiment_id_from_kind(job.kind),
            "setup_id": job.setup_id,
            "status": job.status,
            "stage": job.stage,
            "percent": job.percent,
            "message": _compact_text(job.message),
            "created_at": job.created_at,
            "started_at": job.started_at,
            "finished_at": job.finished_at,
            "error": _compact_text(job.error),
            "run_dir": None,
            "session_id": job.session_id,
            "recovered": 0,
            "created_order": job.created_order,
        }

    def _finished_record(
        self,
        job: Job,
        *,
        status: str,
        message: str,
        result: Any,
        error: str | None,
        stage: str,
        percent: float | None,
        finished_at: str,
    ) -> dict[str, Any]:
        return self._queued_record(job) | {
            "status": status,
            "stage": stage,
            "percent": percent,
            "message": _compact_text(message),
            "finished_at": finished_at,
            "error": _compact_text(error),
            "run_dir": _extract_run_dir(result),
        }

    def _remember_record(self, record: dict[str, Any]) -> None:
        self._local_records[record["id"]] = record
        if record.get("request_id") is not None:
            self._local_requests[record["request_id"]] = record

    def _save_new_record_locked(self, record: dict[str, Any]) -> None:
        if self.ledger is not None:
            self.ledger.insert(record)
        else:
            self._remember_record(record)

    def _save_finished_record_locked(self, record: dict[str, Any]) -> None:
        if self.ledger is None:
            self._remember_record(record)
            return
        try:
            self.ledger.update(record)
        except Exception:
            # 持久化失败时保留真实终态，避免内存淘汰后重新显示为排队中。
            self._remember_record(record)
            raise

    def _rollback_record_locked(self, job: Job) -> None:
        self._local_records.pop(job.id, None)
        if job.request_id is not None:
            self._local_requests.pop(job.request_id, None)
        if self.ledger is not None:
            try:
                self.ledger.delete(job.id)
            except Exception:
                logger.exception("回滚任务台账记录失败: %s", job.id)

    @staticmethod
    def _job_from_record(record: dict[str, Any]) -> Job:
        run_dir = record.get("run_dir")
        return Job(
            id=str(record.get("id") or ""),
            kind=str(record.get("kind") or ""),
            status=str(record.get("status") or "failed"),
            stage=str(record.get("stage") or ""),
            percent=record.get("percent"),
            estimated_remaining_seconds=None,
            message=str(record.get("message") or ""),
            created_at=str(record.get("created_at") or ""),
            started_at=record.get("started_at"),
            finished_at=record.get("finished_at"),
            result={"run_dir": run_dir} if run_dir else None,
            error=record.get("error"),
            setup_id=record.get("setup_id"),
            request_id=record.get("request_id"),
            request_fingerprint=record.get("request_fingerprint"),
            session_id=record.get("session_id"),
            tracked=True,
            created_order=int(record.get("created_order") or 0),
        )

    def _ensure_accepting_locked(self) -> None:
        if self._shutdown_pending:
            raise ShutdownInProgressError("后台正在安全退出，暂不能接纳新的任务或硬件操作")
        if self._restart_pending:
            raise RestartInProgressError("后端正在重启，暂不能创建新任务")

    def _prune_workers_locked(self) -> None:
        """仅移除已真正退出的线程；任务终态不代替线程完成。"""
        self._workers = {
            worker: job for worker, job in self._workers.items() if worker.is_alive()
        }

    def check_hardware_policy(self) -> None:
        """需要硬件的请求入队或取锁前调用；策略拒绝时原样抛出。"""
        if self.hardware_policy is not None:
            self.hardware_policy()

    def begin_shutdown(self) -> None:
        """幂等地封口并请求所有已接纳任务协作停止，不等待或强杀。"""
        with self._hardware_condition:
            if self._shutdown_pending:
                return
            self._shutdown_pending = True
            for job in self.jobs.values():
                if job.status in {"queued", "running"}:
                    job.cancellation.cancel()
                    job.message = "后台正在退出，已请求安全停止"
            self._hardware_condition.notify_all()

    def wait_for_shutdown(self) -> None:
        """等待真实工作线程及已开始的短硬件操作结束，无超时强退。"""
        self.begin_shutdown()
        started = time.monotonic()
        next_warning = started + SHUTDOWN_WARNING_INTERVAL_S
        while True:
            with self._hardware_condition:
                self._prune_workers_locked()
                workers = tuple(self._workers)
                hardware_busy = self.hardware_lock.locked()
                if not workers and not hardware_busy:
                    return
                kinds = [job.kind for job in self._workers.values()]
            now = time.monotonic()
            if now >= next_warning:
                logger.warning(
                    "后台仍在等待收尾（%.1f 秒，任务=%s，硬件占用=%s）；不会强行退出，也未确认仪器安全",
                    now - started, kinds, hardware_busy,
                )
                next_warning = now + SHUTDOWN_WARNING_INTERVAL_S
            if workers:
                # 不持状态锁 join，让任务继续上报、保存和释放硬件。
                workers[0].join(timeout=SHUTDOWN_POLL_INTERVAL_S)
            else:
                # 短操作沿用公开 hardware_lock 的释放方式，周期复查其真实状态。
                with self._hardware_condition:
                    self._hardware_condition.wait(timeout=SHUTDOWN_POLL_INTERVAL_S)

    def begin_restart(self) -> bool:
        """在没有任务或硬件操作时原子地锁定重启阶段。"""
        with self._hardware_condition:
            if self._restart_pending or self._shutdown_pending:
                return False
            self._prune_workers_locked()
            if self.hardware_lock.locked() or self._hardware_queue or self._workers:
                return False
            if any(job.status in {"queued", "running"} for job in self.jobs.values()):
                return False
            self._restart_pending = True
            return True

    def _run(
        self,
        job: Job,
        runner: Callable[[Job], Any],
        hardware_required: bool,
    ) -> None:
        acquired = False
        if hardware_required:
            if not self._wait_for_hardware(job):
                return
            acquired = True
        status = "completed"
        message = "任务完成"
        error = None
        result: Any = None
        stage = "complete"
        percent: float | None = 100
        try:
            with self.jobs_lock:
                # 包括未入队、已获得硬件但尚未启动，以及不占硬件的分析任务。
                job.cancellation.raise_if_cancelled()
                job.status = "running"
                job.started_at = datetime.now().isoformat(timespec="seconds")
            self.event(job, ProgressEvent("start", "任务开始", 0))
            with bound_setup(job.setup_id) if job.setup_id is not None else nullcontext():
                result = runner(job)
        except WorkflowCancelled as exc:
            status = "cancelled"
            message = str(exc)
            stage = job.stage
            percent = job.percent
        except Exception as exc:
            status = "failed"
            error = str(exc)
            message = str(exc)
            stage = job.stage
            percent = job.percent
            if self._shutdown_pending:
                logger.error(
                    "后台退出期间任务 %s（%s）失败，未确认仪器安全：%s",
                    job.id, job.kind, exc, exc_info=True,
                )
        finally:
            if acquired:
                self._release_hardware()
        self._finish(
            job,
            status=status,
            message=message,
            result=result,
            error=error,
            stage=stage,
            percent=percent,
        )
        self._save_instrument_snapshot(job)

    def _instrument_directory(self) -> Path | None:
        """仪器记录与任务台账同目录；没有台账（直接导入、测试）时不落盘。"""
        return self.ledger.path.parent / "instrument_snapshots" if self.ledger is not None else None

    def _save_instrument_snapshot(self, job: Job) -> None:
        """终态之后存一次该任务的仪器记录；不持任务锁，失败只记日志，不影响任务终态。"""
        directory = self._instrument_directory()
        if job.instrument is None or directory is None:
            return
        try:
            save_snapshot(directory, job)
        except (OSError, RuntimeError, TypeError, ValueError):
            logger.warning("任务 %s 的仪器记录存盘失败；任务终态与安全收尾不受影响", job.id, exc_info=True)

    def _wait_for_hardware(self, job: Job) -> bool:
        """硬件任务按 FIFO 排队等待硬件锁；排队期间取消返回 False。"""
        with self._hardware_condition:
            self._hardware_queue.append(job)
            self.event(job, ProgressEvent("queued", "等待硬件空闲", 0))
            self._hardware_condition.notify_all()
            while True:
                if job.cancellation.cancelled:
                    self._hardware_queue.remove(job)
                    self._finish(
                        job,
                        status="cancelled",
                        message="排队期间已取消",
                        stage=job.stage,
                        percent=job.percent,
                    )
                    return False
                if self._hardware_queue[0] is job and self.hardware_lock.acquire(blocking=False):
                    self._hardware_queue.popleft()
                    self._hardware_condition.notify_all()
                    return True
                self._hardware_condition.wait(timeout=0.25)

    def _release_hardware(self) -> None:
        """释放硬件锁并唤醒排队的下一个硬件任务。"""
        self.hardware_lock.release()
        with self._hardware_condition:
            self._hardware_condition.notify_all()

    def queued_hardware_count(self) -> int:
        with self._hardware_condition:
            return len(self._hardware_queue)

    def try_acquire_short_hardware(self, *, timeout: float = 0.0) -> bool:
        """短时仪器操作尝试获取硬件锁，且不绕过排队的硬件任务。

        与硬件任务共享同一把锁和同一队列条件：只要还有排队任务，
        短时操作就必须让位（等待排队任务消化，或按 timeout 返回
        False），避免长任务排队后仍被短时接口插队。返回 False 表示
        硬件正忙（长任务运行中或已有排队任务），调用方应返回
        hardware_busy 冲突；成功时保证不会同时持有锁并返回 False。
        """
        deadline = time.monotonic() + max(0.0, float(timeout))
        with self._hardware_condition:
            while True:
                if self._shutdown_pending:
                    raise ShutdownInProgressError("后台正在安全退出，暂不能接纳新的硬件操作")
                if self._restart_pending:
                    return False
                if not self._hardware_queue:
                    return self.hardware_lock.acquire(blocking=False)
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return False
                self._hardware_condition.wait(timeout=min(0.25, remaining))

    def _finish(
        self,
        job: Job,
        *,
        status: str,
        message: str,
        result: Any = None,
        error: str | None = None,
        stage: str | None = None,
        percent: float | None = None,
    ) -> None:
        """原子地写入终态，并淘汰最旧的已结束任务。"""
        with self.jobs_lock:
            finished_at = datetime.now().isoformat(timespec="seconds")
            final_stage = job.stage if stage is None else stage
            final_percent = job.percent if percent is None else percent
            if job.tracked:
                try:
                    self._save_finished_record_locked(
                        self._finished_record(
                            job,
                            status=status,
                            message=message,
                            result=result,
                            error=error,
                            stage=final_stage,
                            percent=final_percent,
                            finished_at=finished_at,
                        )
                    )
                except Exception:
                    logger.exception(
                        "任务 %s 终态台账保存失败；任务终态与安全收尾不受影响",
                        job.id,
                    )
            job.status = status
            job.message = message
            job.result = result
            job.error = error
            job.stage = final_stage
            job.percent = final_percent
            job.finished_at = finished_at
            # 终态不再有剩余时间。
            job.estimated_remaining_seconds = None
            self._finished_sequence += 1
            job.finished_order = self._finished_sequence
            self._prune_terminal_locked()
            self._prune_workers_locked()
            self._hardware_condition.notify_all()

    def _prune_terminal_locked(self) -> None:
        finished = sorted(
            (
                job
                for job in self.jobs.values()
                if job.status in TERMINAL_STATUSES and job.finished_order is not None
            ),
            key=lambda item: item.finished_order or 0,
        )
        excess = len(finished) - self.max_terminal_jobs
        for old_job in finished[:max(0, excess)]:
            self.jobs.pop(old_job.id, None)

    def event(self, job: Job, event: ProgressEvent) -> None:
        if event.stage == INSTRUMENT_STAGE:
            with self.jobs_lock:
                merge_instrument_event(job, event.data)
            return
        with self.jobs_lock:
            payload = {
                "index": len(job.events),
                "timestamp": datetime.now().isoformat(timespec="seconds"),
                **asdict(event),
            }
            job.events.append(payload)
            job.stage = event.stage
            job.message = event.message
            if event.percent is not None:
                job.percent = event.percent
            if "estimated_remaining_seconds" in event.data:
                # 事件显式携带（含 None）时更新；普通日志事件不覆盖已有 ETA。
                job.estimated_remaining_seconds = event.data["estimated_remaining_seconds"]

    def instrument_source(self) -> tuple[Job | None, dict[str, Any] | None]:
        """看板数据来源：优先正在运行的任务，否则取最近一个有仪器记录的任务。"""
        with self.jobs_lock:
            recorded = [job for job in reversed(list(self.jobs.values())) if job.instrument is not None]
            job = next((j for j in recorded if j.status in {"queued", "running"}), None)                 or (recorded[0] if recorded else None)
            return job, (job.instrument.public() if job is not None else None)

    def restored_instrument_source(self) -> tuple[Job | None, dict[str, Any] | None]:
        """当前装置上次存盘的仪器记录，供本进程还没有任何上报时显示；没有或已损坏时为 (None, None)。"""
        directory = self._instrument_directory()
        if directory is None:
            return None, None
        try:
            path = snapshot_path(directory, self.setup_resolver() if self.setup_resolver is not None else None)
            stamp = (path, path.stat().st_mtime_ns)
        except (OSError, ValueError):
            # 没有存盘记录，或装置登记损坏（由装置接口报告）。
            return None, None
        with self.jobs_lock:
            if self._restored_instrument is None or self._restored_instrument[0] != stamp:
                self._restored_instrument = (stamp, load_snapshot(path))
            record = self._restored_instrument[1]
        return (None, None) if record is None else (Job(**record[0]), record[1])

    def get(self, job_id: str) -> Job:
        with self.jobs_lock:
            job = self.jobs.get(job_id)
            if job is not None:
                return job
            record = self._find_record_by_id_locked(job_id)
            if record is not None:
                return self._job_from_record(record)
            raise KeyError(f"未知任务: {job_id}")

    def list_public(self) -> list[dict[str, Any]]:
        """返回从新到旧的一致任务快照。"""
        with self.jobs_lock:
            return [job.public() for job in reversed(list(self.jobs.values()))]

    def list_summaries(
        self,
        *,
        request_id: str | None = None,
        experiment_id: str | None = None,
        statuses: list[str] | set[str] | None = None,
        kind: str | None = None,
        setup_id: str | None = None,
        limit: int | None = None,
        offset: int = 0,
    ) -> list[dict[str, Any]]:
        """无筛选时保持旧行为返回内存任务；带筛选时合并轻量台账与实时内存状态。"""
        if (
            request_id is None
            and experiment_id is None
            and statuses is None
            and kind is None
            and setup_id is None
            and limit is None
            and not offset
        ):
            with self.jobs_lock:
                return [job.summary() for job in reversed(list(self.jobs.values()))]
        status_values = (
            {str(value) for value in statuses}
            if statuses is not None
            else None
        )
        with self.jobs_lock:
            candidates: dict[str, tuple[int, dict[str, Any]]] = {}
            filters = dict(request_id=request_id, experiment_id=experiment_id,
                           status_values=status_values, kind=kind, setup_id=setup_id)
            if self.ledger is not None:
                # 取足当前页和被实时记录覆盖的行，无需加载全部历史。
                count = None if limit is None else offset + limit + len(self.jobs) + len(self._local_records)
                records = self.ledger.list_records(
                    request_id=request_id, experiment_id=experiment_id, statuses=status_values,
                    kind=kind, setup_id=setup_id, limit=count,
                )
                for record in records:
                    if record["id"] not in self.jobs and record["id"] not in self._local_records:
                        view = self._job_from_record(record)
                        candidates[view.id] = (view.created_order, view.summary())
            for record in self._local_records.values():
                if record["id"] not in self.jobs and self._record_matches(record, **filters):
                    view = self._job_from_record(record)
                    candidates[view.id] = (view.created_order, view.summary())
            for job in self.jobs.values():
                if self._job_matches(job, **filters):
                    candidates[job.id] = (job.created_order, job.summary())
            ordered = [
                summary
                for _, summary in sorted(
                    candidates.values(),
                    key=lambda item: item[0],
                    reverse=True,
                )
            ]
            offset_value = max(0, int(offset or 0))
            if offset_value:
                ordered = ordered[offset_value:]
            if limit is not None:
                ordered = ordered[: max(0, int(limit))]
            return ordered

    @staticmethod
    def _record_matches(
        record: dict[str, Any],
        *,
        request_id: str | None,
        experiment_id: str | None,
        status_values: set[str] | None,
        kind: str | None,
        setup_id: str | None,
    ) -> bool:
        if request_id is not None and record.get("request_id") != request_id:
            return False
        if experiment_id is not None and record.get("experiment_id") != experiment_id:
            return False
        if status_values is not None and record.get("status") not in status_values:
            return False
        if kind is not None and record.get("kind") != kind:
            return False
        if setup_id is not None and record.get("setup_id") != setup_id:
            return False
        return True

    @staticmethod
    def _job_matches(
        job: Job,
        *,
        request_id: str | None,
        experiment_id: str | None,
        status_values: set[str] | None,
        kind: str | None,
        setup_id: str | None,
    ) -> bool:
        if request_id is not None and job.request_id != request_id:
            return False
        if experiment_id is not None and _experiment_id_from_kind(job.kind) != experiment_id:
            return False
        if status_values is not None and job.status not in status_values:
            return False
        if kind is not None and job.kind != kind:
            return False
        if setup_id is not None and job.setup_id != setup_id:
            return False
        return True

    def has_active_kind(self, kind: str) -> bool:
        with self.jobs_lock:
            return any(
                job.kind == kind and job.status in {"queued", "running"}
                for job in self.jobs.values()
            )

    def stream_state(
        self,
        job: Job,
        start_index: int,
    ) -> tuple[list[dict[str, Any]], str]:
        """为 SSE 复制指定位置之后的事件和当前状态。"""
        with self.jobs_lock:
            return [dict(event) for event in job.events[start_index:]], job.status

    def cancel(self, job_id: str) -> Job:
        with self.jobs_lock:
            job = self.jobs.get(job_id)
            if job is None:
                if self._find_record_by_id_locked(job_id) is not None:
                    raise ValueError("任务不在当前进程中运行或已经结束，无法取消")
                raise KeyError(f"未知任务: {job_id}")
            if job.status not in {"queued", "running"}:
                raise ValueError("任务已经结束，无法取消")
            job.cancellation.cancel()
            job.message = "已请求安全停止"
            self._hardware_condition.notify_all()
            return job


manager = JobManager(setup_resolver=lambda: capture_setup(find_project_root()).id)
