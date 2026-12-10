"""Probe AM 噪声谱的操作定义与真实依赖传播。"""
from dataclasses import asdict, replace
from ..noise_spectrum_xy.stages import ACQUISITION as SINE_STAGES
from lab_workflows.workflow_stages import Stage, initial_states, bind_rules, stages_definition

EXPERIMENT_ID = "noise-spectrum-xy-uncontrolled-probe-am"
FINISH_ID = "A16"
CARRIER = ("PROBE_AOM_CARRIER_FREQ_HZ", "PROBE_AOM_CARRIER_VPP", "PROBE_AOM_AM_DEPTH_PERCENT")
AM_NOISE = ("NOISE_BAND_STARTS_HZ", "NOISE_BAND_STOPS_HZ", "NOISE_BAND_PSDS_V2_PER_HZ",
            "NOISE_REPEAT_FREQ_HZ", "NOISE_AMPLITUDE_VPP", "NOISE_SEED")
Z_NOISE = ("INJECT_CONTROLLED_NOISE", "Z_NOISE_BAND_STARTS_HZ", "Z_NOISE_BAND_STOPS_HZ",
           "Z_NOISE_BAND_PSDS_V2_PER_HZ", "Z_NOISE_REPEAT_FREQ_HZ", "Z_NOISE_AMPLITUDE_VPP", "Z_NOISE_SEED")
ACQUISITION = (
    *SINE_STAGES[:7],
    # 载波在 Demod0 校相前开启：Probe 光是校相与采集的信号来源。
    Stage("A08", "Probe AOM 载波与外部 AM 配置", "激励与触发", ("A07",), CARRIER),
    replace(SINE_STAGES[7], id="A09", dependencies=("A08",)),
    replace(SINE_STAGES[8], id="A10", dependencies=("A09",)),
    replace(SINE_STAGES[9], id="A11", dependencies=("A10",)),
    Stage("A12", "生成与上传 AM 噪声任意波", "噪声激励", ("A11",), (*AM_NOISE, *Z_NOISE)),
    replace(SINE_STAGES[10], id="A13", dependencies=("A12",)),
    replace(SINE_STAGES[11], id="A14", title="AM 噪声 ON/OFF 配对扫描", dependencies=("A13",),
            artifacts=("experiment_config.yaml", "raw/control_scan_axes.npz", "raw/probe_am_noise_waveform.npy",
                       "raw/controlled_z_noise_waveform.npy", "raw/pair_timing.jsonl", "raw/waveform_C*_{off,on}.npy"),
            display_parameters=SINE_STAGES[11].display_parameters),
    replace(SINE_STAGES[12], id="A15", dependencies=("A14",)),
    Stage(FINISH_ID, "安全收尾 / 结束会话", "扫描与结束", ()),
)
ANALYSIS = (
    Stage("B01", "加载配置与原始数据", "加载", (),
          quality_gates=("实验身份、OFF/ON 配对、实际采样率和波形长度有效，采集已封存",)),
    Stage("B02", "ON/OFF Welch PSD", "两态谱", ("B01",),
          ("ANALYSIS_BIN_WIDTH_HZ", "ANALYSIS_FREQUENCY_MIN_HZ", "ANALYSIS_FREQUENCY_MAX_HZ"),
          ("psd_matrices.npz", "known_noise_preview.npz", "known_noise_preview.png", "known_noise_preview.pdf")),
    Stage("B03", "OFF 移动脊线重标定", "控制轴", ("B02",), (),
          ("calibration.npz", "noise_spectrum_2d.png", "noise_spectrum_2d.pdf"),
          display_parameters=("ANALYSIS_FREQUENCY_MIN_HZ", "ANALYSIS_FREQUENCY_MAX_HZ")),
    Stage("B04", "全控制轴两态拟合、谱分离与有符号差谱", "谱分离", ("B03",),
          ("ANALYSIS_FIT_HALF_WIDTH_HZ",),
          ("popt_fit.npz", "noise_spectra.npz", "noise_spectra.csv",
           "lorentzian_line_shapes.png", "lorentzian_line_shapes.pdf",
           "controlled_uncontrolled_comparison.png", "controlled_uncontrolled_comparison.pdf",
           "signed_spectral_difference.png", "signed_spectral_difference.pdf")),
)


invalidated_stages, invalidate, parameter_impacts, validate_selection = bind_rules(FINISH_ID, check_finish=False)


def definition():
    return stages_definition(ACQUISITION, ANALYSIS, run_step_id="A14", finish_id=FINISH_ID,
        diagram_url=f"/api/experiments/{EXPERIMENT_ID}/workflow/diagram")
