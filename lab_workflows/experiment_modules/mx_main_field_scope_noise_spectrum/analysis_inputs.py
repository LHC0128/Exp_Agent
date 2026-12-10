"""运行目录加载、输入校验与配置解析；不改写已有产物。"""

from __future__ import annotations

from dataclasses import fields
import hashlib
import json
import math
from pathlib import Path
from typing import Any

import numpy as np
import yaml

from ...experiment_runtime import check_cancelled
from .models import MxMainFieldScopeNoiseSpectrumParams
from .stages import ANALYSIS_KEYS
from . import run_format


def plain(value):
    """接口状态使用严格 JSON；原科学数组和科学报告仍沿用原格式。"""
    if isinstance(value, dict):
        return {key: plain(item) for key, item in value.items()}
    if isinstance(value, (tuple, list)):
        return [plain(item) for item in value]
    if isinstance(value, float) and not math.isfinite(value):
        return None
    return value


class AnalysisQualityError(ValueError):
    """原始数据不合格；拒绝破坏仍可查看的旧产物。"""


def contained(path, root):
    path = Path(path)
    if not path.resolve().is_relative_to(Path(root).resolve()) or path.resolve() != path.absolute():
        raise AnalysisQualityError(f"路径经过目录联接或越出运行目录: {path}")
    return path


def signature(path):
    if not path.is_file():
        return None
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return [path.stat().st_size, digest.hexdigest()]


def resolve_options(params, options):
    if unknown := options.keys() - set(ANALYSIS_KEYS):
        raise ValueError("不支持的分析覆盖参数：" + "、".join(sorted(unknown)))
    resolved = type(params).from_external(params.to_external() | options)
    for field in fields(resolved):
        if field.metadata.get("external_name") not in ANALYSIS_KEYS:
            continue
        value = getattr(resolved, field.name)
        for bound, invalid in (("minimum", lambda v, limit: v < limit), ("maximum", lambda v, limit: v > limit)):
            limit = field.metadata.get(bound)
            if limit is not None and invalid(value, limit):
                raise ValueError(f"{field.metadata['external_name']} 超出 {bound}")
    if errors := resolved.validate_model():
        raise ValueError("；".join(errors))
    return resolved


def fingerprint(run_dir):
    config, _ = load_config(run_dir)
    config = {key: value for key, value in config.items() if key not in ("analysis_status", "analysis_error")}
    raw = contained(run_dir / "raw", run_dir)
    return dict(config_sha256=hashlib.sha256(json.dumps(config, sort_keys=True, ensure_ascii=False).encode()).hexdigest(),
        raw_files={p.relative_to(run_dir).as_posix(): signature(contained(p, run_dir))
                   for p in sorted(raw.rglob("*")) if p.is_file()}, analysis_version="main-field-scope-v1")


def load_config(run_dir):
    contained(run_dir / "experiment_config.yaml", run_dir)
    params, config = _load_params(run_dir)
    return config, params


def load_inputs(run_dir, params=None):
    config, saved_params = load_config(run_dir)
    params = params or saved_params
    records = _load_waveforms(contained(run_dir / "raw", run_dir))
    currents = np.asarray([r["main_field_current_ma"] for r in records])
    control = np.asarray([r["control_frequency_hz"] for r in records])
    larmor = np.asarray([r["larmor_frequency_hz"] for r in records])
    predicted = params.main_field_calibration_hz_per_ma * currents + params.main_field_calibration_intercept_hz
    if (not np.all(np.isfinite(predicted)) or not np.allclose(predicted, control, rtol=0, atol=1e-6)
            or not np.allclose(larmor, control, rtol=0, atol=1e-9) or np.any(np.diff(control) <= 0)
            or any(r["point_index"] >= params.control_frequency_points for r in records)):
        raise AnalysisQualityError("原始波形索引、主场标定或控制频率轴不一致")
    # 先检查完整 Welch 网格，坏输入不会先归档已有科学结果。
    frequency = None
    for record in records:
        n = min(params.welch_nperseg, len(record["voltage_v"]))
        axis = np.fft.rfftfreq(n, 1 / record["actual_rate_sa_s"])
        if frequency is not None and (axis.shape != frequency.shape or not np.allclose(axis, frequency, rtol=1e-8, atol=1e-8)):
            raise AnalysisQualityError("各主场点的真实采样率或 Welch 频率轴不一致")
        frequency = axis
    if np.count_nonzero((frequency > 0) & (frequency <= params.control_frequency_stop_hz)) < 3:
        raise AnalysisQualityError("拟合频率点不足 3 个")
    return dict(completed_points=len(records), raw_format_version=config.get("raw_format_version"),
                parameter_schema_version=config.get("schema_version"), acquisition_signal="SDS CH1 PD voltage")


def _builtin(value: Any) -> Any:
    if isinstance(value, dict):
        return {str(key): _builtin(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_builtin(item) for item in value]
    if isinstance(value, np.ndarray):
        return value.tolist()
    if isinstance(value, np.generic):
        return value.item()
    return value


def _load_params(
    run_dir: Path,
) -> tuple[MxMainFieldScopeNoiseSpectrumParams, dict[str, Any]]:
    config_path = run_dir / "experiment_config.yaml"
    if not config_path.exists():
        raise FileNotFoundError(f"未找到实验配置: {config_path}")
    with config_path.open(encoding="utf-8") as stream:
        config = yaml.safe_load(stream) or {}
    if reason := run_format.analysis_block_reason(config):
        raise AnalysisQualityError(reason)
    params = MxMainFieldScopeNoiseSpectrumParams.from_external(
        config.get("parameters", {}),
        schema_version=int(config.get("schema_version", 1)),
    )
    errors = params.validate_model()
    if errors:
        raise ValueError("；".join(errors))
    return params, config


def _load_waveforms(raw_dir: Path) -> list[dict[str, Any]]:
    records: list[dict[str, Any]] = []
    for path in sorted(raw_dir.glob("waveform_I*.npz")):
        check_cancelled()
        contained(path, raw_dir.parent)
        with np.load(path, allow_pickle=False) as data:
            time_s = np.asarray(data["time_s"], dtype=float)
            voltage_v = np.asarray(data["voltage_v"], dtype=float)
            if (time_s.ndim != 1 or voltage_v.ndim != 1 or time_s.size != voltage_v.size or time_s.size < 8
                    or not np.all(np.isfinite(time_s)) or not np.all(np.isfinite(voltage_v)) or np.any(np.diff(time_s) <= 0)):
                raise ValueError(f"示波器时间轴与波形长度无效: {path}")
            sample_interval_s = float(np.median(np.diff(time_s)))
            if not np.isfinite(sample_interval_s) or sample_interval_s <= 0.0:
                raise ValueError(f"示波器时间轴采样间隔无效: {path}")
            calculated_rate_sa_s = 1.0 / sample_interval_s
            saved_rate_sa_s = float(data["actual_rate_sa_s"])
            if not np.isclose(
                calculated_rate_sa_s,
                saved_rate_sa_s,
                rtol=1e-6,
                atol=1e-6,
            ):
                raise ValueError(f"保存采样率与真实时间轴不一致: {path}")
            records.append(
                {
                    "path": path,
                    "point_index": int(data["point_index"]),
                    "control_frequency_hz": float(data["control_frequency_hz"]),
                    "larmor_frequency_hz": float(data["larmor_frequency_hz"]),
                    "main_field_current_ma": float(data["main_field_current_ma"]),
                    "actual_rate_sa_s": calculated_rate_sa_s,
                    "scale_used_v_div": float(data["scale_used_v_div"]),
                    "voltage_v": voltage_v,
                }
            )
    if len(records) < 10:
        raise ValueError(
            f"至少需要 10 个完整主场示波器点，当前仅发现 {len(records)} 个"
        )
    records.sort(key=lambda item: int(item["point_index"]))
    indices = [r["point_index"] for r in records]
    if len(set(indices)) != len(indices) or min(indices) < 0:
        raise AnalysisQualityError("原始波形点索引重复或为负数")
    return records
