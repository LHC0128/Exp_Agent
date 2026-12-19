"""标准实验运行目录与配置快照。"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any
import logging

import yaml

from ..common import atomic_write, find_project_root, load_safety_limits
from ..experiment_runtime import report_run_directory
from ..instrument_config import instrument_config_snapshot
from ..wiring import WiringStorageError, read_wiring_snapshot
from lab_workflows.common import data_root


logger = logging.getLogger(__name__)


def write_run_config(path: Path, config: dict[str, Any]) -> None:
    """同目录临时写完后原子替换；失败保留原配置，不把并发写合并。"""
    atomic_write(path, lambda stream: yaml.safe_dump(config, stream, allow_unicode=True, sort_keys=False), text=True)


@dataclass(slots=True)
class RunDirectory:
    root: Path
    raw: Path
    results: Path
    config_path: Path

    def update_config(self, **updates: Any) -> dict[str, Any]:
        data: dict[str, Any] = {}
        if self.config_path.exists():
            with self.config_path.open(encoding="utf-8") as stream:
                loaded = yaml.safe_load(stream)
                data = {} if loaded is None else loaded
        if not isinstance(data, dict):
            raise ValueError("运行配置必须是 YAML 对象")
        data.update(updates)
        write_run_config(self.config_path, data)
        return data


def require_run_directory(directory: RunDirectory | None) -> RunDirectory:
    """返回已创建的运行目录；尚未创建时抛出 RuntimeError。"""
    if directory is None:
        raise RuntimeError("运行目录尚未创建")
    return directory


def create_run_directory(
    experiment_type: str,
    run_tag: str,
    parameters: dict[str, Any],
    *,
    schema_version: int = 1,
    project_root: Path | None = None,
) -> RunDirectory:
    project_root = project_root or find_project_root()
    timestamp = datetime.now().strftime("%m%d_%H%M%S")
    if any(character in run_tag for character in "/\\:\x00"):
        raise ValueError("运行标签不能包含路径分隔符")
    base = data_root(project_root) / experiment_type
    base.mkdir(parents=True, exist_ok=True)
    stem = f"{timestamp}_{run_tag}"
    counter = 1
    while True:
        root = base / (stem if counter == 1 else f"{stem}_{counter}")
        try:
            root.mkdir()
            break
        except FileExistsError:
            counter += 1
    raw = root / "raw"
    results = root / "results"
    raw.mkdir()
    results.mkdir(exist_ok=True)
    config_path = root / "experiment_config.yaml"
    try:
        wiring = read_wiring_snapshot(project_root)
    except WiringStorageError as exc:
        # 接线记录是附加信息，读取失败不阻塞实验创建，也不伪造空图。
        wiring_revision = None
        wiring_snapshot = None
        wiring_snapshot_error = str(exc)
    else:
        wiring_revision = wiring.revision
        wiring_snapshot = wiring.model_dump(mode="json", exclude={"revision"})
        wiring_snapshot_error = None
    instrument_snapshot = instrument_config_snapshot(project_root)
    config = {
        "experiment_type": experiment_type,
        "schema_version": schema_version,
        "run_tag": run_tag,
        "timestamp": timestamp,
        "parameters": parameters,
        "mapping_snapshot": instrument_snapshot["resolved_mapping"],
        "setup_id": instrument_snapshot["setup_id"],
        "setup_label": instrument_snapshot["setup_label"],
        "beam_geometry": instrument_snapshot["beam_geometry"],
        "coil_snapshot": instrument_snapshot["coils"],
        "device_library_revision": instrument_snapshot["device_library_revision"],
        "physical_mapping_revision": instrument_snapshot["physical_mapping_revision"],
        "device_library_snapshot": instrument_snapshot["device_library"],
        "physical_mapping_snapshot": instrument_snapshot["physical_mappings"],
        "wiring_revision": wiring_revision,
        "wiring_snapshot": wiring_snapshot,
        "wiring_snapshot_error": wiring_snapshot_error,
        "safety_limits_snapshot": load_safety_limits(project_root),
        "actual_rates": {},
        "data_files": [],
    }
    write_run_config(config_path, config)
    report_run_directory(root, experiment_type)
    return RunDirectory(root, raw, results, config_path)
