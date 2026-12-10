"""完整灵敏度分析与零基点方法全图。"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import numpy as np

from ...plotting import (
    COLOR_GRAY,
    COLOR_GREEN,
    COLOR_OPTIMAL,
    COLOR_ORANGE,
    COLOR_PURPLE,
    COLOR_TRAD,
    PAPER_STANDARD,
    format_axis,
    new_figure,
    save_figure_chart,
    set_plot_style,
    style_legend,
)
from .analysis_core import absolute_dispersive_response
from .models import MxYRFParams


def _plot_full_analysis(
    *,
    results_dir: Path,
    params: MxYRFParams,
    amplitude_vpp: np.ndarray,
    r_mean_v: np.ndarray,
    fit_mask: np.ndarray,
    bad_point_mask: np.ndarray,
    response_fit: Any,
    primary_slope: float,
    frequency_hz: np.ndarray,
    sensitivity: dict[str, Any],
    hwhm_hz: float | None,
    filename: str = "full_analysis.png",
    title: str | None = None,
    slope_method_label: str | None = None,
    local_slope_fit: dict[str, Any] | None = None,
) -> str | None:
    """按静磁场完整分析图版式绘制磁场灵敏度。"""
    if "corrected_ft_per_sqrt_hz" not in sensitivity:
        return None

    set_plot_style("paper")
    dense_amplitude = np.linspace(
        float(amplitude_vpp.min()),
        float(amplitude_vpp.max()),
        1000,
    )
    calibration = params.y_rf_nt_per_vpp
    field_nt = amplitude_vpp * calibration
    dense_field_nt = dense_amplitude * calibration
    slope_v_per_ft = primary_slope / (calibration * 1e6)

    fig, (ax1, ax2) = new_figure(
        (PAPER_STANDARD[0], PAPER_STANDARD[1] * 2.25),
        2,
        1,
        height_ratios=[1.0, 1.0],
    )
    ax1.plot(
        field_nt[fit_mask],
        r_mean_v[fit_mask],
        "o",
        color=COLOR_OPTIMAL,
        label="Data",
    )
    if np.any(bad_point_mask):
        ax1.plot(
            field_nt[bad_point_mask],
            r_mean_v[bad_point_mask],
            "x",
            color=COLOR_TRAD,
            label="Excluded",
        )
    ax1.plot(
        dense_field_nt,
        absolute_dispersive_response(
            dense_amplitude,
            *response_fit.parameters,
        ),
        "--",
        color=COLOR_TRAD,
        label=f"Fit ($R^2$={response_fit.r_squared:.3f})",
    )
    if local_slope_fit is not None and local_slope_fit["success"]:
        local_mask = np.asarray(local_slope_fit["mask"], dtype=bool)
        fit_amplitude = amplitude_vpp[fit_mask]
        local_amplitude = fit_amplitude[local_mask]
        local_order = np.argsort(local_amplitude)
        local_amplitude = local_amplitude[local_order]
        local_response = (
            local_slope_fit["slope"]
            * np.abs(local_amplitude - response_fit.center)
            + local_slope_fit["intercept"]
        )
        ax1.plot(
            local_amplitude * calibration,
            local_response,
            "-.",
            color=COLOR_PURPLE,
            marker="o",
            markerfacecolor="none",
            label=(
                "Local data "
                f"($R^2$={local_slope_fit['r_squared']:.3f})"
            ),
        )
    ax1.axvline(
        response_fit.center * calibration,
        color=COLOR_GRAY,
        ls=":",
        alpha=0.5,
    )
    format_axis(
        ax1,
        xlabel="Signed Y RF field amplitude (nT)",
        ylabel="Demod R (V)",
    )
    ax1.text(
        0.03,
        0.08,
        (
            f"{slope_method_label}: {slope_v_per_ft:.2e} V/fT"
            if slope_method_label
            else f"Slope = {slope_v_per_ft:.2e} V/fT"
        ),
        transform=ax1.transAxes,
    )
    if title:
        ax1.set_title(title)
    style_legend(ax1, loc="upper right", fontsize=7.5)

    positive = frequency_hz > 0
    corrected_ft = sensitivity["corrected_ft_per_sqrt_hz"]
    raw_ft = sensitivity["raw_ft_per_sqrt_hz"]
    flat_mask = np.asarray(sensitivity["flat_mask"], dtype=bool) & positive
    ax2.plot(
        frequency_hz[positive],
        corrected_ft[positive],
        color=COLOR_OPTIMAL,
        label="Corrected",
    )
    if np.any(flat_mask):
        flat_min_hz = float(frequency_hz[flat_mask].min())
        flat_max_hz = float(frequency_hz[flat_mask].max())
        flat_median_ft = float(
            sensitivity["flat_median_ft_per_sqrt_hz"]
        )
        ax2.plot(
            frequency_hz[flat_mask],
            corrected_ft[flat_mask],
            color=COLOR_GREEN,
            label=f"Flat: {flat_min_hz:.0f}-{flat_max_hz:.0f} Hz",
        )
        ax2.axvline(flat_max_hz, color=COLOR_GRAY, ls=":", alpha=0.5)
        if np.isfinite(flat_median_ft) and flat_median_ft > 0:
            ax2.axhline(
                flat_median_ft,
                color=COLOR_PURPLE,
                ls="--",
                label=(
                    f"Sensitivity (flat median): {flat_median_ft:.1f} "
                    "fT/√Hz"
                ),
            )
    ax2.plot(
        frequency_hz[positive],
        raw_ft[positive],
        color=COLOR_GRAY,
        lw=0.7,
        alpha=0.45,
        label="Raw",
    )
    if hwhm_hz is not None:
        ax2.axvline(
            hwhm_hz,
            color=COLOR_ORANGE,
            ls=":",
            alpha=0.5,
            label=f"Gamma (3 dB half-width): {hwhm_hz:.0f} Hz",
        )
    format_axis(
        ax2,
        xlabel="Frequency (Hz)",
        ylabel="Sensitivity (fT/√Hz)",
    )
    ax2.set_xlim(0.5, max((hwhm_hz or 0.0) * 2, 1000.0))
    ax2.set_yscale("log")
    ax2.grid(True, which="both")
    style_legend(
        ax2,
        loc="upper right",
        fontsize=6.5,
        ncol=2,
        columnspacing=0.8,
        handlelength=2.2,
        labelspacing=0.25,
    )

    save_figure_chart(
        fig,
        results_dir / filename,
        title=title or "Field sensitivity: amplitude response and noise spectrum",
    )
    return filename


def _plot_full_analyses(results_dir, params, evaluation):
    """图：完整灵敏度分析与零基点方法全图，返回两个文件名。"""
    amplitude_vpp = evaluation["amplitude_vpp"]
    r_mean_v = evaluation["r_mean_v"]
    fit_mask = evaluation["fit_mask"]
    bad_point_mask = evaluation["bad_point_mask"]
    response_fit = evaluation["response_fit"]
    primary_slope = evaluation["primary_slope"]
    frequency_hz = evaluation["frequency_hz"]
    sensitivity = evaluation["sensitivity"]
    hwhm_hz = evaluation["hwhm_hz"]
    zero_point_linear = evaluation["zero_point_linear"]
    zero_point_slope = evaluation["zero_point_slope"]
    zero_point_sensitivity = evaluation["zero_point_sensitivity"]
    full_analysis_file = _plot_full_analysis(
        results_dir=results_dir,
        params=params,
        amplitude_vpp=amplitude_vpp,
        r_mean_v=r_mean_v,
        fit_mask=fit_mask,
        bad_point_mask=bad_point_mask,
        response_fit=response_fit,
        primary_slope=primary_slope,
        frequency_hz=frequency_hz,
        sensitivity=sensitivity,
        hwhm_hz=hwhm_hz,
    )
    zero_point_full_analysis_file = None
    if zero_point_sensitivity is not None:
        zero_point_full_analysis_file = _plot_full_analysis(
            results_dir=results_dir,
            params=params,
            amplitude_vpp=amplitude_vpp,
            r_mean_v=r_mean_v,
            fit_mask=fit_mask,
            bad_point_mask=bad_point_mask,
            response_fit=response_fit,
            primary_slope=zero_point_slope,
            frequency_hz=frequency_hz,
            sensitivity=zero_point_sensitivity,
            hwhm_hz=hwhm_hz,
            filename="full_analysis_zero_point.png",
            title="Zero-point measured-data slope method",
            slope_method_label="Zero-point slope",
            local_slope_fit=zero_point_linear,
        )
    return full_analysis_file, zero_point_full_analysis_file
