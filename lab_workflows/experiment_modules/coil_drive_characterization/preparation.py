"""无硬件预检、设备连接、时钟、示波器帧配置与安全收尾；导入不连接设备。

链路器件操作已收敛到 ``lab_workflows.steps.coil_drive_chain``，跨实验相同的连接与收尾顺序在
``lab_workflows.experiments.coil_drive_preparation``；本模块只保留实验语义：
预检边界、计划电平、脉冲记录窗与本实验的收尾清单。
"""
from __future__ import annotations

from aigtek_1200b import Aigtek1200BInstrument
from oscilloscope import create_oscilloscope, create_scope_acquisition

from ...common import validate_safety_limit
from ...devices import create_signal_generator, require_signal_generator_model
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
    "preflight", "pulse_window_s", "scale_for", "set_amp_output", "set_dc", "shutdown", "sleep",
]


def amplifier_safety_check(ctx):
    return shared.amplifier_safety_check(ctx, preflight)


def plan(p):
    """计划中的全部信号源电平、峰值电流与示波器窗口；预检和执行共用。"""
    k = p.amps_per_drive_volt
    return dict(sine_drive_peak_v=p.sine_peak_current_ma * 1e-3 / k, pulse_drive_v=p.pulse_current_ma * 1e-3 / k,
                gain_check_drive_v=p.gain_check_current_ma * 1e-3 / k)


def pulse_window_s(p, width_s):
    """脉冲记录窗：max(PULSE_WINDOW_MULTIPLE × 脉宽, PULSE_MIN_WINDOW_US)。

    触发点居中时后半窗 = 窗长/2，必须装下脉宽与 RL 衰减尾：默认参数下
    （倍数 5、下限 20 µs，本装置 τ≈0.7 µs）所有脉宽都满足「后半窗 ≥ 脉宽 + 5τ」；
    倍数与下限改动后由 test_workflow 的窗口判据用例守住这条。
    """
    return max(p.pulse_window_multiple * width_s, p.pulse_min_window_us * 1e-6)


def set_dc(ctx, volts):
    """写 Z 通道 DC 电平；安全键固定为 Z_magnetic_field。"""
    return _chain_set_dc(ctx, volts, SOURCE_KEY)


# Z 信号源用到的 DG4000 专有命令（脉冲边沿回读，用于判断脉宽钳位）。
SOURCE_DG4000_METHODS = ("get_pulse_leading", "get_pulse_trailing")


def preflight(params, root):
    mapping, limits = shared.preflight_common(
        params, root, required_keys=REQUIRED_MAPPING_KEYS, source_key=SOURCE_KEY,
        amplifier_key=AMPLIFIER_KEY, scope_key=SCOPE_KEY)
    require_signal_generator_model(mapping, (SOURCE_KEY,), "DG4000", methods=SOURCE_DG4000_METHODS)
    levels = plan(params)
    for value in (levels["sine_drive_peak_v"], -levels["sine_drive_peak_v"], levels["pulse_drive_v"],
                  levels["gain_check_drive_v"]):
        validate_safety_limit(SOURCE_KEY, value, limits)
    for current_ma in (params.sine_peak_current_ma, -params.sine_peak_current_ma, params.pulse_current_ma,
                       params.gain_check_current_ma):
        validate_safety_limit(CURRENT_LIMIT_KEY, current_ma * 1e-3, limits)
    resistor = max(params.sense_resistor_ohm, params.damping_resistor_ohm)
    power = max((params.sine_peak_current_ma * 1e-3) ** 2 / 2 * resistor,
                (params.gain_check_current_ma * 1e-3) ** 2 * resistor,
                (params.pulse_current_ma * 1e-3) ** 2 * max(params.pulse_widths_s) * params.pulse_repetition_hz * resistor)
    if power > params.resistor_rated_w / 2:
        raise ValueError(f"电阻平均功耗 {power:.3g} W 超过额定功率 {params.resistor_rated_w:g} W 的一半")
    # 记录窗在连接前就能判定，避免测到一半才拒绝。
    capture_config(params, params.zero_window_s, 1.0)
    for frequency in params.frequencies():
        capture_config(params, params.sine_cycles / frequency, 1.0, sync=True)
    for width in params.pulse_widths_s:
        capture_config(params, params.pulse_window_multiple * width, 1.0, sync=True)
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
