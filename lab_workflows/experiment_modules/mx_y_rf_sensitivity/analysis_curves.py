"""色散/洛伦兹响应模型、拟合结果与质量门槛。"""

from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Any

import numpy as np
from scipy.optimize import curve_fit


def dispersive_response(x: np.ndarray, amplitude: float, gamma: float, center: float, offset: float) -> np.ndarray:
    return amplitude * (x - center) / ((x - center) ** 2 + gamma**2) + offset


def absolute_dispersive_response(
    x: np.ndarray,
    amplitude: float,
    gamma: float,
    center: float,
    offset: float,
) -> np.ndarray:
    """返回带基线色散线形的绝对值。"""
    return np.abs(
        dispersive_response(x, amplitude, gamma, center, offset)
    )


def lorentzian_response(x: np.ndarray, amplitude: float, gamma: float, center: float, offset: float) -> np.ndarray:
    """平方根洛伦兹幅度；gamma 为功率 HWHM／幅度 −3 dB 半宽。"""
    return offset + amplitude * abs(gamma) / np.hypot(x - center, gamma)


@dataclass(slots=True)
class FitResult:
    method: str
    success: bool
    parameters: tuple[float, float, float, float]
    uncertainties: tuple[float, float, float, float]
    r_squared: float
    rmse: float
    relative_gamma_uncertainty: float
    rejection_reasons: tuple[str, ...]

    def to_dict(self) -> dict[str, Any]:
        result = asdict(self)
        if self.method == "lorentzian":
            # method 保留历史接口；新模型和宽度定义显式记录，旧文件不会因此改写。
            result.update(
                model_type="sqrt_lorentzian_amplitude",
                model="C + A*gamma/sqrt((f-f0)^2+gamma^2)",
                gamma_definition="power_hwhm_and_amplitude_3db_half_width",
                amplitude_hwhm_hz=float(np.sqrt(3.0) * abs(self.gamma)),
                amplitude_fwhm_hz=float(2.0 * np.sqrt(3.0) * abs(self.gamma)),
            )
        return result

    @property
    def amplitude(self) -> float:
        return self.parameters[0]

    @property
    def gamma(self) -> float:
        return self.parameters[1]

    @property
    def center(self) -> float:
        return self.parameters[2]

    @property
    def offset(self) -> float:
        return self.parameters[3]


def _quality(
    x: np.ndarray,
    y: np.ndarray,
    predicted: np.ndarray,
    parameters: np.ndarray,
    covariance: np.ndarray,
    *,
    r_squared_min: float | None,
    relative_gamma_uncertainty_max: float | None,
    require_center_inside: bool,
    minimum_gamma: float,
) -> tuple[float, float, tuple[float, ...], float, tuple[str, ...]]:
    residual = y - predicted
    ss_res = float(np.sum(residual**2))
    ss_tot = float(np.sum((y - np.mean(y)) ** 2))
    r_squared = 1.0 - ss_res / ss_tot if ss_tot > 1e-30 else 0.0
    rmse = float(np.sqrt(ss_res / len(y)))
    uncertainty = np.full(4, np.nan, dtype=float)
    if covariance.shape == (4, 4) and np.all(np.isfinite(covariance)):
        uncertainty = np.sqrt(np.maximum(np.diag(covariance), 0.0))
    gamma = abs(float(parameters[1]))
    relative = float(uncertainty[1] / gamma) if gamma > 0 and np.isfinite(uncertainty[1]) else float("nan")
    reasons: list[str] = []
    if r_squared_min is not None and r_squared < r_squared_min:
        reasons.append(f"R^2={r_squared:.4f} < {r_squared_min:.4f}")
    if gamma <= minimum_gamma:
        reasons.append(f"gamma={gamma:.6g} <= {minimum_gamma:.6g}")
    if (
        relative_gamma_uncertainty_max is not None
        and np.isfinite(relative)
        and relative > relative_gamma_uncertainty_max
    ):
        reasons.append(
            f"gamma 相对不确定度={relative:.2%} > {relative_gamma_uncertainty_max:.2%}"
        )
    if require_center_inside and not float(np.min(x)) < float(parameters[2]) < float(np.max(x)):
        reasons.append("拟合中心不在扫描范围内")
    return r_squared, rmse, tuple(float(item) for item in uncertainty), relative, tuple(reasons)


def fit_absolute_dispersive_response(
    x: np.ndarray,
    y: np.ndarray,
    *,
    r_squared_min: float = 0.85,
    relative_gamma_uncertainty_max: float | None = 0.5,
    initial_center: float | None = None,
) -> FitResult:
    """拟合 R=|A(V-V0)/((V-V0)^2+gamma^2)+C|。"""
    x = np.asarray(x, dtype=float)
    y = np.asarray(y, dtype=float)
    valid = np.isfinite(x) & np.isfinite(y)
    x, y = x[valid], y[valid]
    if x.size < 5:
        return FitResult(
            "absolute_dispersive_r",
            False,
            (0.0, 0.0, 0.0, 0.0),
            (np.nan,) * 4,
            0.0,
            np.nan,
            np.nan,
            ("有效点不足 5",),
        )
    span = float(np.ptp(x))
    step = float(np.median(np.diff(np.sort(x))))
    # 可由实验变体指定物理中心初值；未指定时保留 Mx Y 的历史初始化方式。
    center0 = (
        float(initial_center)
        if initial_center is not None and np.isfinite(initial_center)
        else float(x[np.argmin(y)])
    )
    gamma0 = max(
        abs(float(x[np.argmax(y)]) - center0),
        span / 4.0,
        step,
    )
    amplitude0 = max(float(np.max(y)), np.finfo(float).eps) * 2.0 * gamma0
    offset0 = 0.0
    p0 = (amplitude0, gamma0, center0, offset0)
    lower = (
        0.0,
        max(step * 0.05, np.finfo(float).eps),
        float(np.min(x)),
        -np.inf,
    )
    upper = (
        np.inf,
        span,
        float(np.max(x)),
        np.inf,
    )
    try:
        popt, pcov = curve_fit(
            absolute_dispersive_response,
            x,
            y,
            p0=p0,
            bounds=(lower, upper),
            maxfev=50000,
        )
        predicted = absolute_dispersive_response(x, *popt)
        quality = _quality(
            x,
            y,
            predicted,
            popt,
            pcov,
            r_squared_min=r_squared_min,
            relative_gamma_uncertainty_max=(
                relative_gamma_uncertainty_max
            ),
            require_center_inside=True,
            minimum_gamma=step,
        )
        return FitResult(
            "absolute_dispersive_r",
            not quality[-1],
            tuple(map(float, popt)),
            quality[2],
            quality[0],
            quality[1],
            quality[3],
            quality[4],
        )
    except Exception as exc:
        return FitResult(
            "absolute_dispersive_r",
            False,
            (0.0, 0.0, 0.0, 0.0),
            (np.nan,) * 4,
            0.0,
            np.nan,
            np.nan,
            (f"拟合异常: {exc}",),
        )


def fit_lorentzian_response(
    frequency_hz: np.ndarray,
    response_v: np.ndarray,
    *,
    r_squared_min: float | None = 0.85,
    relative_gamma_uncertainty_max: float | None = 0.5,
) -> FitResult:
    x = np.asarray(frequency_hz, dtype=float)
    y = np.asarray(response_v, dtype=float)
    valid = np.isfinite(x) & np.isfinite(y)
    x, y = x[valid], y[valid]
    if x.size < 5:
        return FitResult("lorentzian", False, (0.0, 0.0, 0.0, 0.0), (np.nan,) * 4, 0.0, np.nan, np.nan, ("有效点不足 5",))
    span = float(np.ptp(x))
    step = float(np.median(np.diff(np.sort(x))))
    edge_count = max(1, x.size // 10)
    baseline = float(np.median(np.r_[y[:edge_count], y[-edge_count:]]))
    peak_idx = int(np.argmax(np.abs(y - baseline)))
    p0 = (float(y[peak_idx] - baseline), max(span / 10.0, step), float(x[peak_idx]), baseline)
    lower = (-np.inf, max(step * 0.05, np.finfo(float).eps), float(np.min(x)), -np.inf)
    upper = (np.inf, span, float(np.max(x)), np.inf)
    try:
        popt, pcov = curve_fit(lorentzian_response, x, y, p0=p0, bounds=(lower, upper), maxfev=30000)
        predicted = lorentzian_response(x, *popt)
        quality = _quality(
            x, y, predicted, popt, pcov,
            r_squared_min=r_squared_min,
            relative_gamma_uncertainty_max=relative_gamma_uncertainty_max,
            require_center_inside=True,
            minimum_gamma=step,
        )
        if popt[1] >= span / 2.0:
            quality = (*quality[:-1], (*quality[-1], "HWHM 不小于扫描跨度的一半"))
        return FitResult("lorentzian", not quality[-1], tuple(map(float, popt)), quality[2], quality[0], quality[1], quality[3], quality[4])
    except Exception as exc:
        return FitResult("lorentzian", False, (0.0, 0.0, 0.0, 0.0), (np.nan,) * 4, 0.0, np.nan, np.nan, (f"拟合异常: {exc}",))
