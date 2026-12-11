"""无硬件预检、设备连接、时钟、示波器帧配置与安全收尾；导入不连接设备。

链路器件操作复用 ``lab_workflows.steps.coil_drive_chain``，跨实验相同的连接与收尾顺序在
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
    "VERTICAL_HALF_DIVISIONS", "SafetyAbort", "amplifier_safety_check", "capture_config",
    "clocks", "configure_amplifier", "connect", "current_limit", "nice_up", "plan",
    "preflight", "scale_for", "set_amp_output", "set_dc", "shutdown", "sleep",
]


def amplifier_safety_check(ctx):
    return shared.amplifier_safety_check(ctx, preflight)


def plan(p):
    """计划中的信号源电平、峰值电流与示波器窗口；预检与执行共用。"""
    baseline_v = p.baseline_setpoint_voltage
    pulse_offset_v = p.pulse_baseline_voltage
    pulse_vpp = p.pulse_vpp
    k = p.conversion_amps_per_volt
    offset_a = p.conversion_offset_ma * 1e-3
    return dict(baseline_nominal_v=baseline_v,
                pulse_vpp=pulse_vpp,
                pulse_offset_nominal_v=pulse_offset_v,
                pulse_max_v=pulse_offset_v + pulse_vpp / 2.0,
                pulse_min_v=pulse_offset_v - pulse_vpp / 2.0,
                baseline_current_a=p.baseline_current_ma * 1e-3,
                pulse_peak_current_a=p.pulse_peak_current_ma * 1e-3,
                pulse_low_current_a=k * (pulse_offset_v - pulse_vpp / 2.0) + offset_a,
                pulse_high_current_a=k * (pulse_offset_v + pulse_vpp / 2.0) + offset_a)


def zero_scale(p):
    """A03 零点帧的垂直档位：只按 DG 0 V 下的 mA 量级选档，与 A04 基线目标无关。"""
    return scale_for(1e-3 * p.sense_resistor_ohm)


def pulse_scale(p):
    return scale_for(p.pulse_peak_current_ma * 1e-3 * p.sense_resistor_ohm)


def baseline_scale(p):
    """A04 基线帧的垂直档位：覆盖目标基线电流；自动量程仍会逐档兜底。"""
    peak = max(abs(p.baseline_current_ma) * 1e-3, 1e-3)
    return scale_for(peak * p.sense_resistor_ohm)


def set_dc(ctx, volts):
    return _chain_set_dc(ctx, volts, SOURCE_KEY)


def preflight(params, root):
    mapping, limits = shared.preflight_common(
        params, root, required_keys=REQUIRED_MAPPING_KEYS, source_key=SOURCE_KEY,
        amplifier_key=AMPLIFIER_KEY, scope_key=SCOPE_KEY)
    levels = plan(params)
    for value in (levels["baseline_nominal_v"], levels["pulse_offset_nominal_v"],
                  levels["pulse_max_v"], levels["pulse_min_v"]):
        validate_safety_limit(SOURCE_KEY, value, limits)
    for current_a in (levels["baseline_current_a"], levels["pulse_low_current_a"], levels["pulse_high_current_a"]):
        validate_safety_limit(CURRENT_LIMIT_KEY, current_a, limits)
    duty = 2.0 * params.pulse_width_us / params.pulse_period_us
    resistor = max(params.sense_resistor_ohm, params.damping_resistor_ohm)
    power = max((levels["pulse_peak_current_a"]) ** 2 * duty * resistor,
                (levels["baseline_current_a"]) ** 2 * resistor)
    if power > params.resistor_rated_w / 2:
        raise ValueError(f"电阻平均/瞬时功耗 {power:.3g} W 超过额定功率 {params.resistor_rated_w:g} W 的一半")
    # 连接前先验证示波器窗口可组成合法时基。
    capture_config(params, params.zero_window_s, zero_scale(params))
    capture_config(params, params.pulse_capture_window_s, pulse_scale(params), sync=True)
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
    """先关功放去掉线圈电流，再把 Z 通道归零并关闭同步/输出、停止示波器，最后断开全部设备。"""
    return shared.shutdown(ctx, source_key=SOURCE_KEY)
