"""Mx 正弦控制射频相位灵敏度测量的唯一执行清单、分析产物、参数展示和失效规则。"""

from lab_workflows.workflow_stages import Stage, bind_rules, stages_definition

from . import run_format
from .models import MxSineControlRfPhaseSensitivityParams

# 采集链：整周相图 → 工作点细扫 → 基带频响 → 无调制噪声。A06 完成才算一整轮结束。
MEASUREMENT_IDS = ("A03", "A04", "A05", "A06")
FINISH_ID = "A07"
RUN_ID = MEASUREMENT_IDS[-1]
ANALYSIS_KEYS: tuple[str, ...] = ()

# 建立本轮共同条件：射频、主场标定、读出、温控与 Z 正弦控制场。
# 改任一项都要重做整条采集链（Z 正弦控制场在 A02 写入，所以从 A02 起失效）。
SETUP_KEYS = ("Y_RF_FREQ_HZ", "Y_RF_VPP", "X_BIAS_V", "Y_BIAS_V", "CAL_K_HZ_PER_MA", "CAL_B_HZ",
              "MAIN_FIELD_MODE", "MAIN_FIELD_CURRENT_MA", "Z_CTRL_SINE_VPP")
# A02–A04 的窄带静态读出；A05/A06 改用 SWEEP_KEYS 里的宽带档。
READOUT_KEYS = ("DEMOD_IDX", "DEMOD_SIGNAL_RANGE", "DEMOD_ORDER", "DEMOD_TC", "DEMOD_RATE",
                "SYSTEM_SETTLE_S", "TEMP_SWITCH_ON_LAG_S", "SET_TEC_TARGET", "TARGET_TEMPERATURE_C")
SCAN_KEYS = ("TANGENT_MODE", "PHASE_GRID_STEP_DEG", "POINT_DURATION_S")
# 宽带档、基带调相扫频与跳过选项只影响 A05/A06；改任一项都要重做这两段。
SWEEP_KEYS = ("DEMOD_DYNAMIC_TC", "DEMOD_DYNAMIC_RATE", "DYNAMIC_TEMP_SWITCH_ON_LAG_S",
              "PM_FREQUENCIES_HZ", "PM_TONE_DURATION_S", "SKIP_FREQUENCY_RESPONSE",
              "DEFAULT_RESPONSE_FC_HZ")
NOISE_KEYS = ("NOISE_SEGMENTS", "NOISE_DURATION_S", "WELCH_SEGMENT_S")
MEASUREMENT_KEYS = tuple(SETUP_KEYS + READOUT_KEYS + SCAN_KEYS + SWEEP_KEYS + NOISE_KEYS)
assert set(MEASUREMENT_KEYS) == set(MxSineControlRfPhaseSensitivityParams.external_names()) - {"RUN_TAG"}

ACQUISITION = (
    Stage("A01", "参数、映射与安全预检", "准备", (),
          ("RUN_TAG", *SETUP_KEYS),
          display_parameters=("RUN_TAG", *SETUP_KEYS),
          quality_gates=("不连接硬件；GS200 电流取固定值或按 (Y_RF_FREQ_HZ - CAL_B_HZ) / CAL_K_HZ_PER_MA 反算，按 "
                         "main_magnetic_field 限值校验，载波包络含偏置，索引 3 另计 2° 峰值边带，按 "
                         "MFLI Signal Output 1 ±10 V 校验；Z 通道始终写连续正弦控制场，按 Z_magnetic_field "
                         "校验 0 V 与峰值 ±Z_CTRL_SINE_VPP/2。",)),
    Stage("A02", "连接设备、时钟、主场与载波准备", "准备", ("A01",), READOUT_KEYS,
          artifacts=("experiment_config.yaml",),
          quality_gates=("按设备库同步 10 MHz 并严格回读；温控开关 5 V DC + ON；X 偏置回读；共同触发方波与 "
                         "SYNC 回读；Z 通道始终写连续正弦控制场（频率等于载波、偏置 0、相位 0，"
                         "峰值按 Z_magnetic_field 校验）并逐项回读；Demod 1 或 4 窄带静态读出；只开连续载波"
                         "（上下边带关闭）并全节点回读；最后按标定式设 GS200 并回读。",)),
    Stage("A03", "整周相位扫描与粗定位", "采集", ("A02",), SCAN_KEYS,
          artifacts=("raw/mx_sine_settle_*.npz", "raw/mx_sine_warmup_*.npz", "raw/mx_sine_coarse_*.npz",
                     "raw/mx_sine_repeat_*.npz"),
          quality_gates=("先等原子响应稳定（相邻两次直流相量差不超过 0.1 mV），采一段丢弃做预热，再按网格逐点采集，"
                         "末尾回采首点量整圈漂移。切向模式按 15° 周期 XY 中心差分模最大选点；普通模式圆拟合。",)),
    Stage("A04", "工作点选择与细扫", "采集", ("A03",), (),
          artifacts=("raw/mx_sine_fine_*.npz",),
          quality_gates=("切向模式连续 ±15°、0.5° 步进，完整 ±2° 窗 XY 斜率模最大处选点，边界拒绝。"
                         "普通模式按圆模型取 |cos phi| 最大处，±5°、1° 步进，回归 dY/dphi 与圆模型互校。",)),
    Stage("A05", "基带频率响应测量（可跳过）", "采集", ("A04",), SWEEP_KEYS,
          artifacts=("raw/mx_sine_pm_*.npz",),
          quality_gates=("仅对 A05/A06 把 MFLI 所选解调器切到高带宽 DEMOD_DYNAMIC_TC / DEMOD_DYNAMIC_RATE"
                         "（A03/A04 的窄带滤波不动）。索引 0 只允许固定带宽，索引 3 需要 MF-MD 和 MF-MOD；"
                         "SKIP_FREQUENCY_RESPONSE 默认为真（固定带宽）：取消跳过时才额外开启 2° 峰值相干边带 PM，按 PM_FREQUENCIES_HZ 单次顺序切换边带频率并逐点采集 XY 帧，"
                         "每点恢复温控并按 DYNAMIC_TEMP_SWITCH_ON_LAG_S 等待后写盘；为真时不开边带、不扫频、"
                         "不出 PM 帧，但仍把所选解调器 切到宽带档供 A06 使用，并按 DEFAULT_RESPONSE_FC_HZ 与 "
                         "H0 = K0 的默认 √Lorentzian 线型回补。",)),
    Stage("A06", "无调制噪声测量", "采集", ("A05",), NOISE_KEYS,
          artifacts=("raw/mx_sine_noise_*.npz",),
          quality_gates=("A05 已跳过时不再要求 PM 频响记录，直接沿用宽带档。保持 A05 的高带宽滤波设置，"
                         "确认无边带并保留连续载波在工作点，切向模式逐段前后核验相同指令和 Z 正弦，按 "
                         "NOISE_SEGMENTS × NOISE_DURATION_S 分段独立进出温控窗口采集无调制噪声 XY 帧；"
                         "每段恢复温控并等待后写盘；宽频帧体检忽略 5 kHz 载波泄漏的已知寄生频点；本轮收尾成功才封存。",)),
    Stage(FINISH_ID, "安全结束会话", "结束", (),
          quality_gates=("先关输出再归零：关闭 Z 正弦控制场（sine_control.disable），再关闭已启用的边带"
                         "与调制并清零载波幅值，回读确认 Out1 为 OFF、偏置 0；Z/X 通道归零回读，"
                         "温控恢复 5 V DC + ON，恢复 GS200 运行前状态，"
                         "停所选解调器传输并断开设备；共同触发保持。",)),
)
ANALYSIS = (
    Stage("B01", "相位标定、基带频响与相位灵敏度分析", "独立分析", (), (),
          artifacts=(run_format.SUMMARY, run_format.DIAGRAM_PLOT,
                     run_format.DIAGRAM_PLOT.replace(".png", ".pdf"), run_format.NOISE_PLOT,
                     run_format.NOISE_PLOT.replace(".png", ".pdf"),
                     run_format.PHASE_TRANSFER_PLOT, run_format.PHASE_TRANSFER_PLOT.replace(".png", ".pdf"),
                     run_format.PHASE_NOISE_PLOT, run_format.PHASE_NOISE_PLOT.replace(".png", ".pdf"),
                     * (run_format.chart_name(name) for name in (run_format.DIAGRAM_PLOT, run_format.NOISE_PLOT,
                                                                  run_format.PHASE_TRANSFER_PLOT, run_format.PHASE_NOISE_PLOT))),
          quality_gates=("目录已停止写入、原始格式受支持；逐帧复检直流幅度与单音；A05 按工频与 5 kHz 载波泄漏模型"
                         "联合拟合音调幅值并以 √Lorentzian H0 归一化（A05 已跳过时改用默认模型：fc 取 "
                         "DEFAULT_RESPONSE_FC_HZ、H0 取工作点斜率 K0，summary 显式标记 transfer_skipped 与 "
                         "response_model），A06 宽带噪声折算成相位灵敏度（µrad/√Hz，"
                         "含全频段 √Lorentzian 回补）；输出 summary.json、相图、三条噪声路径、"
                         "A05/A06 合并双纵轴图与相位灵敏度单面板图，两图与脉冲射频相位灵敏度实验同款样式，"
                         "图中文字用英文。",)),
)

invalidated_stages, invalidate, parameter_impacts, validate_selection = bind_rules(FINISH_ID, check_finish=False)


def definition():
    return stages_definition(ACQUISITION, ANALYSIS, run_step_id=RUN_ID, finish_id=FINISH_ID,
        diagram_url=f"/api/experiments/{run_format.EXPERIMENT_ID}/workflow/diagram")
