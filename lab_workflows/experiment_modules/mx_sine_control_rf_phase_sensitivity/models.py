"""Mx 正弦控制射频相位灵敏度测量的强类型参数。

Mx 正弦控制构型：MFLI Out1 的连续载波、Z 通道连续正弦控制场（频率恒等于
Y_RF_FREQ_HZ、偏置 0、相位 0、幅度以 Vpp 写入）、GS200 常量主场、读出锁 Demod 1 或 4。
A03/A04 保持窄带静态读出（DEMOD_TC / DEMOD_RATE）；A05 起把所选解调器 切到高带宽档
（DEMOD_DYNAMIC_TC / DEMOD_DYNAMIC_RATE），并开启 MF-MOD 的 2° 峰值相干边带 PM 按
PM_FREQUENCIES_HZ 单次顺序扫频；A06 关闭边带后仍用同一宽带档采集无调制噪声。

本实验是 Mx 相位灵敏度三实验族之一：标准 Mx 只有 GS200 常量主场，脉冲 Mx 用 Z 双脉冲，
本实验在 Z 通道始终写连续正弦控制场；三者的测量内容、阶段与产物完全一致，可逐项对比。

SKIP_FREQUENCY_RESPONSE 只跳过 A05 的 PM 扫频：相位扫描写输出相移，解调相位独立，
A05 仍把所选解调器 切到宽带档供 A06 使用，分析按默认 √Lorentzian（fc 取
DEFAULT_RESPONSE_FC_HZ、H0 = K0）回补。

主磁场默认使用固定电流，也可通过标定式反算：

    I_mA = (Y_RF_FREQ_HZ - CAL_B_HZ) / CAL_K_HZ_PER_MA

CAL_K_HZ_PER_MA 与 CAL_B_HZ 是界面参数，反算值在使用前按 main_magnetic_field
安全限值校验。
"""
from __future__ import annotations

import math
from dataclasses import dataclass
from typing import ClassVar

from ...experiment_params import ExperimentParams, parameter
from ..z_chain_common import sine_control
from ..z_chain_common.rf_phase import (MFLI_MAX_SIGOUT_V, PM_DEPTH_DEG, PM_TONE_DURATION_S,
                                       default_pm_frequencies_hz)

# MF-MOD 模式下统一 Demod n ↔ Osc n：载波由 Demod 1 / Osc 1 产生，上下边带用 Osc 2 / Osc 3（只在 A05 频响
# 扫频期间开启，A06 前关闭），原子读出固定 Demod 4 / Osc 4。索引均为 0 起。
MOD_CARRIER_OSC_IDX = 0
# MF-MOD 的上下两个边带共用同一个振荡器：真机上写 (1, 2) 后回读恒为 (2, 2)，
# 两个边带的频率也就都等于该振荡器频率。这里按真机取值，调频只改 osc 2 一处。
MOD_SIDEBAND_OSC_IDXS = (2, 2)
READOUT_OSC_IDX = 3
READOUT_DEMOD_IDX = 3

CARRIER_HZ = 5000.0
CARRIER_VPP = 0.5
# A05/A06 宽带解调默认档（时间常数 1 µs、传输率 50 kSa/s），与标准 Mx、脉冲 Mx 一致。
DYNAMIC_TC_S = 1.0e-6
DYNAMIC_RATE_SA_S = 50000.0
# 主磁场标定：11-27 实测 K_f = 11089.0 ± 9.8 Hz/mA（R² = 0.999996）、f0 = 219.7 Hz。
# 默认 b 取 279.7 Hz = 标定截距 + 60 Hz，即 Larmor 比载波低 60 Hz：零失谐处 A05 基带频响呈双极点
# （11-30 实测 √Lorentzian 拟合 chi2_red ≈ 80），−60 Hz 处拟合成单极点（chi2_red ≈ 0.58、fc ≈ 55 Hz），
# √Lorentzian 回补才成立。
CAL_K_HZ_PER_MA = 11089.0
CAL_B_HZ = 279.7
DEFAULT_RESPONSE_FC_HZ = 130.0
# 正弦控制场：Z 通道 DG4000/DG900 直驱（1200B 已拆除），偏置 0、相位 0、幅度以 Vpp 写入；
# 峰值 ±Vpp/2 只用 params/safety_limits.yaml 的 Z_magnetic_field 校验，模型不重复硬编码限值。
Z_CTRL_DEFAULT_VPP = 0.05
# 整周相位网格步长（度）：360 / 步长必须取整。
PHASE_GRID_STEP_DEG = 15.0
# 工作点局部细扫半宽与步长（度）：量 |dy/dphi|，与圆模型 R|cos phi| 互校。
FINE_SPAN_DEG = 5.0
FINE_STEP_DEG = 1.0


@dataclass(slots=True)
class MxSineControlRfPhaseSensitivityParams(ExperimentParams):
    schema_version: ClassVar[int] = 2
    system_settle_legacy_defaults: ClassVar[dict[str, float]] = {}
    # 本实验从无旧温度键迁移；保留声明供共享采集契约核对。
    removed_temperature_keys: ClassVar[tuple[str, ...]] = ()
    # Z 通道由 DG 直驱连续正弦控制场，1200B 功放已从实验系统拆除。
    z_drive_amplifier_enabled: ClassVar[bool] = False
    # 公共 Z 链协议字段；本实验不打脉冲，这些值只为共享步骤的结构兼容，不参与写入。
    amplifier_write_settings: ClassVar[bool] = False
    y_rf_phase_deg: ClassVar[float] = 0.0

    run_tag: str = parameter(default="mx_sine_phase_noise", external_name="RUN_TAG", label="运行标签", group="basic")
    y_rf_freq_hz: float = parameter(
        default=CARRIER_HZ, external_name="Y_RF_FREQ_HZ", label="载波频率", unit="Hz",
        group="basic", minimum=1000.0, maximum=20000.0,
        description="MFLI Out1连续输出的射频频率，同步决定 Z 正弦控制场频率，仅在标定模式下决定 GS200 电流。")
    y_rf_vpp: float = parameter(
        default=CARRIER_VPP, external_name="Y_RF_VPP", label="载波幅度", unit="Vpp",
        group="basic", minimum=0.001, maximum=20.0,
        description="按峰值 Vpk = Vpp / 2 写入射频载波幅度；叠加偏置后须落在 MFLI Signal Output 1 "
                    "±10 V 安全包络内。")
    x_bias_v: float = parameter(default=0.0, external_name="X_BIAS_V", label="X 静态偏置", unit="V",
                                group="basic", minimum=-10.0, maximum=10.0)
    y_bias_v: float = parameter(
        default=0.0, external_name="Y_BIAS_V", label="载波直流偏置", unit="V", group="basic",
        minimum=-10.0, maximum=10.0,
        description="叠加在 MFLI Signal Output 1 的直流偏置（sigouts/0/offset）。")
    z_ctrl_sine_vpp: float = parameter(
        default=Z_CTRL_DEFAULT_VPP, external_name="Z_CTRL_SINE_VPP", label="正弦控制场幅度", unit="Vpp",
        group="basic", minimum=0.001, maximum=20.0,
        description="Z 通道连续正弦控制场的幅度（Vpp）：频率恒等于 Y_RF_FREQ_HZ、偏置 0、相位 0，"
                    "峰值 ±Vpp/2 按 Z_magnetic_field 校验。")
    main_field_mode: str = parameter(
        default="fixed", external_name="MAIN_FIELD_MODE", label="主磁场模式", group="basic",
        options=(("fixed", "固定电流"), ("calibrated", "按频率标定")),
        description="固定模式直接设置电流；标定模式按 (f−b)/K 计算。")
    fixed_main_field_current_ma: float = parameter(
        default=-0.028, external_name="MAIN_FIELD_CURRENT_MA", label="固定主场电流", unit="mA",
        group="basic", description="仅固定模式使用；按 main_magnetic_field 安全限值校验。")
    cal_k_hz_per_ma: float = parameter(
        default=CAL_K_HZ_PER_MA, external_name="CAL_K_HZ_PER_MA", label="主磁场标定斜率 K",
        unit="Hz/mA", group="basic", minimum=1.0, maximum=1.0e6,
        description="仅用于标定模式的 f = K·I + b 斜率。")
    cal_b_hz: float = parameter(
        default=CAL_B_HZ, external_name="CAL_B_HZ", label="主磁场标定截距 b", unit="Hz",
        group="basic", minimum=-1.0e6, maximum=1.0e6,
        description="仅标定模式使用的截距；K、b 变化会改变反算电流，运行前按安全限值校验。")
    tangent_mode: bool = parameter(
        default=False, external_name="TANGENT_MODE", label="切向工作点与噪声投影", group="basic",
        description="限索引 0、固定带宽、15° 整周；连续 ±15° 细扫，以 ±2° XY 切向斜率最大处采噪声。")
    phase_grid_step_deg: float = parameter(
        default=PHASE_GRID_STEP_DEG, external_name="PHASE_GRID_STEP_DEG", label="相位网格步长",
        unit="°", group="basic", minimum=5.0, maximum=60.0,
        description="整周扫描步长；360 / 步长必须取整且至少 6 点（默认 15° 对应 24 点），最后一个点不重复首点。")
    point_duration_s: float = parameter(
        default=0.5, external_name="POINT_DURATION_S", label="单点采集时长", unit="s",
        group="basic", minimum=0.05, maximum=1.0,
        description="每个相图点、细扫点与稳定等待读数的 XY 采集时长。")
    noise_segments: int = parameter(
        default=4, external_name="NOISE_SEGMENTS", label="噪声分段数", group="basic",
        minimum=1, maximum=60,
        description="A05 独立温控窗口的噪声段数；每段恢复温控并等待后采集下一段。")
    noise_duration_s: float = parameter(
        default=4.0, external_name="NOISE_DURATION_S", label="单段噪声时长", unit="s",
        group="basic", minimum=1.0, maximum=60.0,
        description="每段关闭温控窗口内的连续采集时长；不得短于 Welch 段长。")
    welch_segment_s: float = parameter(
        default=4.0, external_name="WELCH_SEGMENT_S", label="Welch 段长", unit="s",
        group="basic", minimum=1.0, maximum=10.0)
    demod_idx: int = parameter(
        default=READOUT_DEMOD_IDX, external_name="DEMOD_IDX", label="MFLI 读出解调器索引",
        options=((0, "0 · 基础版正弦（仅固定带宽）"), (3, "3 · MF-MD + MF-MOD")),
        description="索引 0：普通正弦输出，Demod 1 与输出共用 Osc 1；索引 3：MF-MOD 载波，Demod 4 / Osc 4 读出。")
    demod_signal_range_v: float = parameter(
        default=3.0, external_name="DEMOD_SIGNAL_RANGE", label="MFLI 输入量程", unit="V",
        minimum=0.001, maximum=3.0)
    demod_order: int = parameter(default=4, external_name="DEMOD_ORDER", label="MFLI 滤波阶数",
                                 minimum=1, maximum=8)
    demod_tc_s: float = parameter(
        default=0.001, external_name="DEMOD_TC", label="读出时间常数", unit="s",
        minimum=1.0e-6, maximum=0.1,
        description="A02–A04 的窄带静态读出时间常数；A05/A06 另用 DEMOD_DYNAMIC_TC 切宽带档。")
    demod_rate_sa_s: float = parameter(
        default=5000.0, external_name="DEMOD_RATE", label="读出传输率", unit="Sa/s",
        minimum=1000.0, maximum=20000.0,
        description="所选解调器连续流传输率；A02–A04 的窄带静态读出共用该采样率。")
    demod_dynamic_tc_s: float = parameter(
        default=DYNAMIC_TC_S, external_name="DEMOD_DYNAMIC_TC", label="A05/A06 读出时间常数", unit="s",
        minimum=1.0e-6, maximum=0.1,
        description="仅对 A05 基带频响与 A06 无调制噪声放宽的宽带时间常数；A02–A04 仍用 DEMOD_TC。")
    demod_dynamic_rate_sa_s: float = parameter(
        default=DYNAMIC_RATE_SA_S, external_name="DEMOD_DYNAMIC_RATE", label="A05/A06 读出传输率",
        unit="Sa/s", minimum=1000.0, maximum=60000.0,
        description="A05/A06 高带宽连续流采样率，须不低于最高调相频率的 10 倍。")
    pm_frequencies_hz: list[float] = parameter(
        default_factory=default_pm_frequencies_hz,
        external_name="PM_FREQUENCIES_HZ", label="基带调相频率列表", unit="Hz", group="basic",
        description="A05 严格递增、不改变 5 kHz 载波，按列表顺序单次扫描（默认 3–1000 Hz：3–203 Hz 每 10 Hz "
                    "共 21 点、250–1000 Hz 每 50 Hz 共 16 点，错开 50 Hz 工频）；与标准 Mx、脉冲 Mx 共用同一张表。")
    pm_tone_duration_s: float = parameter(
        default=PM_TONE_DURATION_S, external_name="PM_TONE_DURATION_S", label="每档调相采集时长", unit="s",
        minimum=0.5, maximum=12.0,
        description="A05 每个频点关闭温控窗口内的连续采集时长；须覆盖最低频点至少 10 个周期。")
    skip_frequency_response: bool = parameter(
        default=True, external_name="SKIP_FREQUENCY_RESPONSE", label="跳过基带频响测量", group="basic",
        description="默认启用（固定带宽）：A05 不开启 PM 边带、不扫频（仍把所选解调器 切到宽带档给 A06 用），"
                    "相位扫描与载波路径不变；分析按默认 √Lorentzian 线型回补"
                    "（H0 = K0、fc 取 DEFAULT_RESPONSE_FC_HZ，fc 为拐点/HWHM 而不是 FWHM 线宽）。")
    default_response_fc_hz: float = parameter(
        default=DEFAULT_RESPONSE_FC_HZ, external_name="DEFAULT_RESPONSE_FC_HZ", label="默认响应拐点 fc",
        unit="Hz", group="basic", minimum=1.0, maximum=2000.0, active_when="SKIP_FREQUENCY_RESPONSE",
        description="跳过 A05 时使用的 √Lorentzian 拐点 fc：H(f) = H0 / sqrt(1 + (f/fc)²)。")
    dynamic_temp_switch_on_lag_s: float = parameter(
        default=4.0, external_name="DYNAMIC_TEMP_SWITCH_ON_LAG_S", label="A05/A06 温控恢复等待", unit="s",
        group="basic", minimum=0.1, maximum=30.0,
        description="A05 每个频点与 A06 每段噪声恢复温控（5 V DC + ON）后的固定等待时间。")
    system_settle_s: float = parameter(
        default=0.5, external_name="SYSTEM_SETTLE_S", label="系统稳定等待", unit="s",
        group="basic", minimum=0.1, maximum=4.0)
    temp_switch_on_lag_s: float = parameter(
        default=2.0, external_name="TEMP_SWITCH_ON_LAG_S", label="温控恢复等待", unit="s",
        minimum=0.1, maximum=30.0,
        description="每次恢复温控开关（5 V DC + ON）后的固定等待，之后才允许写盘或采下一点。")
    set_tec_target: bool = parameter(default=False, external_name="SET_TEC_TARGET", label="下发 TEC 目标温度")
    target_temperature_c: float = parameter(
        default=90.0, external_name="TARGET_TEMPERATURE_C", label="TEC 目标温度", unit="°C",
        minimum=20.0, maximum=130.0, active_when="SET_TEC_TARGET",
        description="只下发目标温度；不启停 TEC、不判稳，串口不可用时跳过。")

    @property
    def y_carrier_vpk(self) -> float:
        """射频载波幅度（Vpk）。"""
        return self.y_rf_vpp / 2.0

    @property
    def y_pm_depth_rad(self) -> float:
        """MF-MOD 相干边带调相深度（A05 扫频用；A06 前关掉上下边带）。"""
        return math.radians(PM_DEPTH_DEG)

    @property
    def carrier_osc_idx(self) -> int:
        return MOD_CARRIER_OSC_IDX

    @property
    def sideband_osc_idxs(self) -> tuple[int, int]:
        return MOD_SIDEBAND_OSC_IDXS

    @property
    def readout_osc_idx(self) -> int:
        return self.demod_idx

    @property
    def z_ctrl_peak_v(self) -> float | None:
        """正弦控制场峰值电压（V）= Vpp / 2；幅度无效时不给值。"""
        try:
            return max(abs(value) for value in sine_control.sine_levels(self.z_ctrl_sine_vpp))
        except ValueError:
            return None

    def y_output_envelope(self, *, pm_enabled: bool = False) -> tuple[float, float]:
        """MFLI Signal Output 1 的理论电压包络 (min_v, max_v)。

        pm_enabled 为真时计入 A05 的 2° 峰值相干边带，包络按 (1 + depth) 放大；
        A02–A04 与 A06 的边带关闭，按未调制载波校验。
        """
        depth = self.y_pm_depth_rad if pm_enabled and self.demod_idx == READOUT_DEMOD_IDX else 0.0
        half_span = (1.0 + depth) * self.y_carrier_vpk
        return float(self.y_bias_v - half_span), float(self.y_bias_v + half_span)

    @classmethod
    def migrate_external(cls, values: dict, schema_version: int) -> dict:
        migrated = super(MxSineControlRfPhaseSensitivityParams, cls).migrate_external(values, schema_version)
        if schema_version == 1:
            migrated.setdefault("MAIN_FIELD_MODE", "calibrated")
            migrated.setdefault("MAIN_FIELD_CURRENT_MA", cls().fixed_main_field_current_ma)
        migrated.setdefault("TANGENT_MODE", False)
        return migrated

    @property
    def main_field_current_ma(self) -> float:
        """本轮 GS200 目标电流（mA），预检、写入和快照使用同一个值。"""
        if self.main_field_mode == "fixed":
            current = self.fixed_main_field_current_ma
            if type(current) not in (int, float) or not math.isfinite(current):
                raise ValueError("固定主场电流必须是有限数值")
            return float(current)
        if self.main_field_mode != "calibrated":
            raise ValueError("MAIN_FIELD_MODE 必须为 fixed 或 calibrated")
        for name, value in (("载波频率", self.y_rf_freq_hz), ("标定斜率 K", self.cal_k_hz_per_ma),
                            ("标定截距 b", self.cal_b_hz)):
            if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
                raise ValueError(f"{name} 必须是有限数值：{value!r}")
        if self.cal_k_hz_per_ma <= 0:
            raise ValueError(f"标定斜率 K 必须为正：{self.cal_k_hz_per_ma}")
        return (self.y_rf_freq_hz - self.cal_b_hz) / self.cal_k_hz_per_ma

    @property
    def response_fc_hz_effective(self) -> float | None:
        """跳过 A05 时实际使用的默认 √Lorentzian 拐点 fc（Hz）；未跳过时为 None。"""
        return float(self.default_response_fc_hz) if self.skip_frequency_response else None

    @property
    def sweep_order_hz(self) -> list[float]:
        """A05 基带调相扫描顺序：与 PM_FREQUENCIES_HZ 严格一致，不重排、不插入频点。"""
        return list(self.pm_frequencies_hz)

    @property
    def phase_grid_deg(self) -> tuple[float, ...]:
        """整周相位网格（度）：点数 = 360 / 步长，从 0° 起，不重复 360°。"""
        return phase_grid(self.phase_grid_step_deg)

    def validate_model(self) -> list[str]:
        errors = [] if self.run_tag.strip() else ["RUN_TAG 不能为空"]
        if self.demod_idx not in (0, READOUT_DEMOD_IDX):
            errors.append("DEMOD_IDX 只允许 0（基础版）或 3（MF-MD + MF-MOD）")
        if self.demod_idx == 0 and not self.skip_frequency_response:
            errors.append("基础版 DEMOD_IDX=0 仅支持固定带宽，请设置 SKIP_FREQUENCY_RESPONSE=true")
        if self.tangent_mode and (self.demod_idx != 0 or not self.skip_frequency_response
                                  or self.phase_grid_step_deg != 15.0):
            errors.append("TANGENT_MODE 要求 DEMOD_IDX=0、SKIP_FREQUENCY_RESPONSE=true、PHASE_GRID_STEP_DEG=15")
        try:
            sine_control.sine_levels(self.z_ctrl_sine_vpp)
        except ValueError as exc:
            errors.append(str(exc))
        try:
            count = 360.0 / float(self.phase_grid_step_deg)
        except ZeroDivisionError:
            errors.append("PHASE_GRID_STEP_DEG 不能为 0")
        else:
            if not math.isfinite(count) or abs(count - round(count)) > 1e-9:
                errors.append(f"PHASE_GRID_STEP_DEG={self.phase_grid_step_deg:g} 不能整除 360°")
            elif round(count) < 6:
                errors.append("相位网格点数过少（少于 6 点），无法做圆拟合与段差分")
        try:
            current_ma = self.main_field_current_ma
        except ValueError as exc:
            errors.append(str(exc))
        else:
            if not math.isfinite(current_ma):
                errors.append(" GS200 电流不是有限值")
        # A05 的 2° 峰值边带把包络放大 (1 + depth) 倍，按最不利情形校验 Signal Output 1。
        y_min, y_max = self.y_output_envelope(pm_enabled=True)
        if max(abs(y_min), abs(y_max)) > MFLI_MAX_SIGOUT_V + 1e-9:
            errors.append(f"载波、调相边带与偏置包络 {y_min:g}～{y_max:g} V 超出 MFLI Signal Output 1 "
                          f"±{MFLI_MAX_SIGOUT_V:g} V 安全范围")
        if self.skip_frequency_response:
            if not math.isfinite(self.default_response_fc_hz) or self.default_response_fc_hz <= 0:
                errors.append("跳过基带频响时 DEFAULT_RESPONSE_FC_HZ 必须是有限正数")
        if self.welch_segment_s > self.noise_duration_s + 1e-9:
            errors.append("WELCH_SEGMENT_S 不得大于 NOISE_DURATION_S")
        samples = self.demod_rate_sa_s * self.point_duration_s
        if samples < 256:
            errors.append(f"单点样本数 {samples:.0f} 过少（至少 256），请提高 DEMOD_RATE 或 POINT_DURATION_S")
        frequencies = self.pm_frequencies_hz
        if (not 2 <= len(frequencies) <= 40
                or any(not math.isfinite(f) or not 1.0 <= f <= 1000.0 for f in frequencies)
                or any(a >= b for a, b in zip(frequencies, frequencies[1:]))):
            errors.append("PM_FREQUENCIES_HZ 须含 2–40 个严格递增的 1–1000 Hz 频点")
        else:
            # 跳过 A05 时不要求频率表覆盖 10 个周期，也不要求宽带档采样率高于最高调相频率 10 倍。
            if not self.skip_frequency_response and (
                    self.pm_tone_duration_s * frequencies[0] < 10
                    or self.demod_dynamic_rate_sa_s < 10 * max(frequencies)):
                errors.append("A05 采集至少覆盖最低频点 10 个周期，A05/A06 采样率至少为最高频点的 10 倍")
        if self.system_settle_s < 10 * self.demod_order * max(self.demod_tc_s, self.demod_dynamic_tc_s):
            errors.append("SYSTEM_SETTLE_S 必须覆盖至少 10 × 滤波阶数 × 时间常数")
        dynamic_samples = self.demod_dynamic_rate_sa_s * self.pm_tone_duration_s
        if dynamic_samples < 256:
            errors.append(f"A05 单档样本数 {dynamic_samples:.0f} 过少（至少 256），"
                          "请提高 DEMOD_DYNAMIC_RATE 或 PM_TONE_DURATION_S")
        return errors

    @classmethod
    def derive_external(cls, values):
        """表单派生预览：当前模式的 GS200 电流、正弦控制场峰值、调相频点与噪声统计量；校验不通过时不给值。"""
        params = cls.from_external(values)
        if params.validate_model():
            return {}
        return dict(
            main_field_current_ma=params.main_field_current_ma,
            y_rf_vpk=params.y_carrier_vpk,
            z_ctrl_vpp=params.z_ctrl_sine_vpp,
            z_ctrl_peak_v=params.z_ctrl_peak_v,
            response_fc_hz_effective=params.response_fc_hz_effective,
            pm_depth_deg_peak=PM_DEPTH_DEG,
            pm_sweep_order_hz=params.sweep_order_hz,
            phase_point_count=len(params.phase_grid_deg),
            welch_resolution_hz=(1.0 / params.welch_segment_s if params.welch_segment_s > 0 else float("nan")),
            total_noise_duration_s=params.noise_segments * params.noise_duration_s,
        )


def phase_grid(step_deg: float) -> tuple[float, ...]:
    """按步长生成整周网格；步长不能整除 360° 时抛出。"""
    step = float(step_deg)
    if not math.isfinite(step) or step <= 0:
        raise ValueError(f"相位网格步长必须是有限正数：{step_deg!r}")
    count = 360.0 / step
    if abs(count - round(count)) > 1e-9:
        raise ValueError(f"相位网格步长 {step:g}° 不能整除 360°")
    return tuple(index * step for index in range(int(round(count))))
