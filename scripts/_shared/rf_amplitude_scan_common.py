"""射频幅度扫描的公共口径：Mx 标准构型（不打脉冲）与 Mx 脉冲构型共用。

两个实验的产物结构不同，这里统一成同一组字段，供 compare.py 与 compare_configurations.py 共用：

- 标准 `mx-standard-rf-phase-sensitivity`：`results/summary.json`，A06 相位谱在 `asd` 键，
  K0 取 `circle_fit.radius_v`；
- 脉冲 `rf-phase-sensitivity`：`results/phase_sensitivity_summary.json`（K0 取 `calibration.k0_v_per_rad`）
  与 `results/phase_noise.csv`（谱取 `phase_asd_lorentzian_urad_per_sqrt_hz`，即 √Lorentzian 回补后，
  与 12-01 Y 偏置研究同一口径）。

运行目录里的 `experiment_config.yaml` 提供强度（`Y_RF_VPP`）、运行标签、完成状态与 `CAL_B_HZ`
工作点；按强度分组时每个强度取最新一轮已完成且产出分析的目录。
"""
from __future__ import annotations

import csv
import json
from pathlib import Path
from typing import Any

import numpy as np

BANDS_HZ = {"3_50_hz": (3.0, 50.0), "10_100_hz": (10.0, 100.0),
            "3_203_hz": (3.0, 203.0), "100_203_hz": (100.0, 203.0)}
# 底噪口径：谱按 1 Hz 一格合并后，取 1–1000 Hz 内灵敏度最低的 100 个频点（即最低的 10%）。
FLOOR_BAND_HZ = (1.0, 1000.0)
FLOOR_WIDTH_HZ = 1.0
FLOOR_POINTS = 100
MEDIAN_SE_FACTOR = 1.2533
MAD_TO_SIGMA = 1.4826
BAND_ORDER = ("3_50_hz", "10_100_hz", "3_203_hz", "100_203_hz")
BAND_LABELS = {"3_50_hz": "3–50 Hz", "10_100_hz": "10–100 Hz",
               "3_203_hz": "3–203 Hz", "100_203_hz": "100–203 Hz"}

CONFIGURATIONS: dict[str, dict[str, Any]] = {
    "standard": dict(
        experiment_id="mx-standard-rf-phase-sensitivity",
        data_type="mx_standard_rf_phase_sensitivity",
        analysis_program="experiments/MxStandardRfPhaseSensitivity_plot.py",
        label="Standard Mx (no pulse)",
        summary_name="summary.json",
        spectrum_column=None,
        k0_path=("circle_fit", "radius_v"),
        # 该构型默认工作点在 −60 Hz 失谐（CAL_B_HZ = 279.7）；零失谐 219.7 的早期数据线型不同。
        default_cal_b_hz=279.7,
    ),
    "pulsed": dict(
        experiment_id="rf-phase-sensitivity",
        data_type="rf_phase_sensitivity",
        analysis_program="experiments/RfPhaseSensitivity_plot.py",
        label="Pulsed Mx",
        summary_name="phase_sensitivity_summary.json",
        spectrum_column="phase_asd_lorentzian_urad_per_sqrt_hz",
        k0_path=("calibration", "k0_v_per_rad"),
        default_cal_b_hz=None,
    ),
}

ALIASES = {
    "standard": "standard",
    "mx-standard-rf-phase-sensitivity": "standard",
    "mx_standard_rf_phase_sensitivity": "standard",
    "pulsed": "pulsed",
    "rf-phase-sensitivity": "pulsed",
    "rf_phase_sensitivity": "pulsed",
}


def spec(configuration: str) -> dict[str, Any]:
    """按名称（简称或实验 ID）取构型规格。"""
    key = ALIASES.get(str(configuration).strip().lower())
    if key is None:
        raise SystemExit(f"未知构型：{configuration}（可用：{', '.join(CONFIGURATIONS)}）")
    return CONFIGURATIONS[key]


def read_config(run_dir: Path) -> dict[str, Any]:
    """读运行目录的 experiment_config.yaml；读不到按空处理，交给调用方过滤。"""
    import yaml

    path = run_dir / "experiment_config.yaml"
    try:
        return yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    except Exception:  # noqa: BLE001 - 历史目录可能缺字段
        return {}


def _vpp_v(config: dict[str, Any]) -> float | None:
    try:
        return float((config.get("parameters") or {})["Y_RF_VPP"])
    except (KeyError, TypeError, ValueError):
        return None


def discover(data_root: Path, configuration: str, tag_prefix: str | None = None,
             cal_b_hz: float | None = None) -> dict[float, Path]:
    """按 Y_RF_VPP（V）分组，每个强度取最新一轮已完成、已出分析的运行目录。"""
    configuration_spec = spec(configuration)
    base = Path(data_root) / configuration_spec["data_type"]
    if not base.is_dir():
        raise FileNotFoundError(f"找不到数据目录：{base}")
    latest: dict[float, Path] = {}
    for run_dir in sorted(base.iterdir()):
        if not run_dir.is_dir():
            continue
        if not (run_dir / "results" / configuration_spec["summary_name"]).is_file():
            continue
        config = read_config(run_dir)
        if config.get("completion_status") != "completed":
            continue
        if tag_prefix and not str(config.get("run_tag", "")).startswith(tag_prefix):
            continue
        if cal_b_hz is not None:
            try:
                run_cal_b = float((config.get("parameters") or {})["CAL_B_HZ"])
            except (KeyError, TypeError, ValueError):
                continue
            if abs(run_cal_b - cal_b_hz) > 1e-6:
                continue
        vpp = _vpp_v(config)
        if vpp is None:
            continue
        key = round(vpp, 6)
        if key not in latest or run_dir.stat().st_mtime > latest[key].stat().st_mtime:
            latest[key] = run_dir
    return latest


def _spectrum(run_dir: Path, configuration_spec: dict[str, Any],
              summary: dict[str, Any]) -> tuple[np.ndarray, np.ndarray]:
    """取频率与相位灵敏度谱（µrad/√Hz）。"""
    column = configuration_spec["spectrum_column"]
    if column is None:
        asd = summary.get("asd") or {}
        return (np.asarray(asd.get("frequency_hz") or [], dtype=float),
                np.asarray(asd.get("y_over_slope_rad_per_sqrt_hz") or [], dtype=float) * 1e6)
    path = run_dir / "results" / "phase_noise.csv"
    with path.open(encoding="utf-8") as stream:
        header = stream.readline().strip().split(",")
    index = {name: position for position, name in enumerate(header)}
    frequency = np.genfromtxt(path, delimiter=",", skip_header=1, usecols=index["frequency_hz"])
    asd = np.genfromtxt(path, delimiter=",", skip_header=1, usecols=index[column])
    # 高幅度下 10–203 Hz 频响可能无明显滚降，Lorentzian 列全为空；此时用原始相位 ASD。
    if "lorentzian" in column and not np.isfinite(asd).any():
        fallback = "phase_asd_urad_per_sqrt_hz"
        if fallback in index:
            asd = np.genfromtxt(path, delimiter=",", skip_header=1, usecols=index[fallback])
    return np.asarray(frequency, dtype=float), np.asarray(asd, dtype=float)


def band_median(frequency: np.ndarray, asd: np.ndarray, low: float, high: float) -> float:
    mask = (frequency >= low) & (frequency <= high)
    return float(np.nanmedian(asd[mask])) if mask.any() else float("nan")


def median_with_se(values: np.ndarray) -> tuple[float, float]:
    """一组频点的中位数与其标准误。

    离散度用 MAD 估计（1.4826 × MAD），再按中位数的标准误 1.2533 σ/√N 折算。谱线随频率
    本身在变（低频 1/f 抬升、高频按 fc 滚降），用样本标准差会把随频率的系统变化一起当成
    误差；MAD 只反映中位数附近的散布。
    """
    values = np.asarray(values, dtype=float)
    if values.size == 0:
        return float("nan"), float("nan")
    median = float(np.nanmedian(values))
    mad = float(np.nanmedian(np.abs(values - median)))
    return median, MEDIAN_SE_FACTOR * MAD_TO_SIGMA * mad / float(np.sqrt(values.size))


def band_median_with_se(frequency: np.ndarray, asd: np.ndarray, low: float, high: float,
                        rebin: bool = True) -> tuple[float, float]:
    """[low, high] Hz 内的相位灵敏度中位数及其标准误。

    默认先把谱按 1 Hz 一格合并，与底噪统计同一套频点；rebin=False 用原始 0.25 Hz 频点。
    """
    frequency = np.asarray(frequency, dtype=float)
    asd = np.asarray(asd, dtype=float)
    if rebin:
        centers, values = rebin_spectrum(frequency, asd)
        mask = (centers >= low) & (centers <= high)
        return median_with_se(values[mask])
    mask = (frequency >= low) & (frequency <= high)
    return median_with_se(asd[mask])


def rebin_spectrum(frequency: np.ndarray, asd: np.ndarray,
                   width_hz: float = FLOOR_WIDTH_HZ) -> tuple[np.ndarray, np.ndarray]:
    """把相位灵敏度谱合并成 width_hz 一格，返回各格中心频率与共用的 ASD。

    ASD 是密度（µrad/√Hz），合并时先把各子频点平方（功率）平均再开方，不能直接对 ASD 取中位。
    """
    frequency = np.asarray(frequency, dtype=float)
    asd = np.asarray(asd, dtype=float)
    low, high = FLOOR_BAND_HZ
    mask = (frequency >= low) & (frequency <= high)
    if not mask.any():
        return np.empty(0), np.empty(0)
    index = np.floor((frequency[mask] - low) / width_hz).astype(int)
    size = int(np.ceil((high - low) / width_hz))
    power = np.bincount(index, weights=asd[mask] ** 2, minlength=size)
    counts = np.bincount(index, minlength=size)
    keep = counts > 0
    centers = low + (np.arange(size) + 0.5) * width_hz
    return centers[keep], np.sqrt(power[keep] / counts[keep]) if keep.any() else np.empty(0)


def floor_median(frequency: np.ndarray, asd: np.ndarray) -> tuple[float, float]:
    """1–1000 Hz 内灵敏度最低的 100 个 1 Hz 频点的中位数及其标准误。"""
    _, values = rebin_spectrum(frequency, asd)
    if values.size == 0:
        return float("nan"), float("nan")
    return median_with_se(np.sort(values)[:min(FLOOR_POINTS, values.size)])


def load(run_dir: Path, configuration: str) -> dict[str, Any]:
    """读一轮运行的 K0、分频段中位、频响拟合与质量标记。"""
    configuration_spec = spec(configuration)
    summary = json.loads((run_dir / "results" / configuration_spec["summary_name"])
                         .read_text(encoding="utf-8"))
    node: Any = summary
    for key in configuration_spec["k0_path"]:
        node = (node or {}).get(key) if isinstance(node, dict) else None
    k0_v_per_rad = float(node) if node is not None else float("nan")
    frequency, spectrum = _spectrum(run_dir, configuration_spec, summary)
    fit = summary.get("transfer_lorentzian_fit") or {}
    h0_v = float(fit.get("h0_v_per_rad", float("nan")))
    bands = {name: band_median(frequency, spectrum, *limits) for name, limits in BANDS_HZ.items()}
    floor_value, floor_se = floor_median(frequency, spectrum)
    return dict(
        run_dir=run_dir,
        configuration=configuration,
        frequency_hz=frequency,
        spectrum_urad=spectrum,
        bands=bands,
        floor_median=floor_value,
        floor_se=floor_se,
        k0_v_per_rad=k0_v_per_rad,
        k0_mv_per_rad=k0_v_per_rad * 1e3,
        h0_v_per_rad=h0_v,
        # 诊断：相位 ASD × K0 就是解调噪声底，单位 µV/√Hz（µrad/√Hz × V/rad = 1e-6 V/√Hz）。
        asd_x_k0=bands["3_50_hz"] * k0_v_per_rad,
        h0_over_k0=(h0_v / k0_v_per_rad) if k0_v_per_rad else float("nan"),
        fc_hz=float(fit.get("fc_hz", float("nan"))),
        chi2_red=float(fit.get("chi2_red", float("nan"))),
        quality=summary.get("quality_passed"),
        referral_quality=summary.get("referral_quality"),
        accepted_points=summary.get("accepted_primary_points"),
        clean_points=summary.get("clean_primary_points"),
        warnings=len(summary.get("referral_warnings") or []),
    )


def build_table(data_root: Path, configuration: str, tag_prefix: str | None = None,
                cal_b_hz: float | None = None) -> list[dict[str, Any]]:
    """按强度升序返回整张对照表。"""
    runs = discover(Path(data_root), configuration, tag_prefix, cal_b_hz)
    table = []
    for vpp in sorted(runs):
        row = load(runs[vpp], configuration)
        row["vpp_v"] = vpp
        row["vpp_mv"] = vpp * 1e3
        table.append(row)
    return table


def write_table_csv(path: Path, table: list[dict[str, Any]]) -> None:
    """把对照表写成 CSV（两份构型同列名，便于跨构型合并）。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="") as stream:
        writer = csv.writer(stream)
        writer.writerow(["rf_vpp_v", "k0_v_per_rad", "h0_v_per_rad", "h0_over_k0", "fc_hz",
                         "chi2_red", *BAND_ORDER, "asd_x_k0", "quality_passed", "referral_quality",
                         "accepted_points", "clean_points", "advisory_warnings", "run_dir"])
        for row in table:
            writer.writerow([f"{row['vpp_v']:g}", f"{row['k0_v_per_rad']:.6g}",
                             f"{row['h0_v_per_rad']:.6g}",
                             f"{row['h0_over_k0']:.4g}", f"{row['fc_hz']:.4g}", f"{row['chi2_red']:.4g}",
                             *(f"{row['bands'][name]:.4g}" for name in BAND_ORDER),
                             f"{row['asd_x_k0']:.4g}", row["quality"], row["referral_quality"],
                             row["accepted_points"], row["clean_points"], row["warnings"],
                             row["run_dir"].name])


def read_table_csv(path: Path) -> list[dict[str, Any]]:
    """读回 write_table_csv 写出的对照表。"""
    if not Path(path).is_file():
        raise SystemExit(f"缺少对照表：{path}")
    rows = []
    for raw in csv.DictReader(Path(path).open(encoding="utf-8")):
        rows.append(dict(
            vpp_v=float(raw["rf_vpp_v"]),
            vpp_mv=float(raw["rf_vpp_v"]) * 1e3,
            k0_v_per_rad=float(raw["k0_v_per_rad"]),
            k0_mv_per_rad=float(raw["k0_v_per_rad"]) * 1e3,
            bands={name: float(raw[name]) for name in BAND_ORDER},
            asd_x_k0=float(raw["asd_x_k0"]),
            quality=raw["quality_passed"],
        ))
    return sorted(rows, key=lambda row: row["vpp_v"])


def print_table(configuration: str, table: list[dict[str, Any]]) -> None:
    """在终端打印对照表。"""
    print(f"{'Vpp/mV':>7s} {'K0/mV·rad⁻¹':>12s} {'3–50':>8s} {'10–100':>8s} {'3–203':>8s} "
          f"{'100–203':>8s} {'ASD·K0':>8s} {'H0/K0':>7s} {'chi2':>7s} {'qual':>6s}")
    for row in table:
        print(f"{row['vpp_mv']:7.0f} {row['k0_mv_per_rad']:12.2f} "
              f"{row['bands']['3_50_hz']:8.1f} {row['bands']['10_100_hz']:8.1f} "
              f"{row['bands']['3_203_hz']:8.1f} {row['bands']['100_203_hz']:8.1f} "
              f"{row['asd_x_k0']:8.1f} {row['h0_over_k0']:7.3f} {row['chi2_red']:7.1f} "
              f"{str(row['quality']):>6s}")
