"""Z 脉冲链公共编排读取的参数协议、任意波常量与电流换算。

协议只描述公共编排实际访问的字段，实验自己的参数模型在结构上满足它；
导入本模块不实例化参数、不读取配置、不连接设备。

Z 线圈由 Z 通道信号源（DG4000/DG900）高阻档直驱：写入幅度是开路电动势，经
DG 源阻抗、阻尼电阻、线圈与采样电阻组成的回路产生电流。Aigtek 1200B 功放已于
2026-12-18 由用户确认永久拆除，链路里没有增益级。
"""
from __future__ import annotations

from typing import Protocol

from ...steps.coil_drive_chain import DEFAULT_DRIVE_SOURCE_IMPEDANCE_OHM, DG_HIGH_Z_MAX_VPP

__all__ = ["ARB_POINTS", "DEFAULT_DRIVE_SOURCE_IMPEDANCE_OHM", "DG_HIGH_Z_MAX_VPP", "PulseChainParams",
           "amps_per_drive_volt", "estimated_peak_current_ma", "loop_resistance_ohm", "pulse_vpp",
           "vpp_for_peak_current"]

# 任意波点数：与 pi_pulse_calibration 相同，DG4000 的上限正好是 16384 点。
ARB_POINTS = 16384


class PulseChainParams(Protocol):
    """``prep.plan`` / ``pulse_wave`` / ``rf_levels`` 实际读取的参数（单位见各实验的参数模型）。

    只列公共编排读到的字段，实验参数模型的其余字段不受约束。``z_pulse_vpp`` 是写入 Z 通道的
    高阻档幅度：以电压为输入的实验直接声明它，以目标电流为输入的实验按回路电阻派生它。
    """

    y_rf_vpp: float
    y_bias_v: float
    x_bias_v: float
    z_pulse_vpp: float
    z_pulse_edge_us: float
    z_tail_comp_enabled: bool
    z_tail_s_f: float
    z_tail_tau_e_us: float
    sense_resistor_ohm: float
    damping_resistor_ohm: float
    coil_resistance_ohm: float

    @property
    def pulse_period_us(self) -> float: ...


def loop_resistance_ohm(params) -> float:
    """Z 回路总电阻：采样 + 阻尼 + 线圈 + DG 源阻抗。"""
    return (params.sense_resistor_ohm + params.damping_resistor_ohm + params.coil_resistance_ohm
            + float(getattr(params, "z_drive_source_impedance_ohm", DEFAULT_DRIVE_SOURCE_IMPEDANCE_OHM)))


def amps_per_drive_volt(params) -> float:
    """每伏开路电动势对应的线圈电流（A/V）；直驱没有增益级，即回路电导。"""
    return 1.0 / loop_resistance_ohm(params)


def pulse_vpp(params) -> float:
    """Z 通道写入的信号源高阻档幅度（Vpp）。"""
    return float(params.z_pulse_vpp)


def vpp_for_peak_current(peak_current_ma: float, params) -> float:
    """目标峰值电流（mA）对应的高阻档幅度：Vpp = 2·I·R_loop。"""
    return 2.0 * float(peak_current_ma) * 1e-3 * loop_resistance_ohm(params)


def estimated_peak_current_ma(params) -> float:
    """按回路电阻估算的线圈峰值电流（mA），不是直接测量值。"""
    return pulse_vpp(params) / 2.0 * amps_per_drive_volt(params) * 1e3
