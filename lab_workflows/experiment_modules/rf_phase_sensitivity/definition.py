"""独立 Mx 脉冲射频相位灵敏度的注册定义；导入不连接设备。"""
from ...experiments.contracts import ExperimentDefinition, RunHistory, WorkflowApi
from ...experiments.typed import TypedWorkflowAdapter
from ...experiments.preflight import WorkflowDefaultsMixin
from . import run_format
from .models import RfPhaseSensitivityParams
from .preparation import preflight


class Adapter(WorkflowDefaultsMixin, TypedWorkflowAdapter):
    _workflow_preflight = staticmethod(preflight)
    preflight_errors = (OSError, KeyError, TypeError, ValueError)

MODULE = "lab_workflows.experiment_modules.rf_phase_sensitivity"
ADAPTER = Adapter(run_format.EXPERIMENT_ID, run_format.DATA_TYPE, RfPhaseSensitivityParams,
                  f"{MODULE}.workflow", f"{MODULE}.analysis")
DEFINITION = ExperimentDefinition(
    id=run_format.EXPERIMENT_ID, title="Mx 脉冲射频相位灵敏度", category="measurement", family="z-chain",
    variant="rf-phase-sensitivity", beam_geometry="mx", data_type=run_format.DATA_TYPE,
    description=("采用 MFLI Signal Output 1（普通正弦或 MF-MOD）产生 Y 向 5 kHz 连续载波与可选偏置，"
                 "与 Z 外触发 ±π 双脉冲配合，整周扫描输出相位初定并经多阶谐波细化工作点后对齐到 sample.y，"
                 "以 MFLI 指令角加密局部斜率标定 K₀ 并据此更新后续 A05/A06 工作点。"
                 "A05 默认固定带宽（SKIP_FREQUENCY_RESPONSE=true）：不开固定 2° 峰值相干边带 PM、"
                 "不扫频、不出 PM 帧，仍把读出解调器 切到宽带档供 A06 使用；仅 MF-MOD 模式取消跳过时才顺序扫描基带调制频率。"
                 "分析按默认 √Lorentzian（fc 取 DEFAULT_RESPONSE_FC_HZ=130 Hz（HWHM）、"
                 "H0 取工作点斜率 K0）回补并标记 transfer_skipped。"
                 "保留同一无调制载波按独立温控分段采集无调制噪声（每点/每段均先恢复温控等待后再测下一段），"
                 "全程仅在 MFLI 锁相采集并用同轮实测相位频响（或跳过时的默认模型）折算输入等效相位噪声；"
                 "参考质检（音调信噪比、低频闭合）仅作告警与 advisory 标注，不扣留折算。"),
    documentation="docs/experiments/rf_phase_sensitivity.md",
    required_devices=("DG4000", "MFLI", "GS200", "TEC103（可选设温）"),
    required_mapping_keys=run_format.REQUIRED_MAPPING_KEYS,
    drive_requirements=run_format.DRIVE_REQUIREMENTS,
    execution_mode="typed_workflow", schema_version=RfPhaseSensitivityParams.schema_version,
    acquisition_program="experiments/RfPhaseSensitivity.py", analysis_program="experiments/RfPhaseSensitivity_plot.py",
    wiring_notes=("Time_sequence_2 接入 Z 外触发端，并与 MFLI 共用 10 MHz 外部参考时钟（不使用 DHO924 示波器）。",
                  "Y_magnetic_field 按映射：接 MFLI Signal Output 时经串联大电阻进 Y 方向射频线圈；"
                  "索引 0 声明 sine，DG 通道或 MFLI 均可（DG 写普通正弦），索引 3 声明 mfmod，只有带 MF-MOD 的 MFLI 可用；当前接法见「装置拓扑」页。",
                  "Z_magnetic_field 直连 Z 线圈（1200B 已永久拆除），DG 负载配成高阻，回路电阻计入 DG 源阻抗；"
                  "MFLI Signal Input 1 接探测器；索引 0 为基础版普通正弦，Demod 1 与输出共用 Osc 1，解调与输出相位独立，仅固定带宽；"
                  "索引 3 为 MF-MD + MF-MOD，Demod 4 / Osc 4 读出、Osc 1 载波、Osc 3 边带。"),
    safety_notes=("每轮预检 Z_PULSE_VPP/2、DG 高阻档上限、按已知回路电阻估算的峰值电流、"
                  "MFLI Signal Output 1 ±10 V 安全包络（含边带与偏置）及电阻平均功耗；强射频不在本方案中。",
                  "线圈电流为按已知回路电阻估算，非直接测量；判据与报告都标注估算值。",
                  "温控窗口内暂存采集，恢复后才落盘。结束 Z/X 归零回读、关 MFLI Out1 并清零幅值与偏置；恢复温控与主场。"),
    run_history=RunHistory(run_format=run_format, historical_parameters=run_format.recorded_parameters),
    workflow_api=WorkflowApi(history="add_history_routes", gate="run_history"),
    schema_provider=ADAPTER.schema, defaults_saver=ADAPTER.save_defaults, preflight_runner=ADAPTER.preflight,
    derive_runner=ADAPTER.derive, experiment_runner=ADAPTER.run, analysis_runner=ADAPTER.analyze,
)
