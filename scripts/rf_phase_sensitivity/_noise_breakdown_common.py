"""noise_breakdown_6states 的阶段子模块：公共常量、状态定义、研究会话与参数加载。"""
from __future__ import annotations
import argparse
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any
import numpy as np
import yaml
from lab_workflows.common import data_root
from lab_workflows.experiment_modules.rf_phase_sensitivity import analysis_steps, preparation
from lab_workflows.experiment_modules.rf_phase_sensitivity import run_format
from lab_workflows.experiment_modules.rf_phase_sensitivity.models import RfPhaseSensitivityParams
from lab_workflows.plotting import COLOR_BROWN, COLOR_GRAY, COLOR_GREEN, COLOR_OPTIMAL, COLOR_ORANGE
from lab_workflows.plotting import COLOR_PURPLE
from lab_workflows.steps import DeviceSession
from lab_workflows.steps.run_directory import write_run_config

PUMP_RESOURCE = "TCPIP0::192.168.124.32::5025::SOCKET"
PUMP_DEVICE_ID = "dg9q275000733"
PUMP_CHANNEL = 1
CONST_Z_MA_DEFAULT = 0.3893
MAINS_HARMONICS_HZ = analysis_steps.MAINS_HARMONICS_HZ
SHORT_LABELS = {
    "all_on": "All ON",
    "rf_only": "Y RF only",
    "ctrl_only": "Z ctrl only",
    "pump_off": "Pump OFF",
    "const_z_rf_on": "Const-Z + RF",
    "const_z_rf_off": "Const-Z, RF OFF",
}


@dataclass(frozen=True, slots=True)
class StateSpec:
    state_id: str
    label_zh: str
    label_en: str
    xy_label: str
    pump_on: bool
    rf_on: bool
    z_on: bool
    main_field_mode: str  # "pulse_default" | "const_z"
    color: str
    linestyle: str
    linewidth: float
    alpha: float
    zorder: int


FOUR_STATES: tuple[StateSpec, ...] = (
    StateSpec(
        state_id="all_on",
        label_zh="全开（Pump + Y 射频 + Z 脉冲控制）",
        label_en="All ON (Pump + Y RF + Z ctrl)",
        xy_label="noise_all_on_xy",
        pump_on=True,
        rf_on=True,
        z_on=True,
        main_field_mode="pulse_default",
        color=COLOR_OPTIMAL,
        linestyle="-",
        linewidth=1.35,
        alpha=0.92,
        zorder=5,
    ),
    StateSpec(
        state_id="rf_only",
        label_zh="仅开 Y 射频场（Z 脉冲控制关闭）",
        label_en="Y RF ON, Z ctrl OFF",
        xy_label="noise_rf_only_xy",
        pump_on=True,
        rf_on=True,
        z_on=False,
        main_field_mode="pulse_default",
        color=COLOR_ORANGE,
        linestyle="-",
        linewidth=1.20,
        alpha=0.88,
        zorder=3,
    ),
    StateSpec(
        state_id="ctrl_only",
        label_zh="仅开 Z 脉冲控制（Y 射频关闭）",
        label_en="Z ctrl ON, Y RF OFF",
        xy_label="noise_ctrl_only_xy",
        pump_on=True,
        rf_on=False,
        z_on=True,
        main_field_mode="pulse_default",
        color=COLOR_GREEN,
        linestyle="-",
        linewidth=1.15,
        alpha=0.88,
        zorder=4,
    ),
    StateSpec(
        state_id="pump_off",
        label_zh="关闭泵浦光（192.168.124.32 CH1 OFF）",
        label_en="Pump OFF (Y RF + Z ctrl ON)",
        xy_label="noise_pump_off_xy",
        pump_on=False,
        rf_on=True,
        z_on=True,
        main_field_mode="pulse_default",
        color=COLOR_GRAY,
        linestyle="--",
        linewidth=1.05,
        alpha=0.88,
        zorder=2,
    ),
)

CONST_Z_STATES: tuple[StateSpec, ...] = (
    StateSpec(
        state_id="const_z_rf_on",
        label_zh="GS200 常数 Z（{ma:g} mA，Z 脉冲关）+ Y 射频 ON",
        label_en="Const Z (GS200 {ma:g} mA, Z pulses OFF) + Y RF ON",
        xy_label="noise_const_z_rf_on_xy",
        pump_on=True,
        rf_on=True,
        z_on=False,
        main_field_mode="const_z",
        color=COLOR_PURPLE,
        linestyle="-.",
        linewidth=1.30,
        alpha=0.92,
        zorder=4,
    ),
    StateSpec(
        state_id="const_z_rf_off",
        label_zh="GS200 常数 Z（{ma:g} mA，Z 脉冲关）+ Y 射频 OFF",
        label_en="Const Z (GS200 {ma:g} mA, Z pulses OFF) + Y RF OFF",
        xy_label="noise_const_z_rf_off_xy",
        pump_on=True,
        rf_on=False,
        z_on=False,
        main_field_mode="const_z",
        color=COLOR_BROWN,
        linestyle="--",
        linewidth=1.20,
        alpha=0.90,
        zorder=3,
    ),
)

ALL_STATES: tuple[StateSpec, ...] = (*FOUR_STATES, *CONST_Z_STATES)


def _format_labels(spec: StateSpec, const_z_ma: float | None) -> tuple[str, str]:
    ma = CONST_Z_MA_DEFAULT if const_z_ma is None else float(const_z_ma)
    return spec.label_zh.format(ma=ma), spec.label_en.format(ma=ma)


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
        self.state["study_type"] = "rf_phase_noise_breakdown_6states"
        self.state["study_root"] = str(directory.root)

    def save(self) -> None:
        self.directory.update_config(**self.state)


def _create_study_directory(root: Path, tag: str) -> StudyDirectory:
    if any(ch in tag for ch in '/\\:*?"<>|\x00') or not tag.strip():
        raise ValueError(f"非法研究目录标签：{tag!r}")
    studies_root = data_root(root) / run_format.DATA_TYPE / "_studies"
    studies_root.mkdir(parents=True, exist_ok=True)
    parent_readme = studies_root / "README.md"
    if not parent_readme.exists():
        parent_readme.write_text(
            "# rf_phase_sensitivity 探索研究目录\n\n"
            "本目录存放射频相位灵敏度探索脚本生成的原始 .npz 帧、配置快照与结果图表（不进 git）。\n",
            encoding="utf-8",
        )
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
    if args.vpp is not None:
        merged["Y_RF_VPP"] = float(args.vpp)
    if args.duration is not None:
        merged["NOISE_DURATION_S"] = float(args.duration)
    if args.n_avg is not None:
        merged["NOISE_N_AVG"] = int(args.n_avg)
    if args.temp_lag is not None:
        merged["DYNAMIC_TEMP_SWITCH_ON_LAG_S"] = float(args.temp_lag)
    if args.welch_segment is not None:
        merged["WELCH_SEGMENT_S"] = float(args.welch_segment)
    elif args.duration is not None and float(args.duration) < float(merged.get("WELCH_SEGMENT_S", 4.0)):
        # 段长小于原 Welch 分段时自动把 Welch 窗缩到段长，保证每段仍有 1 个 PSD 窗。
        merged["WELCH_SEGMENT_S"] = float(args.duration)
    params = RfPhaseSensitivityParams.from_external(merged, schema_version=schema_ver)
    errors = params.validate(root)
    if errors:
        raise ValueError("参数校验失败：" + "；".join(errors))
    return params

def _trapz(values: np.ndarray, grid: np.ndarray) -> float:
    trapz = getattr(np, "trapezoid", None) or np.trapz
    return float(trapz(values, grid)) if grid.size >= 2 else 0.0


def _smooth(values, window_samples: int):
    """居中移动平均；窗长取 5 kHz 解调镜像周期的整数倍时会把该镜像压掉。"""
    v = np.asarray(values, float)
    n = int(window_samples)
    if n <= 1 or n >= v.size:
        return v
    cumulative = np.cumsum(np.concatenate(([0.0], v)))
    return (cumulative[n:] - cumulative[:-n]) / n


def _spur_window(rate_sa_s: float, carrier_hz: float = 5000.0, cycles: int = 7) -> int:
    """去 5 kHz 解调镜像的移动平均窗：正好覆盖整数个镜像周期（53571.4 Sa/s 时为 75 点）。"""
    return max(1, int(round(cycles * float(rate_sa_s) / float(carrier_hz))))


def _median_phasor(phasors) -> complex:
    return complex(float(np.median(phasors.real)), float(np.median(phasors.imag)))


def _median_spectrum(frames, segment_s: float):
    """逐帧算 Welch PSD 后按频率点取中位；单帧大瞬态不会把整段 PSD 抬起来。"""
    frequency = None
    stacked = []
    first_details: dict[str, Any] = {}
    for frame in frames:
        freq, psd, details = analysis_steps.welch_segmented([frame], segment_s)
        if frequency is None:
            frequency, first_details = freq, details
        elif freq.shape != frequency.shape or not np.allclose(freq, frequency, rtol=1e-9, atol=1e-9):
            raise ValueError("各噪声帧的 Welch 频率网格不一致")
        stacked.append(np.asarray(psd, float))
    combined = dict(first_details, aggregation="median_across_frames", frames=len(stacked))
    return frequency, np.median(np.vstack(stacked), axis=0), combined


def _noise_config(config: dict[str, Any]) -> dict[str, Any]:
    """读取本轮噪声分段配置；兼容历史 four_state_noise 键与更新后的 noise_breakdown 键。"""
    for key in ("noise_breakdown", "six_state_noise", "four_state_noise"):
        block = config.get(key)
        if isinstance(block, dict):
            return block
    return {}
