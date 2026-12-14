"""Mx 正弦控制场最优幅度扫描的强类型参数。

链路：GS200 固定或标定主场 + MFLI Out1 连续载波
（不开启 PM 边带）+ Z 通道 DG4000/DG900 直驱的连续正弦控制场（频率恒等于载波）+ 所选解调器 读出。

本实验逐频率扫描正弦控制场幅度 Vpp，求使工作点斜率 |dY/dphi| 最大的幅度，并把最优幅度
与射频频率拟合成本实验的交付结论：

    V_opt = EST_SLOPE_VPP_PER_KHZ * f[kHz] + EST_INTERCEPT_VPP

估计斜率与截距只用于给出每个频率幅度网格的中心，实测最优点与拟合结果由分析阶段给出。

固定主场使用 MAIN_FIELD_CURRENT_MA；标定模式按频率计算：

    I_mA(f)   = (f - CAL_B_HZ) / CAL_K_HZ_PER_MA
    V_pred(f) = EST_SLOPE_VPP_PER_KHZ * f / 1000 + EST_INTERCEPT_VPP

反算电流与整条幅度网格在使用前分别按 main_magnetic_field 与 Z_magnetic_field 安全限值校验。
"""
from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any, ClassVar

from ...experiment_params import ExperimentParams, parameter
from ..z_chain_common.phase import phase_grid
from ..z_chain_common.rf_phase import MFLI_MAX_SIGOUT_V

# 增强模式的读出索引；基础模式收发共用 Osc 1。
MOD_CARRIER_OSC_IDX = 0
READOUT_OSC_IDX = 3
READOUT_DEMOD_IDX = 3

# 主磁场标定与标准 Mx 共用同一条标定式；默认值取自 11-27 实测。
CAL_K_HZ_PER_MA = 11089.0
CAL_B_HZ = 279.7
# 整周相位网格步长（度）：360 / 步长必须取整。
PHASE_GRID_STEP_DEG = 15.0
# 工作点局部细扫半宽与步长（度）：每个幅度点都在工作点相位附近做 11 点细扫。
FINE_SPAN_DEG = 5.0
FINE_STEP_DEG = 1.0
# 默认频率与幅度网格：3–15 kHz 每 2 kHz 一点；步长 10 mVpp、单侧 5 步（共 11 点）。
DEFAULT_FREQUENCIES_HZ = (3000.0, 5000.0, 7000.0, 9000.0, 11000.0, 13000.0, 15000.0)
DEFAULT_AMP_STEP_VPP = 0.01
DEFAULT_AMP_STEPS_EACH_SIDE = 5
# 正弦控制场幅度与射频频率的允许区间：幅度上下限与 Z_magnetic_field 的 ±20 V 口径一致，
# 实际限值仍由预检读 params/safety_limits.yaml 校验。
VPP_MIN = 0.001
VPP_MAX = 20.0
FREQUENCY_MIN_HZ = 1000.0
FREQUENCY_MAX_HZ = 20000.0
MAX_FREQUENCY_POINTS = 20
# 单点样本数与系统稳定时间的最小判据。
MIN_POINT_SAMPLES = 256
SETTLE_ORDER_MULTIPLE = 10


def default_frequencies_hz() -> list[float]:
    """默认频率列表的副本：7 个 3–15 kHz 频点。"""
    return [float(value) for value in DEFAULT_FREQUENCIES_HZ]


@dataclass(slots=True)
class MxSineControlFieldOptimizationParams(ExperimentParams):
    schema_version: ClassVar[int] = 2
    system_settle_legacy_defaults: ClassVar[dict[str, float]] = {}
    # 本实验从无旧温度键迁移；保留声明供共享采集契约核对。
    removed_temperature_keys: ClassVar[tuple[str, ...]] = ()
    # Z 通道由 DG 直驱正弦控制场：1200B 功放已从实验系统拆除，不在本链路中。
    z_drive_amplifier_enabled: ClassVar[bool] = False
    # 公共 Z 链协议字段；本实验不打脉冲，这些值只为共享步骤的结构兼容，不参与写入。
    amplifier_write_settings: ClassVar[bool] = False
    y_rf_phase_deg: ClassVar[float] = 0.0

    run_tag: str = parameter(default="mx_sine_ctrl_opt", external_name="RUN_TAG", label="运行标签",
                             group="basic")
    frequencies_hz: list[float] = parameter(
        default_factory=default_frequencies_hz, external_name="FREQUENCIES_HZ", label="射频频率列表",
        unit="Hz", group="basic",
        description="严格递增的载波与控制场频率；每个频点逐项切换主场电流、载波频率与读出参考，"
                    "并各自做整周相图定工作点后扫幅度。")
    est_slope_vpp_per_khz: float = parameter(
        default=0.03, external_name="EST_SLOPE_VPP_PER_KHZ", label="估计斜率 k", unit="Vpp/kHz",
        group="basic", minimum=0.0, maximum=100.0,
        description="预测最优幅度 V_pred = k·f[kHz] + b 的斜率，只用于给出每个频率幅度网格的中心。")
    est_intercept_vpp: float = parameter(
        default=0.0, external_name="EST_INTERCEPT_VPP", label="估计截距 b", unit="Vpp", group="basic",
        minimum=-5.0, maximum=5.0,
        description="预测最优幅度的截距；实测最优点与拟合结果由分析阶段给出。")
    full_phase_scan: bool = parameter(
        default=False, external_name="FULL_PHASE_SCAN", label="逐幅度完整相图", group="basic",
        description="每个幅度独立测整周 XY；不选圆形工作点、不推断最优幅度。")
    fine_phase_scan: bool = parameter(
        default=False, external_name="FINE_PHASE_SCAN", label="整周后连续细扫", group="basic",
        description="仅完整相图模式可用。回采首点后以 XY 中心差分模最大处为中心连续细扫，步长 0.5°。")
    detail_span_deg: int = parameter(
        default=10, external_name="DETAIL_SPAN_DEG", label="连续细扫半宽", unit="°", group="basic",
        options=((10, "±10°（41 点）"), (15, "±15°（61 点）")),
        description="仅整周后连续细扫生效，默认 ±10°，旧记录保持 41 点。")
    amplitudes_vpp: list[float] = parameter(
        default_factory=list, external_name="AMPLITUDES_VPP", label="Z 幅度列表", unit="Vpp", group="basic",
        description="留空沿用对称网格；指定时按严格递增列表扫描，首点用于整周相图。")
    amp_step_vpp: float = parameter(
        default=DEFAULT_AMP_STEP_VPP, external_name="AMP_STEP_VPP", label="幅度步长", unit="Vpp",
        group="basic", minimum=0.001, maximum=1.0,
        description="幅度网格步长；网格为预测 Vpp ± 单侧步数，按 Vpp 升序逐点采集。")
    amp_steps_each_side: int = parameter(
        default=DEFAULT_AMP_STEPS_EACH_SIDE, external_name="AMP_STEPS_EACH_SIDE", label="单侧步数",
        group="basic", minimum=0, maximum=20,
        description="以预测 Vpp 为中心的幅度网格单侧步数；总点数 = 2 × 单侧步数 + 1。")
    y_rf_vpp: float = parameter(
        default=0.5, external_name="Y_RF_VPP", label="载波幅度", unit="Vpp", group="basic",
        minimum=0.001, maximum=20.0,
        description="按峰值 Vpk = Vpp / 2 写入 载波幅度；叠加偏置后须落在 MFLI Signal Output 1 "
                    "±10 V 安全包络内。")
    x_bias_v: float = parameter(default=0.0, external_name="X_BIAS_V", label="X 静态偏置", unit="V",
                                group="basic", minimum=-10.0, maximum=10.0)
    y_bias_v: float = parameter(
        default=0.0, external_name="Y_BIAS_V", label="载波直流偏置", unit="V", group="basic",
        minimum=-10.0, maximum=10.0,
        description="叠加在 MFLI Signal Output 1 的直流偏置（sigouts/0/offset）。")
    main_field_mode: str = parameter(
        default="fixed", external_name="MAIN_FIELD_MODE", label="主磁场模式", group="basic",
        options=(("fixed", "固定电流"), ("calibrated", "按频率标定")))
    main_field_current_ma: float = parameter(
        default=-0.028, external_name="MAIN_FIELD_CURRENT_MA", label="固定主磁场电流",
        unit="mA", group="basic", description="仅固定模式生效，所有频点共用。")
    cal_k_hz_per_ma: float = parameter(
        default=CAL_K_HZ_PER_MA, external_name="CAL_K_HZ_PER_MA", label="主磁场标定斜率 K",
        unit="Hz/mA", group="basic", minimum=1.0, maximum=1.0e6,
        description="主磁场标定式 f = K·I + b 的斜率；仅标定模式生效。")
    cal_b_hz: float = parameter(
        default=CAL_B_HZ, external_name="CAL_B_HZ", label="主磁场标定截距 b", unit="Hz", group="basic",
        minimum=-1.0e6, maximum=1.0e6,
        description="主磁场标定式的截距；仅标定模式生效，运行前按安全限值校验。")
    phase_grid_step_deg: float = parameter(
        default=PHASE_GRID_STEP_DEG, external_name="PHASE_GRID_STEP_DEG", label="相位网格步长",
        unit="°", group="basic", minimum=5.0, maximum=60.0,
        description="整周相图步长；360 / 步长必须取整且至少 6 点（默认 15° 对应 24 点），最后一个点不重复首点。")
    point_duration_s: float = parameter(
        default=0.5, external_name="POINT_DURATION_S", label="单点采集时长", unit="s", group="basic",
        minimum=0.05, maximum=1.0,
        description="每个相图点、细扫点与稳定等待读数的 XY 采集时长。")
    demod_idx: int = parameter(
        default=0, external_name="DEMOD_IDX", label="MFLI 读出解调器索引",
        options=((0, "0 · 基础版正弦"), (3, "3 · MF-MD + MF-MOD")),
        description="基础版共用 Osc 1；增强版读出采用 Demod 4 / Osc 4。")
    demod_signal_range_v: float = parameter(
        default=3.0, external_name="DEMOD_SIGNAL_RANGE", label="MFLI 输入量程", unit="V",
        minimum=0.001, maximum=3.0)
    demod_order: int = parameter(default=4, external_name="DEMOD_ORDER", label="MFLI 滤波阶数",
                                 minimum=1, maximum=8)
    demod_tc_s: float = parameter(
        default=0.001, external_name="DEMOD_TC", label="读出时间常数", unit="s",
        minimum=1.0e-6, maximum=0.1,
        description="分辨率带宽由该时间常数决定；本实验全程使用同一窄带静态读出，不切高带宽档。")
    demod_rate_sa_s: float = parameter(
        default=5000.0, external_name="DEMOD_RATE", label="读出传输率", unit="Sa/s",
        minimum=1000.0, maximum=20000.0,
        description="Demod 4 连续流传输率；A03 相图与 A04 幅度扫描共用该采样率。")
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
    def detail_offsets_deg(self) -> tuple[float, ...]:
        """连续细扫使用半度整数格，包含两端及中心。"""
        if not self.fine_phase_scan:
            return ()
        half = 2 * int(self.detail_span_deg)
        return tuple(i / 2 for i in range(-half, half + 1))
    @classmethod
    def migrate_external(cls, values: dict[str, Any], schema_version: int) -> dict[str, Any]:
        """旧配置只支持标定模式；保留显式传入的新键。"""
        if schema_version not in (1, cls.schema_version):
            raise ValueError(f"不支持的参数版本：{schema_version}")
        result = dict(values)
        if schema_version == 1:
            result.setdefault("MAIN_FIELD_MODE", "calibrated")
            result.setdefault("MAIN_FIELD_CURRENT_MA", -0.028)
        return result

    @property
    def skip_frequency_response(self) -> bool:
        """幅扫只用连续载波，不使用 PM 边带。"""
        return True

    @property
    def y_carrier_vpk(self) -> float:
        """载波幅度（Vpk）。"""
        return self.y_rf_vpp / 2.0

    def y_output_envelope(self, *, pm_enabled: bool = False) -> tuple[float, float]:
        """MFLI Signal Output 1 的理论电压包络 (min_v, max_v)。

        本实验全程不开启 PM 边带，``pm_enabled`` 只为与共享量程选择函数的结构兼容；
        两种取值给出同一包络。
        """
        half_span = self.y_carrier_vpk
        return float(self.y_bias_v - half_span), float(self.y_bias_v + half_span)

    @property
    def phase_grid_deg(self) -> tuple[float, ...]:
        """整周相位网格（度）：点数 = 360 / 步长，从 0° 起，不重复 360°。"""
        return tuple(phase_grid(0.0, 360.0, float(self.phase_grid_step_deg), include_stop=False))

    @property
    def amplitude_point_count(self) -> int:
        """每个频点的实际幅度点数。"""
        return len(self.amplitudes_vpp) or (2 * int(self.amp_steps_each_side) + 1)

    def main_field_current_ma_for(self, frequency_hz: float) -> float:
        """返回该频点应下发的 GS200 电流（mA）。"""
        frequency = _require_finite("射频频率", frequency_hz)
        if self.main_field_mode == "fixed":
            return _require_finite("固定主场电流", self.main_field_current_ma)
        if self.main_field_mode != "calibrated":
            raise ValueError("MAIN_FIELD_MODE 只允许 fixed 或 calibrated")
        if self.cal_k_hz_per_ma <= 0:
            raise ValueError(f"标定斜率 K 必须为正：{self.cal_k_hz_per_ma}")
        return (frequency - self.cal_b_hz) / self.cal_k_hz_per_ma

    def predicted_vpp(self, frequency_hz: float) -> float:
        """整周相图参考值：指定列表首点或预测中心。"""
        frequency = _require_finite("射频频率", frequency_hz)
        if self.amplitudes_vpp:
            return self.amplitudes_vpp[0]
        return self.est_slope_vpp_per_khz * frequency / 1000.0 + self.est_intercept_vpp

    def amplitude_grid(self, frequency_hz: float) -> list[float]:
        """按显式列表或预测中心的对称网格扫描。"""
        if self.amplitudes_vpp:
            return list(self.amplitudes_vpp)
        center = self.predicted_vpp(frequency_hz)
        half = int(self.amp_steps_each_side)
        step = float(self.amp_step_vpp)
        values = [center + (index - half) * step for index in range(2 * half + 1)]
        return sorted(values)

    @property
    def main_field_currents_ma(self) -> list[float]:
        """逐频率反算的 GS200 电流（mA），顺序与 FREQUENCIES_HZ 一致。"""
        return [self.main_field_current_ma_for(frequency) for frequency in self.frequencies_hz]

    @property
    def predicted_vpps(self) -> list[float]:
        """逐频率的预测最优幅度（Vpp），顺序与 FREQUENCIES_HZ 一致。"""
        return [self.predicted_vpp(frequency) for frequency in self.frequencies_hz]

    def validate_model(self) -> list[str]:
        errors = [] if self.run_tag.strip() else ["RUN_TAG 不能为空"]
        if self.fine_phase_scan and not self.full_phase_scan:
            errors.append("FINE_PHASE_SCAN 需要 FULL_PHASE_SCAN=true")
        if self.detail_span_deg not in (10, 15):
            errors.append("DETAIL_SPAN_DEG 只允许 10 或 15")
        if self.demod_idx not in (0, READOUT_DEMOD_IDX):
            errors.append("DEMOD_IDX 只允许 0 或 3")
        errors.extend(self._validate_phase_grid())
        errors.extend(self._validate_frequency_axis())
        errors.extend(self._validate_amplitude_grid())
        y_min, y_max = self.y_output_envelope()
        if max(abs(y_min), abs(y_max)) > MFLI_MAX_SIGOUT_V + 1e-9:
            errors.append(f"载波与偏置包络 {y_min:g}～{y_max:g} V 超出 MFLI Signal Output 1 "
                          f"±{MFLI_MAX_SIGOUT_V:g} V 安全范围")
        samples = self.demod_rate_sa_s * self.point_duration_s
        if samples < MIN_POINT_SAMPLES:
            errors.append(f"单点样本数 {samples:.0f} 过少（至少 {MIN_POINT_SAMPLES}），"
                          "请提高 DEMOD_RATE 或 POINT_DURATION_S")
        if self.system_settle_s < SETTLE_ORDER_MULTIPLE * self.demod_order * self.demod_tc_s:
            errors.append("SYSTEM_SETTLE_S 必须覆盖至少 10 × 滤波阶数 × 时间常数")
        return errors

    def _validate_phase_grid(self) -> list[str]:
        try:
            count = 360.0 / float(self.phase_grid_step_deg)
        except ZeroDivisionError:
            return ["PHASE_GRID_STEP_DEG 不能为 0"]
        if not math.isfinite(count) or abs(count - round(count)) > 1e-9:
            return [f"PHASE_GRID_STEP_DEG={self.phase_grid_step_deg:g} 不能整除 360°"]
        if round(count) < 6:
            return ["相位网格点数过少（少于 6 点），无法做圆拟合与工作点选择"]
        return []

    def _validate_frequency_axis(self) -> list[str]:
        frequencies = list(self.frequencies_hz)
        if not 1 <= len(frequencies) <= MAX_FREQUENCY_POINTS:
            return [f"FREQUENCIES_HZ 须含 1–{MAX_FREQUENCY_POINTS} 个频点"]
        if any(not math.isfinite(value) or not FREQUENCY_MIN_HZ <= value <= FREQUENCY_MAX_HZ
               for value in frequencies):
            return [f"FREQUENCIES_HZ 每个频点须落在 {FREQUENCY_MIN_HZ:g}–{FREQUENCY_MAX_HZ:g} Hz"]
        if any(a >= b for a, b in zip(frequencies, frequencies[1:])):
            return ["FREQUENCIES_HZ 必须严格递增"]
        try:
            noisy = [value for value in self.main_field_currents_ma if not math.isfinite(value)]
        except ValueError as exc:
            return [str(exc)]
        if noisy:
            return ["逐频率的 GS200 电流不是有限值"]
        return []

    def _validate_amplitude_grid(self) -> list[str]:
        if self.amplitudes_vpp:
            grid = self.amplitudes_vpp
            if len(grid) > 41 or any(isinstance(v, bool) or not isinstance(v, (int, float))
                                     or not VPP_MIN <= v <= VPP_MAX for v in grid):
                return ["AMPLITUDES_VPP 最多 41 点，每点须为 0.001–20 Vpp"]
            if any(a >= b for a, b in zip(grid, grid[1:])):
                return ["AMPLITUDES_VPP 须严格递增"]
            return []
        errors: list[str] = []
        step = float(self.amp_step_vpp)
        out_of_range: list[str] = []
        for frequency in self.frequencies_hz:
            try:
                predicted = self.predicted_vpp(frequency)
                grid = self.amplitude_grid(frequency)
            except ValueError as exc:
                errors.append(str(exc))
                continue
            if not math.isfinite(predicted):
                errors.append(f"{frequency:g} Hz 的预测幅度不是有限值")
                continue
            if len(grid) != self.amplitude_point_count:
                errors.append(f"{frequency:g} Hz 的幅度网格点数与单侧步数不一致：{len(grid)}")
            if any(b - a <= 0 or not math.isclose(b - a, step, rel_tol=1e-9, abs_tol=1e-12)
                   for a, b in zip(grid, grid[1:])):
                errors.append(f"{frequency:g} Hz 的幅度网格步长与 AMP_STEP_VPP 不一致")
            if any(not VPP_MIN <= value <= VPP_MAX for value in (predicted, *grid)):
                out_of_range.append(f"{frequency:g} Hz（{min(grid):g}–{max(grid):g} Vpp）")
        if out_of_range:
            errors.append(f"预测幅度或幅度网格超出 {VPP_MIN:g}–{VPP_MAX:g} Vpp："
                          + "、".join(out_of_range)
                          + "；请检查 EST_SLOPE_VPP_PER_KHZ、EST_INTERCEPT_VPP 与 AMP_STEP_VPP")
        return errors

    @classmethod
    def derive_external(cls, values):
        """表单派生预览：逐频率反算电流、预测幅度与幅度网格端点；校验不通过时不给值。"""
        params = cls.from_external(values)
        if params.validate_model():
            return {}
        grids = [params.amplitude_grid(frequency) for frequency in params.frequencies_hz]
        return dict(
            main_field_current_ma=params.main_field_currents_ma,
            predicted_vpp=params.predicted_vpps,
            amplitude_grid_min_vpp=[min(grid) for grid in grids],
            amplitude_grid_max_vpp=[max(grid) for grid in grids],
            amplitude_point_count=params.amplitude_point_count,
            phase_point_count=len(params.phase_grid_deg),
            fine_point_count=len(params.detail_offsets_deg) if params.full_phase_scan
            else int(round(2 * FINE_SPAN_DEG / FINE_STEP_DEG)) + 1,
            y_rf_vpk=params.y_carrier_vpk,
        )


def _require_finite(name: str, value: Any) -> float:
    """把频率类入参规范成有限数值；布尔与非数值一律拒绝。"""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{name}必须是数值：{value!r}")
    result = float(value)
    if not math.isfinite(result):
        raise ValueError(f"{name}必须是有限数值：{value!r}")
    return result
