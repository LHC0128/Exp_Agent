"""px_field_states_scope 的阶段子模块：公共常量、五态定义、研究会话与参数加载。"""
from __future__ import annotations
import argparse
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any
import yaml
from lab_workflows.common import data_root
from lab_workflows.experiment_modules.rf_phase_sensitivity import preparation, run_format
from lab_workflows.experiment_modules.rf_phase_sensitivity.models import RfPhaseSensitivityParams
from lab_workflows.plotting import COLOR_BROWN, COLOR_GRAY, COLOR_GREEN, COLOR_ORANGE, COLOR_PURPLE
from lab_workflows.steps import DeviceSession
from lab_workflows.steps.run_directory import write_run_config

PUMP_RESOURCE = "TCPIP0::192.168.124.32::5025::SOCKET"
PUMP_DEVICE_ID = "dg9q275000733"
PUMP_CHANNEL = 1
SCOPE_DEVICE_ID = "rigol_dho900_192_168_124_21"
PX_CHANNEL = 1
TRIGGER_CHANNEL = 3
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


# ---------------------------------------------------------------- 研究目录与会话


@dataclass(slots=True)
class StudyDirectory:
    root: Path
    raw: Path
    results: Path
    config_path: Path

    def update_config(self, **updates: Any) -> dict[str, Any]:
        payload = dict(updates)
        write_run_config(self.config_path, payload)
        return payload


class StudyContext:
    """复用 rf_phase_sensitivity 采集原语的轻量研究会话上下文。"""

    def __init__(self, params: RfPhaseSensitivityParams, root: Path, directory: StudyDirectory) -> None:
        self.root = Path(root).resolve()
        self.params, self.mapping = preparation.preflight(params, self.root)
        self.directory = directory
        self.device_session = DeviceSession()
        self.devices: dict[str, Any] = {}
        self.outputs: dict[str, str] = {}
        self.active = False
        self.main_field_state = None
        self.state = run_format.initial_metadata(self.params)
        self.state["study_type"] = "rf_phase_px_field_states_scope"
        self.state["study_root"] = str(directory.root)

    def save(self) -> None:
        self.directory.update_config(**self.state)


def _create_study_directory(root: Path, tag: str) -> StudyDirectory:
    if any(ch in tag for ch in '/\\:*?"<>|\x00') or not tag.strip():
        raise ValueError(f"非法研究目录标签：{tag!r}")
    studies_root = data_root(root) / run_format.DATA_TYPE / "_studies"
    studies_root.mkdir(parents=True, exist_ok=True)
    timestamp = datetime.now().strftime("%m%d_%H%M%S")
    stem = f"{timestamp}_{tag}"
    counter = 1
    while True:
        study_root = studies_root / (stem if counter == 1 else f"{stem}_{counter}")
        try:
            study_root.mkdir()
            break
        except FileExistsError:
            counter += 1
    raw = study_root / "raw"
    results = study_root / "results"
    raw.mkdir()
    results.mkdir(exist_ok=True)
    return StudyDirectory(root=study_root, raw=raw, results=results, config_path=study_root / "study_config.yaml")


def _load_params(root: Path, args: argparse.Namespace) -> RfPhaseSensitivityParams:
    defaults_path = root / "params" / "experiments" / f"{run_format.EXPERIMENT_ID}.yaml"
    base = RfPhaseSensitivityParams.from_yaml(defaults_path)
    merged = base.to_external()
    schema_ver = RfPhaseSensitivityParams.schema_version
    local_path = defaults_path.with_name(f"{run_format.EXPERIMENT_ID}.local.yaml")
    if local_path.is_file():
        loaded = yaml.safe_load(local_path.read_text(encoding="utf-8")) or {}
        if isinstance(loaded, dict):
            overlay = loaded.get("parameters", loaded)
            if isinstance(overlay, dict):
                merged.update(overlay)
            if isinstance(loaded.get("schema_version"), int):
                schema_ver = int(loaded["schema_version"])
    params = RfPhaseSensitivityParams.from_external(merged, schema_version=schema_ver)
    errors = params.validate(root)
    if errors:
        raise ValueError("参数校验失败：" + "；".join(errors))
    return params
