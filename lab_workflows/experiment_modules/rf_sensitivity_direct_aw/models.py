"""保留 GUI/YAML 外部键的 DirectAW 参数模型。"""

from __future__ import annotations

from lockin_amplifier import SignalInputConfig
from dataclasses import Field, dataclass, replace
from pathlib import Path
from typing import Any, ClassVar, Literal
import math
import re

from ...common import find_project_root, load_mapping, validate_safety_limit
from ...control_sources import resolve_control_results_root
from ...devices import signal_generator_max_arb_points
from ...experiment_params import ExperimentParams, SettingBinding, parameter


# X/Y 任意波上传包络公共周期频率与自动满量程：前者在容差内等于 AW_REPEAT_FREQ，后者须由标定换算。
_AW_FREQUENCY_NOTE = "上传值取包络公共周期频率 1/(点数×CSV dt)，load_envelope 保证与 AW_REPEAT_FREQ 相对偏差 ≤1e-6"
_XY_AMPLITUDE_NOTE = ("vpp = 2×max|包络电压|，包络电压 = (控制波形×CONTROL_SCALE_FACTORS − XY_CTRL_B_HZ) / XY_CTRL_K_HZ_PER_V；"
                      "X/Y 共用同一满量程，offset 恒为 0")


@dataclass(slots=True)
class RFSensitivityDirectAWSingleParams(ExperimentParams):
    schema_version: ClassVar[int] = 3
    require_rf_integer_cycles: ClassVar[bool] = True
    compensate_control_on_load: ClassVar[bool] = True
    # 依据 excitation / phase / waveform / preparation 中各参数写入的映射键；无仪器写入的采集与分析参数不列。
    parameter_roles: ClassVar[dict[str, tuple[str, ...]]] = {
        **dict.fromkeys(("RF_AMP_START", "RF_AMP_STOP", "Z_RF_AMPLITUDE_INIT", "Z_PHASE_SCAN_ENABLED", "Z_BURST_PHASE_INIT",
                         "Z_PHASE_SCAN_START_DEG", "Z_PHASE_SCAN_STOP_DEG", "Z_PHASE_SCAN_STEP_DEG"), ("Z_magnetic_field",)),
        **dict.fromkeys(("Z_RF_FREQ", "BW_FREQ_START", "BW_FREQ_STOP"), ("Z_magnetic_field", "lockin_demod0")),
        **dict.fromkeys(("ARB_WAVEFORM_FILE", "CONTROL_WAVEFORM_FILES", "CONTROL_SCALE_FACTORS", "AW_REPEAT_FREQ",
                         "XY_CTRL_K_HZ_PER_V", "XY_CTRL_B_HZ", "XY_CTRL_PHASE", "XY_CTRL_QUAD"), ("X_magnetic_field", "Y_magnetic_field")),
        **dict.fromkeys(("XY_TRIGGER_FREQ", "XY_TRIGGER_AMPLITUDE", "XY_TRIGGER_OFFSET", "XY_TRIGGER_DUTY", "XY_TRIGGER_PHASE"), ("Time_sequence_2",)),
        "PUMP_MOD_FREQ": ("Time_sequence", "lockin_demod0", "X_magnetic_field", "Y_magnetic_field"),
        **dict.fromkeys(("PUMP_MOD_DUTY", "RF_GATE_AMPLITUDE", "RF_GATE_OFFSET"), ("Time_sequence",)),
        "PUMP_MOD_AMPLITUDE": ("Pump_modulation",),
        **dict.fromkeys(("DEMOD0_SIGNAL_RANGE", "DEMOD0_ORDER", "DEMOD0_TC_CALIB", "DEMOD0_TC_MEAS", "DEMOD0_RATE", "DEMOD3_IDX",
                         "RF_INPUT_ROUTE", "RF_AUX_OUTPUT_IDX", "RF_PHYSICAL_INPUT_SOURCE", "DEMOD3_ORDER", "DEMOD3_TC", "DEMOD3_RATE",
                         "DEMOD3_NOISE_TC", "DEMOD3_NOISE_ORDER", "LOOPBACK_AUX_SCALE", "LOOPBACK_AUX_OFFSET_V",
                         "LOOPBACK_INPUT_RANGE_V", "LOOPBACK_INPUT_DIFF"), ("lockin_demod0",)),
        "FIXED_PARAMS.Pump_laser_power": ("Pump_laser_power",),
        "FIXED_PARAMS.Probe_laser_power": ("Probe_laser_power",),
        "FIXED_PARAMS.main_magnetic_field": ("main_magnetic_field",),
        "FIXED_PARAMS.temperature": ("temperature",),
        "FIXED_PARAMS.Temp_Switch": ("Temp_Switch",),
    }
    # 设置项级绑定：按物理量（用途键）登记 excitation 的实际写入，调试页再经设备库映射找到通道。
    # 代码写死的常量（Z 偏置/相位、X/Y 偏置与 Burst 相位、Pump 载波 100 MHz）、扫描量、
    # 锁相与激光/电流源参数不登记。
    parameter_settings: ClassVar[dict[str, tuple[SettingBinding, ...]]] = {
        # Time_sequence_2：configure_trigger 的 setup_square(freq, amplitude, offset, dcycle, phase)。
        "XY_TRIGGER_FREQ": (SettingBinding("Time_sequence_2", "frequency"),),
        "XY_TRIGGER_AMPLITUDE": (SettingBinding("Time_sequence_2", "amplitude"),),
        "XY_TRIGGER_OFFSET": (SettingBinding("Time_sequence_2", "offset"),),
        "XY_TRIGGER_DUTY": (SettingBinding("Time_sequence_2", "square_duty"),),
        "XY_TRIGGER_PHASE": (SettingBinding("Time_sequence_2", "phase"),),
        # Pump_modulation：configure_pump 的 setup_sine(amplitude=...)。
        "PUMP_MOD_AMPLITUDE": (SettingBinding("Pump_modulation", "amplitude"),),
        # Time_sequence：configure_pump 的 setup_pulse(freq, amplitude, offset, width)。
        "PUMP_MOD_FREQ": (SettingBinding("Time_sequence", "frequency"),),
        "RF_GATE_AMPLITUDE": (SettingBinding("Time_sequence", "amplitude"),),
        "RF_GATE_OFFSET": (SettingBinding("Time_sequence", "offset"),),
        "PUMP_MOD_DUTY": (SettingBinding("Time_sequence", "pulse_width", "derived",
                                         "脉宽 = PUMP_MOD_DUTY / 100 / PUMP_MOD_FREQ；占空比另经 set_pulse_dcycle 写入，通道回读无占空比字段"),),
        # Z_magnetic_field：prepare_z_rf 的 setup_sine 与 arm_z 的 set_amplitude / set_burst_phase。
        "Z_RF_FREQ": (SettingBinding("Z_magnetic_field", "frequency"),),
        "Z_RF_AMPLITUDE_INIT": (SettingBinding("Z_magnetic_field", "amplitude",
                                               note="prepare_z_rf 写入的初始幅度；幅度扫描中由 RF_AMP_START / RF_AMP_STOP 经 set_amplitude 改写"),),
        "Z_BURST_PHASE_INIT": (SettingBinding("Z_magnetic_field", "burst_phase",
                                              note="arm_z 写入 (相位基准 + 负幅度 180°) % 360；初始幅度为正故无 180°，相位扫描后由选定相位取代"),),
        # X/Y_magnetic_field：upload_xy 的 upload_arbitrary(freq=envelope["repeat_freq_Hz"], amplitude=vpp, offset=0)。
        "AW_REPEAT_FREQ": tuple(SettingBinding(role, "frequency", note=_AW_FREQUENCY_NOTE)
                                for role in ("X_magnetic_field", "Y_magnetic_field")),
        **{name: tuple(SettingBinding(role, "amplitude", "derived", _XY_AMPLITUDE_NOTE)
                       for role in ("X_magnetic_field", "Y_magnetic_field"))
           for name in ("CONTROL_SCALE_FACTORS", "XY_CTRL_K_HZ_PER_V", "XY_CTRL_B_HZ")},
    }

    system_settle_legacy_defaults: ClassVar[dict[str, float]] = {'RF_STEP_SETTLE_S': 0.3, 'TEMP_OFF_SETTLE_S': 0.5}
    removed_temperature_keys: ClassVar[tuple[str, ...]] = ()
    system_settle_s: float = parameter(default=0.5, external_name="SYSTEM_SETTLE_S", label="系统稳定时间", unit="s", group="basic", minimum=0, description="配置和温控门控共同稳定的采集前等待；组内每次换点或换态后重新等待。")
    run_tag: str = parameter(default="rf_sens_aw", external_name="RUN_TAG", label="运行标签", group="basic")
    rf_amp_start: float = parameter(default=-0.2, external_name="RF_AMP_START", label="RF 起始幅度", unit="Vpp", group="basic", safety_key="Z_magnetic_field")
    rf_amp_stop: float = parameter(default=0.2, external_name="RF_AMP_STOP", label="RF 终止幅度", unit="Vpp", group="basic", safety_key="Z_magnetic_field")
    rf_amp_points: int = parameter(default=81, external_name="RF_AMP_POINTS", label="RF 扫描点数", group="basic", minimum=2)
    temp_group_size: int = parameter(default=5, external_name="TEMP_GROUP_SIZE", label="温控分组点数", group="basic", minimum=1, description="RF 相位/幅度扫描与带宽扫频中每关闭一次温控连续采集的扫描点数；组间恢复温控并按温控恢复后等待。")
    temp_switch_on_lag_s: float = parameter(default=0.5, external_name="TEMP_SWITCH_ON_LAG_S", label="温控恢复后等待", unit="s", group="basic", minimum=0, description="每个温控分组（末组不足分组点数也适用）或其他校相/采集阶段恢复温控后，等待的时间。")
    noise_n_avg: int = parameter(default=10, external_name="NOISE_N_AVG", label="噪声采集次数", group="basic", minimum=1)
    noise_duration: float = parameter(default=1.0, external_name="NOISE_DURATION", label="每次噪声时长", unit="s", group="basic", minimum=1e-6)
    noise_rate: float = parameter(default=100000, external_name="NOISE_RATE", label="请求噪声采样率", unit="Sa/s", minimum=1)
    noise_nperseg: int = parameter(default=10000, external_name="NOISE_NPERSEG", label="Welch 段长", minimum=2)
    arb_waveform_file: str = parameter(default="", external_name="ARB_WAVEFORM_FILE", label="最优控制波形版本", group="basic", description=r"从 D:\Code\theory_agent\simulate\results\oc_sens 选择 vN/waveforms/optimal_control_waveform.csv；时间单位为秒。")
    control_scale_factors: dict[str, float] = parameter(default_factory=dict, external_name="CONTROL_SCALE_FACTORS", label="各控制补偿倍率", group="basic", legacy_default={}, description="按控制名称手动保存，未设置时为 1；缩放 XY 完整物理包络后再按 K/B 转电压，不改变主场、Z RF 或注入噪声。")
    aw_repeat_freq: float = parameter(default=2000.0, external_name="AW_REPEAT_FREQ", label="AW 重复频率", unit="Hz", group="basic", minimum=1e-6)
    xy_ctrl_k_hz_per_v: float = parameter(default=7508.36, external_name="XY_CTRL_K_HZ_PER_V", label="XY 标定 K", unit="Hz/V")
    xy_ctrl_b_hz: float = parameter(default=-58.77, external_name="XY_CTRL_B_HZ", label="XY 标定 B", unit="Hz")

    xy_ctrl_phase: float = parameter(default=0.0, external_name="XY_CTRL_PHASE", label="XY 初始相位", unit="°")
    xy_ctrl_quad: float = parameter(default=90.0, external_name="XY_CTRL_QUAD", label="XY 正交相差", unit="°")
    xy_ctrl_phase_tol_deg: float = parameter(default=1.0, external_name="XY_CTRL_PHASE_TOL_DEG", label="XY 校相容差", unit="°", minimum=1e-9)
    xy_ctrl_phase_max_iter: int = parameter(default=8, external_name="XY_CTRL_PHASE_MAX_ITER", label="XY 最大相位更新次数", minimum=0)
    xy_ctrl_phase_min_r_v: float = parameter(default=1e-12, external_name="XY_CTRL_PHASE_MIN_R_V", label="XY 校相最低 R", unit="V", minimum=1e-15)
    xy_ctrl_phase_min_r_ratio: float = parameter(default=0.1, external_name="XY_CTRL_PHASE_MIN_R_RATIO", label="XY 最低 R / 最佳 R", minimum=0, maximum=1)

    # GUI 只呈现 XY 键；后端从 XY 派生隐藏的 Z 键，再统一做模型与安全限值校验。
    xy_trigger_freq: float = parameter(default=100.0, external_name="XY_TRIGGER_FREQ", label="XYZ 共同触发频率", unit="Hz", group="basic", minimum=1e-6)
    xy_trigger_amplitude: float = parameter(default=5.0, external_name="XY_TRIGGER_AMPLITUDE", label="共同触发幅度", unit="Vpp", minimum=1e-9)
    xy_trigger_offset: float = parameter(default=2.5, external_name="XY_TRIGGER_OFFSET", label="共同触发偏置", unit="V")
    xy_trigger_duty: float = parameter(default=50.0, external_name="XY_TRIGGER_DUTY", label="共同触发占空比", unit="%", minimum=0.01, maximum=99.99)
    xy_trigger_phase: float = parameter(default=0.0, external_name="XY_TRIGGER_PHASE", label="共同触发相位", unit="°")
    z_trigger_freq: float = parameter(default=100.0, external_name="Z_TRIGGER_FREQ", label="Z 触发频率", visible=False)
    z_trigger_amplitude: float = parameter(default=5.0, external_name="Z_TRIGGER_AMPLITUDE", label="Z 触发幅度", visible=False)
    z_trigger_offset: float = parameter(default=2.5, external_name="Z_TRIGGER_OFFSET", label="Z 触发偏置", visible=False)
    z_trigger_duty: float = parameter(default=50.0, external_name="Z_TRIGGER_DUTY", label="Z 触发占空比", visible=False)
    z_trigger_phase: float = parameter(default=0.0, external_name="Z_TRIGGER_PHASE", label="Z 触发相位", visible=False)
    z_rf_freq: float = parameter(default=8000.0, external_name="Z_RF_FREQ", label="Z RF 频率", unit="Hz", group="basic", minimum=1e-6)
    z_v_to_nt: float = parameter(default=1758.5, external_name="Z_V_TO_NT", label="Z 电压到 RF 场转换", unit="nT/V", group="basic", minimum=1e-12, description="Z 通道电压到射频磁场大小的转换系数，响应磁场轴与灵敏度换算使用该值。")
    z_rf_amplitude_init: float = parameter(default=0.1, external_name="Z_RF_AMPLITUDE_INIT", label="Z 校相幅度", unit="Vpp", minimum=1e-9, safety_key="Z_magnetic_field")
    scan_rf_phase: bool = parameter(default=True, external_name="Z_PHASE_SCAN_ENABLED", label="扫描 RF 触发相位", group="basic", description="关闭时跳过 A11 相位扫描，使用手动输入的正 RF 触发相位；分步模式仍需执行 A11 应用相位。")
    z_burst_phase_init: float = parameter(default=181.5, external_name="Z_BURST_PHASE_INIT", label="正 RF 触发相位", unit="°", group="basic", description="Z RF Burst 相位基准；开启扫描时为初始值，扫描成功后由选定相位取代；关闭扫描时使用此手动输入值（按 360° 归一化），负幅度加 180°。")
    z_phase_scan_start_deg: float = parameter(default=0.0, external_name="Z_PHASE_SCAN_START_DEG", label="RF 校相起始相位", unit="°", minimum=0.0, maximum=360.0)
    z_phase_scan_stop_deg: float = parameter(default=340.0, external_name="Z_PHASE_SCAN_STOP_DEG", label="RF 校相终止相位", unit="°", minimum=0.0, maximum=360.0)
    z_phase_scan_step_deg: float = parameter(default=20.0, external_name="Z_PHASE_SCAN_STEP_DEG", label="RF 校相相位步进", unit="°", minimum=0.001, maximum=360.0)
    scan_point_duration_s: float = parameter(default=0.2, external_name="SCAN_POINT_DURATION_S", label="每点采样时长", unit="s", group="basic", minimum=1e-6, description="RF 相位扫描、幅度扫描与带宽扫频每个扫描点的 DAQ 采样时长；三段扫描共用 RF 解调器响应时间常数、阶数和采样率。")
    linewidth_mode: Literal["frequency_sweep", "dispersive_equivalent"] = parameter(
        default="dispersive_equivalent", external_name="LINEWIDTH_MODE", label="线宽模式", group="basic",
        options=(("frequency_sweep", "扫频测线宽"), ("dispersive_equivalent", "色散等效线宽")),
        description="扫频测线宽时在 A14 零 RF X 噪声采集后执行 A13B，以每点 R 均值做平方根洛伦兹幅度拟合并回补灵敏度谱；gamma 是幅度 −3 dB 半宽，幅度半高半宽为 √3 gamma；色散等效模式仍沿用幅度扫描色散拟合的 gamma。")
    bw_freq_start: float = parameter(default=2000.0, external_name="BW_FREQ_START", label="带宽扫频起点", unit="Hz", group="basic", minimum=1e-6, description="A13B 带宽扫频起始频率，须与终点共同包含 Z_RF_FREQ。")
    bw_freq_stop: float = parameter(default=4000.0, external_name="BW_FREQ_STOP", label="带宽扫频终点", unit="Hz", group="basic", minimum=1e-6)
    bw_freq_points: int = parameter(default=21, external_name="BW_FREQ_POINTS", label="带宽扫频点数", group="basic", minimum=5)
    pump_mod_freq: float = parameter(default=10000.0, external_name="PUMP_MOD_FREQ", label="Pump / Larmor 频率", unit="Hz", group="basic", minimum=1e-6)
    pump_mod_duty: float = parameter(default=5.0, external_name="PUMP_MOD_DUTY", label="Pump 门控占空比", unit="%", safety_key="PUMP_MOD_DUTY")
    pump_mod_amplitude: float = parameter(default=0.18, external_name="PUMP_MOD_AMPLITUDE", label="Pump 载波幅度", unit="Vpp", minimum=0, safety_key="Pump_modulation")
    rf_gate_amplitude: float = parameter(default=5.0, external_name="RF_GATE_AMPLITUDE", label="Pump 门控幅度", unit="Vpp", minimum=1e-9)
    rf_gate_offset: float = parameter(default=2.5, external_name="RF_GATE_OFFSET", label="Pump 门控偏置", unit="V")
    demod0_idx: int = parameter(default=0, external_name="DEMOD0_IDX", label="主解调器索引", read_only=True)
    demod0_osc_idx: int = parameter(default=0, external_name="DEMOD0_OSC_IDX", label="主振荡器索引", read_only=True)
    demod0_signal_range: float = parameter(default=2.0, external_name="DEMOD0_SIGNAL_RANGE", label="Input1 量程", unit="V", minimum=1e-6)
    demod0_order: int = parameter(default=4, external_name="DEMOD0_ORDER", label="Demod0 阶数", minimum=1, maximum=8)
    demod0_tc_calib: float = parameter(default=0.001, external_name="DEMOD0_TC_CALIB", label="Demod0 校相时间常数", unit="s", minimum=1e-9)
    demod0_tc_meas: float = parameter(default=1e-6, external_name="DEMOD0_TC_MEAS", label="Demod0 测量时间常数", unit="s", minimum=1e-9)
    demod0_rate: float = parameter(default=100000, external_name="DEMOD0_RATE", label="Demod0 请求采样率", unit="Sa/s", minimum=1)
    demod3_idx: int = parameter(default=3, external_name="DEMOD3_IDX", label="RF 解调器索引", minimum=1, maximum=5, description="从 0 开始计数；不能占用主解调器 0，可用上限按锁相型号和选件检查。")
    demod3_osc_idx: int = parameter(default=1, external_name="DEMOD3_OSC_IDX", label="RF 振荡器索引", read_only=True)
    demod3_adc_select: int = parameter(default=1, external_name="DEMOD3_ADC_SELECT", label="RF 输入节点编码", visible=False, description="历史兼容键，由型号和 RF 输入线路派生。")
    rf_input_route: str = parameter(default="physical", external_name="RF_INPUT_ROUTE", label="RF 输入线路", group="basic", options=(("physical", "物理连接"), ("internal", "内部回采（仅 MFLI）")))
    rf_aux_output_idx: int = parameter(default=1, external_name="RF_AUX_OUTPUT_IDX", label="RF 辅助输出通道", group="basic", options=tuple((idx, f"AuxOut{idx + 1}") for idx in range(4)))
    rf_physical_input_source: str = parameter(default="aux_input1", external_name="RF_PHYSICAL_INPUT_SOURCE", label="RF 物理输入通道", group="basic", options=(("aux_input0", "Aux Input1"), ("aux_input1", "Aux Input2"), ("voltage1", "Signal Input2（仅 HF2）")), description="仅物理线路生效；用 BNC 将所选 AuxOut 接到此输入。内部线路直接读取所选 AuxOut。")
    demod3_order: int = parameter(default=8, external_name="DEMOD3_ORDER", label="RF 解调器响应阶数", minimum=1, maximum=8)
    demod3_tc: float = parameter(default=0.009576194757015027, external_name="DEMOD3_TC", label="RF 解调器响应时间常数", unit="s", minimum=1e-9)
    demod3_rate: float = parameter(default=1000, external_name="DEMOD3_RATE", label="RF 解调器响应请求采样率", unit="Sa/s", minimum=1)
    demod3_noise_tc: float = parameter(default=1e-5, external_name="DEMOD3_NOISE_TC", label="RF 解调器噪声时间常数", unit="s", minimum=1e-9)
    demod3_noise_order: int = parameter(default=4, external_name="DEMOD3_NOISE_ORDER", label="RF 解调器噪声阶数", minimum=1, maximum=8)
    loopback_aux_scale: float = parameter(default=2.2044316004030406, external_name="LOOPBACK_AUX_SCALE", label="辅助输出回环增益")
    loopback_aux_offset_v: float = parameter(default=0.0, external_name="LOOPBACK_AUX_OFFSET_V", label="辅助输出回环偏置", unit="V", minimum=-10, maximum=10)
    loopback_input_range_v: float = parameter(default=1.8160198402606689, external_name="LOOPBACK_INPUT_RANGE_V", label="Signal Input2 回环量程", unit="V", minimum=1e-6, description="仅 HF2 物理线路选择 Signal Input2 时生效。")
    loopback_input_ac: bool = parameter(default=False, external_name="LOOPBACK_INPUT_AC", label="Input2 AC 耦合（关闭为 DC）", visible=False)
    loopback_input_impedance_ohm: int = parameter(default=1000000, external_name="LOOPBACK_INPUT_IMPEDANCE_OHM", label="Input2 阻抗", unit="Ω", options=((1000000, "1 MΩ"), (50, "50 Ω")), visible=False)
    loopback_input_diff: bool = parameter(default=False, external_name="LOOPBACK_INPUT_DIFF", label="Signal Input2 差分（关闭为单端）", description="仅 HF2 物理线路选择 Signal Input2 时生效。")
    pump_laser_power: float = parameter(default=0.5, external_name="FIXED_PARAMS.Pump_laser_power", label="Pump 光功率", unit="V", group="basic", safety_key="Pump_laser_power")
    probe_laser_power: float = parameter(default=0.3, external_name="FIXED_PARAMS.Probe_laser_power", label="Probe 光功率", unit="V", group="basic", safety_key="Probe_laser_power")
    main_magnetic_field: float = parameter(default=1.03, external_name="FIXED_PARAMS.main_magnetic_field", label="主磁场电流", unit="mA", group="basic", safety_key="main_magnetic_field")
    temperature: float = parameter(default=100.0, external_name="FIXED_PARAMS.temperature", label="Cell 温度", unit="°C", group="basic", safety_key="temperature")
    temp_switch: float = parameter(default=5.0, external_name="FIXED_PARAMS.Temp_Switch", label="温控开启电平", unit="V", read_only=True, safety_key="Temp_Switch")

    def __post_init__(self):
        # 历史参数键仍可读取，输入模式统一使用公共关闭设置。
        defaults = SignalInputConfig()
        self.loopback_input_ac = defaults.ac_coupling
        self.loopback_input_impedance_ohm = defaults.impedance

    def control_scale_factor(self, relative=None):
        name = Path(relative or self.arb_waveform_file).parent.parent.name
        return self.control_scale_factors.get(name, 1.0)

    @property
    def rf_input_source(self) -> str:
        return f"aux_output{self.rf_aux_output_idx}" if self.rf_input_route == "internal" else self.rf_physical_input_source

    def signal_chain(self, component: str = "X") -> str:
        output = f"AuxOut{self.rf_aux_output_idx + 1}"
        destination = "internal" if self.rf_input_route == "internal" else {
            "voltage1": "Signal Input2", "aux_input0": "Aux Input1", "aux_input1": "Aux Input2",
        }[self.rf_physical_input_source]
        return f"Demod0 Y -> {output} -> {destination} -> RF demodulator (index {self.demod3_idx}) {component} calibration / X noise"

    @staticmethod
    def _options(item: Field, root: Path) -> list[tuple]:
        if item.name != "arb_waveform_file":
            return ExperimentParams._options(item, root)
        directory = resolve_control_results_root("oc_sens").resolve()
        # vN 按版本号升序，自定义命名目录（如中文备注名）排在后面。
        sort_key = lambda path: (0, int(path.name[1:])) if re.fullmatch(r"v[1-9]\d*", path.name) else (1, path.name)
        choices = [("", "请选择最优控制版本")]
        # 理论结果根目录只存在于装了 theory_agent 的机器；缺失时不给候选，由 validate_model 报告未选版本。
        if not directory.is_dir():
            return choices
        for version in sorted((path for path in directory.iterdir() if path.is_dir()), key=sort_key):
            waveform = version / "waveforms" / "optimal_control_waveform.csv"
            if waveform.is_file() and directory in waveform.resolve().parents:
                choices.append((waveform.relative_to(directory).as_posix(), version.name))
        return choices

    def validate_model(self) -> list[str]:
        errors = []
        if (not isinstance(self.control_scale_factors, dict)
                or any(not isinstance(name, str) or not name or isinstance(value, bool)
                       or not isinstance(value, (int, float)) or not math.isfinite(value)
                       for name, value in self.control_scale_factors.items())):
            errors.append("CONTROL_SCALE_FACTORS 必须按控制名称填写有限数值")
        if not self.arb_waveform_file:
            errors.append("请选择 oc_sens 中的最优控制波形版本")
        if not self.run_tag or any(char in self.run_tag for char in ("/", "\\", "\0")) or self.run_tag in (".", ".."):
            errors.append("RUN_TAG 必须是安全的单层目录标签")
        if self.rf_amp_start >= self.rf_amp_stop:
            errors.append("RF_AMP_START 必须小于 RF_AMP_STOP")
        if self.xy_ctrl_k_hz_per_v == 0 or self.loopback_aux_scale == 0:
            errors.append("XY 标定 K 和回环增益不能为 0")
        for suffix in ("freq", "amplitude", "offset", "duty", "phase"):
            if getattr(self, f"xy_trigger_{suffix}") != getattr(self, f"z_trigger_{suffix}"):
                errors.append(f"共同触发的 XY_TRIGGER_{suffix.upper()} 与 Z_TRIGGER_{suffix.upper()} 必须一致")
        if self.xy_trigger_freq > 0:
            frequencies = [("AW_REPEAT_FREQ", self.aw_repeat_freq)]
            if self.require_rf_integer_cycles:
                frequencies.append(("Z_RF_FREQ", self.z_rf_freq))
            for key, value in frequencies:
                cycles = value / self.xy_trigger_freq
                if not math.isfinite(cycles) or cycles < 1 or abs(cycles - round(cycles)) > 1e-6:
                    errors.append(f"{key} 必须是共同触发频率的正整数倍")
        for key, actual, fixed in (("DEMOD0_IDX", self.demod0_idx, 0), ("DEMOD0_OSC_IDX", self.demod0_osc_idx, 0), ("DEMOD3_OSC_IDX", self.demod3_osc_idx, 1), ("FIXED_PARAMS.Temp_Switch", self.temp_switch, 5)):
            if actual != fixed:
                errors.append(f"{key} 固定为 {fixed}")
        if not math.isfinite(self.z_burst_phase_init):
            errors.append("Z_BURST_PHASE_INIT 必须是有限的触发相位")
        if not self.scan_rf_phase:
            pass
        elif self.z_phase_scan_start_deg >= self.z_phase_scan_stop_deg:
            errors.append("Z_PHASE_SCAN_START_DEG 必须小于 Z_PHASE_SCAN_STOP_DEG")
        else:
            intervals = (self.z_phase_scan_stop_deg - self.z_phase_scan_start_deg) / self.z_phase_scan_step_deg
            if not math.isclose(intervals, round(intervals), abs_tol=1e-10):
                errors.append("RF 校相扫描范围必须被相位步进整除")
            else:
                points = int(round(intervals)) + 1
                if points < 6 or points % 2 or not math.isclose(points * self.z_phase_scan_step_deg, 360.0):
                    errors.append("RF 相位扫描必须以至少 6 个偶数点恰好覆盖一个 360° 周期")
        if self.linewidth_mode == "frequency_sweep":
            if self.bw_freq_start >= self.bw_freq_stop:
                errors.append("BW_FREQ_START 必须小于 BW_FREQ_STOP")
            elif not self.bw_freq_start < self.z_rf_freq < self.bw_freq_stop:
                errors.append("带宽扫频窗口必须完整包含 Z_RF_FREQ")
            if self.xy_trigger_freq > 0 and self.require_rf_integer_cycles:
                for key, value in (("BW_FREQ_START", self.bw_freq_start), ("BW_FREQ_STOP", self.bw_freq_stop)):
                    cycles = value / self.xy_trigger_freq
                    if not math.isfinite(cycles) or cycles < 1 or abs(cycles - round(cycles)) > 1e-6:
                        errors.append(f"{key} 必须是共同触发频率的正整数倍")
        for key, amplitude, offset in (("Time_sequence_2", self.xy_trigger_amplitude, self.xy_trigger_offset), ("Time_sequence", self.rf_gate_amplitude, self.rf_gate_offset)):
            for level in (offset - amplitude / 2, offset + amplitude / 2):
                try:
                    validate_safety_limit(key, level)
                except ValueError as exc:
                    errors.append(str(exc))
        return errors

    @classmethod
    def migrate_external(cls, values: dict[str, Any], schema_version: int) -> dict[str, Any]:
        """AW 满量程自动选择；响应采集改为定长 DAQ，剥离/迁移旧稳定等待与平均键。"""
        migrated = super(RFSensitivityDirectAWSingleParams, cls).migrate_external(values, schema_version)
        # 隐藏的 Z 触发与共同 XY 触发同值；在类型转换及模型/安全限值校验前派生。
        for suffix in ("FREQ", "AMPLITUDE", "OFFSET", "DUTY", "PHASE"):
            if f"XY_TRIGGER_{suffix}" in migrated:
                migrated[f"Z_TRIGGER_{suffix}"] = migrated[f"XY_TRIGGER_{suffix}"]
        # 固定校相策略的派生实验不沿用主实验的可选扫描开关。
        if "Z_PHASE_SCAN_ENABLED" not in cls.external_names():
            migrated.pop("Z_PHASE_SCAN_ENABLED", None)
        if not any(key in migrated for key in ("RF_INPUT_ROUTE", "RF_AUX_OUTPUT_IDX", "RF_PHYSICAL_INPUT_SOURCE")):
            # 旧参数保存的是 HF2 AuxOut2 到 Signal Input2，不能套用新默认接线。
            migrated.update(RF_INPUT_ROUTE="physical", RF_AUX_OUTPUT_IDX=1, RF_PHYSICAL_INPUT_SOURCE="voltage1")
        for key in ("XY_AW_OUTPUT_VPP", "XY_AW_OUTPUT_OFFSET", "RESPONSE_N_AVG", "RESPONSE_AVG_INTERVAL"):
            migrated.pop(key, None)
        for old, new in (("RF_SETTLE_TIME", "RF_STEP_SETTLE_S"), ("XY_PHASE_SETTLE_TIME", "TEMP_OFF_SETTLE_S"), ("Z_PHASE_SCAN_DURATION_S", "SCAN_POINT_DURATION_S")):
            if old in migrated:
                migrated[new] = migrated.pop(old)
        return migrated

    @classmethod
    def migrate_history_external(cls, values: dict[str, Any], schema_version: int = 1) -> dict[str, Any]:
        """历史摘要复用模型迁移（旧接线、波形版本与等待键），再补齐字段兼容值。"""
        migrated = cls.migrate_external(dict(values), schema_version)
        return super(RFSensitivityDirectAWSingleParams, cls).migrate_history_external(migrated, schema_version)

    def validate(self, project_root: Path | None = None) -> list[str]:
        root = project_root or find_project_root()
        errors = super(RFSensitivityDirectAWSingleParams, self).validate(root)
        if errors:
            return errors
        from ...steps.field_drive import drive_requirement_errors
        from .waveform import load_envelope, synthesize_xy
        try:
            mapping = load_mapping(root)
            # X/Y 任意波点数只有 DG 通道有；端点不支持任意波时给出「需要 / 当前 / 改法」，不再落到驱动表查询报错。
            xy_keys = ("X_magnetic_field", "Y_magnetic_field")
            if capability_errors := drive_requirement_errors({key: {"arbitrary"} for key in xy_keys}, mapping):
                return errors + capability_errors
            max_points = min(signal_generator_max_arb_points(mapping[key]) for key in xy_keys)
            envelope = load_envelope(self, max_points)
            # 满量程自动跟随包络峰值；下限与安全限值检查均在 synthesize_xy 内完成。
            synthesize_xy(self, envelope, self.xy_ctrl_phase)
        except (OSError, KeyError, TypeError, ValueError) as exc:
            errors.append(str(exc))
        return errors


@dataclass(slots=True)
class RFSensitivityDirectAWParams(RFSensitivityDirectAWSingleParams):
    """多控制正式参数；None 仅保留旧 Python 单文件调用的目录布局。"""

    schema_version: ClassVar[int] = 4
    arb_waveform_file: str = parameter(default="", external_name="ARB_WAVEFORM_FILE", label="当前控制文件", visible=False)
    control_waveform_files: list[str] | None = parameter(default=None, external_name="CONTROL_WAVEFORM_FILES", label="控制波形版本（可多选）", group="basic", legacy_default=[], description="按选择顺序逐控制独立校相、采集和分析；共用本轮 RF 参数，不自动改频。旧 ARB_WAVEFORM_FILE 仍可读取。")
    noise_outlier_policy: Literal["mad_high", "none"] = parameter(default="mad_high", external_name="NOISE_OUTLIER_POLICY", label="噪声异常谱处理", legacy_default="none", options=(("mad_high", "保守 MAD 高值剔除"), ("none", "保留全部记录")), description="每个控制独立评分，至少 5 条且有正基线时才剔除显著高值整条记录；保留原始数据、全部 PSD、未剔除均值和清单，不删除频率点。")
    sensitivity_band_min_hz: float = parameter(default=3.0, external_name="SENSITIVITY_BAND_MIN_HZ", label="异常谱评分频带下限", unit="Hz", minimum=1e-9, legacy_default=3.0)
    sensitivity_band_max_hz: float = parameter(default=150.0, external_name="SENSITIVITY_BAND_MAX_HZ", label="异常谱评分频带上限", unit="Hz", minimum=1e-9, legacy_default=150.0)

    def __post_init__(self):
        super(RFSensitivityDirectAWParams, self).__post_init__()
        if self.control_waveform_files is not None:
            self.arb_waveform_file = self.control_waveform_files[0] if self.control_waveform_files else ""

    @property
    def selected_control_files(self):
        if self.control_waveform_files is not None:
            return self.control_waveform_files
        return [self.arb_waveform_file] if self.arb_waveform_file else []

    @staticmethod
    def normalize_control_selection(values):
        """合并当前默认值前迁移旧单选键，避免被默认多选列表遮蔽。"""
        values = dict(values)
        if "CONTROL_WAVEFORM_FILES" not in values and "ARB_WAVEFORM_FILE" in values:
            values["CONTROL_WAVEFORM_FILES"] = [values["ARB_WAVEFORM_FILE"]] if values["ARB_WAVEFORM_FILE"] else []
        return values

    @classmethod
    def migrate_external(cls, values, schema_version):
        migrated = super(RFSensitivityDirectAWParams, cls).migrate_external(values, schema_version)
        migrated = cls.normalize_control_selection(migrated)
        # 缺少筛选策略的历史配置保持原来的全部平均；新默认文件显式启用 MAD。
        migrated.setdefault("NOISE_OUTLIER_POLICY", "none")
        return migrated

    @staticmethod
    def _options(item, root):
        if item.name == "control_waveform_files":
            from dataclasses import fields
            scalar = next(field for field in fields(RFSensitivityDirectAWSingleParams) if field.name == "arb_waveform_file")
            return RFSensitivityDirectAWSingleParams._options(scalar, root)[1:]
        return RFSensitivityDirectAWSingleParams._options(item, root)

    def validate_model(self):
        errors = super(RFSensitivityDirectAWParams, self).validate_model()
        files = self.selected_control_files
        if not files or len(set(files)) != len(files):
            errors.append("请选择至少一个不重复的控制波形版本")
        if self.noise_outlier_policy not in ("mad_high", "none"):
            errors.append("NOISE_OUTLIER_POLICY 必须为 mad_high 或 none")
        if not (math.isfinite(self.sensitivity_band_min_hz) and math.isfinite(self.sensitivity_band_max_hz)
                and 0 < self.sensitivity_band_min_hz < self.sensitivity_band_max_hz):
            errors.append("异常谱评分频带必须满足 0 < 下限 < 上限")
        return errors

    def validate(self, project_root=None):
        # 所有控制逐个进行真实包络、电压和输出限值预检，不能只检查第一项。
        selected = self.selected_control_files
        normalized = replace(self, control_waveform_files=selected)
        errors = RFSensitivityDirectAWSingleParams.validate(normalized, project_root)
        if not errors:
            for relative in selected[1:]:
                single = replace(normalized, control_waveform_files=[relative])
                errors.extend(RFSensitivityDirectAWSingleParams.validate(single, project_root))
        return errors
