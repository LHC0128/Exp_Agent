"""无硬件预检、设备连接、时钟与安全收尾；导入不连接设备。

链路的器件操作复用 ``lab_workflows.steps.coil_drive_chain``，跨实验相同的连接与收尾顺序在
``lab_workflows.experiments.coil_drive_preparation``；本模块只保留本实验的预检、计划电平与收尾清单。
"""
from __future__ import annotations

from aigtek_1200b import Aigtek1200BInstrument
from oscilloscope import create_oscilloscope, create_scope_acquisition

from ...common import validate_safety_limit
from ...devices import create_signal_generator
from ...experiment_runtime import check_cancelled
from ...experiments import coil_drive_preparation as shared
from ...steps.coil_drive_chain import (
    VERTICAL_HALF_DIVISIONS,
    SafetyAbort,
    capture_config,
    configure_amplifier,
    current_limit,
    nice_up,
    scale_for,
    set_amp_output,
    set_dc as _chain_set_dc,
    sleep,
)
from .run_format import AMPLIFIER_KEY, CURRENT_LIMIT_KEY, REQUIRED_MAPPING_KEYS, SCOPE_KEY, SOURCE_KEY

__all__ = [
    "VERTICAL_HALF_DIVISIONS", "SafetyAbort", "amplifier_safety_check", "baseline_scale", "capture_config",
    "clocks", "configure_amplifier", "connect", "current_limit", "nice_up", "plan", "preflight",
    "pulse_scale", "scale_for", "set_amp_output", "set_dc", "shutdown", "sleep",
]


def amplifier_safety_check(ctx):
    return shared.amplifier_safety_check(ctx, preflight)


def plan(p):
    """计划中的电平、峰值电流与示波器窗口；预检与执行共用。"""
    vpp = p.pulse_vpp
    offset = p.pulse_baseline_v
    k = p.conversion_amps_per_volt if hasattr(p, "conversion_amps_per_volt") else p.amps_per_drive_volt
    return dict(pulse_vpp=vpp,
                pulse_offset_v=offset,
                pulse_max_v=offset + vpp / 2.0,
                pulse_min_v=offset - vpp / 2.0,
                pulse_peak_current_a=p.pulse_peak_current_ma * 1e-3,
                peak_sense_v=p.pulse_peak_current_ma * 1e-3 * p.sense_resistor_ohm)


def pulse_scale(p):
    """脉冲帧的垂直档位：覆盖峰值电流对应的采样电阻电压。"""
    return scale_for(p.pulse_peak_current_ma * 1e-3 * p.sense_resistor_ohm)


def baseline_scale(p):
    """直流基线帧的垂直档位：按 1 mA 量级，与脉冲档位区分开。"""
    return scale_for(1e-3 * p.sense_resistor_ohm)


def set_dc(ctx, volts):
    return _chain_set_dc(ctx, volts, SOURCE_KEY)


def preflight(params, root):
    mapping, limits = shared.preflight_common(
        params, root, required_keys=REQUIRED_MAPPING_KEYS, source_key=SOURCE_KEY,
        amplifier_key=AMPLIFIER_KEY, scope_key=SCOPE_KEY)
    levels = plan(params)
    for value in (levels["pulse_max_v"], levels["pulse_min_v"]):
        validate_safety_limit(SOURCE_KEY, value, limits)
    for current_a in (levels["pulse_peak_current_a"], -levels["pulse_peak_current_a"]):
        validate_safety_limit(CURRENT_LIMIT_KEY, current_a, limits)
    duty = 2.0 * max(params.pulse_widths_us) / params.pulse_period_us
    resistor = max(params.sense_resistor_ohm, params.damping_resistor_ohm)
    power = (levels["pulse_peak_current_a"]) ** 2 * duty * resistor
    if power > params.resistor_rated_w / 2:
        raise ValueError(f"电阻平均功耗 {power:.3g} W 超过额定功率 {params.resistor_rated_w:g} W 的一半")
    capture_config(params, params.capture_window_s, pulse_scale(params), sync=True)
    return params, mapping


def connect(ctx):
    return shared.connect(
        ctx, source_key=SOURCE_KEY, amplifier_key=AMPLIFIER_KEY, scope_key=SCOPE_KEY,
        create_signal_generator=create_signal_generator, create_oscilloscope=create_oscilloscope,
        create_scope_acquisition=create_scope_acquisition, amplifier_class=Aigtek1200BInstrument,
        check_cancelled=check_cancelled, preflight=preflight, configure_amplifier=configure_amplifier)


def clocks(ctx):
    return shared.clocks(ctx, source_key=SOURCE_KEY, sleep=sleep)


def shutdown(ctx):
    """先关功放去掉线圈电流，再把 Z 通道归零、关闭同步/输出、停止示波器，最后断开。"""
    return shared.shutdown(ctx, source_key=SOURCE_KEY)
