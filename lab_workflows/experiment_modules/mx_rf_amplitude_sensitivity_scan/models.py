"""双构型射频幅扫：明确每个工作点的构型、顺序、驱动及离线折算参数。"""
from __future__ import annotations

import math
from dataclasses import dataclass, fields, replace
from typing import ClassVar

import numpy as np

from ...experiment_params import ExperimentParams, parameter
from ..z_chain_common.rf_phase import MFLI_MAX_SIGOUT_V
from ..z_chain_common.welch_psd import MIN_WELCH_SEGMENTS

DEFAULT_VPP = (0.01, 0.02, 0.03, 0.04, 0.05, 0.06, 0.07, 0.08, 0.09, 0.10,
               0.15, 0.20, 0.30, 0.40, 0.50, 0.60, 0.70, 0.80, 0.90, 1.00)
QUICK_VPP = (0.01, 0.03, 0.05, 0.10, 0.20, 0.50, 1.00)


@dataclass(frozen=True, slots=True)
class ScanPoint:
    index: int
    mode: str
    vpp: float
    repeat: int
    prefix: str
    current_ma: float


@dataclass(slots=True)
class MxRfAmplitudeSensitivityScanParams(ExperimentParams):
    system_settle_legacy_defaults: ClassVar[dict[str, float]] = {}
    removed_temperature_keys: ClassVar[tuple[str, ...]] = ()
    demod_idx: ClassVar[int] = 0
    readout_osc_idx: ClassVar[int] = 0
    carrier_osc_idx: ClassVar[int] = 0
    skip_frequency_response: ClassVar[bool] = True
    phase_grid_step_deg: ClassVar[float] = 15.0
    phase_grid_deg: ClassVar[tuple[float, ...]] = tuple(range(0, 360, 15))
    pm_frequencies_hz: ClassVar[tuple[float, ...]] = (0.0,)  # 基础版载波，无调相边带
    tangent_mode: ClassVar[bool] = True
    set_tec_target: ClassVar[bool] = False
    z_drive_amplifier_enabled: ClassVar[bool] = False
    amplifier_write_settings: ClassVar[bool] = False
    y_rf_phase_deg: ClassVar[float] = 0.0

    run_tag: str = parameter(default="mx_rf_amp", external_name="RUN_TAG", label="运行标签", group="basic")
    resume_run_dir: str = parameter(
        default="", external_name="RESUME_RUN_DIR", label="续测来源目录名", group="basic",
        description="留空为新测；仅填写同实验安全结束的中断运行目录名，复核完整点后另存新目录。")
    mode: str = parameter(
        default="paired", external_name="MODE", label="测量构型", group="basic",
        options=(("paired", "双构型逐幅配对"), ("standard", "静磁场标准 Mx"), ("sine", "正弦控制")))
    pair_order: str = parameter(
        default="alternate", external_name="PAIR_ORDER", label="配对顺序", group="basic",
        options=(("alternate", "逐对交替"), ("standard_first", "标准优先"), ("sine_first", "正弦优先")))
    repeats: int = parameter(default=1, external_name="REPEATS", label="重复轮数", group="basic",
                             minimum=1, maximum=20)
    scan_type: str = parameter(
        default="custom", external_name="SCAN_TYPE", label="扫描方式", group="basic",
        options=(("custom", "自定义列表"), ("linear", "线性"), ("log", "对数"), ("quick", "快速七点")))
    amplitudes_vpp: list[float] = parameter(
        default_factory=lambda: list(DEFAULT_VPP), external_name="AMPLITUDES_VPP", label="自定义射频幅度",
        unit="Vpp", group="basic", description="按列表顺序扫描，允许单点；重复测量请设置重复轮数。")
    start_vpp: float = parameter(
        default=0.01, external_name="START_VPP", label="起始幅度", unit="Vpp",
        group="basic", minimum=0.001, maximum=20.0)
    stop_vpp: float = parameter(
        default=1.0, external_name="STOP_VPP", label="终止幅度", unit="Vpp",
        group="basic", minimum=0.001, maximum=20.0)
    point_count: int = parameter(
        default=20, external_name="POINT_COUNT", label="线性或对数幅度点数", unit="",
        group="basic", minimum=2, maximum=200)
    y_rf_freq_hz: float = parameter(
        default=5000.0, external_name="Y_RF_FREQ_HZ", label="载波频率", unit="Hz",
        group="basic", minimum=1000.0, maximum=20000.0,
        description="射频和正弦控制频率；标准主场按 (f−b)/K 计算。")
    x_bias_v: float = parameter(default=0.0, external_name="X_BIAS_V", label="X 静态偏置", unit="V",
                                group="basic", minimum=-10.0, maximum=10.0)
    y_bias_v: float = parameter(
        default=0.0, external_name="Y_BIAS_V", label="载波直流偏置", unit="V", group="basic",
        minimum=-10.0, maximum=10.0,
        description="叠加在 MFLI Signal Output 1 的直流偏置（sigouts/0/offset）。")
    z_ctrl_sine_vpp: float = parameter(
        default=2.9, external_name="Z_CTRL_SINE_VPP", label="正弦控制场幅度", unit="Vpp",
        group="basic", minimum=0.001, maximum=20.0,
        description="Z 通道连续正弦控制场的幅度（Vpp）：频率恒等于 Y_RF_FREQ_HZ、偏置 0、相位 0，"
                    "峰值 ±Vpp/2 按 Z_magnetic_field 校验。")
    sine_current_ma: float = parameter(
        default=-0.0252, external_name="SINE_CURRENT_MA", label="正弦固定主场电流", unit="mA", group="basic")
    cal_k_hz_per_ma: float = parameter(
        default=11089.0, external_name="CAL_K_HZ_PER_MA", label="主磁场标定斜率 K",
        unit="Hz/mA", group="basic", minimum=1.0, maximum=1.0e6,
        description="仅用于标定模式的 f = K·I + b 斜率。")
    cal_b_hz: float = parameter(
        default=279.7, external_name="CAL_B_HZ", label="主磁场标定截距 b", unit="Hz",
        group="basic", minimum=-1.0e6, maximum=1.0e6,
        description="仅标定模式使用的截距；K、b 变化会改变反算电流，运行前按安全限值校验。")
    point_duration_s: float = parameter(
        default=0.2, external_name="POINT_DURATION_S", label="单点采集时长", unit="s",
        group="basic", minimum=0.05, maximum=1.0,
        description="每个相图点、细扫点与稳定等待读数的 XY 采集时长。")
    noise_segments: int = parameter(
        default=8, external_name="NOISE_SEGMENTS", label="噪声分段数", group="basic",
        minimum=MIN_WELCH_SEGMENTS, maximum=60,
        description="独立温控窗口的噪声段数；每段恢复温控并等待后采集下一段。")
    noise_duration_s: float = parameter(
        default=4.0, external_name="NOISE_DURATION_S", label="单段噪声时长", unit="s",
        group="basic", minimum=1.0, maximum=10.0,
        description="每段关闭温控窗口内的连续采集时长；与 Welch 段长相同。")
    welch_segment_s: float = parameter(
        default=4.0, external_name="WELCH_SEGMENT_S", label="Welch 段长", unit="s",
        group="basic", minimum=1.0, maximum=10.0)
    demod_signal_range_v: float = parameter(
        default=3.0, external_name="DEMOD_SIGNAL_RANGE", label="MFLI 输入量程", unit="V",
        minimum=0.001, maximum=3.0)
    demod_order: int = parameter(default=4, external_name="DEMOD_ORDER", label="MFLI 滤波阶数",
                                 minimum=1, maximum=8)
    demod_tc_s: float = parameter(
        default=0.001, external_name="DEMOD_TC", label="读出时间常数", unit="s",
        minimum=1.0e-6, maximum=0.1,
        description="相图与细扫 的窄带静态读出时间常数；噪声 另用 DEMOD_DYNAMIC_TC 切宽带档。")
    demod_rate_sa_s: float = parameter(
        default=5000.0, external_name="DEMOD_RATE", label="读出传输率", unit="Sa/s",
        minimum=1000.0, maximum=20000.0,
        description="所选解调器连续流传输率；相图与细扫 的窄带静态读出共用该采样率。")
    demod_dynamic_tc_s: float = parameter(
        default=1.0e-6, external_name="DEMOD_DYNAMIC_TC", label="噪声 读出时间常数", unit="s",
        minimum=1.0e-6, maximum=0.1,
        description="仅对 噪声放宽的宽带时间常数；相图与细扫 仍用 DEMOD_TC。")
    demod_dynamic_rate_sa_s: float = parameter(
        default=50000.0, external_name="DEMOD_DYNAMIC_RATE", label="噪声 读出传输率",
        unit="Sa/s", minimum=1000.0, maximum=60000.0,
        description="噪声 高带宽连续流采样率，须高于统计频带上限的两倍。")
    dynamic_temp_switch_on_lag_s: float = parameter(
        default=4.0, external_name="DYNAMIC_TEMP_SWITCH_ON_LAG_S", label="噪声 温控恢复等待", unit="s",
        group="basic", minimum=0.1, maximum=30.0,
        description="每段噪声恢复温控（5 V DC + ON）后的固定等待时间。")
    system_settle_s: float = parameter(
        default=0.5, external_name="SYSTEM_SETTLE_S", label="系统稳定等待", unit="s",
        group="basic", minimum=0.1, maximum=4.0)
    temp_switch_on_lag_s: float = parameter(
        default=2.0, external_name="TEMP_SWITCH_ON_LAG_S", label="温控恢复等待", unit="s",
        minimum=0.1, maximum=30.0,
        description="每次恢复温控开关（5 V DC + ON）后的固定等待，之后才允许写盘或采下一点。")
    standard_fc_hz: float = parameter(
        default=130.0, external_name="STANDARD_FC_HZ", label="标准响应拐点", unit="Hz",
        group="basic", minimum=1, maximum=2000)
    sine_fc_hz: float = parameter(
        default=130.0, external_name="SINE_FC_HZ", label="正弦响应拐点", unit="Hz",
        group="basic", minimum=1, maximum=2000)
    fit_min_vpp: float = parameter(
        default=0.01, external_name="FIT_MIN_VPP", label="反比拟合起始幅度", unit="Vpp",
        group="basic", minimum=0.001, maximum=20)
    fit_max_vpp: float = parameter(
        default=0.5, external_name="FIT_MAX_VPP", label="反比拟合终止幅度", unit="Vpp",
        group="basic", minimum=0.001, maximum=20)
    band_min_hz: float = parameter(
        default=3.0, external_name="BAND_MIN_HZ", label="统计频段下限", unit="Hz",
        group="basic", minimum=0.1, maximum=1000)
    band_max_hz: float = parameter(
        default=50.0, external_name="BAND_MAX_HZ", label="统计频段上限", unit="Hz",
        group="basic", minimum=0.1, maximum=1000)
    floor_min_hz: float = parameter(
        default=1.0, external_name="FLOOR_MIN_HZ", label="底噪搜索下限", unit="Hz",
        group="basic", minimum=1, maximum=1000)
    floor_max_hz: float = parameter(
        default=1000.0, external_name="FLOOR_MAX_HZ", label="底噪搜索上限", unit="Hz",
        group="basic", minimum=1, maximum=1000)
    floor_points: int = parameter(
        default=100, external_name="FLOOR_POINTS", label="最低频箱数量", unit="",
        group="basic", minimum=1, maximum=1000)

    def amplitudes(self) -> list[float]:
        if self.scan_type == "custom":
            values = self.amplitudes_vpp
        elif self.scan_type == "quick":
            values = QUICK_VPP
        elif self.scan_type in ("linear", "log"):
            if type(self.point_count) is not int or not 2 <= self.point_count <= 200:
                raise ValueError("POINT_COUNT 须为 2–200 的整数")
            if not all(0.001 <= v <= 20 for v in (self.start_vpp, self.stop_vpp)):
                raise ValueError("START_VPP 和 STOP_VPP 须在 0.001–20 Vpp 内")
            spacing = np.geomspace if self.scan_type == "log" else np.linspace
            values = spacing(self.start_vpp, self.stop_vpp, self.point_count).tolist()
        else:
            raise ValueError("SCAN_TYPE 无效")
        if not isinstance(values, (list, tuple)) or not 1 <= len(values) <= 200:
            raise ValueError("AMPLITUDES_VPP 须含 1–200 个幅度")
        if any(type(v) not in (int, float) or not 0.001 <= v <= 20 for v in values):
            raise ValueError("AMPLITUDES_VPP 各项须在 0.001–20 Vpp 内")
        if len(set(values)) != len(values):
            raise ValueError("幅度不能重复；请用 REPEATS 指定重复轮数")
        return list(map(float, values))

    @property
    def standard_current_ma(self) -> float:
        if self.cal_k_hz_per_ma <= 0:
            raise ValueError("CAL_K_HZ_PER_MA 须为正")
        return (self.y_rf_freq_hz - self.cal_b_hz) / self.cal_k_hz_per_ma

    def plan(self) -> list[ScanPoint]:
        if self.mode not in ("paired", "standard", "sine"):
            raise ValueError("MODE 无效")
        if self.pair_order not in ("alternate", "standard_first", "sine_first"):
            raise ValueError("PAIR_ORDER 无效")
        if type(self.repeats) is not int or not 1 <= self.repeats <= 20:
            raise ValueError("REPEATS 须为 1–20 的整数")
        amplitudes = self.amplitudes()
        points = []
        for repeat in range(self.repeats):
            for vpp in amplitudes:
                modes = (self.mode,)
                if self.mode == "paired":
                    modes = ("standard", "sine")
                    if self.pair_order == "sine_first" or (self.pair_order == "alternate" and len(points) % 4):
                        modes = modes[::-1]
                for mode in modes:
                    i = len(points)
                    current = self.standard_current_ma if mode == "standard" else self.sine_current_ma
                    if not math.isfinite(current):
                        raise ValueError("主场电流必须为有限值")
                    points.append(ScanPoint(i, mode, vpp, repeat, f"p{i:04d}", current))
        return points

    def for_point(self, point: ScanPoint) -> MxRfAmplitudeSensitivityScanParams:
        return replace(self, mode=point.mode, scan_type="custom", amplitudes_vpp=[point.vpp], repeats=1)

    @property
    def y_rf_vpp(self) -> float:
        if self.scan_type != "custom" or len(self.amplitudes_vpp) != 1:
            raise ValueError("射频输出需要先指定工作点")
        return self.amplitudes_vpp[0]

    @property
    def main_field_current_ma(self) -> float:
        if self.mode == "paired":
            raise ValueError("主场设置需要先指定构型")
        return self.standard_current_ma if self.mode == "standard" else self.sine_current_ma

    @property
    def default_response_fc_hz(self) -> float:
        if self.mode == "paired":
            raise ValueError("带宽折算需要先指定构型")
        return self.standard_fc_hz if self.mode == "standard" else self.sine_fc_hz

    @property
    def input_range_v(self) -> float:
        return self.demod_signal_range_v

    @property
    def y_carrier_vpk(self) -> float:
        return self.y_rf_vpp / 2

    def y_output_envelope(self, *, pm_enabled: bool = False) -> tuple[float, float]:
        return self.y_bias_v - self.y_carrier_vpk, self.y_bias_v + self.y_carrier_vpk

    def validate_model(self) -> list[str]:
        errors = []
        for f in fields(self):
            v = getattr(self, f.name)
            if f.type == "float" and (type(v) not in (int, float) or not math.isfinite(v)):
                errors.append(f"{f.metadata['external_name']} 必须是有限数值")
            if f.type == "int" and type(v) is not int:
                errors.append(f"{f.metadata['external_name']} 必须是整数")
        if errors:
            return errors
        if not self.run_tag.strip():
            errors.append("RUN_TAG 不能为空")
        source = self.resume_run_dir
        if source and (source != source.strip() or source.endswith(".") or any(ch in source for ch in "/\\:\x00")):
            errors.append("RESUME_RUN_DIR 仅接受单层目录名")
        try:
            points = self.plan()
        except ValueError as exc:
            errors.append(str(exc))
        else:
            if any(abs(self.y_bias_v) + p.vpp / 2 > MFLI_MAX_SIGOUT_V for p in points):
                errors.append("载波与直流偏置的电压包络超出 MFLI 输出范围")
        if self.fit_min_vpp >= self.fit_max_vpp:
            errors.append("FIT_MIN_VPP 必须小于 FIT_MAX_VPP")
        if self.band_min_hz >= self.band_max_hz:
            errors.append("BAND_MIN_HZ 必须小于 BAND_MAX_HZ")
        if self.floor_max_hz - self.floor_min_hz < self.floor_points:
            errors.append("底噪频带内没有足够的 1 Hz 频箱")
        if self.demod_dynamic_rate_sa_s <= 2 * max(self.band_max_hz, self.floor_max_hz):
            errors.append("DEMOD_DYNAMIC_RATE 须大于最高分析频率的两倍")
        if self.noise_duration_s != self.welch_segment_s:
            errors.append("NOISE_DURATION_S 须与 WELCH_SEGMENT_S 一致")
        if self.demod_rate_sa_s * self.point_duration_s < 256:
            errors.append("静态相位点至少需要 256 个样本")
        if self.system_settle_s < 10 * self.demod_order * max(self.demod_tc_s, self.demod_dynamic_tc_s):
            errors.append("SYSTEM_SETTLE_S 须覆盖至少 10 × 滤波阶数 × 时间常数")
        return errors
