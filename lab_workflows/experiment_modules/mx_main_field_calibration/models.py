"""Mx 主磁场（GS200）频率标定参数。"""

from __future__ import annotations
from typing import Any, ClassVar

import math
from dataclasses import dataclass

import numpy as np

from ...common import validate_safety_limit
from ...experiment_params import ExperimentParams, parameter

RF_SOURCE_AUTO = "auto"
RF_SOURCE_MFLI = "MFLI"
RF_SOURCE_DG4000 = "DG4000"
RF_SOURCE_OPTIONS = (
    (RF_SOURCE_AUTO, "按映射自动（Y_magnetic_field 端点）"),
    (RF_SOURCE_MFLI, "MFLI Signal Output 1"),
    (RF_SOURCE_DG4000, "DG4000 Y_magnetic_field"),
)
# Demod n 对应 Osc n：Y 在 MFLI 上时普通正弦由 Osc 1 经输出混频 Demod 2 产生。原子读出两种排法：
# 基础版 MFLI（无 MF-MD）用 Demod 1 / Osc 1，与输出共用 Osc 1，读出与驱动逐频点同频；
# 带 MF-MD 时可用独立的 Demod 4 / Osc 4。
MFLI_CARRIER_OSC_IDX = 0
MFLI_OUTPUT_MIXER_IDX = 1
MFLI_READOUT_DEMOD_IDX = 3
MFLI_READOUT_OSC_IDX = 3
MFLI_SHARED_READOUT_IDX = 0
MFLI_READOUT_CHOICES = (MFLI_SHARED_READOUT_IDX, MFLI_READOUT_DEMOD_IDX)
MFLI_READOUT_RULE = ("MFLI 射频源下原子读出用 Demod 1 / Osc 1（DEMOD_IDX=DEMOD_OSC_IDX=0，基础版，与输出共用 Osc 1）"
                     "或 Demod 4 / Osc 4（DEMOD_IDX=DEMOD_OSC_IDX=3，需 MF-MD）")
MFLI_SIGNAL_OUTPUT_IDX = 0


@dataclass(slots=True)
class MxMainFieldCalibrationParams(ExperimentParams):
    """主场/Pump 沿 Z、Probe 沿 X，以 Y RF 共振频率标定 GS200 主场。"""

    schema_version = 3

    system_settle_legacy_defaults: ClassVar[dict[str, float]] = {'SETTLE_TIME_S': 0.1}
    removed_temperature_keys: ClassVar[tuple[str, ...]] = ('TEMPERATURE_TOLERANCE_C', 'TEMPERATURE_STABLE_READS', 'TEMPERATURE_POLL_INTERVAL_S', 'TEMPERATURE_TIMEOUT_S')
    system_settle_s: float = parameter(default=0.1, external_name="SYSTEM_SETTLE_S", label="系统稳定时间", unit="s", group="basic", minimum=0, description="配置和温控门控共同稳定的采集前等待；组内每次换点或换态后重新等待。")
    run_tag: str = parameter(
        default="mx_main_field_cal",
        external_name="RUN_TAG",
        label="运行标签",
        group="basic",
    )
    rf_source: str = parameter(
        default=RF_SOURCE_AUTO,
        external_name="RF_SOURCE",
        label="Y 射频源",
        group="basic",
        options=RF_SOURCE_OPTIONS,
        description="auto 按 Y_magnetic_field 当前映射选择后端；显式 MFLI/DG4000 须与映射一致，否则预检拒绝。"
                    "MFLI 为 Signal Output 1 普通正弦（Osc 1 经 Demod 2 输出混频），原子读出固定 Demod 4 / Osc 4；"
                    "DG4000 为 Y_magnetic_field 映射通道正弦。",
    )
    main_field_start_ma: float = parameter(
        default=7.0,
        external_name="MAIN_FIELD_START_MA",
        label="主场电流起点",
        unit="mA",
        group="basic",
        safety_key="main_magnetic_field",
    )
    main_field_stop_ma: float = parameter(
        default=10.0,
        external_name="MAIN_FIELD_STOP_MA",
        label="主场电流终点",
        unit="mA",
        group="basic",
        safety_key="main_magnetic_field",
    )
    main_field_step_ma: float = parameter(
        default=0.5,
        external_name="MAIN_FIELD_STEP_MA",
        label="主场电流步进",
        unit="mA",
        group="basic",
        minimum=0.001,
    )
    main_field_reference_current_ma: float = parameter(
        default=9.333,
        external_name="MAIN_FIELD_REFERENCE_CURRENT_MA",
        label="预测参考电流",
        unit="mA",
        group="basic",
        safety_key="main_magnetic_field",
    )
    main_field_reference_frequency_hz: float = parameter(
        default=90000.0,
        external_name="MAIN_FIELD_REFERENCE_FREQUENCY_HZ",
        label="预测参考频率",
        unit="Hz",
        group="basic",
        minimum=0.001,
    )
    main_field_initial_hz_per_ma: float = parameter(
        default=9643.201542912248,
        external_name="MAIN_FIELD_INITIAL_HZ_PER_MA",
        label="主场初始频率斜率",
        unit="Hz/mA",
        group="basic",
        minimum=0.001,
        description="仅用于预测每个主场电流点的局部扫频中心，不作为最终标定结果。",
    )
    frequency_half_width_hz: float = parameter(
        default=10000.0,
        external_name="FREQUENCY_HALF_WIDTH_HZ",
        label="局部扫频半宽",
        unit="Hz",
        group="basic",
        minimum=0.001,
    )
    frequency_step_hz: float = parameter(
        default=500.0,
        external_name="FREQUENCY_STEP_HZ",
        label="局部扫频步进",
        unit="Hz",
        group="basic",
        minimum=0.001,
    )
    y_rf_amplitude_vpp: float = parameter(
        default=0.05,
        external_name="Y_RF_AMPLITUDE_VPP",
        label="Y RF 扫频幅度",
        unit="Vpp",
        group="basic",
        minimum=0.0,
        safety_key="Y_magnetic_field",
        description="DG4000 模式为写入 Y_magnetic_field 通道的峰峰值；MFLI 模式按峰值 Vpk = Vpp / 2 写入 "
                    "Signal Output 1 的输出混频幅度。",
    )
    gyromagnetic_ratio_hz_per_nt: float = parameter(
        default=7.0,
        external_name="GYROMAGNETIC_RATIO_HZ_PER_NT",
        label="频率-磁场换算系数",
        unit="Hz/nT",
        group="basic",
        minimum=0.001,
        description="作为精确配置常数使用，不额外传播其系统不确定度。",
    )
    frequency_duration_s: float = parameter(
        default=0.1,
        external_name="FREQUENCY_DURATION_S",
        label="频点采样时间",
        unit="s",
        group="basic",
        minimum=0.001,
    )
    temp_switch_on_lag_s: float = parameter(
        default=1.0,
        external_name="TEMP_SWITCH_ON_LAG_S",
        label="每频点温控恢复等待",
        unit="s",
        group="basic",
        minimum=0.0,
    )
    r_bad_point_std_threshold_v: float = parameter(
        default=0.01,
        external_name="R_BAD_POINT_STD_THRESHOLD_V",
        label="R 坏点标准差阈值",
        unit="V",
        group="advanced",
        minimum=0.0,
    )
    r_point_max_attempts: int = parameter(
        default=3,
        external_name="R_POINT_MAX_ATTEMPTS",
        label="R 点最大采集次数",
        group="advanced",
        minimum=1,
    )

    demod_idx: int = parameter(
        default=MFLI_READOUT_DEMOD_IDX,
        external_name="DEMOD_IDX",
        label="锁相放大器 Demod 索引",
        group="advanced",
        minimum=0,
        description="按 Demod n ↔ Osc n 使用；MFLI 射频模式 Y 输出混频占用 Demod 2，原子读出用 Demod 1（索引 0，"
                    "基础版，与输出共用 Osc 1）或 Demod 4（索引 3，需 MF-MD）。",
    )
    demod_osc_idx: int = parameter(
        default=MFLI_READOUT_OSC_IDX,
        external_name="DEMOD_OSC_IDX",
        label="锁相放大器 振荡器索引",
        group="advanced",
        minimum=0,
        description="与 Demod 编号一致；MFLI 射频模式读出参考 Osc 1（索引 0，与输出共用）或 Osc 4（索引 3，需 MF-MD）。",
    )
    hf2_signal_range_v: float = parameter(default=2.0, external_name="HF2_SIGNAL_RANGE_V", label="锁相放大器 Input1 量程", unit="V", group="advanced", minimum=0.001)
    response_rate_sa_s: float = parameter(default=1000.0, external_name="RESPONSE_RATE_SA_S", label="响应请求采样率", unit="Sa/s", group="advanced", minimum=1.0)
    response_time_constant_s: float = parameter(default=0.001, external_name="RESPONSE_TIME_CONSTANT_S", label="响应时间常数", unit="s", group="advanced", minimum=0.0)
    response_demod_order: int = parameter(default=4, external_name="RESPONSE_DEMOD_ORDER", label="响应解调阶数", group="advanced", minimum=1)


    pump_carrier_frequency_hz: float = parameter(default=100e6, external_name="PUMP_CARRIER_FREQUENCY_HZ", label="Pump AOM 载波频率", unit="Hz", group="advanced", minimum=1.0)
    pump_carrier_amplitude_vpp: float = parameter(default=0.18, external_name="PUMP_CARRIER_AMPLITUDE_VPP", label="Pump AOM 载波幅度", unit="Vpp", group="advanced", minimum=0.0, safety_key="Pump_modulation")
    pump_gate_voltage_v: float = parameter(default=5.0, external_name="PUMP_GATE_VOLTAGE_V", label="Pump RF 开关常开电平", unit="V", group="advanced", minimum=5.0, maximum=5.0, safety_key="Time_sequence")
    pump_laser_power_v: float = parameter(default=0.5, external_name="FIXED_PARAMS.Pump_laser_power", label="Pump 光功率", unit="V", group="basic", safety_key="Pump_laser_power")
    probe_laser_power_v: float = parameter(default=0.3, external_name="FIXED_PARAMS.Probe_laser_power", label="Probe 光功率", unit="V", group="basic", safety_key="Probe_laser_power")
    temperature_c: float = parameter(default=120.0, external_name="FIXED_PARAMS.temperature", label="气室温度", unit="°C", group="basic", safety_key="temperature")

    linear_r_squared_min: float = parameter(default=0.99, external_name="LINEAR_R_SQUARED_MIN", label="线性标定最低 R²", group="advanced", minimum=0.0, maximum=1.0)

    @classmethod
    def migrate_external(cls, values: dict[str, Any], schema_version: int) -> dict[str, Any]:
        # slots dataclass 的零参 super() 指向装饰前类，这里显式复刻基类检查后迁移。
        if schema_version > cls.schema_version:
            raise ValueError(f"配置 schema_version={schema_version} 高于程序支持版本 {cls.schema_version}")
        migrated = dict(values)
        if schema_version < 3:
            # 3：新增射频源选择；历史快照的射频源为 DG4000，Demod/Osc 保留原记录。
            migrated.setdefault("RF_SOURCE", RF_SOURCE_DG4000)
        return migrated

    @property
    def rf_is_mfli(self) -> bool:
        """显式选择 MFLI；auto 的实际后端由映射决定（见 rf_source.resolve_rf_kind）。"""
        return self.rf_source == RF_SOURCE_MFLI

    @property
    def y_rf_amplitude_vpk(self) -> float:
        """MFLI 输出混频峰值；DG4000 模式不使用。"""
        return self.y_rf_amplitude_vpp / 2.0

    def signed_center_hz(self, current_ma: float) -> float:
        """带符号的预测中心：总场沿正主场方向为正，跨零后为负；实测共振频率是其绝对值。"""
        return float(self.main_field_reference_frequency_hz + self.main_field_initial_hz_per_ma
                     * (float(current_ma) - self.main_field_reference_current_ma))

    def scan_currents_ma(self) -> list[float]:
        """设定轴上扫频下限大于 0 Hz 的电流点；跨零扫描时过零附近的点不扫。"""
        count = round((self.main_field_stop_ma - self.main_field_start_ma) / self.main_field_step_ma)
        axis = np.linspace(self.main_field_start_ma, self.main_field_stop_ma, count + 1)
        return [float(value) for value in axis
                if abs(self.signed_center_hz(value)) > self.frequency_half_width_hz]

    def validate_model(self) -> list[str]:
        errors: list[str] = []
        if self.rf_source not in {RF_SOURCE_AUTO, RF_SOURCE_MFLI, RF_SOURCE_DG4000}:
            errors.append("RF_SOURCE 必须是 auto、MFLI 或 DG4000")
        if self.demod_idx != self.demod_osc_idx:
            errors.append("解调器与参考振荡器编号必须一致（Demod n ↔ Osc n）")
        if self.rf_is_mfli and self.demod_idx not in MFLI_READOUT_CHOICES:
            errors.append(MFLI_READOUT_RULE)
        if not math.isfinite(self.y_rf_amplitude_vpp) or self.y_rf_amplitude_vpp <= 0:
            errors.append("Y_RF_AMPLITUDE_VPP 必须为有限正值")
        if not self.run_tag.strip():
            errors.append("RUN_TAG 不能为空")
        if self.main_field_start_ma >= self.main_field_stop_ma:
            errors.append("MAIN_FIELD_START_MA 必须小于 MAIN_FIELD_STOP_MA")
        span = self.main_field_stop_ma - self.main_field_start_ma
        count = span / self.main_field_step_ma
        if not math.isclose(count, round(count), rel_tol=0.0, abs_tol=1e-9):
            errors.append("主场电流范围必须包含整数个步进")
        freq_count = 2.0 * self.frequency_half_width_hz / self.frequency_step_hz
        if not math.isclose(freq_count, round(freq_count), rel_tol=0.0, abs_tol=1e-9):
            errors.append("局部扫频宽度必须包含整数个频率步进")
        low, high = (self.signed_center_hz(value) for value in (self.main_field_start_ma, self.main_field_stop_ma))
        if low < 0 < high:
            if -low <= self.frequency_half_width_hz or high <= self.frequency_half_width_hz:
                errors.append("跨零扫描时两端的预测中心都必须大于局部扫频半宽")
        elif min(abs(low), abs(high)) <= self.frequency_half_width_hz:
            errors.append("预测扫频下限必须大于 0 Hz")
        if self.response_rate_sa_s * self.frequency_duration_s < 8:
            errors.append("频率点预计采样数不足 8")
        for name, value in (
            ("MAIN_FIELD_START_MA", self.main_field_start_ma),
            ("MAIN_FIELD_STOP_MA", self.main_field_stop_ma),
            ("MAIN_FIELD_REFERENCE_CURRENT_MA", self.main_field_reference_current_ma),
        ):
            try:
                validate_safety_limit("main_magnetic_field", value)
            except ValueError as exc:
                errors.append(f"{name}: {exc}")
        return errors
