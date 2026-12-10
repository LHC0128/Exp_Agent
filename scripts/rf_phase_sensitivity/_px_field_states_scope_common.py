"""px_field_states_scope 的阶段子模块：公共常量、五态定义、研究会话与参数加载。"""
from __future__ import annotations
import argparse
from dataclasses import dataclass
from pathlib import Path
from lab_workflows.experiment_modules.rf_phase_sensitivity.models import RfPhaseSensitivityParams
from lab_workflows.plotting import COLOR_BROWN, COLOR_GRAY, COLOR_GREEN, COLOR_ORANGE, COLOR_PURPLE
from _rf_scope_shared import PX_CHANNEL, PUMP_CHANNEL, PUMP_DEVICE_ID, PUMP_RESOURCE
from _rf_scope_shared import SCOPE_DEVICE_ID, TRIGGER_CHANNEL, StudyDirectory
from _rf_scope_shared import StudyContext as _SharedStudyContext
from _rf_scope_shared import build_params, create_study_directory, load_param_overlay

WEAK_CONST_MA = 0.3893
STRONG_CONST_MA = 8.08
DEFAULT_WINDOW_S = 10e-3
DEFAULT_RATE_SA_S = 10e6
DEFAULT_FRAMES = 5
DEFAULT_TRIGGER_LEVEL_V = 2.5
MAX_MEMORY_POINTS = 5_000_000


@dataclass(frozen=True, slots=True)
class StateSpec:
    state_id: str
    label_zh: str
    label_en: str
    pump_on: bool
    z_on: bool
    const_field_ma: float | None
    color: str
    linestyle: str


STATES: tuple[StateSpec, ...] = (
    StateSpec("z_pulse_on", "脉冲控制场开", "Z pulse ON", True, True, None, COLOR_GREEN, "-"),
    StateSpec("z_pulse_off", "脉冲控制场关（基线）", "Z pulse OFF (baseline)", True, False, None, COLOR_GRAY, "-"),
    StateSpec("pump_off", "关闭泵浦光", "Pump OFF", False, False, None, COLOR_BROWN, "--"),
    StateSpec("const_0p3893", f"常数场 {WEAK_CONST_MA:g} mA", f"Const field {WEAK_CONST_MA:g} mA",
              True, False, WEAK_CONST_MA, COLOR_ORANGE, "-"),
    StateSpec("const_8p08", f"常数场 {STRONG_CONST_MA:g} mA", f"Const field {STRONG_CONST_MA:g} mA",
              True, False, STRONG_CONST_MA, COLOR_PURPLE, "-"),
)
BASELINE_ID = "z_pulse_off"


class StudyContext(_SharedStudyContext):
    """复用 rf_phase_sensitivity 采集原语的轻量研究会话上下文。"""

    study_type = "rf_phase_px_field_states_scope"


def _create_study_directory(root: Path, tag: str) -> StudyDirectory:
    return create_study_directory(root, tag)


def _load_params(root: Path, args: argparse.Namespace) -> RfPhaseSensitivityParams:
    merged, schema_ver = load_param_overlay(root)
    return build_params(merged, schema_ver, root)
