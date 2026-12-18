"""采集、独立分析与历史共用身份/原始资格；不改写历史运行。"""
import numpy as np

from ...run_identity import SimpleRunFormat
from .models import RFDirectAWFrequencyParams

EXPERIMENT_ID, DATA_TYPE = "rf-sensitivity-direct-aw-frequency", "RF_Field_Sensitivity_AW_FreqSweep_DirectAW"
# 每张结果图成对写 PNG/PDF；交互数据为 <stem>.chart.json（chart_id=<stem>，历史页只读 results/ 顶层）。
CHART_SUFFIX = ".chart.json"
# 映射要求：线圈键按驱动能力核对，不再列 rf_coil；其余键同 DirectAW 共用要求。
REQUIRED_MAPPING_KEYS = (
    "main_magnetic_field", "Z_magnetic_field", "X_magnetic_field", "Y_magnetic_field",
    "Pump_laser_power", "Probe_laser_power", "Pump_modulation", "Time_sequence",
    "Temp_Switch", "lockin_demod0", "Time_sequence_2", "X_magnetic_field_AM", "Y_magnetic_field_AM",
)
# 线圈驱动能力：X/Y 直接任意波经外触发无限 Burst（DG 句柄）；Z RF 连续正弦（Burst 关闭）经驱动设置源相位，
# 0 Hz 基线写 DC 0 V。X/Y 映射到 MFLI 输出时预检拒绝。
DRIVE_REQUIREMENTS = {
    "X_magnetic_field": frozenset({"arbitrary", "burst", "infinite_burst"}),
    "Y_magnetic_field": frozenset({"arbitrary", "burst", "infinite_burst"}),
    "Z_magnetic_field": frozenset({"dc", "sine"}),
}
RESULT_FILES = ('analysis.json', 'analysis.yaml',
                'freq_phase_heatmap.png', 'freq_phase_heatmap.pdf',
                'freq_response_amplitude.png', 'freq_response_amplitude.pdf', 'freq_response_amplitude.chart.json',
                'freq_response_amplitude_robust.png', 'freq_response_amplitude_robust.pdf',
                'freq_response_phase.png', 'freq_response_phase.pdf', 'freq_response_phase.chart.json',
                'phase_scan_cv.png', 'phase_scan_cv.pdf', 'phase_scan_cv.chart.json')

_IDENTITY = SimpleRunFormat(EXPERIMENT_ID, DATA_TYPE, EXPERIMENT_ID + "-stages-v1")
format_block_reason = _IDENTITY.format_block_reason
analysis_block_reason = _IDENTITY.analysis_block_reason
safe_path = _IDENTITY.safe_path
load_config = _IDENTITY.load_config
signature = _IDENTITY.signature


def raw_files(run_dir):
    path = safe_path(run_dir, "raw/freq_phase_scan.npz")
    return [path] if path.is_file() else []


def fingerprint(run_dir):
    return _IDENTITY.fingerprint(run_dir, raw_files(run_dir))


def validate_inputs(run_dir):
    load_config(run_dir)
    with np.load(safe_path(run_dir, "raw/freq_phase_scan.npz"), allow_pickle=False) as data:
        f, phase, r = (np.asarray(data[k], dtype=float) for k in ("freq_Hz", "phase_deg", "r_matrix_V"))
        if f.ndim != 1 or phase.ndim != 1 or not f.size or not phase.size or r.shape != (len(f), len(phase)):
            raise ValueError("频率、相位与 R 矩阵形状不一致")
        if not np.isfinite(f).all() or not np.isfinite(phase).all() or not np.all(np.diff(f) > 0):
            raise ValueError("频率与相位索引无效")
        for key in ("x_matrix_V", "y_matrix_V"):
            if key in data and data[key].shape != r.shape:
                raise ValueError("X/Y 矩阵与 R 矩阵形状不一致")
        if not np.isfinite(r).any():
            raise ValueError("r_matrix_V 中没有任何有效 R 数据")
    return dict(n_frequencies=len(f), n_phases=len(phase))


def historical_parameters(config):
    values = config.get("parameters")
    if values is not None:
        if not isinstance(values, dict):
            raise ValueError("历史参数快照必须为映射")
        return RFDirectAWFrequencyParams.migrate_external(dict(values), config.get("schema_version", 1))
    # 只返回实际记录的条件，未保存的参数不拿当前默认值冒充。
    values = {"RUN_TAG": config["run_tag"]} if "run_tag" in config else {}
    for key, value in config.get("fixed_params", {}).items():
        values["FIXED_PARAMS." + key] = value
    for group in ("freq_sweep", "phase_sweep", "xy_direct_aw", "xy_trigger", "pump_modulation"):
        for name, value in config.get(group, {}).items():
            if name in set(RFDirectAWFrequencyParams().to_external()):
                values[name] = value
    return RFDirectAWFrequencyParams.migrate_external(values, config.get("schema_version", 1))
