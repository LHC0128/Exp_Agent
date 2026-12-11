"""本实验原科学算法及科研绘图；仅在显式 evaluate(run_dir) 时运行。"""
from pathlib import Path
import os
import sys
import json
import matplotlib
import numpy as np
from scipy import optimize as scipy_optimize
from scipy import signal as scipy_signal
import yaml
from lab_workflows.experiment_runtime import runtime_run_dir
from lab_workflows.plotting import COLOR_GRAY, COLOR_OPTIMAL, COLOR_ORANGE, COLOR_PURPLE, COLOR_TRAD, PAPER_WIDE, format_axis, new_figure, save_figure_chart, set_plot_style, style_legend
EXPERIMENT_TYPE = 'XY_DirectAW_DC_Calibration'
OFFLINE_LOCKIN_USE_INTEGER_CYCLES = True
FIT_MIN_POINTS = 6
ABS_FIT_MIN_V = 0.25
EXAMPLE_VOLTAGES_V = [-2.0, -1.0, 0.0, 1.0, 2.0]
SWEEP_EDGE_MARGIN_STEPS = 1.0
FIXED_SPUR_BANDS_HZ = [(19000.0, 21000.0)]
SPUR_PROXIMITY_MARGIN_HZ = 2000.0

def require_npz_fields(data, fields, path):
    missing = [field for field in fields if field not in data.files]
    if missing:
        raise KeyError(f'''{path} 缺少字段 {missing}; 实际字段: {data.files}''')

def offline_lockin_r(y, fs, drive_freq, use_integer_cycles=True):
    """对时域信号做离线正交锁相，返回 X/Y/R/phase。"""
    y = np.asarray(y, dtype=float)
    if len(y) < 4 or fs <= 0 or drive_freq <= 0:
        return {'X': np.nan, 'Y': np.nan, 'R': np.nan, 'phase_deg': np.nan}
    n_use = len(y)
    if use_integer_cycles:
        n_cycles = int(np.floor(len(y) * drive_freq / fs))
        if n_cycles >= 1:
            n_use = int(np.floor(n_cycles * fs / drive_freq))
    n_use = min(max(n_use, 4), len(y))
    y_use = y[:n_use] - np.mean(y[:n_use])
    t = np.arange(n_use, dtype=float) / fs
    phase = 2.0 * np.pi * drive_freq * t
    x = float(2.0 * np.mean(y_use * np.cos(phase)))
    q = float(2.0 * np.mean(y_use * np.sin(phase)))
    return {'X': x, 'Y': q, 'R': float(np.hypot(x, q)), 'phase_deg': float(np.degrees(np.arctan2(q, x)))}

def nearest_bin_fft_amp(y, fs, drive_freq):
    """Hann 窗单边振幅谱在最近驱动频点处的幅值。"""
    y = np.asarray(y, dtype=float)
    if len(y) < 4 or fs <= 0:
        return np.nan
    y0 = y - np.mean(y)
    window = scipy_signal.windows.hann(len(y0), sym=False)
    coherent_gain = float(np.mean(window))
    spectrum = np.fft.rfft(y0 * window)
    freqs = np.fft.rfftfreq(len(y0), d=1.0 / fs)
    amplitude = 2.0 * np.abs(spectrum) / (len(y0) * coherent_gain)
    idx = int(np.argmin(np.abs(freqs - drive_freq)))
    return float(amplitude[idx])

def frequency_keep_mask(freqs, excluded_bands_Hz):
    """返回排除固定杂散频带后的频点掩码。"""
    freqs = np.asarray(freqs, dtype=float)
    keep = np.isfinite(freqs)
    for lower_Hz, upper_Hz in excluded_bands_Hz:
        lower_Hz = float(lower_Hz)
        upper_Hz = float(upper_Hz)
        if lower_Hz > upper_Hz:
            raise ValueError(f'''无效杂散频带: {lower_Hz}--{upper_Hz} Hz''')
        keep &= ~((freqs >= lower_Hz) & (freqs <= upper_Hz))
    return keep

def raw_maximum(freqs, response):
    """返回未屏蔽响应的最大采样点，供杂散诊断与结果追溯。"""
    freqs = np.asarray(freqs, dtype=float)
    response = np.asarray(response, dtype=float)
    valid = np.isfinite(freqs) & np.isfinite(response)
    if not np.any(valid):
        return {'frequency_Hz': np.nan, 'response_V': np.nan}
    f = freqs[valid]
    r = response[valid]
    idx = int(np.argmax(r))
    return {'frequency_Hz': float(f[idx]), 'response_V': float(r[idx])}

def frequency_in_bands(freq_Hz, bands_Hz, margin_Hz=0.0):
    """判断频率是否位于屏蔽带内或其指定邻域。"""
    if not np.isfinite(freq_Hz):
        return False
    return any((float(lower_Hz) - margin_Hz <= freq_Hz <= float(upper_Hz) + margin_Hz for lower_Hz, upper_Hz in bands_Hz))

def sweep_boundary_status(freqs, fit, margin_steps=SWEEP_EDGE_MARGIN_STEPS):
    """判断拟合峰是否已触及扫频边界，避免把边界或次峰用于标定。"""
    freqs = np.asarray(freqs, dtype=float)
    finite_freqs = np.sort(np.unique(freqs[np.isfinite(freqs)]))
    if len(finite_freqs) == 0:
        return {'limited': True, 'lower_limited': True, 'upper_limited': True, 'margin_Hz': np.nan, 'scan_range_Hz': [np.nan, np.nan]}
    positive_steps = np.diff(finite_freqs)
    positive_steps = positive_steps[positive_steps > 0]
    step_Hz = float(np.median(positive_steps)) if len(positive_steps) else 0.0
    margin_Hz = max(float(margin_steps) * step_Hz, np.finfo(float).eps)
    lower_Hz = float(finite_freqs[0])
    upper_Hz = float(finite_freqs[-1])
    peak_locations = np.asarray([fit.get('center_Hz', np.nan), fit.get('max_bin_Hz', np.nan)], dtype=float)
    peak_locations = peak_locations[np.isfinite(peak_locations)]
    lower_limited = bool(len(peak_locations) == 0 or np.any(peak_locations <= lower_Hz + margin_Hz))
    upper_limited = bool(len(peak_locations) == 0 or np.any(peak_locations >= upper_Hz - margin_Hz))
    return {'limited': lower_limited or upper_limited, 'lower_limited': lower_limited, 'upper_limited': upper_limited, 'margin_Hz': margin_Hz, 'scan_range_Hz': [lower_Hz, upper_Hz]}

def fit_response_peak_excluding_spurs(freqs, response):
    """屏蔽固定杂散后拟合响应峰，并记录实际删除的频点。"""
    freqs = np.asarray(freqs, dtype=float)
    response = np.asarray(response, dtype=float)
    keep = frequency_keep_mask(freqs, FIXED_SPUR_BANDS_HZ)
    result = dict(fit_response_peak(freqs[keep], response[keep]))
    result['excluded_frequency_points_Hz'] = [float(value) for value in freqs[~keep]]
    return result

def fit_lorentzian(freqs, response):
    """拟合 C + A*g/sqrt((f-f0)²+g²)，g 为功率 HWHM；失败保留最大点。"""
    freqs = np.asarray(freqs, dtype=float)
    response = np.asarray(response, dtype=float)
    valid = np.isfinite(freqs) & np.isfinite(response)
    f = freqs[valid]
    r = response[valid]
    out = {'success': False, 'center_Hz': np.nan, 'center_unc_Hz': np.nan, 'fwhm_Hz': np.nan, 'max_bin_Hz': np.nan, 'max_response_V': np.nan, 'rmse_V': np.nan, 'fit_freq_Hz': np.array([]), 'fit_response_V': np.array([]), 'message': 'insufficient points'}
    if len(f) == 0:
        return out
    max_idx = int(np.argmax(r))
    out['max_bin_Hz'] = float(f[max_idx])
    out['max_response_V'] = float(r[max_idx])
    out['center_Hz'] = float(f[max_idx])
    if len(f) < FIT_MIN_POINTS:
        return out
    span = float(f.max() - f.min())
    step = float(np.median(np.diff(np.sort(f)))) if len(f) > 1 else 1.0
    baseline0 = float(np.percentile(r, 10))
    amplitude0 = max(float(r[max_idx] - baseline0), np.finfo(float).eps)
    gamma0 = max(span / 10.0, step)

    def model(freq, baseline, amplitude, center, hwhm):
        return baseline + amplitude * hwhm / np.hypot(freq - center, hwhm)
    try:
        popt, pcov = scipy_optimize.curve_fit(model, f, r, p0=[baseline0, amplitude0, float(f[max_idx]), gamma0], bounds=([-np.inf, 0.0, float(f.min()), max(step * 0.1, 0.001)], [np.inf, 20.0 * max(float(np.ptp(r)), amplitude0), float(f.max()), max(span, step)]), maxfev=30000)
        predicted = model(f, *popt)
        grid = np.linspace(float(f.min()), float(f.max()), 800)
        perr = np.sqrt(np.diag(pcov))
        out.update({'success': True, 'center_Hz': float(popt[2]), 'center_unc_Hz': float(perr[2]), 'fwhm_Hz': float(2.0 * popt[3]),
                    'gamma_Hz': float(popt[3]), 'width_definition': 'power_fwhm_and_amplitude_3db_full_width',
                    'amplitude_hwhm_Hz': float(np.sqrt(3.0) * popt[3]), 'amplitude_fwhm_Hz': float(2.0 * np.sqrt(3.0) * popt[3]),
                    'model': 'single_sqrt_lorentzian', 'model_formula': 'C + A*gamma/sqrt((f-f0)^2+gamma^2)',
                    'rmse_V': float(np.sqrt(np.mean((r - predicted) ** 2))), 'fit_freq_Hz': grid, 'fit_response_V': model(grid, *popt), 'message': 'ok'})
    except Exception as exc:
        out['message'] = f'''fit failed: {type(exc).__name__}: {exc}'''
    return out

def fit_bloch_response(freqs, response):
    """拟合恒定旋转控制场的 Bloch 稳态幅频响应。"""
    freqs = np.asarray(freqs, dtype=float)
    response = np.asarray(response, dtype=float)
    valid = np.isfinite(freqs) & np.isfinite(response) & (freqs > 0)
    f = freqs[valid]
    r = response[valid]
    out = {'success': False, 'center_Hz': np.nan, 'center_unc_Hz': np.nan, 'fwhm_Hz': np.nan, 'max_bin_Hz': np.nan, 'max_response_V': np.nan, 'rmse_V': np.nan, 'fit_freq_Hz': np.array([]), 'fit_response_V': np.array([]), 'message': 'insufficient points', 'model': 'bloch_steady_state'}
    if len(f) == 0:
        return out
    max_idx = int(np.argmax(r))
    out['max_bin_Hz'] = float(f[max_idx])
    out['max_response_V'] = float(r[max_idx])
    out['center_Hz'] = float(f[max_idx])
    if len(f) < FIT_MIN_POINTS:
        return out
    f_min = float(f.min())
    f_max = float(f.max())
    span = f_max - f_min
    step = float(np.median(np.diff(np.sort(f))))
    baseline0 = float(np.percentile(r, 10))
    gamma0 = max(step, span / 20.0)
    omega0 = float(f[max_idx])
    p0 = max(2.0 * gamma0 * (float(r[max_idx]) - baseline0), 1e-09)

    def model(freq, baseline, amplitude, gamma, omega_ctrl):
        numerator = np.sqrt(gamma ** 2 + freq ** 2)
        denominator = np.sqrt((gamma ** 2 - freq ** 2 + omega_ctrl ** 2) ** 2 + 4.0 * gamma ** 2 * freq ** 2)
        return baseline + amplitude * numerator / np.maximum(denominator, 1e-15)
    bounds = ([-np.inf, 0.0, max(step * 0.05, 0.001), f_min], [np.inf, np.inf, max(span, step), f_max])
    best = None
    for gamma_factor in (0.25, 0.5, 1.0, 2.0, 4.0):
        for omega_factor in (0.9, 1.0, 1.1):
            initial = [baseline0, p0, min(max(gamma0 * gamma_factor, bounds[0][2]), bounds[1][2]), min(max(omega0 * omega_factor, f_min), f_max)]
            try:
                popt, pcov = scipy_optimize.curve_fit(model, f, r, p0=initial, bounds=bounds, maxfev=30000)
                predicted = model(f, *popt)
                rmse = float(np.sqrt(np.mean((r - predicted) ** 2)))
                if best is None or rmse < best[0]:
                    best = (rmse, popt, pcov)
            except Exception:
                continue
    if best is None:
        out['message'] = 'all Bloch fit restarts failed'
        return out
    rmse, popt, pcov = best
    out.update(gamma_Hz=float(popt[2]), width_definition='legacy_2gamma_not_exact_bloch_amplitude_fwhm')
    perr = np.sqrt(np.diag(pcov))
    grid = np.linspace(f_min, f_max, 800)
    out.update({'success': True, 'center_Hz': float(popt[3]), 'center_unc_Hz': float(perr[3]), 'fwhm_Hz': float(2.0 * popt[2]), 'rmse_V': rmse, 'fit_freq_Hz': grid, 'fit_response_V': model(grid, *popt), 'message': 'ok'})
    return out

def fit_response_peak(freqs, response):
    """优先使用物理 Bloch 幅度模型，并以平方根洛伦兹/最大点回退。"""
    bloch = fit_bloch_response(freqs, response)
    lorentz = fit_lorentzian(freqs, response)
    lorentz['model'] = 'single_sqrt_lorentzian'
    if bloch['success'] and lorentz['success']:
        selected = bloch if bloch['rmse_V'] <= 1.5 * lorentz['rmse_V'] else lorentz
    elif bloch['success']:
        selected = bloch
    else:
        selected = lorentz
    selected = dict(selected)
    selected['bloch_fit_success'] = bool(bloch['success'])
    selected['bloch_rmse_V'] = float(bloch['rmse_V']) if np.isfinite(bloch['rmse_V']) else np.nan
    selected['lorentzian_fit_success'] = bool(lorentz['success'])
    selected['lorentzian_rmse_V'] = float(lorentz['rmse_V']) if np.isfinite(lorentz['rmse_V']) else np.nan
    return selected

def linear_fit(x, y, min_points=3):
    """普通最小二乘直线拟合及基本质量指标。"""
    x = np.asarray(x, dtype=float)
    y = np.asarray(y, dtype=float)
    valid = np.isfinite(x) & np.isfinite(y)
    x_v = x[valid]
    y_v = y[valid]
    out = {'success': False, 'slope_Hz_per_V': np.nan, 'intercept_Hz': np.nan, 'slope_unc_Hz_per_V': np.nan, 'intercept_unc_Hz': np.nan, 'r_squared': np.nan, 'rmse_Hz': np.nan, 'n_points': int(len(x_v)), 'residual_Hz': np.full(len(x), np.nan)}
    if len(x_v) < min_points or np.ptp(x_v) <= 0:
        return out
    coeff, cov = np.polyfit(x_v, y_v, 1, cov=True)
    slope, intercept = (float(coeff[0]), float(coeff[1]))
    pred_v = slope * x_v + intercept
    residual_v = y_v - pred_v
    ss_res = float(np.sum(residual_v ** 2))
    ss_tot = float(np.sum((y_v - np.mean(y_v)) ** 2))
    residual_all = np.full(len(x), np.nan)
    residual_all[valid] = residual_v
    out.update({'success': True, 'slope_Hz_per_V': slope, 'intercept_Hz': intercept, 'slope_unc_Hz_per_V': float(np.sqrt(cov[0, 0])), 'intercept_unc_Hz': float(np.sqrt(cov[1, 1])), 'r_squared': float(1.0 - ss_res / ss_tot) if ss_tot > 0 else np.nan, 'rmse_Hz': float(np.sqrt(np.mean(residual_v ** 2))), 'residual_Hz': residual_all})
    return out

def clean_fit(fit):
    """提取可写入 YAML/JSON 的线性拟合标量。"""
    return {key: bool(value) if isinstance(value, (bool, np.bool_)) else int(value) if isinstance(value, (int, np.integer)) else None if isinstance(value, float) and (not np.isfinite(value)) else float(value) if isinstance(value, (float, np.floating)) else value for key, value in fit.items() if key != 'residual_Hz'}

def _load_index(raw_dir):
    index_json = raw_dir / 'frequency_index.json'
    index_npz = raw_dir / 'frequency_index.npz'
    if index_json.exists():
        with open(index_json, encoding='utf-8') as f:
            return json.load(f)
    if index_npz.exists():
        return np.load(index_npz, allow_pickle=True)['records'].tolist()
    raise FileNotFoundError(f'''未找到频点索引: {raw_dir}''')


def _scan_per_voltage(raw_dir, global_index):
    """按包络电压分组逐频点读取响应，并打印每点选用的方法。"""
    groups = {}
    for record in global_index:
        envelope_v = float(record['xy_envelope_voltage_V'])
        groups.setdefault(envelope_v, []).append(record)
    envelope_values = np.array(sorted(groups), dtype=float)
    per_voltage = {}
    for envelope_v in envelope_values:
        records = sorted(groups[float(envelope_v)], key=lambda item: item['z_freq_Hz'])
        z_freqs = np.asarray([record['z_freq_Hz'] for record in records], dtype=float)
        lockin_demod0 = np.full(len(records), np.nan)
        fft_r = np.full(len(records), np.nan)
        hardware_r = np.full(len(records), np.nan)
        for idx, record in enumerate(records):
            path = raw_dir / record['subdir'] / record['file']
            data = np.load(path, allow_pickle=True)
            require_npz_fields(data, ['xy_envelope_voltage_V', 'z_freq_Hz'], path)
            if 'y_V' in data.files:
                fs = float(data['actual_rate_Sa_s'])
                y = np.asarray(data['y_V'], dtype=float)
                lockin_demod0[idx] = offline_lockin_r(y, fs, z_freqs[idx], use_integer_cycles=OFFLINE_LOCKIN_USE_INTEGER_CYCLES)['R']
                fft_r[idx] = nearest_bin_fft_amp(y, fs, z_freqs[idx])
            if 'demod3_r_vector_mean_V' in data.files:
                hardware_r[idx] = float(data['demod3_r_vector_mean_V'])
        primary_method = 'hardware_demod3_spur_masked'
        primary_response = hardware_r
        if not np.any(np.isfinite(primary_response)):
            primary_method = 'offline_lockin_spur_masked'
            primary_response = lockin_demod0
        if not np.any(np.isfinite(primary_response)):
            raise ValueError(f'''envelope={envelope_v:+.4f} V 没有可用响应数据''')
        unfiltered_primary_max = raw_maximum(z_freqs, primary_response)
        primary_fit = fit_response_peak_excluding_spurs(z_freqs, primary_response)
        lockin_fit = fit_response_peak_excluding_spurs(z_freqs, lockin_demod0)
        fft_fit = fit_response_peak_excluding_spurs(z_freqs, fft_r)
        hardware_fit = fit_response_peak_excluding_spurs(z_freqs, hardware_r)
        excluded_spur_was_raw_max = frequency_in_bands(unfiltered_primary_max['frequency_Hz'], FIXED_SPUR_BANDS_HZ)
        near_excluded_band = frequency_in_bands(primary_fit['center_Hz'], FIXED_SPUR_BANDS_HZ, margin_Hz=SPUR_PROXIMITY_MARGIN_HZ)
        boundary_status = sweep_boundary_status(z_freqs, primary_fit)
        per_voltage[float(envelope_v)] = {'z_freq_Hz': z_freqs, 'lockin_R_V': lockin_demod0, 'fft_R_V': fft_r, 'hardware_R_V': hardware_r, 'primary_method': primary_method, 'primary_response_V': primary_response, 'primary_fit': primary_fit, 'unfiltered_primary_max': unfiltered_primary_max, 'excluded_spur_was_raw_max': excluded_spur_was_raw_max, 'near_excluded_band': near_excluded_band, 'sweep_boundary_status': boundary_status, 'lockin_fit': lockin_fit, 'fft_fit': fft_fit, 'hardware_fit': hardware_fit}
        print(f'''V={envelope_v:+.4f} V: center={primary_fit['center_Hz']:.2f} Hz ({primary_method}, model={primary_fit.get('model', 'max-bin')}, fit={('OK' if primary_fit['success'] else 'max-bin fallback')}, raw_max={unfiltered_primary_max['frequency_Hz']:.1f} Hz, near_spur={('YES' if near_excluded_band else 'no')}, sweep_limited={('YES' if boundary_status['limited'] else 'no')})''')
    return envelope_values, per_voltage


def _collect_arrays(envelope_values, per_voltage):
    """把逐点结果整理成标定用数组。"""
    peak_freq_Hz = np.array([per_voltage[float(v)]['primary_fit']['center_Hz'] for v in envelope_values], dtype=float)
    peak_unc_Hz = np.array([per_voltage[float(v)]['primary_fit']['center_unc_Hz'] for v in envelope_values], dtype=float)
    fit_success = np.array([per_voltage[float(v)]['primary_fit']['success'] for v in envelope_values], dtype=bool)
    near_excluded_band = np.array([per_voltage[float(v)]['near_excluded_band'] for v in envelope_values], dtype=bool)
    unfiltered_peak_freq_Hz = np.array([per_voltage[float(v)]['unfiltered_primary_max']['frequency_Hz'] for v in envelope_values], dtype=float)
    sweep_boundary_limited = np.array([per_voltage[float(v)]['sweep_boundary_status']['limited'] for v in envelope_values], dtype=bool)
    upper_sweep_limited = np.array([per_voltage[float(v)]['sweep_boundary_status']['upper_limited'] for v in envelope_values], dtype=bool)
    lower_sweep_limited = np.array([per_voltage[float(v)]['sweep_boundary_status']['lower_limited'] for v in envelope_values], dtype=bool)
    return dict(peak_freq_Hz=peak_freq_Hz, peak_unc_Hz=peak_unc_Hz,
                fit_success=fit_success, near_excluded_band=near_excluded_band,
                unfiltered_peak_freq_Hz=unfiltered_peak_freq_Hz,
                sweep_boundary_limited=sweep_boundary_limited,
                upper_sweep_limited=upper_sweep_limited,
                lower_sweep_limited=lower_sweep_limited)


def _calibration_mask(envelope_values, arrays):
    """标定点筛选：拟合成功、有限、避开扫频边界，并记录逐点排除原因。"""
    peak_freq_Hz = arrays['peak_freq_Hz']
    fit_success = arrays['fit_success']
    upper_sweep_limited = arrays['upper_sweep_limited']
    lower_sweep_limited = arrays['lower_sweep_limited']
    base_fit_mask = (np.abs(envelope_values) >= ABS_FIT_MIN_V) & fit_success & np.isfinite(peak_freq_Hz)
    upper_limited_magnitudes = np.abs(envelope_values[base_fit_mask & upper_sweep_limited])
    first_upper_limited_abs_voltage_V = float(np.min(upper_limited_magnitudes)) if len(upper_limited_magnitudes) else np.nan
    calibration_fit_mask = base_fit_mask & ~lower_sweep_limited
    if np.isfinite(first_upper_limited_abs_voltage_V):
        calibration_fit_mask &= np.abs(envelope_values) < first_upper_limited_abs_voltage_V
    fit_min_included_abs_voltage_V = float(np.min(np.abs(envelope_values[calibration_fit_mask]))) if np.any(calibration_fit_mask) else np.nan
    fit_max_abs_voltage_V = float(np.max(np.abs(envelope_values[calibration_fit_mask]))) if np.any(calibration_fit_mask) else np.nan
    calibration_exclusion_reasons = []
    for idx, voltage in enumerate(envelope_values):
        reasons = []
        if abs(voltage) < ABS_FIT_MIN_V:
            reasons.append(f'''|V_env| < {ABS_FIT_MIN_V:g} V''')
        if not fit_success[idx] or not np.isfinite(peak_freq_Hz[idx]):
            reasons.append('peak fit failed')
        if lower_sweep_limited[idx] and abs(voltage) >= ABS_FIT_MIN_V:
            reasons.append('peak reaches the lower sweep boundary')
        if np.isfinite(first_upper_limited_abs_voltage_V) and abs(voltage) >= first_upper_limited_abs_voltage_V:
            reasons.append(f'''true peak reaches or exceeds the upper sweep boundary from |V_env|={first_upper_limited_abs_voltage_V:g} V''')
        calibration_exclusion_reasons.append('; '.join(reasons) if reasons else None)
    return dict(base_fit_mask=base_fit_mask,
                first_upper_limited_abs_voltage_V=first_upper_limited_abs_voltage_V,
                calibration_fit_mask=calibration_fit_mask,
                fit_min_included_abs_voltage_V=fit_min_included_abs_voltage_V,
                fit_max_abs_voltage_V=fit_max_abs_voltage_V,
                calibration_exclusion_reasons=calibration_exclusion_reasons)


def _calibration_fits(envelope_values, arrays, mask):
    """四条线性标定拟合：有符号全局、正支、负支 |V| 轴与 |V| 主模型。"""
    peak_freq_Hz = arrays['peak_freq_Hz']
    calibration_fit_mask = mask['calibration_fit_mask']
    signed_fit = linear_fit(envelope_values[calibration_fit_mask], peak_freq_Hz[calibration_fit_mask])
    positive_mask = calibration_fit_mask & (envelope_values >= ABS_FIT_MIN_V)
    negative_mask = calibration_fit_mask & (envelope_values <= -ABS_FIT_MIN_V)
    abs_mask = calibration_fit_mask
    positive_fit = linear_fit(envelope_values[positive_mask], peak_freq_Hz[positive_mask])
    negative_abs_fit = linear_fit(np.abs(envelope_values[negative_mask]), peak_freq_Hz[negative_mask])
    absolute_fit = linear_fit(np.abs(envelope_values[abs_mask]), peak_freq_Hz[abs_mask])
    return dict(signed_fit=signed_fit, positive_fit=positive_fit,
                negative_abs_fit=negative_abs_fit, absolute_fit=absolute_fit)


def _pair_rows(envelope_values, arrays, mask):
    """正负包络配对行，供符号对称图与结果文档使用。"""
    peak_freq_Hz = arrays['peak_freq_Hz']
    calibration_fit_mask = mask['calibration_fit_mask']
    pair_rows = []
    for magnitude in sorted(set(np.abs(envelope_values))):
        if magnitude < ABS_FIT_MIN_V:
            continue
        pos = np.where(np.isclose(envelope_values, magnitude))[0]
        neg = np.where(np.isclose(envelope_values, -magnitude))[0]
        if len(pos) and len(neg):
            f_pos = float(peak_freq_Hz[pos[0]])
            f_neg = float(peak_freq_Hz[neg[0]])
            pair_rows.append({'abs_voltage_V': float(magnitude), 'f_positive_Hz': f_pos, 'f_negative_Hz': f_neg, 'positive_minus_negative_Hz': f_pos - f_neg, 'pair_mean_Hz': 0.5 * (f_pos + f_neg), 'included_in_calibration_fit': bool(calibration_fit_mask[pos[0]] and calibration_fit_mask[neg[0]])})
    return pair_rows


def _plot_calibration_curve(envelope_values, arrays, mask, fits, results_dir):
    """标定曲线：可用点、排除点与 |V| 主模型。"""
    peak_freq_Hz = arrays['peak_freq_Hz']
    peak_unc_Hz = arrays['peak_unc_Hz']
    near_excluded_band = arrays['near_excluded_band']
    calibration_fit_mask = mask['calibration_fit_mask']
    fit_min_included_abs_voltage_V = mask['fit_min_included_abs_voltage_V']
    fit_max_abs_voltage_V = mask['fit_max_abs_voltage_V']
    absolute_fit = fits['absolute_fit']
    fig1, ax1 = new_figure(kind='wide')
    ax1.errorbar(envelope_values[calibration_fit_mask], peak_freq_Hz[calibration_fit_mask], yerr=np.where(np.isfinite(peak_unc_Hz[calibration_fit_mask]), peak_unc_Hz[calibration_fit_mask], 0.0), fmt='o', color=COLOR_OPTIMAL, capsize=3, label='Peak center used for calibration')
    excluded_fit_mask = ~calibration_fit_mask
    if np.any(excluded_fit_mask):
        ax1.errorbar(envelope_values[excluded_fit_mask], peak_freq_Hz[excluded_fit_mask], yerr=np.where(np.isfinite(peak_unc_Hz[excluded_fit_mask]), peak_unc_Hz[excluded_fit_mask], 0.0), fmt='x', color=COLOR_GRAY, capsize=3, label='Excluded from calibration fit')
    if np.any(near_excluded_band):
        ax1.scatter(envelope_values[near_excluded_band], peak_freq_Hz[near_excluded_band], facecolors='none', edgecolors=COLOR_ORANGE, label='Near excluded band', zorder=4)
    x_grid = np.linspace(float(envelope_values.min()), float(envelope_values.max()), 500)
    fit_grid_mask = np.abs(x_grid) <= fit_max_abs_voltage_V if np.isfinite(fit_max_abs_voltage_V) else np.zeros_like(x_grid, dtype=bool)
    if absolute_fit['success']:
        ax1.plot(x_grid[fit_grid_mask], absolute_fit['slope_Hz_per_V'] * np.abs(x_grid[fit_grid_mask]) + absolute_fit['intercept_Hz'], '-', color=COLOR_TRAD, label=f'''Absolute-voltage fit (R²={absolute_fit['r_squared']:.3f})''')
        fit_annotation = f'''$f_{{peak}}=K|V_{{env}}|+B$\nK = {absolute_fit['slope_Hz_per_V']:.3f} Hz/V\nB = {absolute_fit['intercept_Hz']:+.3f} Hz\nR² = {absolute_fit['r_squared']:.5f}\nFit: {fit_min_included_abs_voltage_V:g} <= |V| <= {fit_max_abs_voltage_V:g} V'''
        ax1.text(0.98, 0.5, fit_annotation, transform=ax1.transAxes, ha='right', va='center', bbox={'boxstyle': 'round,pad=0.35', 'facecolor': 'white', 'edgecolor': COLOR_TRAD, 'alpha': 0.88})
    ax1.axvline(0.0, color=COLOR_GRAY, linestyle='--')
    format_axis(ax1, xlabel='DirectAW constant envelope voltage (V)', ylabel='Response peak frequency (Hz)')
    style_legend(ax1)
    save_figure_chart(fig1, results_dir / 'direct_aw_dc_calibration_curve.png',
                      title="DirectAW DC calibration: envelope voltage vs peak frequency")


def _plot_absolute_residuals(envelope_values, arrays, mask, fits, results_dir):
    """|V| 主模型残差图；返回残差供 npz 落盘。"""
    peak_freq_Hz = arrays['peak_freq_Hz']
    calibration_fit_mask = mask['calibration_fit_mask']
    excluded_fit_mask = ~calibration_fit_mask
    absolute_fit = fits['absolute_fit']
    fig2, ax2 = new_figure()
    if absolute_fit['success']:
        abs_prediction = absolute_fit['slope_Hz_per_V'] * np.abs(envelope_values) + absolute_fit['intercept_Hz']
        abs_residual = peak_freq_Hz - abs_prediction
        ax2.axhline(0.0, color=COLOR_GRAY, linestyle='--')
        ax2.plot(envelope_values[calibration_fit_mask], abs_residual[calibration_fit_mask], 'o-', color=COLOR_OPTIMAL, label='Used for calibration')
        if np.any(excluded_fit_mask):
            ax2.plot(envelope_values[excluded_fit_mask], abs_residual[excluded_fit_mask], 'x', color=COLOR_GRAY, label='Excluded')
    else:
        abs_residual = np.full_like(peak_freq_Hz, np.nan)
    format_axis(ax2, xlabel='DirectAW constant envelope voltage (V)', ylabel='Absolute-fit residual (Hz)')
    style_legend(ax2)
    residual_path = results_dir / 'direct_aw_dc_calibration_residual.png'
    if not absolute_fit['success']:
        residual_path.with_suffix(".chart.json").unlink(missing_ok=True)
    # 拟合失败时残差图没有可导出的数据轴，只保存 PNG/PDF 并删除过期 chart。
    save_figure_chart(fig2, residual_path, title="Absolute-fit residual",
                      interactive=bool(absolute_fit['success']))
    return abs_residual


def _plot_examples(envelope_values, per_voltage, results_dir):
    """代表包络电压的频响示例网格。"""
    available_examples = []
    for target in EXAMPLE_VOLTAGES_V:
        idx = int(np.argmin(np.abs(envelope_values - target)))
        value = float(envelope_values[idx])
        if value not in available_examples:
            available_examples.append(value)
    fig3, axes3 = new_figure(figsize=(PAPER_WIDE[0], 1.8 * len(available_examples)), nrows=len(available_examples), ncols=1, sharex=True)
    axes3 = np.atleast_1d(axes3)
    for ax, voltage in zip(axes3, available_examples):
        result = per_voltage[voltage]
        ax.plot(result['z_freq_Hz'], result['primary_response_V'], 'o', color=COLOR_OPTIMAL, label=result['primary_method'])
        keep = frequency_keep_mask(result['z_freq_Hz'], FIXED_SPUR_BANDS_HZ)
        if np.any(~keep):
            ax.plot(result['z_freq_Hz'][~keep], result['primary_response_V'][~keep], 'x', color=COLOR_GRAY, label='Excluded fixed spur')
        for lower_Hz, upper_Hz in FIXED_SPUR_BANDS_HZ:
            ax.axvspan(lower_Hz, upper_Hz, color=COLOR_TRAD, alpha=0.08)
        fit = result['primary_fit']
        if fit['success']:
            ax.plot(fit['fit_freq_Hz'], fit['fit_response_V'], '-', color=COLOR_TRAD, label=fit.get('model', 'Selected fit').replace('_', ' ').title())
        ax.axvline(fit['center_Hz'], color=COLOR_TRAD, linestyle='--')
        format_axis(ax, ylabel='Response (V)')
        ax.set_title(f'''Envelope = {voltage:+.2f} V, center = {fit['center_Hz']:.1f} Hz''')
        style_legend(ax)
    format_axis(axes3[-1], xlabel='Z RF frequency (Hz)')
    # 每个包络电压一个面板的示例网格，超出交互模板两个面板上限，只保存静态图。
    save_figure_chart(fig3, results_dir / 'direct_aw_frequency_response_examples.png',
                      title="DirectAW frequency responses at representative envelopes", interactive=False)


def _plot_sign_symmetry(pair_rows, results_dir):
    """正负包络峰位与对称性残差。"""
    fig4, (ax4a, ax4b) = new_figure(figsize=(PAPER_WIDE[0], 2.0 * PAPER_WIDE[1]), nrows=2, ncols=1, sharex=True)
    if pair_rows:
        pair_abs_v = np.array([row['abs_voltage_V'] for row in pair_rows])
        pair_pos = np.array([row['f_positive_Hz'] for row in pair_rows])
        pair_neg = np.array([row['f_negative_Hz'] for row in pair_rows])
        pair_delta = pair_pos - pair_neg
        ax4a.plot(pair_abs_v, pair_pos, 'o-', color=COLOR_OPTIMAL, label='Positive envelope')
        ax4a.plot(pair_abs_v, pair_neg, 's--', color=COLOR_TRAD, label='Negative envelope')
        ax4b.axhline(0.0, color=COLOR_GRAY, linestyle='--')
        ax4b.plot(pair_abs_v, pair_delta, 'o-', color=COLOR_PURPLE)
    format_axis(ax4a, ylabel='Peak frequency (Hz)')
    ax4a.set_title('DirectAW sign symmetry')
    if pair_rows:
        style_legend(ax4a)
    format_axis(ax4b, xlabel='Absolute envelope voltage (V)', ylabel='f(+V) - f(-V) (Hz)')
    symmetry_path = results_dir / 'direct_aw_sign_symmetry.png'
    if not pair_rows:
        symmetry_path.with_suffix(".chart.json").unlink(missing_ok=True)
    # 没有正负配对点时两个面板都没有数据，只保存静态图。
    save_figure_chart(fig4, symmetry_path, title="DirectAW sign symmetry",
                      interactive=bool(pair_rows))


def _fit_summary_for_voltage(voltage, result, envelope_values, sweep_boundary_limited,
                            upper_sweep_limited, lower_sweep_limited,
                            calibration_fit_mask, calibration_exclusion_reasons):
    """单包络电压的逐点摘要（字段顺序与原文档一致）。"""
    fit = result['primary_fit']
    idx = int(np.where(np.isclose(envelope_values, voltage))[0][0])
    return {'envelope_voltage_V': float(voltage), 'primary_method': result['primary_method'], 'center_Hz': float(fit['center_Hz']), 'center_unc_Hz': float(fit['center_unc_Hz']) if np.isfinite(fit['center_unc_Hz']) else None, 'fwhm_Hz': float(fit['fwhm_Hz']) if np.isfinite(fit['fwhm_Hz']) else None, 'max_bin_Hz': float(fit['max_bin_Hz']), 'unfiltered_max_bin_Hz': float(result['unfiltered_primary_max']['frequency_Hz']), 'unfiltered_max_response_V': float(result['unfiltered_primary_max']['response_V']), 'excluded_spur_was_raw_max': bool(result['excluded_spur_was_raw_max']), 'near_excluded_band': bool(result['near_excluded_band']), 'sweep_boundary_limited': bool(sweep_boundary_limited[idx]), 'upper_sweep_boundary_limited': bool(upper_sweep_limited[idx]), 'lower_sweep_boundary_limited': bool(lower_sweep_limited[idx]), 'included_in_calibration_fit': bool(calibration_fit_mask[idx]), 'calibration_exclusion_reason': calibration_exclusion_reasons[idx], 'excluded_frequency_points_Hz': fit['excluded_frequency_points_Hz'], 'fit_success': bool(fit['success']), 'fit_model': fit.get('model', 'max_bin'), 'fit_message': fit['message'], **{key: fit[key] for key in ('gamma_Hz', 'width_definition', 'amplitude_hwhm_Hz', 'amplitude_fwhm_Hz', 'model_formula') if key in fit}}


def _analysis_header(data_dir, config, envelope_values, mask):
    """analysis 文档的前段：实验标识、杂散过滤与标定点筛选。"""
    calibration_fit_mask = mask['calibration_fit_mask']
    calibration_exclusion_reasons = mask['calibration_exclusion_reasons']
    first_upper_limited_abs_voltage_V = mask['first_upper_limited_abs_voltage_V']
    fit_min_included_abs_voltage_V = mask['fit_min_included_abs_voltage_V']
    fit_max_abs_voltage_V = mask['fit_max_abs_voltage_V']
    return {'experiment_type': EXPERIMENT_TYPE, 'data_dir': data_dir, 'primary_response_method': 'hardware Demod3 with fixed-spur masking; offline lock-in fallback', 'fixed_spur_filter': {'excluded_bands_Hz': [list(band) for band in FIXED_SPUR_BANDS_HZ], 'proximity_margin_Hz': SPUR_PROXIMITY_MARGIN_HZ, 'reason': '0713 数据确认 20 kHz 分量在不同 Z 驱动频率下持续存在，属于固定相干杂散，不作为标定峰。'}, 'calibration_point_filter': {'method': 'exclude failed/lower-boundary fits; after the first |V_env| whose peak reaches the upper sweep edge, exclude that magnitude and all larger magnitudes', 'sweep_edge_margin_steps': SWEEP_EDGE_MARGIN_STEPS, 'minimum_abs_voltage_threshold_V': ABS_FIT_MIN_V, 'first_upper_limited_abs_voltage_V': first_upper_limited_abs_voltage_V if np.isfinite(first_upper_limited_abs_voltage_V) else None, 'fit_abs_voltage_range_V': [fit_min_included_abs_voltage_V, fit_max_abs_voltage_V] if np.isfinite(fit_min_included_abs_voltage_V) and np.isfinite(fit_max_abs_voltage_V) else None, 'included_voltage_points_V': [float(value) for value in envelope_values[calibration_fit_mask]], 'excluded_voltage_points': [{'envelope_voltage_V': float(envelope_values[idx]), 'reason': calibration_exclusion_reasons[idx]} for idx in np.where(~calibration_fit_mask)[0]]}, 'n_voltage_points': int(len(envelope_values)), 'voltage_range_V': [float(envelope_values.min()), float(envelope_values.max())], 'fixed_aw_output': config.get('xy_direct_aw_scan', {}), 
    }


def _analysis_models(mask, fits, pair_rows):
    """analysis 文档的后段：四条标定模型、正负对称行与解释。"""
    signed_fit = fits['signed_fit']
    positive_fit = fits['positive_fit']
    negative_abs_fit = fits['negative_abs_fit']
    absolute_fit = fits['absolute_fit']
    fit_min_included_abs_voltage_V = mask['fit_min_included_abs_voltage_V']
    fit_max_abs_voltage_V = mask['fit_max_abs_voltage_V']
    return {'calibration_models': {'signed_global': {'formula': 'f_peak_Hz = K_signed * V_env + B_signed', **clean_fit(signed_fit)}, 'positive_branch': {'formula': 'f_peak_Hz = K_pos * V_env + B_pos, valid positive sweep range', **clean_fit(positive_fit)}, 'negative_branch_abs_axis': {'formula': 'f_peak_Hz = K_neg_abs * abs(V_env) + B_neg, valid negative sweep range', **clean_fit(negative_abs_fit)}, 'absolute_voltage_primary': {'formula': 'f_peak_Hz = K_abs * abs(V_env) + B_abs', 'fit_min_abs_voltage_V': ABS_FIT_MIN_V, 'fit_actual_min_abs_voltage_V': fit_min_included_abs_voltage_V if np.isfinite(fit_min_included_abs_voltage_V) else None, 'fit_max_abs_voltage_V': fit_max_abs_voltage_V if np.isfinite(fit_max_abs_voltage_V) else None, **clean_fit(absolute_fit)}}, 'sign_symmetry': pair_rows, 'interpretation_note': '负包络只将正交旋转场整体翻转 180 度；若物理链路线性且无偏置，峰位通常更接近 |V_env| 的函数。主标定已屏蔽固定 20 kHz 杂散；靠近屏蔽带的点仍标记为低可信度。触及扫频上边界的 |V_env| 及更高电压点不参与标定拟合，避免将边界或次峰误认为真实峰。'
    }


def _analysis_document(data_dir, config, envelope_values, per_voltage, arrays, mask, fits, pair_rows):
    """按原键顺序拼出 analysis.yaml/json 内容。"""
    sweep_boundary_limited = arrays['sweep_boundary_limited']
    upper_sweep_limited = arrays['upper_sweep_limited']
    lower_sweep_limited = arrays['lower_sweep_limited']
    calibration_fit_mask = mask['calibration_fit_mask']
    calibration_exclusion_reasons = mask['calibration_exclusion_reasons']
    return {
        **_analysis_header(data_dir, config, envelope_values, mask),
        'per_voltage': [_fit_summary_for_voltage(float(voltage), per_voltage[float(voltage)], envelope_values,
                                                             sweep_boundary_limited, upper_sweep_limited,
                                                             lower_sweep_limited, calibration_fit_mask,
                                                             calibration_exclusion_reasons) for voltage in envelope_values], 
        **_analysis_models(mask, fits, pair_rows),
    }


def _write_analysis(results_dir, analysis, envelope_values, arrays, mask, fits, abs_residual):
    """按原顺序写 analysis.yaml、analysis.json 与结果 npz。"""
    peak_freq_Hz = arrays['peak_freq_Hz']
    peak_unc_Hz = arrays['peak_unc_Hz']
    fit_success = arrays['fit_success']
    near_excluded_band = arrays['near_excluded_band']
    sweep_boundary_limited = arrays['sweep_boundary_limited']
    unfiltered_peak_freq_Hz = arrays['unfiltered_peak_freq_Hz']
    calibration_fit_mask = mask['calibration_fit_mask']
    first_upper_limited_abs_voltage_V = mask['first_upper_limited_abs_voltage_V']
    absolute_fit = fits['absolute_fit']
    positive_fit = fits['positive_fit']
    negative_abs_fit = fits['negative_abs_fit']
    with open(results_dir / 'analysis.yaml', 'w', encoding='utf-8') as f:
        yaml.safe_dump(analysis, f, allow_unicode=True, sort_keys=False)
    with open(results_dir / 'analysis.json', 'w', encoding='utf-8') as f:
        json.dump(analysis, f, indent=2, ensure_ascii=False)
    np.savez(results_dir / 'direct_aw_dc_calibration_results.npz', envelope_voltage_V=envelope_values, peak_frequency_Hz=peak_freq_Hz, peak_frequency_unc_Hz=peak_unc_Hz, peak_fit_success=fit_success, peak_near_excluded_band=near_excluded_band, peak_sweep_boundary_limited=sweep_boundary_limited, peak_included_in_calibration_fit=calibration_fit_mask, unfiltered_peak_frequency_Hz=unfiltered_peak_freq_Hz, fixed_spur_bands_Hz=np.asarray(FIXED_SPUR_BANDS_HZ, dtype=float), first_upper_limited_abs_voltage_V=first_upper_limited_abs_voltage_V, absolute_fit_residual_Hz=abs_residual, K_abs_Hz_per_V=absolute_fit['slope_Hz_per_V'] if absolute_fit['success'] else np.nan, B_abs_Hz=absolute_fit['intercept_Hz'] if absolute_fit['success'] else np.nan, R2_abs=absolute_fit['r_squared'] if absolute_fit['success'] else np.nan, K_positive_Hz_per_V=positive_fit['slope_Hz_per_V'] if positive_fit['success'] else np.nan, B_positive_Hz=positive_fit['intercept_Hz'] if positive_fit['success'] else np.nan, K_negative_abs_Hz_per_V=negative_abs_fit['slope_Hz_per_V'] if negative_abs_fit['success'] else np.nan, B_negative_Hz=negative_abs_fit['intercept_Hz'] if negative_abs_fit['success'] else np.nan)


def _report(absolute_fit, positive_fit, negative_abs_fit, results_dir):
    """控制台摘要，措辞与原实现一致。"""
    print('\nDirectAW DC 标定结果')
    print('=' * 60)
    if absolute_fit['success']:
        print(f'''PRIMARY |V| model: f_peak = {absolute_fit['slope_Hz_per_V']:+.3f} * |V| + {absolute_fit['intercept_Hz']:+.3f} Hz''')
        print(f'''R^2={absolute_fit['r_squared']:.5f}, RMSE={absolute_fit['rmse_Hz']:.2f} Hz''')
    if positive_fit['success']:
        print(f'''Positive branch: K={positive_fit['slope_Hz_per_V']:+.3f} Hz/V, B={positive_fit['intercept_Hz']:+.3f} Hz, R^2={positive_fit['r_squared']:.5f}''')
    if negative_abs_fit['success']:
        print(f'''Negative branch on |V|: K={negative_abs_fit['slope_Hz_per_V']:+.3f} Hz/V, B={negative_abs_fit['intercept_Hz']:+.3f} Hz, R^2={negative_abs_fit['r_squared']:.5f}''')
    print(f'''结果已保存到: {results_dir}''')


def evaluate(run_dir):
    matplotlib.use(os.environ.get("MPLBACKEND", "Agg"))
    DATA_DIR = Path(run_dir).resolve()
    if DATA_DIR is None or not DATA_DIR.exists():
        raise FileNotFoundError(f'''未找到 DirectAW DC 标定数据目录: {DATA_DIR}''')
    raw_dir = DATA_DIR / 'raw'
    results_dir = DATA_DIR / 'results'
    results_dir.mkdir(parents=True, exist_ok=True)
    with open(DATA_DIR / 'experiment_config.yaml', encoding='utf-8') as f:
        config = yaml.safe_load(f)
    global_index = _load_index(raw_dir)
    print(f'''数据目录: {DATA_DIR}''')
    print(f'''索引记录: {len(global_index)}''')
    envelope_values, per_voltage = _scan_per_voltage(raw_dir, global_index)
    arrays = _collect_arrays(envelope_values, per_voltage)
    mask = _calibration_mask(envelope_values, arrays)
    fits = _calibration_fits(envelope_values, arrays, mask)
    pair_rows = _pair_rows(envelope_values, arrays, mask)

    set_plot_style('paper')
    _plot_calibration_curve(envelope_values, arrays, mask, fits, results_dir)
    abs_residual = _plot_absolute_residuals(envelope_values, arrays, mask, fits, results_dir)
    _plot_examples(envelope_values, per_voltage, results_dir)
    _plot_sign_symmetry(pair_rows, results_dir)

    analysis = _analysis_document(str(DATA_DIR), config, envelope_values, per_voltage,
                                  arrays, mask, fits, pair_rows)
    _write_analysis(results_dir, analysis, envelope_values, arrays, mask, fits, abs_residual)
    _report(fits['absolute_fit'], fits['positive_fit'], fits['negative_abs_fit'], results_dir)
    return dict(analysis, artifacts=[str(p) for p in sorted(results_dir.iterdir()) if p.is_file()])
