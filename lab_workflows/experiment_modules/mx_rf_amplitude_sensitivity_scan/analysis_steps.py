"""两构型按点重建 XY 标定和独立段功率谱；按同轮同幅度配对。"""
from __future__ import annotations

import csv
import json
import math

import numpy as np
from scipy.signal import periodogram

from ...experiment_runtime import check_cancelled
from ..z_chain_common import mx_phase, welch_psd
from ..z_chain_common.mx_tangent_selection import coarse_candidate, select_tangent
from ..z_chain_common.mx_phase_sensitivity_analysis import (
    output_path, signature as signature, fingerprint as fingerprint,
)
from . import run_format
from .adaptive import locate
from .stages import ANALYSIS_KEYS


def load_config(run_dir):
    config = run_format.read_config(output_path(run_dir, "experiment_config.yaml"))
    if reason := run_format.analysis_block_reason(config):
        raise ValueError(reason)
    return config, run_format.parameters(config)


def resolve_options(base, options):
    if options.keys() - set(ANALYSIS_KEYS):
        raise ValueError("分析覆盖值含采集参数")
    return type(base).from_external(base.to_external() | options)


def _identity(meta, point):
    for key in ("mode", "prefix", "index", "repeat"):
        if meta.get(key) != getattr(point, key) or isinstance(meta.get(key), bool):
            raise ValueError(f"工作点 {key} 不符")
    _match(meta, vpp=point.vpp, current_ma=point.current_ma)


def _match(meta, **expected):
    for key, value in expected.items():
        got = meta.get(key)
        if key == "carrier_command_deg" and type(got) in (int, float) and math.isfinite(got):
            # 仪器读回有量化误差；只允许远小于载波硬件容差的 0.0001°。
            if abs(math.remainder(got - value, 360.0)) <= 1e-4:
                continue
        # 基础载波可能回读为有符号相位，只有绝对相位具有整周等价性。
        if key in ("carrier_command_deg", "command_deg") and type(got) in (int, float) and math.isfinite(got):
            got = value + math.remainder(got - value, 360.0)
        if (isinstance(got, bool) or not isinstance(got, (int, float))
                or not math.isclose(got, value, rel_tol=1e-7, abs_tol=1e-9)):
            raise ValueError(f"切向标定 {key} 与原始帧不一致，预期 {value}，记录 {got}")


def _read(path, point, labels, commands, *, dynamic=False, offsets=None):
    frames = mx_phase.load_frames(path, labels, read_frame=run_format.read_frame, dynamic=dynamic)
    for i, (frame, command) in enumerate(zip(frames, commands, strict=True)):
        meta = frame["metadata"]
        _identity(meta, point)
        _match(meta, command_deg=float(command) % 360)
        if meta.get("dynamic") is not dynamic:
            raise ValueError(f"{frame['label']} 宽带标记不符")
        if offsets is not None:
            _match(meta, offset_deg=offsets[i])
    return frames


def _calibrate(run_dir, config, p, plan_point):
    prefix = plan_point.prefix
    grid = list(range(0, 360, 15))
    labels = [f"{prefix}_coarse_{i:02d}" for i in range(len(grid))]
    coarse = _read(run_dir, plan_point, labels + [f"{prefix}_repeat_00"], [*grid, grid[0]])
    z = mx_phase.frame_phasors(coarse)
    center = coarse_candidate(z[:-1])["command_deg"]
    scan = config["fine_scan"]
    if scan.get("method") in ("adaptive-v1", "adaptive-v2", "adaptive-v3", "adaptive-v4"):
        offsets = scan["offsets_deg"]
        if not 61 <= len(offsets) <= 216 or plan_point.mode != "sine":
            raise ValueError("自适应帧数量或构型不符")
        labels = [f"{prefix}_fine_{i:02d}" for i in range(len(offsets))]
        if scan["labels"] != labels:
            raise ValueError("自适应帧清单不符")
        fine = _read(run_dir, plan_point, labels, center + np.asarray(offsets), offsets=offsets)
        samples = iter(zip(offsets, mx_phase.frame_phasors(fine), strict=True))

        def replay(expected):
            item = next(samples, None)
            if item is None or item[0] != expected:
                raise ValueError("补扫原始帧不符合自适应取点顺序")
            return item[1]

        point, grid_final, detail = locate(center, replay, method=scan["method"])
        if scan["method"] in ("adaptive-v2", "adaptive-v3", "adaptive-v4"):
            _match(scan, half_width_deg=point["half_width_deg"])
            _match(config["working_point"], half_width_deg=point["half_width_deg"])
        if next(samples, None) is not None or grid_final.tolist() != scan["final_offsets_deg"]:
            raise ValueError("末轮细扫与原始数据不符")
    else:
        offsets = np.arange(-15., 15.25, .5)
        fine = _read(run_dir, plan_point, [f"{prefix}_fine_{i:02d}" for i in range(len(offsets))],
                     center + offsets, offsets=offsets)
        detail = mx_phase.frame_phasors(fine)
        point = select_tangent(detail, center, fixed_center=plan_point.mode == "standard")
        point.update(half_width_deg=2., step_deg=.5, window_change=None, relative_rms=None, extensions=0)
    _match(config["working_point"], **{key: point[key] for key in (
        "best_index", "command_deg", "kx_v_per_rad", "ky_v_per_rad", "slope_v_per_rad")})
    tangent = complex(point["kx_v_per_rad"], point["ky_v_per_rad"])
    if not 0 < abs(tangent) < math.inf:
        raise ValueError("切向标定斜率无效")
    static = mx_phase._lockin_state(coarse[0]["metadata"])
    _match(static, oscillator_hz=p.y_rf_freq_hz)
    for frame in coarse + fine:
        if not mx_phase.same_lockin(static, mx_phase._lockin_state(frame["metadata"])):
            raise ValueError("整周和细扫期间锁相状态不一致")
    noise = config["noise"]
    _match(noise, carrier_command_deg=point["command_deg"])
    labels = [f"{prefix}_noise_{i:02d}_xy" for i in range(p.noise_segments)]
    if noise.get("labels") != labels or noise.get("accepted") is not True:
        raise ValueError("切向噪声清单不完整或未通过采集验收")
    frames = _read(run_dir, plan_point, labels, [point["command_deg"]] * len(labels), dynamic=True)
    state = mx_phase._lockin_state(frames[0]["metadata"])
    if not mx_phase.same_lockin(state, static | {key: state[key] for key in ("stream_rate_sa_s", "time_constant_s")}):
        raise ValueError("噪声档与标定档的解调参考不一致")
    for frame in frames:
        if not mx_phase.same_lockin(state, mx_phase._lockin_state(frame["metadata"])):
            raise ValueError("噪声段间锁相状态不一致")
    info = dict(point, first_point_drift_v=float(abs(z[0] - z[-1])),
                center_drift_v=float(abs(mx_phase.frame_phasors(fine)[30] - z[grid.index(center)])),
                tangent_x=float(tangent.real / abs(tangent)), tangent_y=float(tangent.imag / abs(tangent)))
    return info, z, detail, frames


def _spectra(frames, point, reference, fc, duration, high):
    k = point["slope_v_per_rad"]
    unit = complex(point["tangent_x"], point["tangent_y"])
    psds, rows = [], []
    rate = frames[0]["metadata"]["rate_sa_s"]
    for frame in frames:
        check_cancelled()
        t = frame["time_s"]
        n = len(t)
        if (abs(n - duration * rate) > 1.1 or not np.allclose(np.diff(t) * rate, 1, rtol=3e-3)
                or not math.isclose(frame["metadata"]["rate_sa_s"], rate, rel_tol=1e-8)):
            raise ValueError("噪声帧实际时长或采样网格不一致")
        z = frame["x_v"] + 1j * frame["y_v"]
        drift = z.mean() - reference
        amp = (z * unit.conjugate()).real
        bins, power = periodogram(amp, fs=rate, window="hann", detrend="constant", scaling="density")
        if psds and (len(bins) != len(f) or not np.array_equal(f, bins)):
            raise ValueError("独立噪声段频率网格不同")
        f = bins
        psds.append(power)
        rows.append(dict(label=frame["label"], samples=n, mean_x_v=float(z.mean().real),
                         mean_y_v=float(z.mean().imag), delta_x_v=float(drift.real), delta_y_v=float(drift.imag),
                         delta_xy_v=float(abs(drift)),
                         equivalent_offset_deg=math.degrees((drift * unit.conjugate()).real / k)))
    # 先平均单边功率谱，再开方；不能将段之间的温控间隔当连续记录。
    if high > f[-1]:
        raise ValueError("噪声谱未覆盖统计上限")
    keep = (f > 0) & (f <= high)
    f = f[keep]
    voltage = np.sqrt(np.mean(psds, axis=0)[keep])
    if not np.isfinite(voltage).all() or not np.any(voltage):
        raise ValueError("无有效切向功率谱")
    return rows, f, voltage, voltage / k, voltage / k * np.hypot(1, f / fc)


def _median(values):
    median = float(np.median(values))
    mad = float(np.median(abs(values - median)))
    return median, 1.2533 * 1.4826 * mad / math.sqrt(values.size)


def floor(f, phase, p):
    """从搜索下界起分 1 Hz 箱，箱内功率平均，再取最低 N 箱的中位数。"""
    mask = (f >= p.floor_min_hz) & (f <= p.floor_max_hz)
    bins = np.floor(f[mask] - p.floor_min_hz).astype(int)
    counts = np.bincount(bins)
    powers = np.bincount(bins, weights=phase[mask] ** 2)
    values = np.sqrt(powers[counts > 0] / counts[counts > 0])
    if values.size < p.floor_points:
        raise ValueError("实际频箱数不足")
    return _median(np.sort(values)[:p.floor_points])


def _write(path, rows, fields):
    with path.open("w", newline="", encoding="utf-8-sig") as stream:
        writer = csv.DictWriter(stream, fieldnames=fields)
        writer.writeheader()
        writer.writerows(rows)


def analyze_point(run_dir, params, record):
    """采集后或离线按点复算，不从历史摘要恢复物理量。"""
    index = record["index"]
    plan = params.plan()
    if type(index) is not int or not 0 <= index < len(plan):
        raise ValueError("工作点序号无效")
    target = plan[index]
    _identity(record, target)
    p = params.for_point(target)
    point, coarse, detail, frames = _calibrate(run_dir, record, p, target)
    circle = None
    if target.mode == "standard":
        circle = mx_phase.circle_fit(coarse[:-1].real, coarse[:-1].imag)
    reference = detail[point["best_index"]]
    fc = p.default_response_fc_hz
    rows, f, voltage, phase, model = _spectra(frames, point, reference, fc, p.noise_duration_s,
                                             max(1000., params.floor_max_hz, params.band_max_hz))
    band = (f >= params.band_min_hz) & (f <= params.band_max_hz)
    if not band.any():
        raise ValueError("指定频带内无数据")
    b, b_se = _median(model[band] * 1e6)
    v, v_se = _median(voltage[band] * 1e6)
    low, low_se = floor(f, model * 1e6, params)
    offset = max(abs(row["equivalent_offset_deg"]) for row in rows)
    quality = len(rows) >= welch_psd.MIN_WELCH_SEGMENTS and offset <= min(2., point["half_width_deg"]) and min(v, b, low) > 0
    prefix = target.prefix
    out = output_path(run_dir, "results")
    out.mkdir(exist_ok=True)
    _write(output_path(out, prefix + "_segments.csv"), rows, rows[0].keys())
    np.savetxt(output_path(out, prefix + "_asd.csv"), np.column_stack((f, voltage, phase, model)),
               header="frequency_hz,output_v_sqrt_hz,static_rad_sqrt_hz,model_rad_sqrt_hz", delimiter=",", comments="")
    from . import plots
    plots.phase(out, target, point, coarse, detail, circle)
    return dict(point, circle_radius_v=circle["radius_v"] if circle else None,
                circle_rms_v=circle["rms_residual_v"] if circle else None,
                response_fc_hz=fc, floor_urad=low, floor_se_urad=low_se, band_urad=b, band_se_urad=b_se,
                static_band_urad=float(np.median(phase[band])) * 1e6, voltage_uv=v, voltage_se_uv=v_se,
                max_offset_deg=offset, segments=len(rows), resolution_hz=float(f[0]), quality_passed=quality)


def gains(points):
    groups = {}
    for r in points:
        pair = groups.setdefault((r["repeat"], r["vpp"]), {})
        if r["mode"] in pair:
            raise ValueError("同一轮同一幅度构型重复")
        pair[r["mode"]] = r
    result = []
    for (repeat, vpp), pair in sorted(groups.items()):
        if set(pair) == {"standard", "sine"}:
            a, b = pair["standard"], pair["sine"]
            result.append(dict(repeat=repeat, vpp=vpp, floor_gain=a["floor_urad"] / b["floor_urad"],
                               band_gain=a["band_urad"] / b["band_urad"],
                               voltage_gain=a["voltage_uv"] / b["voltage_uv"],
                               slope_gain=b["slope_v_per_rad"] / a["slope_v_per_rad"]))
    return result


def inverse_fit(points, params):
    logs = [math.log(r["floor_urad"] * r["vpp"] * 1000) for r in points
            if r["mode"] == "sine" and params.fit_min_vpp <= r["vpp"] <= params.fit_max_vpp]
    return dict(count=len(logs), exponent=-1, min_vpp=params.fit_min_vpp, max_vpp=params.fit_max_vpp,
                coefficient_mvpp_urad=math.exp(float(np.mean(logs))) if logs else None,
                log_se=float(np.std(logs, ddof=1) / math.sqrt(len(logs))) if len(logs) > 1 else None)


def analyze_data(run_dir, config, params):
    from . import plots

    rows = []
    for record in config["points"]:
        check_cancelled()
        if record.get("status") != "completed":
            continue
        metrics = analyze_point(run_dir, params, record)
        if not metrics["quality_passed"]:
            raise ValueError(f"{record['prefix']} 切向噪声质量未通过")
        rows.append({k: record[k] for k in ("index", "prefix", "mode", "repeat", "vpp", "current_ma")} | metrics)
    if not rows:
        raise ValueError("没有完整工作点")
    pairs = gains(rows)
    fit = inverse_fit(rows, params)
    n = len(params.plan())
    partial = len(rows) != n or config["completion_status"] != "completed"
    out = output_path(run_dir, "results")
    _write(out / "points.csv", rows, rows[0].keys())
    _write(out / "gains.csv", pairs, ("repeat", "vpp", "floor_gain", "band_gain", "voltage_gain", "slope_gain"))
    summary = dict(experiment_id=run_format.EXPERIMENT_ID, analysis_version=run_format.ANALYSIS_VERSION,
                   total_points=n, completed_points=len(rows), partial=partial, quality_passed=not partial,
                   completed_pairs=len(pairs), points=rows, gains=pairs, inverse_fit=fit,
                   options={k: params.to_external()[k] for k in ANALYSIS_KEYS},
                   units="电压 µV/√Hz，等效相位 µrad/√Hz，斜率 V/rad。分段 Hann 单边功率平均后开方。",
                   method="分构型固定带宽模型；底噪按 1 Hz 分箱后选最低 N 箱，标准误据 MAD 估计。")
    plots.summary(out, params, rows, pairs, fit)
    (out / run_format.SUMMARY).write_text(json.dumps(summary, ensure_ascii=False, indent=2, allow_nan=False),
                                          encoding="utf-8")
    return summary
