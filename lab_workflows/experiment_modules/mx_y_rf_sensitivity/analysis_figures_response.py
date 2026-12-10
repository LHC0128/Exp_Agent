"""幅度响应、频率线宽与噪声 PSD 图。"""

from __future__ import annotations

from pathlib import Path

import numpy as np

from ...plotting import (
    COLOR_GREEN,
    COLOR_OPTIMAL,
    COLOR_PURPLE,
    COLOR_TRAD,
    format_axis,
    new_figure,
    save_figure_chart,
    set_plot_style,
    style_legend,
)
from .analysis_core import absolute_dispersive_response, lorentzian_response


def _plot_measured_amplitude_response(
    *,
    results_dir: Path,
    amplitude_vpp: np.ndarray,
    r_mean_v: np.ndarray,
    r_std_v: np.ndarray,
    bad_point_mask: np.ndarray,
    filename: str = "amplitude_response.png",
) -> str:
    """拟合失败时仅绘制幅度扫描的实际测量数据。"""
    amplitude = np.asarray(amplitude_vpp, dtype=float).reshape(-1)
    response = np.asarray(r_mean_v, dtype=float).reshape(-1)
    response_std = np.asarray(r_std_v, dtype=float).reshape(-1)
    excluded = np.asarray(bad_point_mask, dtype=bool).reshape(-1)
    if not (
        amplitude.shape
        == response.shape
        == response_std.shape
        == excluded.shape
    ):
        raise ValueError("幅度扫描绘图数组长度不一致")

    finite = np.isfinite(amplitude) & np.isfinite(response)
    set_plot_style("paper")
    fig, ax = new_figure()
    if np.any(finite):
        order = np.argsort(amplitude[finite])
        x_values = amplitude[finite][order]
        y_values = response[finite][order]
        yerr_values = response_std[finite][order]
        use_errorbars = np.all(
            np.isfinite(yerr_values) & (yerr_values >= 0.0)
        )
        if use_errorbars:
            ax.errorbar(
                x_values,
                y_values,
                yerr=yerr_values,
                fmt="o-",
                color=COLOR_OPTIMAL,
                markersize=3.5,
                linewidth=0.9,
                capsize=2.0,
                label="Measured R",
            )
        else:
            ax.plot(
                x_values,
                y_values,
                "o-",
                color=COLOR_OPTIMAL,
                markersize=3.5,
                linewidth=0.9,
                label="Measured R",
            )

        excluded_finite = finite & excluded
        if np.any(excluded_finite):
            excluded_order = np.argsort(amplitude[excluded_finite])
            ax.plot(
                amplitude[excluded_finite][excluded_order],
                response[excluded_finite][excluded_order],
                "x",
                color=COLOR_TRAD,
                markersize=6,
                mew=1.2,
                label="Excluded from fit",
            )
    else:
        ax.text(
            0.5,
            0.5,
            "No finite measured points",
            ha="center",
            va="center",
            transform=ax.transAxes,
        )
    format_axis(
        ax,
        xlabel="Signed Y RF amplitude (Vpp)",
        ylabel="Demod R (V)",
    )
    ax.set_title("Measured dispersive response (fit failed)")
    if np.any(finite):
        style_legend(ax)
    # 没有有限实测点时图中只有说明文字，没有可导出的数据轴；只存 PNG/PDF 让历史页回退静态图。
    save_figure_chart(fig, results_dir / filename, title="Measured dispersive response",
                      interactive=bool(np.any(finite)))
    return filename


def _plot_amplitude_response(results_dir, evaluation):
    """图：Demod R 随带符号 Y RF 幅值的色散响应与中心线性拟合。"""
    amplitude_vpp = evaluation["amplitude_vpp"]
    r_mean_v = evaluation["r_mean_v"]
    fit_mask = evaluation["fit_mask"]
    bad_point_mask = evaluation["bad_point_mask"]
    response_fit = evaluation["response_fit"]
    linear = evaluation["linear"]
    zero_point_linear = evaluation["zero_point_linear"]
    dense_amplitude = np.linspace(
        float(amplitude_vpp.min()),
        float(amplitude_vpp.max()),
        1000,
    )
    set_plot_style("paper")
    fig, ax = new_figure()
    ax.plot(
        amplitude_vpp[fit_mask],
        r_mean_v[fit_mask],
        "o",
        color=COLOR_OPTIMAL,
        label="Data",
    )
    if np.any(bad_point_mask):
        ax.plot(
            amplitude_vpp[bad_point_mask],
            r_mean_v[bad_point_mask],
            "x",
            color=COLOR_TRAD,
            label="Excluded",
        )
    ax.plot(
        dense_amplitude,
        absolute_dispersive_response(
            dense_amplitude,
            *response_fit.parameters,
        ),
        "--",
        color=COLOR_TRAD,
        label="Absolute dispersive fit",
    )
    if linear["success"]:
        mask = np.asarray(linear["mask"], dtype=bool)
        fit_x = amplitude_vpp[fit_mask]
        x_local = fit_x[mask]
        ax.plot(
            x_local,
            linear["slope"]
            * np.abs(x_local - response_fit.center)
            + linear["intercept"],
            ":",
            color=COLOR_GREEN,
            label="Central |V-V0| fit",
        )
    if zero_point_linear["success"]:
        zero_mask = np.asarray(zero_point_linear["mask"], dtype=bool)
        fit_x = amplitude_vpp[fit_mask]
        x_local = fit_x[zero_mask]
        ax.plot(
            x_local,
            zero_point_linear["slope"]
            * np.abs(x_local - response_fit.center)
            + zero_point_linear["intercept"],
            "-.",
            color=COLOR_PURPLE,
            label="Adaptive zero-point data slope",
        )
    format_axis(
        ax,
        xlabel="Signed Y RF amplitude (Vpp)",
        ylabel="Demod R (V)",
    )
    style_legend(ax)
    save_figure_chart(fig, results_dir / "amplitude_response.png",
                      title="Demod R versus signed Y RF amplitude")


def _plot_frequency_linewidth(results_dir, evaluation):
    """图：Y RF 频率响应与 sqrt-Lorentzian 线宽拟合（仅频率扫描模式）。"""
    frequency_scan_hz = evaluation["frequency_scan_hz"]
    frequency_response_v = evaluation["frequency_response_v"]
    linewidth_fit = evaluation["linewidth_fit"]
    if (
        frequency_scan_hz is not None
        and frequency_response_v is not None
        and linewidth_fit is not None
    ):
        dense_frequency = np.linspace(
            float(frequency_scan_hz.min()),
            float(frequency_scan_hz.max()),
            1000,
        )
        fig, ax = new_figure()
        ax.plot(
            frequency_scan_hz,
            frequency_response_v,
            "o",
            color=COLOR_OPTIMAL,
            label="Measured R",
        )
        ax.plot(
            dense_frequency,
            lorentzian_response(
                dense_frequency,
                *linewidth_fit.parameters,
            ),
            "--",
            color=COLOR_TRAD,
            label="R sqrt-Lorentzian fit",
        )
        format_axis(
            ax,
            xlabel="Y RF frequency (Hz)",
            ylabel="Demod R (V)",
        )
        style_legend(ax)
        save_figure_chart(fig, results_dir / "frequency_linewidth.png",
                          title="Y RF frequency response and sqrt-Lorentzian fit")


def _plot_noise_psd(results_dir, evaluation):
    """图：Demod R 噪声幅度谱密度。"""
    frequency_hz = evaluation["frequency_hz"]
    psd_r = evaluation["psd_r"]
    positive = frequency_hz > 0
    fig, ax = new_figure()
    ax.loglog(
        frequency_hz[positive],
        np.sqrt(psd_r[positive]),
        color=COLOR_OPTIMAL,
        label="R ASD",
    )
    format_axis(
        ax,
        xlabel="Frequency (Hz)",
        ylabel="ASD (V/√Hz)",
    )
    ax.grid(which="both")
    style_legend(ax)
    save_figure_chart(fig, results_dir / "noise_psd.png", title="Demod R amplitude spectral density")
