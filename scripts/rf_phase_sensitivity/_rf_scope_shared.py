"""rf_phase_sensitivity 各 _studies 采集脚本共用的泵浦/示波器常量、研究会话与参数加载原语。"""
from __future__ import annotations
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any
import yaml
from lab_workflows.common import data_root
from lab_workflows.experiment_modules.rf_phase_sensitivity import preparation, run_format
from lab_workflows.experiment_modules.rf_phase_sensitivity.models import RfPhaseSensitivityParams
from lab_workflows.steps import DeviceSession
from lab_workflows.steps.run_directory import write_run_config

PUMP_RESOURCE = "TCPIP0::192.168.124.32::5025::SOCKET"
PUMP_DEVICE_ID = "dg9q275000733"
PUMP_CHANNEL = 1
SCOPE_DEVICE_ID = "rigol_dho900_192_168_124_21"
PX_CHANNEL = 1
TRIGGER_CHANNEL = 3
FORBIDDEN_TAG_CHARS = set('/:*?"<>|') | {chr(92), chr(0)}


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

    study_type = ""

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
        self.state["study_type"] = self.study_type
        self.state["study_root"] = str(directory.root)

    def save(self) -> None:
        self.directory.update_config(**self.state)


def create_study_directory(root: Path, tag: str, *, readme_text: str | None = None) -> StudyDirectory:
    """在运行目录的 _studies 下新建研究目录；标签非法或目录已存在时避让重试。"""
    if any(ch in FORBIDDEN_TAG_CHARS for ch in tag) or not tag.strip():
        raise ValueError(f"非法研究目录标签：{tag!r}")
    studies_root = data_root(root) / run_format.DATA_TYPE / "_studies"
    studies_root.mkdir(parents=True, exist_ok=True)
    if readme_text is not None:
        parent_readme = studies_root / "README.md"
        if not parent_readme.exists():
            parent_readme.write_text(readme_text, encoding="utf-8")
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


def load_param_overlay(root: Path) -> tuple[dict[str, Any], int]:
    """读取实验默认参数并叠加运行目录本地覆盖层，返回（外部名参数字典, schema 版本）。"""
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
    return merged, schema_ver


def build_params(merged: dict[str, Any], schema_ver: int, root: Path) -> RfPhaseSensitivityParams:
    """按外部名参数字典构造并校验 RfPhaseSensitivityParams；校验失败时汇总原因。"""
    params = RfPhaseSensitivityParams.from_external(merged, schema_version=schema_ver)
    errors = params.validate(root)
    if errors:
        raise ValueError("参数校验失败：" + "；".join(errors))
    return params
