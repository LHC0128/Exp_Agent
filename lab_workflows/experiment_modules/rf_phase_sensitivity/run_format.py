"""原始格式 v1：单帧时序、实际时间轴及 JSON 回读快照；参数版本独立。"""
from __future__ import annotations

from typing import Any, TypeGuard

import json
import math
import re
from pathlib import Path
from zipfile import BadZipFile

import numpy as np
import yaml

from ..z_chain_common.keys import (
    LOCKIN_KEY, MAIN_FIELD_KEY, RF_KEY,
    SOURCE_KEY, TEMP_SWITCH_KEY, TRIGGER_KEY, X_KEY,
)
from .models import RfPhaseSensitivityParams
from ...common import atomic_write

# 1200B 已永久拆除：DG 直驱不再要求 coil_drive_amplifier 映射。
REQUIRED_MAPPING_KEYS = (
    SOURCE_KEY, X_KEY, TRIGGER_KEY, TEMP_SWITCH_KEY, LOCKIN_KEY,
    MAIN_FIELD_KEY, RF_KEY,
)
# Y 的静态声明是两种载波路径的共同下限 sine（DG 通道或 MFLI 信号输出均可）；DEMOD0_IDX=3 的 MF-MOD 载波
# 另需 mfmod，由模块预检按参数核对。Z 写任意波并 arm 无限 burst，X 只写 DC 偏置。
DRIVE_REQUIREMENTS = {
    SOURCE_KEY: frozenset({"arbitrary", "infinite_burst"}),
    X_KEY: frozenset({"dc"}),
    RF_KEY: frozenset({"sine"}),
}

EXPERIMENT_ID = "rf-phase-sensitivity"
DATA_TYPE = "rf_phase_sensitivity"
RAW_FORMAT_VERSION = 1
SUMMARY = "phase_sensitivity_summary.json"
RESPONSE_PLOT = "phase_response.png"
LOCAL_PLOT = "local_calibration.png"
TRANSFER_TABLE = "phase_transfer.csv"
TRANSFER_PLOT = "phase_transfer.png"
NOISE_TABLE = "phase_noise.csv"
NOISE_PLOT = "phase_noise.png"
# 每张结果图成对写 PNG/PDF；A05/A06 的单面板双纵轴图另有 <stem>.chart.json 交互数据。
# A03 整周相图与 A04 局部标定图含色标和可能的 X 放大插图，交互模板不能忠实表达，只写 PNG/PDF。
CHART_SUFFIX = ".chart.json"
RESULT_PLOTS = (RESPONSE_PLOT, LOCAL_PLOT, TRANSFER_PLOT, NOISE_PLOT)
INTERACTIVE_PLOTS = (TRANSFER_PLOT, NOISE_PLOT)
# 结果为每图成对 PNG/PDF；交互数据只在图中存在可导出数据时生成，因此单独列出。
RESULT_FILES = (*RESULT_PLOTS, *(name.replace(".png", ".pdf") for name in RESULT_PLOTS))
CHART_FILES = tuple(name.removesuffix(".png") + CHART_SUFFIX for name in INTERACTIVE_PLOTS)
_ARRAYS = {"xy": ("time_s", "x_v", "y_v"), "scope": ("time_s", "reference_v", "coil_v")}
_MAX_POINTS = 5_000_000
_LEGACY_V1_ADDED_KEYS = frozenset({"DEMOD0_DYNAMIC_TC", "DEMOD0_DYNAMIC_RATE"})
_LEGACY_V2_ADDED_KEYS = frozenset({"DYNAMIC_TEMP_SWITCH_ON_LAG_S", "NOISE_N_AVG"})
# 4：功放物理旁路，新增 DG 直驱电压设定与源阻抗。
_LEGACY_V3_ADDED_KEYS = frozenset({"Z_PULSE_VPP", "Z_DRIVE_SOURCE_IMPEDANCE_OHM"})
# 5：新增跳过基带频响选项与默认响应拐点。
_LEGACY_V4_ADDED_KEYS = frozenset({"SKIP_FREQUENCY_RESPONSE", "DEFAULT_RESPONSE_FC_HZ"})
_KNOWN_SCHEMA_VERSIONS = frozenset({1, 2, 3, 4, RfPhaseSensitivityParams.schema_version})


def initial_metadata(p: RfPhaseSensitivityParams) -> dict[str, Any]:
    return dict(experiment_id=EXPERIMENT_ID, experiment_type=DATA_TYPE, data_type=DATA_TYPE,
                execution_mode="typed_workflow", raw_format_version=RAW_FORMAT_VERSION, completion_status="running",
                data_files=[], actual_rates={}, phase_response={}, calibration={}, transfer=[], noise={},
                temperature_gating=dict(scope="each_atomic_record", off_voltage_v=0., on_voltage_v=5.,
                                        system_settle_s=p.system_settle_s, on_lag_s=p.temp_switch_on_lag_s,
                                        dynamic_on_lag_s=p.dynamic_temp_switch_on_lag_s),
                temperature=dict(target_temperature_c=p.target_temperature_c if p.set_tec_target else None,
                                 actual_temperature_c=None, controlled_by_experiment=False,
                                 mode="program" if p.set_tec_target else "external"),
                predicted=dict(z_pulse_vpp=p.pulse_vpp, pulse_period_us=p.pulse_period_us,
                               estimated_peak_current_ma=p.estimated_peak_current_ma,
                               z_drive_amplifier_enabled=False,
                               z_drive_source_impedance_ohm=p.z_drive_source_impedance_ohm,
                               loop_resistance_ohm=p.loop_resistance_ohm,
                               pm_sweep_order_hz=p.sweep_order_hz,
                               # 跳过 A05 时的默认线宽口径：fc 取参数、仅在跳过时有值；
                               # transfer_skip 统一按 {requested, skipped, fc_hz, reason} 记录请求与结果。
                               response_fc_hz=p.response_fc_hz_effective,
                               transfer_skip=dict(requested=p.skip_frequency_response, skipped=False,
                                                  fc_hz=p.response_fc_hz_effective, reason="")))


def read_config(path):
    try:
        return yaml.safe_load(Path(path).read_text(encoding="utf-8"))
    except (OSError, UnicodeError, yaml.YAMLError):
        return None


def parameters(config):
    version = config.get("schema_version")
    if version not in _KNOWN_SCHEMA_VERSIONS:
        raise ValueError("不支持该参数版本")
    values = config["parameters"]
    if not isinstance(values, dict):
        raise ValueError("运行参数快照格式无效")
    expected = set(RfPhaseSensitivityParams.external_names())
    if version < 2:
        expected -= _LEGACY_V1_ADDED_KEYS
    if version < 3:
        expected -= _LEGACY_V2_ADDED_KEYS
    if version < 4:
        expected -= _LEGACY_V3_ADDED_KEYS
    if version < 5:
        expected -= _LEGACY_V4_ADDED_KEYS
    if values.keys() != expected:
        raise ValueError("运行参数快照缺键或包含未知字段")
    return RfPhaseSensitivityParams.from_external(values, schema_version=version)


def recorded_parameters(config):
    return parameters(config).to_external()


def format_block_reason(config):
    if not isinstance(config, dict):
        return "运行配置不是有效 YAML 映射"
    if (config.get("experiment_id"), config.get("data_type")) != (EXPERIMENT_ID, DATA_TYPE):
        return "运行目录属于其他实验"
    if type(config.get("raw_format_version")) is not int or config["raw_format_version"] != RAW_FORMAT_VERSION:
        return "不支持该原始数据格式版本"
    try:
        if errors := parameters(config).validate_model():
            raise ValueError("；".join(errors))
    except (KeyError, TypeError, ValueError) as exc:
        return f"历史参数快照无效：{exc}"
    return ""


def analysis_block_reason(config):
    if reason := format_block_reason(config):
        return reason
    if config.get("completion_status") not in {"completed", "failed", "cancelled"}:
        return "本轮采集未结束或缺少明确终态，不读取可能仍在写入的目录"
    return ""


def frame_path(run_dir, label):
    if not isinstance(label, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,80}", label):
        raise ValueError("原始帧标签无效")
    root = Path(run_dir).resolve()
    path = root / "raw" / (label + ".npz")
    if path.resolve() != path:
        raise ValueError("原始帧路径不能含链接或越界")
    return path


def _is_real(value: object) -> TypeGuard[int | float]:
    """精确为 int 或 float（排除 bool 与 numpy 标量），即原 type(x) in (int, float) 判断。"""
    return type(value) in (int, float)


def _validate_frame(label, kind, metadata, arrays):
    if kind not in _ARRAYS or set(arrays) != set(_ARRAYS[kind]):
        raise ValueError(f"{label} 原始帧数组字段不符合 v1")
    if not isinstance(metadata, dict) or metadata.get("kind") != kind or metadata.get("label") != label:
        raise ValueError(f"{label} 原始帧身份不符")
    rate = metadata.get("rate_sa_s")
    if not _is_real(rate) or not math.isfinite(rate) or rate <= 0:
        raise ValueError(f"{label} 缺少真实采样率")
    if kind == "xy" and (metadata.get("time_source") != "module_timestamp" or not isinstance(metadata.get("lockin"), dict)):
        raise ValueError(f"{label} 缺少锁相回读或仪器时间戳")
    time = arrays["time_s"]
    if not 8 <= time.size <= _MAX_POINTS or any(
        values.ndim != 1 or values.shape != time.shape or values.dtype.kind not in "fiu" or not np.isfinite(values).all()
        for values in arrays.values()
    ):
        raise ValueError(f"{label} 原始帧数据长度、维度或数值无效")
    dt = np.diff(time)
    if not np.allclose(dt, 1 / rate, atol=0, rtol=0.003):
        raise ValueError(f"{label} 时间轴不连续或与实际采样率不一致")


def write_frame(run_dir, label, kind, metadata, **arrays):
    path = frame_path(run_dir, label)
    if path.exists():
        raise FileExistsError(f"本轮原始帧已存在，不覆盖 {path.name}")
    meta = dict(metadata, label=label, kind=kind)
    _validate_frame(label, kind, meta, arrays)
    payload = json.dumps(meta, ensure_ascii=False, allow_nan=False)
    # 不覆盖：同名帧已存在即 FileExistsError；逐帧写盘不 fsync，保持采集节拍。
    atomic_write(path, lambda stream: np.savez_compressed(stream, metadata=np.asarray(payload), **arrays),
                 overwrite=False, fsync=False)
    return "raw/" + path.name


def read_frame(run_dir, label, kind):
    path = frame_path(run_dir, label)
    try:
        with np.load(path, allow_pickle=False) as archive:
            if kind not in _ARRAYS or set(archive.files) != {"metadata", *_ARRAYS[kind]}:
                raise ValueError(f"{label} 原始帧字段不符合 v1")
            meta = json.loads(archive["metadata"].item())
            arrays = {key: archive[key] for key in _ARRAYS[kind]}
    except (OSError, BadZipFile, EOFError, TypeError, ValueError) as exc:
        raise ValueError(f"{label} 原始帧无法读取：{exc}") from exc
    _validate_frame(label, kind, meta, arrays)
    return meta, arrays
