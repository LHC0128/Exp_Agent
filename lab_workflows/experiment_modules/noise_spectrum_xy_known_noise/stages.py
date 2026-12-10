"""已知噪声谱的操作定义与真实依赖传播。"""
from dataclasses import asdict, replace
from ..noise_spectrum_xy.stages import ACQUISITION as SINE_STAGES
from lab_workflows.workflow_stages import Stage, initial_states, bind_rules, stages_definition

EXPERIMENT_ID = "noise-spectrum-xy-known-noise"
FINISH_ID = "A15"
# 结果图的同源交互数据：<stem>.chart.json（chart_id=<stem>，历史页只读 results/ 顶层）。
CHART_SUFFIX = ".chart.json"
ACQUISITION = (
    *SINE_STAGES[:10],
    Stage("A11", "生成与上传 Z 噪声任意波", "噪声激励", ("A10",),
          ("NOISE_BAND_STARTS_HZ", "NOISE_BAND_STOPS_HZ", "NOISE_BAND_PSDS_V2_PER_HZ",
           "NOISE_REPEAT_FREQ_HZ", "NOISE_AMPLITUDE_VPP", "NOISE_SEED", "Z_CALIBRATION_K_HZ_PER_V"),
          quality_gates=("本轮 K_Z 为有限正数，噪声电压安全；任意波形状、点数、频率、幅度、偏置、单位和负载严格回读一致",)),
    replace(SINE_STAGES[10], id="A12", dependencies=("A11",),
            quality_gates=("XY 校相已收敛，DAQ 实际采样率与 Welch 预算通过检查",)),
    replace(SINE_STAGES[11], id="A13", title="ON/OFF 配对扫描", dependencies=("A12",),
            artifacts=("experiment_config.yaml", "raw/control_scan_axes.npz", "raw/known_noise_waveform.npy", "raw/pair_timing.jsonl", "raw/waveform_C*_{on,off}.npy"),
            display_parameters=SINE_STAGES[11].display_parameters,
            quality_gates=("XY、Z 任意波与 DAQ 实际设置回读一致；无效波形保留并由离线分析排除该数据对",)),
    Stage("A14", "解调器恢复", "扫描与结束", ("A13",)),
    Stage(FINISH_ID, "安全收尾 / 结束会话", "扫描与结束", ()),
)
ANALYSIS = (
    Stage("B01", "加载本轮配置与原始数据", "加载", (),
          quality_gates=("本实验身份、配置与逐段实际采样率、时长及 Welch 预算有效，两态频率轴与控制轴一致，known_noise/truth_chain 与本轮 K_Z 有效，存在原始波形；仍在采集时拒绝分析",)),
    Stage("B02", "ON/OFF Welch PSD", "两态谱", ("B01",),
          ("ANALYSIS_BIN_WIDTH_HZ", "ANALYSIS_FREQUENCY_MIN_HZ", "ANALYSIS_FREQUENCY_MAX_HZ"),
          ("psd_matrices.npz", "known_noise_preview.npz", "known_noise_preview.png", "known_noise_preview.pdf",
           "known_noise_preview" + CHART_SUFFIX),
          quality_gates=("归档前再次核对采样记录、两态频率轴与 Welch 预算；至少 20 个有效成对控制点",)),
    Stage("B03", "OFF 移动脊线重标定", "控制轴", ("B02",), (),
          ("calibration.npz", "noise_spectrum_2d.png", "noise_spectrum_2d.pdf", "differential_psd.png", "differential_psd.pdf"),
          display_parameters=("ANALYSIS_FREQUENCY_MIN_HZ", "ANALYSIS_FREQUENCY_MAX_HZ"),
          quality_gates=("有效控制点及频率点至少各 20 个；移动峰支持不少于 max(20, 45% 控制点)，覆盖至少 60%，残差与两半斜率通过验收",)),
    Stage("B04", "全控制轴两态拟合、谱分离与背景验收", "谱分离", ("B03",),
          ("ANALYSIS_FIT_HALF_WIDTH_HZ",),
          ("popt_fit.npz", "separated_spectra.npz", "fit_diagnostics.npz", "lorentzian_line_shapes.png", "lorentzian_line_shapes.pdf", "noise_spectra_extracted.png", "noise_spectra_extracted.pdf",
           "noise_spectra_extracted" + CHART_SUFFIX),
          quality_gates=("两态至少一个共同频点通过全控制轴峰拟合验收；失败仍保存诊断，背景另行独立验收",)),
    Stage("B05", "选择静磁场曲线并拟合检测增益", "检测增益", ("B01",),
          ("ANALYSIS_DISPERSION_SOURCE_RUN",),
          ("dispersion_source.npz", "dispersion_source.json", "dispersion_scan.png", "dispersion_scan.pdf",
           "dispersion_scan" + CHART_SUFFIX),
          quality_gates=("外部静磁场原始格式 3 曲线至少 7 点全部完成，有限采样记录、正斜率、R²≥0.85 及线宽相对不确定度≤0.5；旧内置均值仅按已验证 schema 1 身份、完整点数和原拟合质量规则兼容",)),
    Stage("B06", "增益换算、注入真值比较与汇总", "定量比较", ("B04", "B05"),
          ("RATIO_PASS_LOW", "RATIO_PASS_HIGH"),
          ("noise_spectra.npz", "noise_spectra.csv", "controlled_uncontrolled_comparison.png", "controlled_uncontrolled_comparison.pdf", "measured_vs_truth.png", "measured_vs_truth.pdf",
           "controlled_uncontrolled_comparison" + CHART_SUFFIX, "measured_vs_truth" + CHART_SUFFIX)),
)


invalidated_stages, invalidate, parameter_impacts, validate_selection = bind_rules(FINISH_ID, check_finish=False)


def definition():
    return stages_definition(ACQUISITION, ANALYSIS, run_step_id="A13", finish_id=FINISH_ID,
        diagram_url=f"/api/experiments/{EXPERIMENT_ID}/workflow/diagram")
