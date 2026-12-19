"""装置拓扑接口：每个物理量从仪器端口经回路到线圈的链、接线核对状态、各实验能否运行；以及换端口的可选项、预览与保存。"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path

from fastapi import APIRouter, HTTPException

from lab_workflows.drive_reassign import (
    DriveChange, DriveChangePreview, DriveChangeRejected, DriveNotReassignable, DriveOptions, DriveReassignError,
    UnknownDrive, apply_drive_change, drive_options, preview_drive_change,
)
from lab_workflows.instrument_config import RevisionConflict
from lab_workflows.setup_topology import SetupTopologyError, SetupTopologyReport, setup_topology_report

from .jobs import JobManager, manager


@contextmanager
def _drive_errors() -> Iterator[None]:
    """换端口的错误对应的状态码；409 附错误码，与物理映射保存接口一致。"""
    try:
        yield
    except UnknownDrive as exc:
        raise HTTPException(404, str(exc)) from exc
    except DriveNotReassignable as exc:
        raise HTTPException(409, str(exc), headers={"X-Error-Code": "drive_not_reassignable"}) from exc
    except RevisionConflict as exc:
        raise HTTPException(409, str(exc), headers={"X-Error-Code": "revision_conflict"}) from exc
    except DriveChangeRejected as exc:
        raise HTTPException(422, exc.errors) from exc
    except DriveReassignError as exc:
        raise HTTPException(500, str(exc)) from exc


def create_router(root: Callable[[], Path], jobs: JobManager = manager) -> APIRouter:
    router = APIRouter()

    @router.get("/api/setup-topology", response_model=SetupTopologyReport)
    def setup_topology() -> SetupTopologyReport:
        """只读映射、设备库、线圈台账、端口档案与接线清单；不接触硬件、不取硬件锁、不写文件。

        实验可运行性只看映射预检（含驱动能力核对），接线核对只作提醒；不读实验参数、不连接仪器；
        映射预检结果按映射文件修改时间缓存，首次约 3 s。
        """
        try:
            return setup_topology_report(root())
        except SetupTopologyError as exc:
            raise HTTPException(500, str(exc)) from exc

    @router.get("/api/setup-topology/drives/{key}/options", response_model=DriveOptions)
    def setup_drive_options(key: str) -> DriveOptions:
        """换端口的可选端口、线圈、回路与三份记录的修订号；只读。非信号源通道、锁相信号输出的物理量返回 409。"""
        with _drive_errors():
            return drive_options(root(), key)

    @router.post("/api/setup-topology/drives/{key}/preview", response_model=DriveChangePreview)
    def preview_setup_drive(key: str, body: DriveChange) -> DriveChangePreview:
        """校验并列出改动、要拆接的线与影响的实验；不写文件。校验不过写在 errors 里，修订过期返回 409。"""
        with _drive_errors():
            return preview_drive_change(root(), key, body)

    @router.put("/api/setup-topology/drives/{key}", response_model=DriveChangePreview)
    def update_setup_drive(key: str, body: DriveChange) -> DriveChangePreview:
        """更新映射、线圈台账与当前接线，返回与预览相同的内容；只改记录，不连接仪器。

        与物理映射保存接口相同，检查与写入在硬件锁内完成：有任务在运行或排队时返回 409 hardware_busy。
        """
        if not jobs.try_acquire_short_hardware():
            raise HTTPException(409, "硬件任务运行期间不能换端口", headers={"X-Error-Code": "hardware_busy"})
        try:
            with _drive_errors():
                return apply_drive_change(root(), key, body)
        finally:
            jobs.hardware_lock.release()

    return router
