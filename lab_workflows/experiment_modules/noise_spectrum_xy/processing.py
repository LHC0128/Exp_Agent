"""XY 噪声谱：移动脊线定位、标定验收及峰与背景的独立噪声分离。"""
from __future__ import annotations

from typing import Any

import numpy as np
from scipy.ndimage import gaussian_filter, median_filter, maximum_filter1d
from scipy.optimize import least_squares
from scipy.signal import find_peaks

from ...analysis.noise_spectrum_separation import lorentzian_vs_control
from ...experiment_runtime import check_cancelled
from .calibration import fit_robust_linear_calibration

SEPARATION_METHOD = "full_control_range_with_independent_background"


def _background_plateau(control, values, frequency, half_width_hz, *, allow_one_sided=False):
    """独立验证远端平台；控制频率落在扫描边界时允许单侧尾部。"""
    sides = [values[control < frequency-half_width_hz],
             values[control > frequency+half_width_hz]]
    nonempty = [side for side in sides if side.size]
    count = sum(side.size for side in nonempty)
    if (not nonempty or min(side.size for side in nonempty) < 8
            or (len(nonempty) == 1 and not allow_one_sided)):
        return np.nan, count, np.nan, np.nan, "insufficient_background_sides"
    # 各侧按控制轴分成近、远两块；单侧时仍要求远端平台内部稳定。
    blocks = [block for side in nonempty for block in np.array_split(side, 2)]
    levels = np.array([np.median(block) for block in blocks])
    baseline = float(np.median(np.concatenate(nonempty)))
    spread = float(np.ptp(levels) / baseline)
    errors = []
    for i, block in enumerate(blocks):
        training = np.concatenate([other for j, other in enumerate(blocks) if i != j])
        prediction = np.median(training)
        errors.append(np.median(abs(block-prediction)/prediction))
    holdout = float(max(errors))
    edge = len(nonempty) == 1
    reason = ("nonflat_background_tails" if spread > .2 else
              "unstable_background_holdout" if holdout > .4 else
              "accepted_one_sided_edge" if edge else "accepted")
    return baseline, count, holdout, spread, reason


def fixed_spurs(matrix, frequency):
    """用跨控制点持续存在的窄线识别杂散，不硬编码 25 kHz。"""
    df = float(np.median(np.diff(frequency)))
    spectrum = np.median(np.log(np.maximum(matrix, 1e-30)), axis=0)
    width = max(5, int(800 / df) | 1)
    excess = spectrum - median_filter(spectrum, size=width, mode="nearest")
    seeds = excess > np.log(5.0)
    # 为窄线及 Welch 主瓣留出保护带；完整原始 PSD 始终保留。
    return maximum_filter1d(seeds.astype(int), size=2 * max(2, int(100 / df)) + 1) > 0


def locate_ridge(matrix, frequency, voltage) -> dict[str, Any]:
    """归一化仅用于定位；候选线须获得跨电压的独立峰支持。"""
    matrix = np.asarray(matrix, float)
    frequency, voltage = np.asarray(frequency, float), np.asarray(voltage, float)
    if matrix.shape != (voltage.size, frequency.size) or min(matrix.shape) < 20:
        raise ValueError("脊线识别至少需要 20 个有效控制点和频率点")
    if (not np.isfinite(matrix).all() or not np.isfinite(frequency).all() or not np.isfinite(voltage).all() or np.any(matrix <= 0)
            or np.any(np.diff(voltage) <= 0) or np.any(np.diff(frequency) <= 0)):
        raise ValueError("PSD 必须有限且为正，电压与频率轴必须严格递增")
    df = float(np.median(np.diff(frequency)))
    spur = fixed_spurs(matrix, frequency)
    log_psd = np.log(matrix)
    contrast = log_psd - np.median(log_psd, axis=0)
    # 在定位副本中填补窄线，不对用于拟合的 PSD 插值或平滑。
    clean = ~spur
    if clean.sum() < 20:
        raise ValueError("排除固定窄线后频率点不足")
    for row in contrast:
        row[spur] = np.interp(frequency[spur], frequency[clean], row[clean])
    contrast = gaussian_filter(contrast, (1.0, max(1.0, 120.0 / df)))
    contrast -= np.median(contrast, axis=1)[:, None]
    candidates = []
    for i, row in enumerate(contrast):
        peaks, props = find_peaks(row, prominence=0.3, distance=max(1, int(200 / df)))
        good = ~spur[peaks] & (row[peaks] > np.log(1.25))
        peaks, prominence = peaks[good], props["prominences"][good]
        for j in np.argsort(prominence)[-3:]:
            candidates.append((i, frequency[peaks[j]], prominence[j]))
    if len(candidates) < 20:
        raise ValueError("无足够显著的移动峰，拒绝生成控制轴")
    points = np.asarray(candidates)
    rows = points[:, 0].astype(int)
    x, y = voltage[rows], points[:, 1]
    tolerance = max(200.0, 4 * df, 0.006 * np.ptp(frequency))
    rng = np.random.default_rng(20260921)
    hypotheses = []
    for first, second in rng.integers(0, len(points), (2500, 2)):
        if abs(x[second] - x[first]) < 0.35 * np.ptp(voltage):
            continue
        k = (y[second] - y[first]) / (x[second] - x[first])
        b = y[first] - k * x[first]
        if k <= 0 or k * np.ptp(voltage) < 8 * tolerance:
            continue
        residual = abs(y - (k * x + b))
        weights = np.zeros(voltage.size)
        np.maximum.at(weights, rows, np.where(residual < tolerance, np.minimum(points[:, 2], 2), 0))
        hypotheses.append((float(weights.sum()), k, b))
    if not hypotheses:
        raise ValueError("未找到跨越足够频率范围的正斜率移动轨迹")
    hypotheses.sort(reverse=True)
    _, k, b = hypotheses[0]
    # 两条强度接近且明显分离的候选轨迹不得静默择一。
    for score, other_k, other_b in hypotheses[1:]:
        separation = np.median(abs((other_k-k)*voltage + other_b-b))
        if score > 0.85 * hypotheses[0][0] and separation > 4 * tolerance:
            raise ValueError("检测到强度接近的多条移动轨迹，请缩小分析频带后复核")
    chosen = []
    for i in range(voltage.size):
        indices = np.flatnonzero((rows == i) & (abs(y - (k*x+b)) < 2*tolerance))
        if indices.size:
            chosen.append(indices[np.argmin(abs(y[indices]-(k*x[indices]+b)))])
    chosen = np.asarray(chosen, int)
    fit = fit_robust_linear_calibration(x[chosen], y[chosen], min_inliers=20)
    kept = fit.inlier_mask & (abs(y[chosen] - (fit.slope_hz_per_v*x[chosen]+fit.intercept_hz)) < tolerance)
    if kept.sum() < max(20, int(0.45 * voltage.size)):
        raise ValueError("移动峰支持点不足 45%，拒绝标定")
    fit = fit_robust_linear_calibration(x[chosen][kept], y[chosen][kept], min_inliers=20)
    support = chosen[kept][fit.inlier_mask]
    k, b = fit.slope_hz_per_v, fit.intercept_hz
    residual = y[support] - (k*x[support]+b)
    coverage = np.ptp(x[support]) / np.ptp(voltage)
    # 验收阈值来自频率格和扫描跨度，不能随着随机点云的 MAD 无限放宽。
    if coverage < 0.6 or np.std(residual) > tolerance or np.ptp(y[support]) < 8*tolerance:
        raise ValueError("脊线覆盖或残差验收失败，拒绝传播错误控制轴")
    half_slopes = []
    for half in (x[support] <= np.median(x[support]), x[support] > np.median(x[support])):
        half_slopes.append(float(np.polyfit(x[support][half], y[support][half], 1)[0]))
    if abs(half_slopes[0]-half_slopes[1]) / k > 0.2:
        raise ValueError("前后半段斜率相差超过 20%，线性控制轴不适用")
    return dict(k=k, b=b, omega_ctrl=k*voltage+b, contrast=contrast, spur_mask=spur,
                V_candidates=x, f_candidates=y, candidate_rows=rows,
                calibration_inlier_mask=np.isin(np.arange(len(points)), support),
                V_cal=x[support], f_cal=y[support], support_rows=rows[support],
                residual_sigma_hz=fit.residual_sigma_hz, residual_std_hz=float(np.std(residual)),
                coverage=float(coverage), half_slopes=np.asarray(half_slopes))


def _validate_local_spectra_inputs(
    matrix, frequency, control, spur_mask, half_width_hz, support_range
):
    """校验拟合输入并统一为浮点/布尔数组，保持原错误文案。"""
    matrix, frequency, control = (np.asarray(value, float) for value in (matrix, frequency, control))
    spur_mask = np.asarray(spur_mask, bool)
    if (matrix.shape != (control.size, frequency.size) or frequency.size < 2
            or control.size < 12 or spur_mask.shape != frequency.shape
            or not np.isfinite(matrix).all() or np.any(matrix <= 0)
            or not np.isfinite(control).all() or not np.isfinite(frequency).all()
            or np.any(np.diff(control) <= 0) or np.any(np.diff(frequency) <= 0)
            or not np.isfinite(half_width_hz) or half_width_hz <= 0
            or not np.isfinite(support_range).all() or support_range[0] >= support_range[1]):
        raise ValueError("拟合需要正值 PSD、匹配矩阵及递增有限坐标和有效支持范围")
    return matrix, frequency, control, spur_mask


def _new_local_spectra_arrays(n, matrix):
    """创建逐频点参数、验收掩码与模型矩阵。"""
    parameters = np.full((n, 4), np.nan)
    uncertainties = np.full_like(parameters, np.nan)
    valid = np.zeros(n, bool)
    background_valid = np.zeros(n, bool)
    background_reasons = np.full(n, "peak_fit_rejected", dtype="U48")
    tail_counts = np.zeros(n, int)
    tail_score = np.full(n, np.nan)
    reasons = np.full(n, "outside_ridge_support", dtype="U48")
    residual_score, cv_score = np.full(n, np.nan), np.full(n, np.nan)
    model = np.full_like(matrix, np.nan)
    fit_mode = np.full(n, "rejected", dtype="U32")
    return {
        "parameters": parameters,
        "uncertainties": uncertainties,
        "valid": valid,
        "background_valid": background_valid,
        "background_reasons": background_reasons,
        "tail_counts": tail_counts,
        "tail_score": tail_score,
        "reasons": reasons,
        "residual_score": residual_score,
        "cv_score": cv_score,
        "model": model,
        "fit_mode": fit_mode,
        "background": None,
        "background_method": None,
        "background_plateau_relative_spread": None,
    }


def _column_covariance(fit, x, full_range):
    """估计参数协方差；全范围时先归一化雅可比列。"""
    if full_range:
        norms = np.linalg.norm(fit.jac, axis=0)
        if np.any(norms == 0):
            return None
        normalized = fit.jac / norms
        if np.linalg.matrix_rank(normalized) < 4:
            return None
        covariance = np.linalg.pinv(normalized.T@normalized) / np.outer(norms, norms)
        covariance *= np.sum(fit.fun**2)/max(1,len(x)-4)
        return covariance
    return np.linalg.pinv(fit.jac.T@fit.jac) * np.sum(fit.fun**2)/max(1,len(x)-4)


def _accept_local_background(
    arrays,
    j,
    f,
    x,
    y,
    p,
    *,
    prediction,
    baseline,
    evaluate,
    solve,
    background_unstable,
):
    """全范围拟合的尾部背景锚点与整块留出验收。"""
    tail = prediction-baseline <= baseline
    arrays["tail_counts"][j] = int(tail.sum())
    if arrays["tail_counts"][j] < 8:
        arrays["background_valid"][j], arrays["background_reasons"][j] = False, "no_background_anchor"
    elif background_unstable or arrays["uncertainties"][j,2] > .5*arrays["parameters"][j,2]:
        arrays["background_valid"][j], arrays["background_reasons"][j] = False, "background_unresolved"
    else:
        ordered = np.argsort(abs(x-f))
        held_out = np.zeros(len(x), bool)
        held_out[ordered[-max(8, len(x)//5):]] = True
        held = solve(x[~held_out], y[~held_out], p)
        pred = evaluate(held.x, x[held_out])
        arrays["tail_score"][j] = np.median(abs(y[held_out]-pred)/pred) if held.success else np.inf
        if arrays["tail_score"][j] > .4:
            arrays["background_valid"][j], arrays["background_reasons"][j] = False, "unstable_tail_holdout"


def _validate_local_column(
    arrays,
    j,
    f,
    x,
    y,
    peak_region,
    scale,
    *,
    fit,
    p,
    peak_error,
    evaluate,
    solve,
    full_range,
):
    """留出验证、背景与协方差验收；拒绝时记录原因。"""
    gamma, height, baseline, offset = p
    errors, amplitudes, backgrounds = [], [], []
    for parity in (0, 1):
        train = np.arange(len(x)) % 2 == parity
        held = solve(x[train], y[train], p)
        pred = evaluate(held.x, x[~train])
        error = abs(y[~train]-pred)/pred
        errors.append(max(np.median(error), np.median(error[peak_region[~train]]))
                      if held.success else np.inf)
        amplitudes.append(held.x[1]*4*held.x[0]**2)
        backgrounds.append(held.x[2])
    arrays["cv_score"][j] = max(errors)
    if arrays["cv_score"][j] > .4 or abs(amplitudes[0]-amplitudes[1])/max(height*4*gamma**2,1e-30) > .6:
        arrays["reasons"][j] = "unstable_holdout"
        return
    background_unstable = abs(backgrounds[0]-backgrounds[1])/max(baseline,1e-30) > .5
    if not full_range and (baseline < .1*np.percentile(y,20) or background_unstable):
        arrays["reasons"][j] = "background_unresolved"
        return
    if height <= .2*baseline:
        arrays["reasons"][j] = "weak_peak"
        return
    covariance = _column_covariance(fit, x, full_range)
    if covariance is None:
        arrays["reasons"][j] = "singular_parameters"
        return
    transform = np.array([[1,0,0,0],[8*height*gamma*scale,4*gamma**2*scale,0,0],
                          [0,0,scale,0],[0,0,0,1]])
    arrays["uncertainties"][j] = np.sqrt(np.maximum(np.diag(transform@covariance@transform.T),0))
    if (arrays["uncertainties"][j,1] > .5*arrays["parameters"][j,1]
            or (not full_range and arrays["uncertainties"][j,2] > .5*arrays["parameters"][j,2])):
        arrays["reasons"][j] = "large_parameter_uncertainty"
        return
    arrays["valid"][j], arrays["reasons"][j] = True, "accepted"
    arrays["fit_mode"][j] = "four_parameter"
    arrays["background_valid"][j], arrays["background_reasons"][j] = True, "accepted"
    if full_range:
        _accept_local_background(
            arrays,
            j,
            f,
            x,
            y,
            p,
            prediction=evaluate(p, x),
            baseline=baseline,
            evaluate=evaluate,
            solve=solve,
            background_unstable=background_unstable,
        )


def _fit_local_column(
    arrays,
    matrix,
    control,
    j,
    f,
    *,
    half_width_hz,
    support_range,
    full_range,
    gamma_min,
):
    """拟合单个频点；拒绝时只记录原因，异常按原逻辑标记数值失败。"""
    selected = ((control >= support_range[0]) & (control <= support_range[1])
                if full_range else abs(control-f) <= half_width_hz)
    x, y = control[selected], matrix[selected, j]
    peak_region = abs(x-f) <= half_width_hz
    if peak_region.sum() < 12 or min(np.sum(peak_region & (x < f)), np.sum(peak_region & (x > f))) < 4:
        arrays["reasons"][j] = "insufficient_two_sided_points"
        return
    scale = np.median(y)
    y = y/scale
    if np.max(y) < 1.4 * np.median(y):
        arrays["reasons"][j] = "weak_peak"
        return
    bounds = ([gamma_min, 0, 1e-12 if full_range else 1e-6, -half_width_hz/2],
              [half_width_hz/2, np.inf, np.inf, half_width_hz/2])

    def evaluate(p, axis):
        # 用峰高而非极大 A 做数值优化，最终换回原模型的 A。
        gamma, height, baseline, offset = p
        return lorentzian_vs_control(axis, gamma, height*4*gamma**2, baseline, offset, f)

    def solve(xx, yy, start):
        return least_squares(lambda p: np.log(evaluate(p, xx))-np.log(yy), start,
                             bounds=bounds, x_scale="jac", loss="soft_l1", f_scale=0.2,
                             max_nfev=250)

    gamma0 = np.clip(400, 1.2*gamma_min, .4*half_width_hz)
    start = [gamma0, max(np.max(y)-np.median(y), .1), max(np.median(y), .01), 0]
    try:
        fit = solve(x, y, start)
        p = fit.x
        prediction = evaluate(p, x)
        arrays["residual_score"][j] = np.median(abs(y-prediction)/prediction)
        peak_error = np.median(abs(y[peak_region]-prediction[peak_region])/prediction[peak_region])
        gamma, height, baseline, offset = p
        arrays["parameters"][j] = [gamma, height*4*gamma**2*scale, baseline*scale, offset]
        arrays["model"][selected, j] = prediction*scale
        if not fit.success or gamma <= 1.05*gamma_min or gamma >= .49*half_width_hz or abs(offset) >= .48*half_width_hz:
            arrays["reasons"][j] = "optimizer_or_bound"
            return
        if max(arrays["residual_score"][j], peak_error) > .3:
            arrays["reasons"][j] = "large_residual"
            return
        _validate_local_column(
            arrays, j, f, x, y, peak_region, scale,
            fit=fit, p=p, peak_error=peak_error,
            evaluate=evaluate, solve=solve, full_range=full_range,
        )
    except (ValueError, FloatingPointError, np.linalg.LinAlgError):
        arrays["valid"][j], arrays["background_valid"][j] = False, False
        arrays["background_reasons"][j] = "numerical_failure"
        arrays["reasons"][j] = "numerical_failure"


def _fit_local_columns(
    arrays,
    matrix,
    frequency,
    control,
    spur_mask,
    *,
    half_width_hz,
    support_range,
    full_range,
    allow_boundary_fits,
    gamma_min,
):
    """逐频点拟合四参数峰值模型并记录拒绝原因。"""
    edge_indices = []
    for j, f in enumerate(frequency):
        if j % 50 == 0:
            check_cancelled()
        if spur_mask[j]:
            arrays["reasons"][j] = "fixed_spur"
            continue
        margin = 0 if full_range else half_width_hz
        if full_range and allow_boundary_fits and frequency[0] <= f < support_range[0]:
            edge_indices.append(j)
            continue
        if not support_range[0] + margin <= f <= support_range[1] - margin:
            continue
        _fit_local_column(
            arrays, matrix, control, j, f,
            half_width_hz=half_width_hz,
            support_range=support_range,
            full_range=full_range,
            gamma_min=gamma_min,
        )
    return edge_indices


def _boundary_reference_parameters(arrays, frequency, support_range, step):
    """取扫描内部已验收频点的线宽/偏移中位数作为边界固定形状。"""
    parameters = arrays["parameters"]
    reference_indices = np.flatnonzero(
        arrays["valid"]
        & (frequency >= support_range[0])
        & np.isfinite(parameters[:, 0])
        & np.isfinite(parameters[:, 3])
    )
    if reference_indices.size < 12:
        return None
    reference_indices = reference_indices[: min(40, reference_indices.size)]
    gamma_ref = float(np.median(parameters[reference_indices, 0]))
    offset_ref = float(np.median(parameters[reference_indices, 3]))
    gamma_ref_uncertainty = max(
        step,
        1.4826
        * float(np.median(abs(parameters[reference_indices, 0] - gamma_ref))),
    )
    offset_ref_uncertainty = max(
        step,
        1.4826
        * float(np.median(abs(parameters[reference_indices, 3] - offset_ref))),
    )
    return gamma_ref, offset_ref, gamma_ref_uncertainty, offset_ref_uncertainty


def _validate_boundary_column(
    arrays,
    j,
    f,
    x,
    y,
    p,
    *,
    fit,
    prediction,
    baseline,
    amplitude,
    background_level,
    evaluate_edge,
    solve_edge,
    gamma_ref,
    gamma_ref_uncertainty,
    offset_ref_uncertainty,
):
    """边界固定形状拟合的留出、协方差与背景验收。"""
    errors, amplitudes, backgrounds = [], [], []
    for parity in (0, 1):
        train = np.arange(len(x)) % 2 == parity
        held = solve_edge(x[train], y[train], p)
        pred = evaluate_edge(held.x, x[~train])
        errors.append(np.median(abs(y[~train] - pred) / pred) if held.success else np.inf)
        held_height, held_baseline = np.exp(held.x)
        amplitudes.append(held_height * 4 * gamma_ref**2)
        backgrounds.append(held_baseline)
    arrays["cv_score"][j] = max(errors)
    amplitude_change = abs(amplitudes[0] - amplitudes[1]) / max(np.exp(p)[0] * 4 * gamma_ref**2, 1e-30)
    if (not fit.success or max(arrays["residual_score"][j], arrays["cv_score"][j]) > 0.25
            or amplitude_change > 0.6):
        arrays["reasons"][j] = "edge_shape_unstable"
        arrays["background_reasons"][j] = "edge_shape_unstable"
        return
    covariance = np.linalg.pinv(fit.jac.T @ fit.jac)
    covariance *= np.sum(fit.fun**2) / max(1, len(x) - 2)
    parameter_errors = np.sqrt(np.maximum(np.diag(covariance), 0.0))
    arrays["uncertainties"][j] = [
        gamma_ref_uncertainty,
        amplitude * parameter_errors[0],
        background_level * parameter_errors[1],
        offset_ref_uncertainty,
    ]
    if arrays["uncertainties"][j, 1] > 0.5 * amplitude:
        arrays["reasons"][j] = "edge_large_parameter_uncertainty"
        arrays["background_reasons"][j] = "edge_large_parameter_uncertainty"
        return
    arrays["valid"][j], arrays["reasons"][j] = True, "accepted_edge_fixed_shape"
    arrays["background_valid"][j], arrays["background_reasons"][j] = True, "accepted"
    tail = prediction - baseline <= baseline
    arrays["tail_counts"][j] = int(tail.sum())
    if arrays["tail_counts"][j] < 8:
        arrays["background_valid"][j] = False
        arrays["background_reasons"][j] = "no_background_anchor"
    elif arrays["uncertainties"][j, 2] > 0.5 * background_level:
        arrays["background_valid"][j] = False
        arrays["background_reasons"][j] = "background_unresolved"
    else:
        ordered = np.argsort(abs(x - f))
        held_out = np.zeros(len(x), bool)
        held_out[ordered[-max(8, len(x) // 5) :]] = True
        held = solve_edge(x[~held_out], y[~held_out], p)
        pred = evaluate_edge(held.x, x[held_out])
        arrays["tail_score"][j] = (
            np.median(abs(y[held_out] - pred) / pred)
            if held.success
            else np.inf
        )
        if arrays["tail_score"][j] > 0.4:
            arrays["background_valid"][j] = False
            arrays["background_reasons"][j] = "unstable_tail_holdout"


def _fit_boundary_column(
    arrays,
    matrix,
    control,
    j,
    f,
    *,
    half_width_hz,
    gamma_ref,
    offset_ref,
    gamma_ref_uncertainty,
    offset_ref_uncertainty,
):
    """低频边界固定形状拟合；拒绝时记录边界专用原因。"""
    x, raw_y = control, matrix[:, j]
    scale = float(np.median(raw_y))
    y = raw_y / scale
    peak_region = abs(x - f) <= half_width_hz
    if peak_region.sum() < 12:
        arrays["reasons"][j] = "insufficient_edge_points"
        arrays["background_reasons"][j] = "insufficient_edge_points"
        return

    def evaluate_edge(p, axis):
        height, baseline = np.exp(p)
        return lorentzian_vs_control(axis, gamma_ref, height * 4 * gamma_ref**2, baseline, offset_ref, f)

    def solve_edge(xx, yy, start):
        return least_squares(
            lambda p: np.log(evaluate_edge(p, xx)) - np.log(yy),
            start,
            bounds=([-30.0, -30.0], [30.0, 10.0]),
            x_scale="jac",
            loss="soft_l1",
            f_scale=0.2,
            max_nfev=250,
        )

    start = np.log([
        max(np.max(y) - np.median(y), 0.1),
        max(np.median(y), 0.01),
    ])
    try:
        fit = solve_edge(x, y, start)
        p = fit.x
        prediction = evaluate_edge(p, x)
        arrays["residual_score"][j] = np.median(abs(y - prediction) / prediction)
        height, baseline = np.exp(p)
        amplitude = height * 4 * gamma_ref**2 * scale
        background_level = baseline * scale
        arrays["parameters"][j] = [gamma_ref, amplitude, background_level, offset_ref]
        arrays["fit_mode"][j] = "edge_fixed_shape"
        arrays["model"][:, j] = prediction * scale
        _validate_boundary_column(
            arrays,
            j,
            f,
            x,
            y,
            p,
            fit=fit,
            prediction=prediction,
            baseline=baseline,
            amplitude=amplitude,
            background_level=background_level,
            evaluate_edge=evaluate_edge,
            solve_edge=solve_edge,
            gamma_ref=gamma_ref,
            gamma_ref_uncertainty=gamma_ref_uncertainty,
            offset_ref_uncertainty=offset_ref_uncertainty,
        )
    except (ValueError, FloatingPointError, np.linalg.LinAlgError):
        arrays["valid"][j], arrays["background_valid"][j] = False, False
        arrays["reasons"][j] = "edge_numerical_failure"
        arrays["background_reasons"][j] = "edge_numerical_failure"


def _restore_boundary_columns(
    arrays,
    matrix,
    frequency,
    control,
    edge_indices,
    *,
    half_width_hz,
    support_range,
    step,
):
    """低频边界改用已验收频点的固定线宽/偏移，只拟合幅度与背景。"""
    reference = _boundary_reference_parameters(
        arrays,
        frequency,
        support_range,
        step,
    )
    if reference is None:
        return
    (
        gamma_ref,
        offset_ref,
        gamma_ref_uncertainty,
        offset_ref_uncertainty,
    ) = reference
    for j in edge_indices:
        f = frequency[j]
        if j % 50 == 0:
            check_cancelled()
        _fit_boundary_column(
            arrays,
            matrix,
            control,
            j,
            f,
            half_width_hz=half_width_hz,
            gamma_ref=gamma_ref,
            offset_ref=offset_ref,
            gamma_ref_uncertainty=gamma_ref_uncertainty,
            offset_ref_uncertainty=offset_ref_uncertainty,
        )


def _apply_background_plateaus(
    arrays,
    matrix,
    frequency,
    control,
    spur_mask,
    *,
    half_width_hz,
    support_range,
    full_range,
    allow_boundary_fits,
):
    """全范围拟合失败时用远端平台独立估计背景。"""
    n = len(frequency)
    parameters = arrays["parameters"]
    background_valid = arrays["background_valid"]
    background = parameters[:, 2].copy()
    background_method = np.where(background_valid, "lorentzian_fit", "rejected").astype("U32")
    background_method[background_valid & (arrays["fit_mode"] == "edge_fixed_shape")] = "edge_fixed_shape"
    plateau_spread = np.full(n, np.nan)
    if full_range:
        support_control = (control >= support_range[0]) & (control <= support_range[1])
        for j in np.flatnonzero(~background_valid):
            if j % 50 == 0:
                check_cancelled()
            f = frequency[j]
            edge_frequency = allow_boundary_fits and frequency[0] <= f < support_range[0]
            in_domain = edge_frequency or support_range[0] <= f <= support_range[1]
            if spur_mask[j] or not in_domain:
                arrays["background_reasons"][j] = "fixed_spur" if spur_mask[j] else "outside_ridge_support"
                continue
            control_mask = np.ones(control.size, bool) if edge_frequency else support_control
            level, count, error, spread, reason = _background_plateau(
                control[control_mask], matrix[control_mask, j], f, half_width_hz,
                allow_one_sided=allow_boundary_fits)
            plateau_spread[j] = spread
            arrays["tail_counts"][j], arrays["tail_score"][j] = count, error
            arrays["background_reasons"][j] = reason
            if reason in ("accepted", "accepted_one_sided_edge"):
                background[j], background_valid[j] = level, True
                background_method[j] = (
                    "off_resonance_edge_plateau"
                    if edge_frequency or reason == "accepted_one_sided_edge"
                    else "off_resonance_plateau"
                )
    arrays["background"] = background
    arrays["background_method"] = background_method
    arrays["background_plateau_relative_spread"] = plateau_spread


def _local_spectra_result(arrays, n):
    """按原键序输出拟合结果。"""
    parameters = arrays["parameters"]
    valid = arrays["valid"]
    background_valid = arrays["background_valid"]
    background = arrays["background"]
    return dict(popt=parameters, perr=arrays["uncertainties"], fit_mask=valid,
                background_fit_mask=background_valid, background_rejection_reason=arrays["background_reasons"],
                background_method=arrays["background_method"], background_plateau_relative_spread=arrays["background_plateau_relative_spread"],
                background_anchor_points=arrays["tail_counts"], tail_holdout_relative_error=arrays["tail_score"],
                interpolated_mask=np.zeros(n, bool), rejection_reason=arrays["reasons"],
                median_relative_residual=arrays["residual_score"], holdout_relative_error=arrays["cv_score"],
                fit_mode=arrays["fit_mode"], edge_fit_mask=(arrays["fit_mode"] == "edge_fixed_shape") & valid,
                model_matrix=arrays["model"],
                S_beta=np.where(valid, parameters[:,1], np.nan),
                N_S1=np.where(background_valid, background, np.nan))


def fit_local_spectra(matrix, frequency, control, spur_mask, half_width_hz, support_range,
                      *, full_range=False, allow_boundary_fits=False):
    """正值模型与留出验证；可选地恢复低频边界固定形状与单侧背景。"""
    matrix, frequency, control, spur_mask = _validate_local_spectra_inputs(
        matrix, frequency, control, spur_mask, half_width_hz, support_range
    )
    n = len(frequency)
    arrays = _new_local_spectra_arrays(n, matrix)
    step = float(np.median(np.diff(control)))
    gamma_min = max(0.5*step, float(np.median(np.diff(frequency))))
    if half_width_hz <= 4 * gamma_min:
        raise ValueError("局部拟合窗口相对控制轴步长过窄")
    edge_indices = _fit_local_columns(
        arrays,
        matrix,
        frequency,
        control,
        spur_mask,
        half_width_hz=half_width_hz,
        support_range=support_range,
        full_range=full_range,
        allow_boundary_fits=allow_boundary_fits,
        gamma_min=gamma_min,
    )
    if full_range and allow_boundary_fits and edge_indices:
        _restore_boundary_columns(
            arrays,
            matrix,
            frequency,
            control,
            edge_indices,
            half_width_hz=half_width_hz,
            support_range=support_range,
            step=step,
        )
    _apply_background_plateaus(
        arrays,
        matrix,
        frequency,
        control,
        spur_mask,
        half_width_hz=half_width_hz,
        support_range=support_range,
        full_range=full_range,
        allow_boundary_fits=allow_boundary_fits,
    )
    return _local_spectra_result(arrays, n)
