"""采集、独立分析与历史共用身份/原始资格；不改写历史运行。"""
import json
from pathlib import Path
import numpy as np

from ...run_identity import SimpleRunFormat
from .models import XYDirectAWDCCalibrationParams

EXPERIMENT_ID, DATA_TYPE = "xy-direct-aw-dc-calibration", "XY_DirectAW_DC_Calibration"
# 映射要求：线圈键按驱动能力核对，不再列 rf_coil；其余键同 DirectAW 共用要求。
REQUIRED_MAPPING_KEYS = (
    "main_magnetic_field", "Z_magnetic_field", "X_magnetic_field", "Y_magnetic_field",
    "Pump_laser_power", "Probe_laser_power", "Pump_modulation", "Time_sequence",
    "Temp_Switch", "lockin_demod0", "Time_sequence_2", "X_magnetic_field_AM", "Y_magnetic_field_AM",
)
# 线圈驱动能力：X/Y 直接任意波经外触发无限 Burst（DG 句柄）；Z RF 连续正弦（Burst 关闭）经驱动设置源相位。
# X/Y 映射到 MFLI 输出时预检拒绝。
DRIVE_REQUIREMENTS = {
    "X_magnetic_field": frozenset({"arbitrary", "burst", "infinite_burst"}),
    "Y_magnetic_field": frozenset({"arbitrary", "burst", "infinite_burst"}),
    "Z_magnetic_field": frozenset({"sine"}),
}
# 每张结果图成对写 PNG/PDF；单/双面板图另有 <stem>.chart.json 交互数据（历史页只读 results/ 顶层）。
RESULT_FILES = ('analysis.json', 'analysis.yaml', 'direct_aw_dc_calibration_curve.png',
                'direct_aw_dc_calibration_residual.png', 'direct_aw_dc_calibration_results.npz',
                'direct_aw_frequency_response_examples.png', 'direct_aw_sign_symmetry.png',
                'direct_aw_dc_calibration_curve.chart.json', 'direct_aw_dc_calibration_residual.chart.json',
                'direct_aw_sign_symmetry.chart.json')

_IDENTITY = SimpleRunFormat(EXPERIMENT_ID, DATA_TYPE, EXPERIMENT_ID + "-stages-v2-sqrt-amplitude")
format_block_reason = _IDENTITY.format_block_reason
analysis_block_reason = _IDENTITY.analysis_block_reason
safe_path = _IDENTITY.safe_path
load_config = _IDENTITY.load_config
signature = _IDENTITY.signature


def raw_files(run_dir):
    raw = safe_path(run_dir, "raw")
    return sorted(safe_path(run_dir, p.relative_to(Path(run_dir).resolve())) for p in raw.rglob("*")
        if p.is_file() and p.suffix in (".json", ".npz") and "recovery" not in p.relative_to(raw).parts)


def fingerprint(run_dir):
    return _IDENTITY.fingerprint(run_dir, raw_files(run_dir))


def validate_inputs(run_dir):
    load_config(run_dir)
    index = safe_path(run_dir, "raw/frequency_index.json")
    if index.is_file():
        records = json.loads(index.read_text(encoding="utf-8"))
    else:
        with np.load(safe_path(run_dir, "raw/frequency_index.npz"), allow_pickle=True) as data:
            records = data["records"].tolist()
    if not isinstance(records, list) or not records:
        raise ValueError("频点索引必须是非空记录列表")
    for record in records:
        if not isinstance(record, dict) or not all(k in record for k in ("subdir", "file", "z_freq_Hz", "xy_envelope_voltage_V")):
            raise ValueError("频点索引缺少必要字段")
        name = Path("raw") / record["subdir"] / record["file"]
        point = safe_path(run_dir, name)
        raw = safe_path(run_dir, "raw")
        if raw not in point.parents:
            raise ValueError("频点索引不能越出 raw")
        if not np.isfinite(float(record["xy_envelope_voltage_V"])) or not np.isfinite(float(record["z_freq_Hz"])) or float(record["z_freq_Hz"]) <= 0:
            raise ValueError("频率或包络索引无效")
        with np.load(point, allow_pickle=False) as data:
            if "demod3_r_vector_mean_V" not in data and not {"y_V", "actual_rate_Sa_s"}.issubset(data.files):
                raise ValueError("频点缺少硬件解调或时域原始数据")
            if "y_V" in data:
                y = np.asarray(data["y_V"], dtype=float)
                rate = float(data["actual_rate_Sa_s"])
                if y.ndim != 1 or y.size < 4 or not np.isfinite(y).all() or not np.isfinite(rate) or rate <= 0:
                    raise ValueError("时域数据或实际采样率无效")
    return dict(n_points=len(records))


def historical_parameters(config):
    values = config.get("parameters")
    if values is not None:
        if not isinstance(values, dict):
            raise ValueError("历史参数快照必须为映射")
        return XYDirectAWDCCalibrationParams.migrate_external(dict(values), config.get("schema_version", 1))
    # 只返回实际记录的条件，未保存的参数不拿当前默认值冒充。
    values = {"RUN_TAG": config["run_tag"]} if "run_tag" in config else {}
    for key, value in config.get("fixed_params", {}).items():
        values["FIXED_PARAMS." + key] = value
    for group in ("xy_direct_aw_scan", "z_frequency_scan", "pump_modulation"):
        for name, value in config.get(group, {}).items():
            if name in set(XYDirectAWDCCalibrationParams().to_external()):
                values[name] = value
    return XYDirectAWDCCalibrationParams.migrate_external(values, config.get("schema_version", 1))
