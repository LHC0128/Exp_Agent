"""measure 的阶段子模块：公共常量、研究会话与参数加载（拆分自 measure.py，行为不变）。"""
from __future__ import annotations
import argparse
from dataclasses import dataclass
from datetime import datetime
import math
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
DEFAULT_K_HZ_PER_MA = 11089.0
DEFAULT_B_HZ = 219.7
FORBIDDEN_TAG_CHARS = set('/:*?"<>|') | {chr(92), chr(0)}
# 与 rf_phase_response / rf_phase_sensitivity 研究同口径的低频段；50/100 Hz 工频另行报告。
BAND_HZ = (3.0, 50.0)
MAINS_HZ = (50.0, 100.0, 150.0, 200.0, 250.0)
# 帧体检：帧内最强单音幅度不得超过直流的这一比例，否则该帧不是滤波后的解调直流。
# 只查 100 Hz 以上的单音：低频段的涨落就是待测噪声本身，不能当单音。
MAX_TONE_OVER_DC = 0.2
TONE_MIN_HZ = 100.0
MAX_STD_OVER_DC = 5.0
MIN_DC_MV = 0.5
# 工作点局部细扫半宽与步长（度）：量 |dy/dphi|，与圆模型 R|cos phi| 互校。
FINE_SPAN_DEG = 5.0
FINE_STEP_DEG = 1.0
FINE_POINT_S = 0.5
# 开扫前等原子响应建立：相邻两次直流相量差降到阈值以下再扫，超时带读数继续并记录。
STABLE_TOL_V = 0.1e-3
STABLE_TIMEOUT_S = 180.0
STABLE_POLL_S = 3.0
STABLE_READ_S = 0.2


@dataclass(frozen=True, slots=True)
class StudyDirectory:
    root: Path
    raw: Path
    results: Path
    config_path: Path

    def update_config(self, **updates: Any) -> dict[str, Any]:
        write_run_config(self.config_path, dict(updates))
        return updates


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
        self.state["study_type"] = "mx_standard_phase_noise"
        self.state["study_root"] = str(directory.root)

    def save(self) -> None:
        self.directory.update_config(**self.state)


def _create_study_directory(root: Path, tag: str) -> StudyDirectory:
    if any(ch in FORBIDDEN_TAG_CHARS for ch in tag) or not tag.strip():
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
    (study_root / "raw").mkdir()
    (study_root / "results").mkdir()
    return StudyDirectory(root=study_root, raw=study_root / "raw", results=study_root / "results",
                          config_path=study_root / "study_config.yaml")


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
    if args.vpp is not None:
        merged["Y_RF_VPP"] = float(args.vpp)
    if args.freq_hz is not None:
        merged["Y_RF_FREQ_HZ"] = float(args.freq_hz)
    if args.duration is not None:
        merged["NOISE_DURATION_S"] = float(args.duration)
    if args.segments is not None:
        merged["NOISE_N_AVG"] = int(args.segments)
    if args.temp_lag is not None:
        merged["DYNAMIC_TEMP_SWITCH_ON_LAG_S"] = float(args.temp_lag)
    if args.welch_segment is not None:
        merged["WELCH_SEGMENT_S"] = float(args.welch_segment)
    if args.point_duration is not None:
        merged["STATIC_POINT_DURATION_S"] = float(args.point_duration)
    params = RfPhaseSensitivityParams.from_external(merged, schema_version=schema_ver)
    errors = params.validate(root)
    if errors:
        raise ValueError("参数校验失败：" + "；".join(errors))
    return params


def gs200_current_for_frequency_ma(freq_hz: float, k_hz_per_ma: float, b_hz: float) -> float:
    """由主磁场标定式 f = K*I + b 反算 GS200 电流（mA）；只此一条路径，不接受手填覆盖。"""
    for name, value in (("射频频率", freq_hz), ("标定斜率 K", k_hz_per_ma), ("标定截距 b", b_hz)):
        if not math.isfinite(value):
            raise ValueError(f"{name} 必须是有限值：{value}")
    if k_hz_per_ma <= 0:
        raise ValueError(f"标定斜率 K 必须为正：{k_hz_per_ma}")
    return (freq_hz - b_hz) / k_hz_per_ma
