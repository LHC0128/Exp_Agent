"""主场扫描唯一的执行清单、分析产物、参数展示与失效规则。"""
from dataclasses import asdict

from ...workflow_stages import DependencyRules, Stage
from ..rf_phase_sensitivity import stages as point_stages
from . import run_format
from .models import RfPhaseSensitivityMainFieldScanParams

# 采集链：预检 → 连接与时钟 → 整轮会话准备 → 逐点测量 → 最优点 → 安全结束。
FINISH_ID = "A06"
RUN_ID = "A04"
ANALYSIS_KEYS: tuple[str, ...] = ()
# 扫描轴：电流列表同时决定 A03 的首点电流与 A04 的逐点顺序。
AXIS_KEYS = ("MAIN_FIELD_CURRENTS_MA", "MAIN_FIELD_SETTLE_S")
SETUP_KEYS = tuple(point_stages.SETUP_KEYS) + AXIS_KEYS
# 每个点都重做整点测量，因此 A04 取决于全部测量参数。
MEASUREMENT_KEYS = tuple(point_stages.MEASUREMENT_KEYS) + AXIS_KEYS
assert set(MEASUREMENT_KEYS) == set(RfPhaseSensitivityMainFieldScanParams.external_names()) - {"RUN_TAG"}

_SESSION_DISPLAY = ("MAIN_FIELD_CURRENTS_MA", "MAIN_FIELD_SETTLE_S", "Y_RF_VPP", "X_BIAS_V", "Y_BIAS_V",
                    "SET_TEC_TARGET", "TARGET_TEMPERATURE_C")
_POINT_DISPLAY = (
    "PM_FREQUENCIES_HZ", "PM_TONE_DURATION_S", "NOISE_DURATION_S", "NOISE_N_AVG", "WELCH_SEGMENT_S",
    "LOCAL_SPAN_DEG", "STATIC_POINT_DURATION_S", "SYSTEM_SETTLE_S", "TEMP_SWITCH_ON_LAG_S",
    "DYNAMIC_TEMP_SWITCH_ON_LAG_S", "DEMOD0_TC", "DEMOD0_RATE", "DEMOD0_DYNAMIC_TC", "DEMOD0_DYNAMIC_RATE",
    "DEMOD0_ORDER", "DEMOD0_SIGNAL_RANGE", "DEMOD0_IDX", "Y_RF_FREQ_HZ", "Z_PULSE_VPP", "Z_PULSE_WIDTH_US",
    "Z_PULSE_EDGE_US", "Z_TAIL_COMP_ENABLED", "Z_TAIL_S_F", "Z_TAIL_TAU_E_US", "Z_DRIVE_SOURCE_IMPEDANCE_OHM",
    "SENSE_RESISTOR_OHM", "DAMPING_RESISTOR_OHM", "COIL_RESISTANCE_OHM", "RESISTOR_RATED_W",
    "Z_PEAK_CURRENT_MA", "AMPLIFIER_GAIN_DB", "AMPLIFIER_INPUT_IMPEDANCE_OHM", "AMPLIFIER_OUTPUT_IMPEDANCE_OHM",
)
ACQUISITION = (
    Stage("A01", "参数、限值与映射预检", "准备", (), ("RUN_TAG",),
          quality_gates=("核对每条主场电流的 main_magnetic_field 限值、单点实验的载波/脉冲/功率/DAU 边界与映射；"
                         "不连接仪器。",)),
    Stage("A02", "连接设备并同步公共参考时钟", "准备", ("A01",), (),
          quality_gates=("连接全部设备并验证 MFLI MF-MD/MF-MOD 选件；先写入再严格回读 10 MHz 外部时钟；整轮只连一次。",)),
    Stage("A03", "整轮硬件会话准备（主场首点）", "准备", ("A02",), SETUP_KEYS,
          display_parameters=_SESSION_DISPLAY,
          quality_gates=("开启温控、配置 Z 双脉冲/X 偏置/共同触发/MFLI 载波，并把 GS200 写到电流列表首点后回读；"
                         "此后整轮不再重连、不重配激励。",)),
    Stage("A04", "主磁场逐点相位灵敏度测量", "测量", ("A03",), MEASUREMENT_KEYS,
          display_parameters=_POINT_DISPLAY,
          artifacts=("raw/p**/experiment_config.yaml", "raw/p**/raw/*.npz", "raw/p**/results/phase_noise.csv"),
          quality_gates=("每点先写电流、稳定等待后重做整周扫描与工作点选择、局部 K₀ 标定、基带频响与无调制噪声，"
                         "再在采集进程内算该点底噪；任一点失败即停止整轮并保留已完成的点。",)),
    Stage("A05", "底噪最优点选择", "结果", ("A04",), (),
          quality_gates=("在分析完整、折算可用且底噪有限的点中取底噪最低的电流；没有合格点时不选最优点。",)),
    Stage(FINISH_ID, "安全结束会话", "结束", (), (),
          quality_gates=("Z/X/MFLI 输出归零回读、温控恢复 5 V ON；有最优点时 GS200 停在该电流并回读输出 ON，"
                         "没有最优点时恢复运行前主场状态。",)),
)
ANALYSIS = (
    Stage("B01", "逐点重算相位灵敏度、底噪与最优点", "独立分析", (), (),
          artifacts=run_format.ARTIFACTS,
          quality_gates=("每个扫描点重跑 rf-phase-sensitivity 分析取得该点相位灵敏度谱与该点 K₀，再按 1–"
                         "1000 Hz、1 Hz 一格、最低 100 格的口径算底噪；在所有点中取底噪最低且分析完整的电流为最优点，"
                         "并画出底噪与 K₀ 随主场电流的变化。",)),
)
_rules = DependencyRules(finish_id=FINISH_ID)
invalidated_stages = _rules.invalidated_stages
invalidate = _rules.invalidate
parameter_impacts = _rules.parameter_impacts
validate_selection = _rules.validate_selection


def definition():
    def public(stage):
        shown = stage.parameters if stage.display_parameters is None else stage.display_parameters
        return asdict(stage) | {"display_parameters": list(shown)}
    return dict(run_step_id=RUN_ID, finish_step_id=FINISH_ID,
                acquisition=[public(s) for s in ACQUISITION], analysis=[public(s) for s in ANALYSIS],
                parameter_impacts=dict(acquisition=parameter_impacts(ACQUISITION), analysis=parameter_impacts(ANALYSIS)),
                diagram_url=f"/api/experiments/{run_format.EXPERIMENT_ID}/workflow/diagram")
