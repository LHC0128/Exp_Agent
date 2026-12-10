"""DirectAW 的唯一流程清单、参数归属和依赖失效规则。"""
from dataclasses import asdict, replace
from lab_workflows.workflow_stages import Stage, initial_states
from .run_format import CHART_SUFFIX


FINISH_ID = "A16"
TEMP = ("SYSTEM_SETTLE_S", "TEMP_SWITCH_ON_LAG_S")
SCAN = (*TEMP, "TEMP_GROUP_SIZE", "SCAN_POINT_DURATION_S")
ACQUISITION = (
    Stage("A01", "启动预检", "启动准备", (), quality_gates=("参数、控制波形、映射、独立通道与安全限值全部通过预检",)),
    Stage("A02", "设备连接", "启动准备", ("A01",)),
    Stage("A03", "参考时钟同步", "启动准备", ("A02",), quality_gates=("全部已连接设备参考时钟严格回读一致",)),
    Stage("A04", "初始输出设置", "初始条件", ("A03",),
          ("FIXED_PARAMS.Pump_laser_power", "FIXED_PARAMS.Probe_laser_power",
           "FIXED_PARAMS.main_magnetic_field", "FIXED_PARAMS.Temp_Switch")),
    Stage("A05", "目标温度设置", "初始条件", ("A04",), ("FIXED_PARAMS.temperature",)),
    Stage("A06", "Pump 载波与门控", "激励与触发", ("A05",),
          ("PUMP_MOD_FREQ", "PUMP_MOD_AMPLITUDE", "PUMP_MOD_DUTY", "RF_GATE_AMPLITUDE", "RF_GATE_OFFSET")),
    Stage("A07", "XYZ 共同触发", "激励与触发", ("A06",),
          tuple(f"{axis}_TRIGGER_{name}" for axis in ("XY", "Z")
                for name in ("FREQ", "AMPLITUDE", "OFFSET", "DUTY", "PHASE")),
          display_parameters=tuple(f"XY_TRIGGER_{name}" for name in ("FREQ", "AMPLITUDE", "OFFSET", "DUTY", "PHASE"))),
    Stage("A08", "Bell-Bloom / Demod0 校相", "四级相位校准", ("A07",),
          ("DEMOD0_IDX", "DEMOD0_OSC_IDX", "DEMOD0_SIGNAL_RANGE", "DEMOD0_ORDER",
           "DEMOD0_TC_CALIB", "DEMOD0_RATE", *TEMP)),
    Stage("A09", "XY DirectAW 上传与迭代校相", "四级相位校准", ("A08",),
          ("ARB_WAVEFORM_FILE", "CONTROL_SCALE_FACTORS", "AW_REPEAT_FREQ", "XY_CTRL_K_HZ_PER_V", "XY_CTRL_B_HZ",
           "XY_CTRL_PHASE", "XY_CTRL_QUAD", "XY_CTRL_PHASE_TOL_DEG", "XY_CTRL_PHASE_MAX_ITER",
           "XY_CTRL_PHASE_MIN_R_V", "XY_CTRL_PHASE_MIN_R_RATIO"),
          ("raw/xy_aw_waveforms_initial.npz", "raw/xy_aw_waveforms.npz"),
          display_parameters=("ARB_WAVEFORM_FILE", "CONTROL_SCALE_FACTORS", "AW_REPEAT_FREQ", "XY_CTRL_K_HZ_PER_V", "XY_CTRL_B_HZ",
           "XY_CTRL_PHASE", "XY_CTRL_QUAD", "XY_CTRL_PHASE_TOL_DEG", "XY_CTRL_PHASE_MAX_ITER",
           "XY_CTRL_PHASE_MIN_R_V", "XY_CTRL_PHASE_MIN_R_RATIO", *TEMP),
          quality_gates=("XY 校相残差及 R 的绝对幅值、相对幅值满足当前参数门槛",)),
    Stage("A10", "RF 输入线路与 Z RF 响应准备", "四级相位校准", ("A09",),
          ("DEMOD0_TC_MEAS", "DEMOD3_IDX", "DEMOD3_OSC_IDX",
           "DEMOD3_ORDER", "DEMOD3_TC", "DEMOD3_RATE", "LOOPBACK_AUX_SCALE", "LOOPBACK_AUX_OFFSET_V",
           "LOOPBACK_INPUT_RANGE_V",
           "LOOPBACK_INPUT_DIFF", "Z_RF_FREQ", "Z_RF_AMPLITUDE_INIT", "Z_BURST_PHASE_INIT",
           "RF_INPUT_ROUTE", "RF_AUX_OUTPUT_IDX", "RF_PHYSICAL_INPUT_SOURCE")),
    Stage("A11", "控制 AM 与 Z RF 触发相位扫描（可跳过）", "四级相位校准", ("A10",),
          ("Z_PHASE_SCAN_ENABLED", "Z_PHASE_SCAN_START_DEG", "Z_PHASE_SCAN_STOP_DEG", "Z_PHASE_SCAN_STEP_DEG",
           "TEMP_GROUP_SIZE", "SYSTEM_SETTLE_S", "SCAN_POINT_DURATION_S"),
          ("raw/z_phase_scan.npz", "results/z_phase_scan.png", "results/z_phase_scan.pdf",
           "results/z_phase_scan" + CHART_SUFFIX),
          display_parameters=("Z_PHASE_SCAN_ENABLED", "Z_BURST_PHASE_INIT",
                              "Z_PHASE_SCAN_START_DEG", "Z_PHASE_SCAN_STOP_DEG", "Z_PHASE_SCAN_STEP_DEG",
                              "Z_RF_AMPLITUDE_INIT", *SCAN)),
    Stage("A12", "RF 解调器校相", "四级相位校准", ("A11",),
          display_parameters=("Z_RF_AMPLITUDE_INIT", *TEMP)),
    Stage("A13", "有符号 Z RF 幅度扫描", "采集与结束", ("A12",),
          ("RUN_TAG", "RF_AMP_START", "RF_AMP_STOP", "RF_AMP_POINTS", "Z_V_TO_NT"),
          ("raw/response_data.npz", "experiment_config.yaml"),
          display_parameters=("RUN_TAG", "RF_AMP_START", "RF_AMP_STOP", "RF_AMP_POINTS", "Z_V_TO_NT", *SCAN)),
    Stage("A14", "零 RF 工作点 X 噪声采集", "采集与结束", ("A13",),
          ("NOISE_N_AVG", "NOISE_DURATION", "NOISE_RATE", "DEMOD3_NOISE_TC", "DEMOD3_NOISE_ORDER"),
          ("raw/noise_D3_*.npz",),
          display_parameters=("NOISE_N_AVG", "NOISE_DURATION", "NOISE_RATE", "DEMOD3_NOISE_TC", "DEMOD3_NOISE_ORDER", *TEMP)),
    Stage("A13B", "Z RF 扫频带宽测量（可选）", "采集与结束", ("A14",),
          ("LINEWIDTH_MODE", "BW_FREQ_START", "BW_FREQ_STOP", "BW_FREQ_POINTS"),
          ("raw/bandwidth_data.npz",),
          display_parameters=("LINEWIDTH_MODE", "BW_FREQ_START", "BW_FREQ_STOP", "BW_FREQ_POINTS",
                              "Z_RF_AMPLITUDE_INIT", *SCAN)),
    Stage("A15", "响应恢复与本轮安全收尾", "采集与结束", ("A14",)),
    Stage(FINISH_ID, "安全收尾 / 结束会话", "采集与结束", ()),
)
# 原单控制清单供 R、Scale 和已知噪声内核复用；门面同时识别旧单文件键。
MULTI_ACQUISITION = tuple(replace(stage,
    title="所选控制逐版本 XY 上传与迭代校相" if stage.id == "A09" else stage.title,
    parameters=stage.parameters + (("CONTROL_WAVEFORM_FILES",) if stage.id == "A09" else ()),
    display_parameters=tuple("CONTROL_WAVEFORM_FILES" if key == "ARB_WAVEFORM_FILE" else key
        for key in (stage.display_parameters if stage.display_parameters is not None else stage.parameters)),
    artifacts=tuple(dict.fromkeys(path for original in stage.artifacts
        for path in ((original, "controls/*/" + original) if original.startswith(("raw/", "results/")) else (original,)))),
) for stage in ACQUISITION)
SINGLE_ACQUISITION = ACQUISITION
ACQUISITION = MULTI_ACQUISITION

# B04 的单/双面板结果图成对写 PNG/PDF，另有 <stem>.chart.json 交互数据。
RESULT_PLOTS = ("response_curve.png", "sensitivity.png", "noise_psd.png", "full_analysis.png",
                "bandwidth_fit.png")
RESULT_FIGURE_FILES = (*RESULT_PLOTS, *(name.replace(".png", ".pdf") for name in RESULT_PLOTS),
                       *(name.removesuffix(".png") + CHART_SUFFIX for name in RESULT_PLOTS))
# 整轮多控制只汇总 full_analysis；三面板相位对比图超过交互模板两个面板上限，只写静态图。
MULTI_RESULT_FIGURE_FILES = ("full_analysis.png", "full_analysis.pdf", "full_analysis" + CHART_SUFFIX,
                             "z_phase_response_comparison.png", "z_phase_response_comparison.pdf")
ANALYSIS = (
    Stage("B01", "加载配置与校验原始数据", "独立离线分析", (),
          quality_gates=("实验身份、原始格式、响应及噪声数据资格有效，采集已封存",)),
    Stage("B02", "X 色散响应与斜率", "独立离线分析", ("B01",), artifacts=("response_fit.npz",)),
    Stage("B03", "Welch X 噪声 PSD 与异常谱筛选", "独立离线分析", ("B02",),
          ("NOISE_NPERSEG", "NOISE_OUTLIER_POLICY", "SENSITIVITY_BAND_MIN_HZ", "SENSITIVITY_BAND_MAX_HZ"),
          ("psd_avg.npz", "noise_rejection_summary.json", "noise_record_quality.csv")),
    Stage("B04", "RF 灵敏度、频响补偿与结果图", "独立离线分析", ("B03",), artifacts=(
        "sensitivity.npz", "analysis.yaml", "analysis.json", *RESULT_FIGURE_FILES)),
)


MULTI_ANALYSIS = tuple(replace(stage,
    artifacts={"B01": (), "B02": ("response_fits.json",),
        "B03": ("psd_index.json", "noise_rejection_summary.json", "noise_record_quality.csv"),
        "B04": ("sensitivity.npz", "analysis.yaml", "analysis.json", *MULTI_RESULT_FIGURE_FILES)}[stage.id],
) for stage in ANALYSIS)
SINGLE_ANALYSIS = ANALYSIS
ANALYSIS = MULTI_ANALYSIS


def invalidated_stages(stages, stage_id):
    affected = {stage_id}
    for stage in stages:
        if affected.intersection(stage.dependencies):
            affected.add(stage.id)
    return tuple(stage for stage in stages if stage.id in affected and stage.id != FINISH_ID)


def invalidate(stages, states, stage_id):
    for stage in invalidated_stages(stages, stage_id):
        states[stage.id] = {"status": "pending" if states[stage.id]["status"] == "pending" else "stale", "error": ""}


def parameter_impacts(stages):
    result = {}
    for stage in stages:
        for name in stage.parameters:
            result.setdefault(name, [item.id for item in invalidated_stages(stages, stage.id)])
    return result


def validate_selection(stages, states, selected):
    ids = [stage.id for stage in stages]
    if not selected or len(set(selected)) != len(selected) or any(item not in ids for item in selected):
        raise ValueError("请选择有效且不重复的模块")
    ordered = [item for item in ids if item in selected]
    if FINISH_ID in selected and selected[-1] != FINISH_ID:
        raise ValueError("安全收尾必须最后执行")
    available = {key for key, value in states.items() if value["status"] == "completed"}
    for item in ordered:
        stage = stages[ids.index(item)]
        missing = [key for key in stage.dependencies if key not in available]
        if missing:
            raise ValueError(f"{item} {stage.title} 缺少前置模块：" + "、".join(
                f"{key} {stages[ids.index(key)].title}" for key in missing))
        if item != "A01":
            available.difference_update(stage.id for stage in invalidated_stages(stages, item))
        available.add(item)
    return ordered


def definition(*, acquisition=MULTI_ACQUISITION, analysis=MULTI_ANALYSIS, experiment_id="rf-sensitivity-aw"):
    def public(stage):
        return asdict(stage) | {"display_parameters": list(
            stage.parameters if stage.display_parameters is None else stage.display_parameters)}
    return {"run_step_id": "A15", "finish_step_id": FINISH_ID,
            "acquisition": [public(stage) for stage in acquisition],
            "analysis": [public(stage) for stage in analysis],
            "parameter_impacts": {"acquisition": parameter_impacts(acquisition), "analysis": parameter_impacts(analysis)},
            "diagram_url": f"/api/experiments/{experiment_id}/workflow/diagram"}
