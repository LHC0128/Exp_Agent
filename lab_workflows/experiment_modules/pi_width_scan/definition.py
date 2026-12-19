"""π 脉冲宽度原子域定标的正式强类型定义；schema 和预检均无硬件副作用。"""
from ...experiments.contracts import ExperimentDefinition, RunHistory, WorkflowApi
from ...experiments.typed import TypedWorkflowAdapter
from ...experiments.preflight import WorkflowDefaultsMixin
from . import run_format
from .models import PiWidthScanParams
from .preparation import preflight

DESCRIPTION = (
    "在原子域给 π 脉冲宽度定标：Y 向 5 kHz 射频持续激励并用 MFLI 第 0 路解调器读该频率上的 R/θ，"
    "Z 通道由 Time_sequence_2 外触发无限 burst、连续打 +π 与 −π 各一个脉冲（相隔半个周期）；"
    "按 start/stop/step 扫单脉冲宽度，每个宽度在 SCAN_RF_PHASE_COUNT 个等间隔射频相位上各读 N_REPEAT 次；"
    "复读数分解为 Z(φ)=c0+c+1·e^{iφ}+c−1·e^{−iφ}，只由脉冲产生的 c−1 的模量峰位即 π 宽度，"
    "峰后回零点给出 2π 宽度作交叉核对，并与 REFERENCE_PI_WIDTH_US 对照；"
    "SCAN_RF_PHASE_COUNT=1 时退回单相位 R(τ)=R_max|sin(π(τ−τ0)/(2τ_π))| 拟合（R 峰随射频相位移动，仅作兼容）。"
    "Z 通道链路（DG 高阻档直驱 → 阻尼电阻 → Z 线圈 → 采样电阻，无功放）与 π 脉冲面积标定完全一致，"
    "写入幅度按目标峰值电流与回路电阻换算（Vpp = 2·I·R_loop，上限 20 Vpp），"
    "但信号源改为外触发无限 burst 门控；MFLI 第 0 路解调器按 DirectAW 校相档配置（1 ms、100 kSa/s）。"
    "A02 连接 DG、MFLI、DHO900 与 GS200：Z 通道停输出并配成高阻档、"
    "配置第 0 路解调器并把参考频率设为射频频率，射频按无限 burst 与 Y_RF_PHASE_DEG 起振；"
    "关闭 GS200 主磁场输出并回读，参考时钟严格回读。"
    "A03 射频相位粗扫（可勾选，仅单相位模式）：Z 脉冲串按 PHASE_CHECK_WIDTH_US 只写一次，之后逐角度按 DirectAW "
    "顺序改射频 burst 相位（关 burst → 写相位 → 开 burst → 开 output），读 N_REPEAT 次 R/θ 写 raw/phase_scan.csv 与 "
    "results/phase_vs_phase.png；取 R 峰并对相邻三点做抛物线精化，结果记入运行配置；多相位模式下跳过。"
    "A04 扫脉宽：多相位模式在每个宽度上按「重复 → 相位」交错读整组相位，每次读数前按 DirectAW 顺序改相位；"
    "单相位模式的射频相位取 A03 的选中/精化值，A03 未运行或关闭时回落 Y_RF_PHASE_DEG 并记 phase_source；"
    "逐点上传脉宽、关闭温控并等待 SYSTEM_SETTLE_S，在关闭窗口内连续采 SCAN_POINT_DURATION_S，"
    "按 TEMP_GROUP_SIZE 分组，组末恢复温控并等待 TEMP_SWITCH_ON_LAG_S 后再落盘；"
    "关温控窗口内不写文件，取消保留已完成点。A05 先把 Z 通道归零并关 burst/sync，"
    "关 Y 射频、停解调传输与示波器，恢复温控与 GS200 原状态后断开设备；时序信号2 作为共同触发保持运行。"
    "B01 多相位时逐宽度做复数分解，用 |c−1| 峰附近至多 7 点的加权抛物线给出 τπ±1σ，"
    "峰后 c−1 最接近零处给出 τ_2π 与由它推算的 τπ；峰在扫描端点或分解残差超过单相位标准误 3 倍时标记拟合质量差；"
    "单相位时按宽度加权拟合 R(τ)；信号小于其标准误中位数 5 倍时提示 signal_low；"
    "结果图 r_vs_width.png 多相位时上图为各相位 R、下图为 |c0|、|c+1|、|c−1|；"
    "摘要记录射频相位组或实际生效的射频相位、phase_source 与 MFLI 解调相位回读；不做漂移校正。"
)


class PiWidthScanAdapter(WorkflowDefaultsMixin, TypedWorkflowAdapter):
    _workflow_preflight = staticmethod(preflight)
    preflight_errors = (OSError, KeyError, TypeError, ValueError, PermissionError)

    def analyze(self, run_dir, progress=None, *, cancellation=None):
        from ...common import WorkflowCancelled, emit
        if cancellation and cancellation.cancelled:
            raise WorkflowCancelled("分析已取消，原始数据保留")
        emit(progress, "analysis", f"分析 {run_dir.name}", 90, estimated_remaining_seconds=None)
        self._execute_analysis(run_dir=run_dir, progress=progress, cancellation=cancellation)
        return {"run_dir": str(run_dir), "artifacts": [str(p) for p in (run_dir / "results").iterdir() if p.is_file()]}


MODULE = "lab_workflows.experiment_modules.pi_width_scan"
ADAPTER = PiWidthScanAdapter(run_format.EXPERIMENT_ID, run_format.DATA_TYPE, PiWidthScanParams,
                             f"{MODULE}.workflow", f"{MODULE}.analysis")
DEFINITION = ExperimentDefinition(
    documentation="docs/experiments/pi_width_scan.md",
    id=run_format.EXPERIMENT_ID, title="π 脉冲宽度原子域定标", category="calibration",
    family="z-chain", variant="pi-width-atomic", description=DESCRIPTION, data_type=run_format.DATA_TYPE,
    required_devices=("DG4000", "MFLI", "DHO900", "GS200", "TEC103"),
    required_mapping_keys=run_format.REQUIRED_MAPPING_KEYS,
    drive_requirements=run_format.DRIVE_REQUIREMENTS,
    execution_mode="typed_workflow", schema_version=PiWidthScanParams.schema_version,
    acquisition_program="experiments/PiWidthScan.py",
    analysis_program="experiments/PiWidthScan_plot.py",
    wiring_notes=(
        "Z_magnetic_field 主输出 → 阻尼电阻 → Z 线圈 → 采样电阻 → DG 返回地；DG 负载配成高阻，"
        "写入幅度即开路电动势，回路电阻计入 Z_DRIVE_SOURCE_IMPEDANCE_OHM（DG 固定 50 Ω）。",
        "Time_sequence_2 主输出（5 kHz 方波）接 Z 通道与 Y 射频的外触发输入；两条通道都用无限 burst，"
        "由同一个触发沿启动，射频相位只由 burst 相位决定。",
        "Y_magnetic_field 输出 5 kHz 正弦驱动 Y 向射频场（需外触发无限 Burst，只能接 DG 通道）；MFLI Signal Input 1 接探测器输出，参考频率设为射频频率。",
        "DHO900 接采样电阻用于人工核对脉冲波形，本实验不采集示波器数据。",
    ),
    safety_notes=(
        "z_pulse_coil_current 与 Z/Y 场必须有有限上下界；脉冲峰值、射频电平、触发电平与电阻功耗在连接前预检。",
        "A02 关闭 GS200 主磁场输出并回读为 OFF 后才继续；主磁场原状态在 A05 恢复。",
        "DG 直驱时线圈电流上限由开路电动势 ±10 V 与回路电阻决定（72 Ω 回路约 139 mA）；"
        "预检拒绝超过 20 Vpp 的幅度与超出 z_pulse_coil_current 的估算电流。",
        "温控关闭窗口内不写任何文件；每 TEMP_GROUP_SIZE 个读数恢复温控后再落盘，故障时先恢复温控再抢救已读数据。",
        "结束时先把 Z 通道归零并关 burst/sync，切断线圈电流；时序信号2 按共同触发保持运行，Z burst 已关闭故无脉冲。",
    ),
    run_history=RunHistory(run_format=run_format, historical_parameters=run_format.recorded_parameters),
    workflow_api=WorkflowApi(history="add_history_routes"),
    schema_provider=ADAPTER.schema, defaults_saver=ADAPTER.save_defaults, preflight_runner=ADAPTER.preflight,
    derive_runner=ADAPTER.derive, experiment_runner=ADAPTER.run, analysis_runner=ADAPTER.analyze)
