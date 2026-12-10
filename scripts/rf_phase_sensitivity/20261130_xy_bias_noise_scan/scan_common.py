"""scan 的阶段子模块：公共常量、研究会话与格式化（拆分自 scan.py，行为不变）。"""
from __future__ import annotations
from pathlib import Path
from lab_workflows.plotting import COLOR_OPTIMAL, COLOR_ORANGE
import noise_breakdown_6states as nb

BIAS_GRID_MV = (-50.0, -25.0, 0.0, 25.0, 50.0)
CORNER_BIASES_MV = ((-50.0, -50.0), (-50.0, 50.0), (50.0, -50.0), (50.0, 50.0))
SEGMENTS = 4
SEGMENT_DURATION_S = 2.0
TEMP_LAG_S = 2.0
SETTLE_S = 1.0
MAINS_HZ = 50.0
PSD_TABLE_MAX_HZ = 1000.0
AM_COLOR = COLOR_OPTIMAL
PM_COLOR = COLOR_ORANGE


class StudyContext(nb.StudyContext):
    """复用六态噪声脚本的上下文，只改研究类型标记。"""

    def __init__(self, params, root: Path, directory) -> None:
        super().__init__(params, root, directory)
        self.state["study_type"] = "rf_phase_xy_bias_noise_scan"


def _fmt(value) -> str:
    if value is None:
        return ""
    return f"{float(value):.6g}"
