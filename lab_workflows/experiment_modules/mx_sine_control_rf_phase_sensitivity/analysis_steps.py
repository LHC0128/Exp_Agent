"""Mx 正弦控制射频相位灵敏度的相图、基带频响与相位灵敏度离线算法；不连接仪器，不改写 raw。

A03/A04 的圆拟合、工作点斜率与帧体检同时用作采集期判据；A05 的基带频响用共享泄漏模型
拟合音调幅值，并按 √Lorentzian H0 归一化；A06 的无调制噪声经 Welch PSD 与共享回补折算成
相位灵敏度（µrad/√Hz）。A05 被跳过时不拟合实测频响，改用默认 √Lorentzian（fc 取参数、
H0 = K0）回补全频段，summary 标记 transfer_skipped 与 response_model。
通用算法、summary 结构与四张图已迁到 z_chain_common.mx_phase_sensitivity_analysis；本模块
只绑定本实验的 run_format、分析版本、产物文件名与细扫常量，保留同名公开函数、模块级
别名与既有 monkeypatch 点，行为、summary 字段与错误文案不变。帧体检、圆拟合、切线指标、
细扫斜率与锁相回读校验仍由 z_chain_common.mx_phase 提供；所有拟合都基于已保存的原始帧，
可离线重算。
"""
from __future__ import annotations

from pathlib import Path

import numpy as np

from ..z_chain_common import (mx_phase, mx_phase_sensitivity_analysis as shared, spectrum_plot,
                              tone_fit, transfer, welch_psd)
from . import run_format
from .models import FINE_SPAN_DEG, FINE_STEP_DEG
from .run_format import (DIAGRAM_PLOT, NOISE_PLOT, PHASE_NOISE_PLOT, PHASE_TRANSFER_PLOT, SUMMARY,
                         require_raw_format)
from .stages import ANALYSIS_KEYS

# 历史脚本与测试按 analysis_steps.transfer / tone_fit / welch_psd / spectrum_plot /
# require_raw_format 取共享实现；保持这些模块名是可导入的模块属性。
_COMPAT_MODULES = (spectrum_plot, tone_fit, transfer, welch_psd, require_raw_format)

# 帧体检、圆拟合、逐段切线指标、细扫斜率与锁相回读校验与 Mx 正弦控制场优化实验共用
# z_chain_common.mx_phase；模块级别名保持既有导入路径不变。本实验的细扫斜率取默认的
# measured 口径（实测相位角）。
frame_quality = mx_phase.frame_quality
circle_fit = mx_phase.circle_fit
phasor_angles_deg = mx_phase.phasor_angles_deg
diagram_metrics = mx_phase.diagram_metrics
choose_working_point = mx_phase.choose_working_point
as_phasors = mx_phase.as_phasors
frame_phasors = mx_phase.frame_phasors
_lockin_state = mx_phase._lockin_state
_same_lockin = mx_phase.same_lockin
fine_scan_slope = mx_phase.fine_scan_slope

# 测量口径固定取 y 走线（工作点切线投影）；θ 走线只作诊断。常量与共享分析模块同源。
NOISE_LOWPASS_HZ = shared.NOISE_LOWPASS_HZ
THETA_WRAP_LIMIT_RAD = shared.THETA_WRAP_LIMIT_RAD
BAND_HZ = shared.BAND_HZ
MAINS_HZ = shared.MAINS_HZ
FRAME_ERRORS = shared.FRAME_ERRORS
# 分析算法不变时保持版本号，历史对照与 11-27 两轮实测的 summary 可直接比较。
ANALYSIS_VERSION = "mx-sine-control-rf-phase-sensitivity-v1"

SPEC = shared.AnalysisSpec(
    run_format=run_format,
    experiment_id=run_format.EXPERIMENT_ID,
    data_type=run_format.DATA_TYPE,
    analysis_version=ANALYSIS_VERSION,
    summary_name=SUMMARY,
    diagram_plot=DIAGRAM_PLOT,
    noise_plot=NOISE_PLOT,
    phase_transfer_plot=PHASE_TRANSFER_PLOT,
    phase_noise_plot=PHASE_NOISE_PLOT,
    fine_span_deg=FINE_SPAN_DEG,
    fine_step_deg=FINE_STEP_DEG,
    analysis_keys=ANALYSIS_KEYS,
)


def fine_offsets() -> np.ndarray:
    """工作点附近等步长细扫的偏移序列（默认 ±5°、步长 1°，共 11 点）。"""
    return shared.fine_offsets(SPEC)


def load_frames(run_dir: Path, labels, *, dynamic: bool = False) -> list[dict]:
    """按标签读取原始 XY 帧并体检；任一帧不合格即中止。"""
    return shared.load_frames(SPEC, run_dir, labels, dynamic=dynamic)


def load_config(run_dir: Path):
    """读取本轮 experiment_config.yaml 与参数快照，不使用当前默认值代替。"""
    return shared.load_config(SPEC, run_dir)


def resolve_options(base, options):
    """按本实验的分析覆盖键校验并应用覆盖值。"""
    return shared.resolve_options(SPEC, base, options)


def transfer_rows(run_dir: Path, attempts) -> list[dict]:
    """读取 A05 每档 XY 帧，按共享泄漏模型拟合音调并给出 |H(f)|。"""
    return shared.transfer_rows(SPEC, run_dir, attempts)


def analyze_data(run_dir: Path, config: dict) -> dict:
    """读原始帧，输出 summary.json 与四张图；返回供会话摘要使用的精简结论。"""
    if (config.get("parameters") or {}).get("TANGENT_MODE") is True:
        from . import tangent_analysis
        return tangent_analysis.analyze_data(run_dir, config)
    return shared.analyze_data(SPEC, run_dir, config)


# 纯路径、指纹、谱统计与绘图不绑定实验身份，直接复用共享实现并保留模块级公开名。
output_path = shared.output_path
signature = shared.signature
fingerprint = shared.fingerprint
band_median = shared.band_median
mains_median = shared.mains_median
lowpass_keep_dc = shared.lowpass_keep_dc
plot_diagram = shared.plot_diagram
plot_noise = shared.plot_noise
compact = shared.compact