"""标准与正弦射频幅扫：统一完整采集、分步会话与离线重算的节点清单。"""

from lab_workflows.workflow_stages import Stage, bind_rules, stages_definition

from . import run_format
from .models import MxRfAmplitudeSensitivityScanParams

RUN_ID = "A03"
FINISH_ID = "A04"
MEASUREMENT_IDS = (RUN_ID,)
ANALYSIS_KEYS = ("STANDARD_FC_HZ", "SINE_FC_HZ", "FIT_MIN_VPP", "FIT_MAX_VPP", "BAND_MIN_HZ",
                 "BAND_MAX_HZ", "FLOOR_MIN_HZ", "FLOOR_MAX_HZ", "FLOOR_POINTS")
READOUT_KEYS = ("DEMOD_SIGNAL_RANGE", "DEMOD_ORDER", "DEMOD_TC", "DEMOD_RATE", "DEMOD_DYNAMIC_TC",
                "DEMOD_DYNAMIC_RATE", "SYSTEM_SETTLE_S", "TEMP_SWITCH_ON_LAG_S", "DYNAMIC_TEMP_SWITCH_ON_LAG_S")
SCAN_KEYS = ("POINT_DURATION_S", "NOISE_SEGMENTS", "NOISE_DURATION_S", "WELCH_SEGMENT_S")
ALL_KEYS = tuple(MxRfAmplitudeSensitivityScanParams.external_names())
SETUP_KEYS = tuple(k for k in ALL_KEYS if k not in READOUT_KEYS + SCAN_KEYS + ANALYSIS_KEYS)
ACQUISITION = (
    Stage("A01", "幅度计划与安全预检", "准备", (), SETUP_KEYS,
          quality_gates=("不连接设备；逐点校验主场、载波包络、X/Y 偏置、Z 正弦峰值和续测来源。",)),
    Stage("A02", "核验续测点、连接与同步", "准备", ("A01",), READOUT_KEYS,
          artifacts=("experiment_config.yaml",),
          quality_gates=("先复核并复制安全结束的部分扫描，再连接设备并核验公共时钟。",)),
    Stage(RUN_ID, "逐点切换、校相与噪声采集", "采集", ("A02",), SCAN_KEYS + ANALYSIS_KEYS,
          artifacts=("raw/p*_coarse_*.npz", "raw/p*_repeat_*.npz", "raw/p*_fine_*.npz",
                     "raw/p*_noise_*_xy.npz", "experiment_config.yaml"),
          quality_gates=("每点按构型切换场源及主场，验证回读；连续整周与细扫后在同一工作点采集噪声。",
                         "逐点体检与计算指标，成功后才记录完整点；失败或取消停止扫描并安全收尾。",)),
    Stage(FINISH_ID, "安全结束会话", "结束", (),
          quality_gates=("关闭载波和控制场，恢复主场及温控，核查回读和断开结果。",)),
)
ANALYSIS = (
    Stage("B01", "复核工作点并汇总灵敏度", "独立分析", (), ANALYSIS_KEYS,
          artifacts=(run_format.SUMMARY, "points.csv", "gains.csv", run_format.COMPARISON_PLOT,
                     run_format.VOLTAGE_PLOT, run_format.GAIN_PLOT, run_format.SPECTRA_PLOT),
          quality_gates=("只统计已完成点；同幅度、同轮次成对比较。标注模型带宽与反比拟合区间。",)),
)

invalidated_stages, invalidate, parameter_impacts, validate_selection = bind_rules(FINISH_ID, check_finish=False)


def definition():
    return stages_definition(ACQUISITION, ANALYSIS, run_step_id=RUN_ID, finish_id=FINISH_ID,
        diagram_url=f"/api/experiments/{run_format.EXPERIMENT_ID}/workflow/diagram")
