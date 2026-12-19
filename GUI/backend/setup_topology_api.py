"""装置拓扑只读接口：每个物理量从仪器端口经回路到线圈的链、接线核对状态，以及各实验按当前映射能否运行。"""

from __future__ import annotations

from pathlib import Path
from typing import Callable

from fastapi import APIRouter, HTTPException

from lab_workflows.setup_topology import SetupTopologyError, SetupTopologyReport, setup_topology_report


def create_router(root: Callable[[], Path]) -> APIRouter:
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

    return router
