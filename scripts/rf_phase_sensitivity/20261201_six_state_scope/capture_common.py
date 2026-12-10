"""capture 的阶段子模块：公共常量与研究会话上下文（拆分自 capture.py，行为不变）。"""
from __future__ import annotations
from pathlib import Path
import noise_breakdown_6states as nb

DEFAULT_SCOPE_DEVICE_ID = "rigol_dho900_192_168_124_21"
CH_DETECTOR = 1
CH_CONTROL = 2
CH_TRIGGER = 3
CHANNELS = (CH_DETECTOR, CH_CONTROL, CH_TRIGGER)
DEFAULT_TIMEBASE_US = (20.0, 200.0, 20000.0)
DEFAULT_POINTS = 10_000
DEFAULT_TRIGGER_LEVEL_V = 2.5
DEFAULT_TEMP_OFF_SETTLE_S = 0.3
DEFAULT_TEMP_RECOVER_S = 1.0
MAINS_HZ = 50.0
PSD_MAX_HZ = 1000.0


class StudyContext(nb.StudyContext):
    """复用六态噪声脚本的上下文，只改研究类型标记。"""

    def __init__(self, params, root: Path, directory) -> None:
        super().__init__(params, root, directory)
        self.state["study_type"] = "rf_phase_six_state_scope"
