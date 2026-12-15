"""按点相图与双构型幅度标度。"""
import numpy as np
from matplotlib import colormaps
from matplotlib.figure import Figure

from ...experiment_runtime import check_cancelled
from ...plotting import plot_style_context, save_figure_chart


def phase(out, target, point, coarse, fine, circle):
    with plot_style_context("paper"):
        fig = Figure(figsize=(10, 4), layout="constrained")
        xy, local = fig.subplots(1, 2)
        xy.plot(coarse.real, coarse.imag, ".-", label="Full scan")
        if circle:
            ring = circle["radius_v"] * np.exp(1j * np.linspace(0, 2*np.pi, 101))
            xy.plot(ring.real + circle["center_x_v"], ring.imag + circle["center_y_v"], "--", label="Circle")
        j = point["best_index"]
        xy.plot(fine[j].real, fine[j].imag, "*", label="Working point")
        xy.set(xlabel="X (V)", ylabel="Y (V)", aspect="equal", title=f"{target.mode} | {target.vpp*1e3:g} mVpp")
        xy.legend(fontsize=8)
        unit = complex(point["tangent_x"], point["tangent_y"])
        x = (np.arange(len(fine)) - j) * point["step_deg"]
        y = ((fine - fine[j]) * unit.conjugate()).real
        local.plot(x, y, ".-", label="Measured")
        span = np.array([-1., 1.]) * point["half_width_deg"]
        local.plot(span, np.deg2rad(span)*point["slope_v_per_rad"]+y[j-4:j+5].mean(), "--", label="Fit")
        local.set(xlabel="RF phase offset (deg)", ylabel="Tangent projection (V)")
        local.legend()
        save_figure_chart(fig, out / (target.prefix + "_phase.png"), title="XY and tangent fit")


def _curves(ax, rows, key, ylabel, scale=1.):
    for mode, name, color, marker in [("standard", "Standard Mx", "#0072B2", "o"),
                                      ("sine", "Sine control", "#009E73", "^")]:
        entries = [r for r in rows if r["mode"] == mode]
        if not entries:
            continue
        x = sorted({r["vpp"] for r in entries})
        ys = [np.median([r[key] for r in entries if r["vpp"] == v]) for v in x]
        ax.plot(np.array(x)*1e3, np.array(ys)*scale, marker+"-", color=color, label=name)
    ax.set(xlabel="RF amplitude (mVpp)", ylabel=ylabel)
    ax.legend(fontsize=8)


def summary(out, params, rows, pairs, fit):
    with plot_style_context("paper"):
        fig = Figure(figsize=(11, 4.5), layout="constrained")
        a, b = fig.subplots(1, 2)
        _curves(a, rows, "floor_urad", f"Phase ASD (µrad/√Hz) | {params.floor_points} lowest bins")
        a.set(xscale="log", yscale="log")
        if fit["count"] >= 2:
            mv = [r["vpp"]*1e3 for r in rows if r["mode"] == "sine"]
            x = np.array([min(mv), max(mv)])
            a.plot(x, fit["coefficient_mvpp_urad"]/x, "k--", label=f"−1 fit: {fit['min_vpp']:g}–{fit['max_vpp']:g} Vpp")
            a.legend(fontsize=8)
        _curves(b, rows, "slope_v_per_rad", "Tangent slope (mV/rad)", 1e3)
        save_figure_chart(fig, out / "comparison.png", title="Sensitivity and slope")
        fig = Figure(figsize=(10, 4), layout="constrained")
        a, b = fig.subplots(1, 2)
        band = f"{params.band_min_hz:g}–{params.band_max_hz:g} Hz"
        _curves(a, rows, "voltage_uv", f"Raw tangent ASD (µV/√Hz) | {band}")
        _curves(b, rows, "band_urad", f"Model phase ASD (µrad/√Hz) | {band}")
        b.set(xscale="log", yscale="log")
        save_figure_chart(fig, out / "voltage.png", title="Band medians")
        fig = Figure(figsize=(7, 4), layout="constrained")
        a = fig.subplots()
        if pairs:
            x = sorted({p["vpp"] for p in pairs})
            for key in ("floor_gain", "band_gain", "slope_gain", "voltage_gain"):
                y = [np.median([p[key] for p in pairs if p["vpp"] == v]) for v in x]
                a.plot(np.array(x)*1e3, y, "o-", label=key.replace("_", " "))
            a.legend(fontsize=8)
            a.set(xlabel="RF amplitude (mVpp)", ylabel="Paired gain")
        else:
            a.set_title("No matching pair")
        save_figure_chart(fig, out / "gain.png", title="Paired gains", interactive=bool(pairs))
        fig = Figure(figsize=(11, 4.5), layout="constrained")
        mv = sorted({p["vpp"] for p in rows})
        modes = sorted({point["mode"] for point in rows}, reverse=True)
        axes = fig.subplots(1, len(modes), squeeze=False)[0]
        for mode, ax in zip(modes, axes, strict=True):
            for point in rows:
                if point["mode"] != mode:
                    continue
                check_cancelled()
                path = out / (point["prefix"] + "_asd.csv")
                f, model = np.loadtxt(path, delimiter=",", skiprows=1, usecols=(0, 3)).T
                color = colormaps["viridis"](mv.index(point["vpp"])/max(1, len(mv)-1))
                ax.loglog(f, model * 1e6, color=color, lw=.7, label=f"{point['vpp']*1e3:g} mVpp")
            if 0 < len(ax.lines) <= 8:
                ax.legend(fontsize=7)
            fc = params.standard_fc_hz if mode == "standard" else params.sine_fc_hz
            ax.set(title=f"{mode} | {fc:g} Hz model", xlabel="Frequency (Hz)", ylabel="Phase ASD (µrad/√Hz)")
        save_figure_chart(fig, out / "spectra.png", title="Phase spectra")
