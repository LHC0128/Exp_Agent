"""主场扫描的原始格式 v1：整轮身份、扫描点目录与点级运行配置。

每个电流点自己是一份 ``rf-phase-sensitivity`` 形状的运行目录（``raw/p00/`` 下含
``experiment_config.yaml``、``raw/`` 与 ``results/``），点级分析与离线重算都直接复用该实验的
分析实现；整轮目录只多一层扫描信息与汇总产物。
"""
from __future__ import annotations

from pathlib import Path

import yaml

from ...steps import RunDirectory
from ...steps.run_directory import write_run_config
from ..rf_phase_sensitivity import run_format as point_format
from .models import RfPhaseSensitivityMainFieldScanParams

EXPERIMENT_ID = "rf-phase-sensitivity-main-field-scan"
DATA_TYPE = "rf_phase_sensitivity_main_field_scan"
RAW_FORMAT_VERSION = 1
REQUIRED_MAPPING_KEYS = point_format.REQUIRED_MAPPING_KEYS
DRIVE_REQUIREMENTS = point_format.DRIVE_REQUIREMENTS
# 继承自单点实验的跳过基带频响键是后加的：旧快照没有这两个键时按模型默认值补齐后仍可读。
_LEGACY_ADDED_KEYS = frozenset({"SKIP_FREQUENCY_RESPONSE", "DEFAULT_RESPONSE_FC_HZ"})

SUMMARY = "phase_sensitivity_main_field_scan_summary.json"
POINT_TABLE = "point_noise_floor.csv"
FLOOR_PLOT = "main_field_noise_floor.png"
# 每张结果图成对写 PNG/PDF；交互数据为 <stem>.chart.json（chart_id=<stem>，历史页只读 results/ 顶层）。
CHART_SUFFIX = ".chart.json"
# 底噪图成对写 PNG/PDF；交互数据只在图中有可导出数据时生成，单独列出。
ARTIFACTS = (SUMMARY, POINT_TABLE, FLOOR_PLOT, "main_field_noise_floor.pdf")
FLOOR_CHART = "main_field_noise_floor" + CHART_SUFFIX

POINT_CONFIG = "experiment_config.yaml"
POINTS_PARENT = "raw"
_TERMINAL_STATUSES = frozenset({"completed", "failed", "cancelled"})


def initial_metadata(p: RfPhaseSensitivityMainFieldScanParams) -> dict:
    """整轮状态：扫描轴、逐点结果、最优点与主场结束状态。

    ``actual_rates`` 与 ``temperature`` 是单点实验的准备/收尾函数直接写入的共享键，
    整轮状态也保持同名字段。
    """
    return dict(
        experiment_id=EXPERIMENT_ID, experiment_type=DATA_TYPE, data_type=DATA_TYPE,
        execution_mode="typed_workflow", raw_format_version=RAW_FORMAT_VERSION,
        completion_status="running", data_files=[], actual_rates={},
        temperature=dict(target_temperature_c=p.target_temperature_c if p.set_tec_target else None,
                         actual_temperature_c=None, controlled_by_experiment=False,
                         mode="program" if p.set_tec_target else "external"),
        main_field_currents_ma=[float(value) for value in p.main_field_currents_ma],
        points=[], optimum=None,
        main_field=dict(before=None, target_ma=None, held=False),
    )


def point_root(run_dir, index: int) -> Path:
    """扫描点的目录：``<run>/raw/p00``，自成一个 rf-phase-sensitivity 形状的运行目录。"""
    if type(index) is not int or index < 0:
        raise ValueError("扫描点序号必须是非负整数")
    return Path(run_dir).resolve() / POINTS_PARENT / f"p{index:02d}"


def create_point_directory(run_dir, index: int) -> RunDirectory:
    root = point_root(run_dir, index)
    (root / "raw").mkdir(parents=True, exist_ok=True)
    results = root / "results"
    results.mkdir(exist_ok=True)
    return RunDirectory(root=root, raw=root / "raw", results=results, config_path=root / POINT_CONFIG)


def point_state(p: RfPhaseSensitivityMainFieldScanParams, current_ma: float) -> dict:
    """点级运行状态：键集与 ``rf-phase-sensitivity`` 完全一致，便于复用其分析与历史读取。"""
    return point_format.initial_metadata(p.point_params(current_ma))


def write_point_config(directory: RunDirectory, params, state: dict) -> None:
    """写入点级运行配置：身份、参数键集与状态都与 rf-phase-sensitivity 同形。"""
    payload = dict(experiment_type=point_format.DATA_TYPE, schema_version=params.schema_version,
                   run_tag=params.run_tag, parameters=params.to_external())
    payload.update(state)
    write_run_config(directory.config_path, payload)


def read_config(path):
    try:
        return yaml.safe_load(Path(path).read_text(encoding="utf-8"))
    except (OSError, UnicodeError, yaml.YAMLError):
        return None


def parameters(config) -> RfPhaseSensitivityMainFieldScanParams:
    version = config.get("schema_version")
    if version != RfPhaseSensitivityMainFieldScanParams.schema_version:
        raise ValueError("不支持该参数版本")
    values = config.get("parameters")
    if not isinstance(values, dict):
        raise ValueError("运行参数快照格式无效")
    expected = set(RfPhaseSensitivityMainFieldScanParams.external_names())
    if values.keys() not in (expected, expected - _LEGACY_ADDED_KEYS):
        raise ValueError("运行参数快照缺键或包含未知字段")
    return RfPhaseSensitivityMainFieldScanParams.from_external(
        values, schema_version=RfPhaseSensitivityMainFieldScanParams.schema_version)


def recorded_parameters(config) -> dict:
    return parameters(config).to_external()


def format_block_reason(config) -> str:
    if not isinstance(config, dict):
        return "运行配置不是有效 YAML 映射"
    if (config.get("experiment_id"), config.get("data_type")) != (EXPERIMENT_ID, DATA_TYPE):
        return "运行目录属于其他实验"
    if type(config.get("raw_format_version")) is not int or config["raw_format_version"] != RAW_FORMAT_VERSION:
        return "不支持该原始数据格式版本"
    try:
        if errors := parameters(config).validate_model():
            raise ValueError("；".join(errors))
    except (KeyError, TypeError, ValueError) as exc:
        return f"参数快照无效：{exc}"
    return ""


def analysis_block_reason(config) -> str:
    if reason := format_block_reason(config):
        return reason
    if config.get("completion_status") not in _TERMINAL_STATUSES:
        return "本轮采集未结束或缺少明确终态，不读取可能仍在写入的目录"
    return ""


def point_directories(run_dir) -> list[Path]:
    """按序号返回磁盘上已写入运行配置的扫描点目录。"""
    parent = Path(run_dir).resolve() / POINTS_PARENT
    if not parent.is_dir():
        return []
    return sorted((path for path in parent.iterdir()
                   if path.is_dir() and (path / POINT_CONFIG).is_file()),
                  key=lambda path: path.name)
