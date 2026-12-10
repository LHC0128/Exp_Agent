"""px_bias_map_scope 的阶段子模块：公共常量、研究会话与参数加载（行为不变）。"""
from __future__ import annotations
import math
from pathlib import Path
import numpy as np
from lab_workflows.experiment_modules.rf_phase_sensitivity.models import RfPhaseSensitivityParams
from _rf_scope_shared import PX_CHANNEL, PUMP_CHANNEL, PUMP_DEVICE_ID, PUMP_RESOURCE
from _rf_scope_shared import SCOPE_DEVICE_ID, TRIGGER_CHANNEL, StudyDirectory
from _rf_scope_shared import StudyContext as _SharedStudyContext
from _rf_scope_shared import build_params, create_study_directory, load_param_overlay

X_KEY = "X_magnetic_field"
Y_KEY = "Y_magnetic_field"
DEFAULT_X_RANGE = (-0.10, 0.10)
DEFAULT_X_STEP = 0.02
DEFAULT_Y_RANGE = (-0.10, 0.10)
DEFAULT_Y_STEP = 0.02
DEFAULT_WINDOW_S = 10e-3
DEFAULT_RATE_SA_S = 1e6
DEFAULT_FRAMES = 3
DEFAULT_TRIGGER_LEVEL_V = 2.5
MAX_MEMORY_POINTS = 5_000_000
DHO_DEPTHS = (1_000, 10_000, 100_000, 1_000_000, 5_000_000, 10_000_000, 25_000_000, 50_000_000)


class StudyContext(_SharedStudyContext):
    """复用 rf_phase_sensitivity 采集原语的轻量研究会话上下文。"""

    study_type = "rf_phase_px_bias_map_scope"


def _create_study_directory(root: Path, tag: str) -> StudyDirectory:
    return create_study_directory(root, tag)


def _load_params(root: Path) -> RfPhaseSensitivityParams:
    merged, schema_ver = load_param_overlay(root)
    return build_params(merged, schema_ver, root)


def _grid(start: float, stop: float, step: float) -> np.ndarray:
    step = float(step)
    if not (math.isfinite(step) and step > 0):
        raise ValueError("偏置步长必须为有限正数")
    count = int(round((float(stop) - float(start)) / step)) + 1
    if count < 2 or count > 41:
        raise ValueError(f"偏置点数 {count} 不合法（需 2--41）")
    values = np.round(np.linspace(float(start), float(stop), count), 10)
    if not np.allclose(np.diff(values), step, atol=1e-9):
        raise ValueError("偏置范围不能被步长整除")
    return values
