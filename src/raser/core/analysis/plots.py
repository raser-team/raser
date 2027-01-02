"""Plots of the results of one point."""

import math

import numpy as np

from raser.core.analysis.waveform_stats import bin_edges
from raser.supports import figures


def collection_label(values) -> str:
    """Axis label for collected charge per deposited pair: efficiency when <= 1,
    collected charge per pair when gain pushes values above 1."""
    if any(float(value) > 1.0 + 1.0e-6 for value in values):
        return figures.label("Collected charge per pair")
    return figures.label("Charge collection efficiency")


def _room_above(axis, counts):
    """Room above the bars of a count axis for a legend or two lines of text,
    which then cover no bar: the axis is 1.35 times the tallest bar high."""
    axis.set_ylim(0, 1.35 * max(counts.max(), 1))


def draw_efficiencies(efficiencies, folder):
    """Distribution of the charge collection efficiency (or collected charge per
    deposited pair when gain is enabled) of the events."""
    figure, axis = figures.new()
    counts, _, _ = axis.hist(
        efficiencies, bins=60, histtype="stepfilled", color=figures.HISTOGRAM,
        label=f"{len(efficiencies)} events",
    )
    axis.axvline(
        np.mean(efficiencies), color="black", linestyle="--",
        label=f"mean {np.mean(efficiencies):.4f}",
    )
    axis.set_xlabel(collection_label(efficiencies))
    _room_above(axis, counts)
    figures.events(axis)
    axis.legend()
    figures.save(figure, folder, "efficiency")


def draw_amplitudes(amplitudes, amplitude_threshold, events, folder):
    """Distribution of the amplitude of the events above the amplitude
    threshold [V], out of `events` events, in 60 bins from the least to the
    greatest of the amplitudes and the threshold: the axis holds the line of
    the threshold and every bar, and a bar is 1/60 of that range wide however
    close to each other the amplitudes lie. A sample of fewer than two events
    has no distribution; the analysis stage draws this figure from two
    selected events on."""
    values = np.asarray(amplitudes) / figures.UNIT["mV"]
    threshold = amplitude_threshold / figures.UNIT["mV"]
    figure, axis = figures.new()
    counts, _, _ = axis.hist(
        values, bins=bin_edges(min(values.min(), threshold), max(values.max(), threshold), 60),
        histtype="stepfilled", color=figures.HISTOGRAM, label=f"{len(amplitudes)} of {events} events",
    )
    axis.axvline(threshold, color="black", linestyle="--", label=f"threshold {threshold:g} mV")
    axis.set_xlabel(figures.label("Amplitude", "mV"))
    _room_above(axis, counts)
    figures.events(axis)
    axis.legend()
    figures.save(figure, folder, "amplitude")


def _window_gaussian(axis, width, edges, unit, **style):
    """The Gaussian of `width` (what `core_width` gives) that has the events
    of its last window inside the window, over the bins `edges` [unit]."""
    mean, sigma = width["mean"] / unit, width["sigma"] / unit
    low, high = (edge / unit for edge in width["window"])
    inside = 0.5 * (
        math.erf((high - mean) / (sigma * math.sqrt(2)))
        - math.erf((low - mean) / (sigma * math.sqrt(2)))
    )
    x = np.linspace(low, high, 200)
    density = np.exp(-0.5 * ((x - mean) / sigma) ** 2) / (sigma * math.sqrt(2 * math.pi))
    curve, = axis.plot(x, width["window_events"] * (edges[1] - edges[0]) * density / inside, **style)
    return curve


def draw_differences(times, widths, folder):
    """One panel per time of `event_times`: the distribution of time - truth
    around its core, the last window of the fit and the fitted Gaussian."""
    names = list(widths)
    figure, axes = figures.new(3, 4)
    picosecond = figures.UNIT["ps"]
    for axis, name in zip(axes.flat, names):
        width = widths[name]
        difference = times[name] - times["truth"]
        difference = difference[~np.isnan(difference)] / picosecond
        mean, sigma = width["mean"] / picosecond, width["sigma"] / picosecond
        low, high = (edge / picosecond for edge in width["window"])
        edges = np.linspace(mean - 8 * sigma, mean + 8 * sigma, 65)
        counts, _, _ = axis.hist(difference, bins=edges, histtype="stepfilled", color=figures.HISTOGRAM)
        _room_above(axis, counts)
        axis.axvspan(low, high, color="0.85", zorder=0)
        _window_gaussian(axis, width, edges, picosecond, color="black")
        axis.set_title(name)
        axis.text(
            0.03, 0.97,
            f"sigma68 {width['sigma68'] / picosecond:.1f} ps, "
            f"sigma {sigma:.1f} \u00b1 {width['sigma_error'] / picosecond:.1f} ps\n"
            f"{width['window_events']} of {width['events']} events in the window",
            fontsize=9, transform=axis.transAxes, va="top",
        )
        axis.set_xlabel(f"{name} - truth [ps]")
        figures.events(axis)
    for axis in axes.flat[len(names):]:
        axis.set_visible(False)
    figures.save(figure, folder, "time_difference")


def draw_fractions(widths, folder):
    """Width of the core of CFD - truth against the fraction of the CFD."""
    names = [name for name in widths if name.startswith("CFD")]
    fractions = np.array([float(name[3:]) / 100 for name in names])
    chosen = [widths[name] for name in names]
    picosecond = figures.UNIT["ps"]
    figure, axis = figures.new()
    axis.errorbar(
        fractions,
        [width["sigma"] / picosecond for width in chosen],
        [width["sigma_error"] / picosecond for width in chosen],
        fmt="o", color="black", capsize=3, label="sigma of the Gaussian",
    )
    axis.plot(
        fractions, [width["sigma68"] / picosecond for width in chosen],
        linestyle="none", marker="s", color="black", mfc="none", label="sigma68",
    )
    axis.set_xlabel("CFD fraction")
    axis.set_ylabel(figures.label("Time resolution", "ps"))
    axis.set_ylim(bottom=0)
    axis.legend()
    figures.save(figure, folder, "resolution_of_fraction")


def _mixed_panel(axis, window, fit, input_s, input_b):
    """Show the saved S+B window. Each tick locates a B event without rescaling its count."""
    ps = figures.UNIT["ps"]
    low, high = fit["window"]
    s, b = (part / ps for part in window)
    edges = np.linspace(low / ps, high / ps, 65)
    orange = figures.OKABE_ITO[6]
    _, _, (background, signal) = axis.hist([b, s], bins=edges, stacked=True, color=[orange, figures.HISTOGRAM])
    ticks, = axis.plot(b, np.full(b.size, 0.02), "|", color=orange, markersize=8,
                       transform=axis.get_xaxis_transform())
    curve = _window_gaussian(axis, fit, edges, ps, color="black")
    axis.set_xlim(edges[0], edges[-1])
    axis.set_ylim(0, axis.get_ylim()[1] * 1.35)
    width = f"S+B   σ = {fit['sigma']/ps:.1f} ± {fit['sigma_error']/ps:.1f} ps"
    handles = [signal, background, curve]
    labels = [f"S in fit   {s.size} of {input_s}", f"B in fit   {b.size} of {input_b}", width]
    if b.size:
        handles.append(ticks)
        labels.append("B times")
    axis.legend(handles, labels, loc="upper center", ncol=2, columnspacing=1.5, handlelength=1.5)


def _time_label(name):
    return f"CFD {name[3:]}%" if name.startswith("CFD") else name


def draw_pair_differences(pair, values, signal, widths, folder, *, fit_windows=None):
    """Show the S+B fit windows for two-channel DUT/reference timing, otherwise the S peak."""
    _, signal_color, background_color = figures.series(3, ordered=False)
    figure, axes = figures.new(3, 4)
    picosecond = figures.UNIT["ps"]
    for axis, name in zip(axes.flat, values):
        axis.set_title(_time_label(name))
        axis.set_xlabel(figures.label("DUT − reference" if fit_windows is not None else pair, "ps"))
        figures.events(axis)
        if fit_windows is not None:
            fit = widths["S+B"][name]
            if "error" in fit:
                axis.text(0.5, 0.5, f"No S+B fit\n{fit['error']}", transform=axis.transAxes, ha="center", wrap=True)
            else:
                _mixed_panel(axis, fit_windows[name], fit, widths["S"][name]["events"], widths["B"][name]["events"])
            continue
        found = np.isfinite(values[name])
        every = values[name][found] / picosecond
        if not every.size:
            axis.text(0.5, 0.5, "no timing value", transform=axis.transAxes, ha="center")
            continue
        s, b = every[signal[found]], every[~signal[found]]
        width = widths["S"][name]
        if "sigma" in width:
            centre, spread = width["mean"] / picosecond, width["sigma"] / picosecond
        else:
            centre, spread = float(np.median(every)), float(np.std(every)) or 1.0
        edges = np.linspace(centre - 8 * spread, centre + 8 * spread, 65)
        for part, label, color in ((every, "S+B", figures.HISTOGRAM), (s, "S", signal_color), (b, "B", background_color)):
            outside = int(np.sum((part < edges[0]) | (part > edges[-1])))
            axis.hist(part, bins=edges, histtype="stepfilled" if label == "S+B" else "step",
                      color=color, label=f"{label} {part.size}, {outside} outside")
        if "sigma" in width:
            _window_gaussian(axis, width, edges, picosecond, color="black", label=f"S σ {spread:.1f} ps")
        axis.set_ylim(top=axis.get_ylim()[1] * 1.4)
        axis.legend(loc="upper center", ncol=2, columnspacing=1, handlelength=1.5)
    for axis in axes.flat[len(values):]:
        axis.set_visible(False)
    figures.save(figure, folder, "pair_time_difference_" + pair.replace("-", "_"))


def draw_pixel_residuals(residuals, widths, folder):
    """One panel for x and one for y: the distribution of cluster - truth
    [um] of the measured events, on linear axes over the same range in both
    panels, with the last window of the fit and the fitted Gaussian where
    `widths` has one."""
    figure, axes = figures.new(1, 2)
    every = np.concatenate([np.asarray(residuals[name], dtype="float64") for name in ("x", "y")])
    if every.size and np.ptp(every) > 0:
        margin = 0.05 * np.ptp(every)
        edges = np.linspace(every.min() - margin, every.max() + margin, 61)
    else:
        centre = float(every[0]) if every.size else 0.0
        edges = np.linspace(centre - 1.0, centre + 1.0, 61)
    for axis, name in zip(axes.flat, ("x", "y")):
        width = widths[name]
        counts, _, _ = axis.hist(residuals[name], bins=edges, histtype="stepfilled", color=figures.HISTOGRAM)
        axis.set_ylim(0, 1.35 * max(counts.max(), 1))
        if "window" in width:
            axis.axvspan(*width["window"], color="0.85", zorder=0)
            _window_gaussian(axis, width, edges, 1.0, color="black")
            note = (
                f"sigma68 {width['sigma68']:.2f} \u03bcm, sigma {width['sigma']:.2f} \u00b1 {width['sigma_error']:.2f} \u03bcm\n"
                f"{width['window_events']} of {width['events']} events in the window"
            )
        else:
            note = f"{width['events']} events: {width['error']}"
        axis.text(0.03, 0.97, note, fontsize=9, transform=axis.transAxes, va="top", wrap=True)
        axis.set_xlim(edges[0], edges[-1])
        axis.set_xlabel(figures.label(f"Cluster {name} - truth", "um"))
        figures.events(axis)
    figures.save(figure, folder, "pixel_residual")


def draw_pixel_map(values, edges, quantity, name, folder):
    """A quantity of each pixel over the array, a cell per pixel, x and y to
    the same scale; a pixel without a value (NaN) is left blank.

    values   : (n_x, n_y); with the unit of `quantity`, in SI
    edges    : (edges of the pixels along x, along y) [um]
    quantity : the title of the colour bar, or (title, unit of figures.UNIT)
    """
    title, unit = (quantity, None) if isinstance(quantity, str) else quantity
    shown = np.asarray(values, dtype="float64") / (1.0 if unit is None else figures.UNIT[unit])
    figure, axis = figures.new()
    image = axis.pcolormesh(edges[0], edges[1], np.ma.masked_invalid(shown).T, cmap="viridis", shading="flat")
    axis.set_aspect("equal")
    figure.colorbar(image, ax=axis, label=figures.label(title, unit))
    axis.set_xlabel(figures.label("True x", "um"))
    axis.set_ylabel(figures.label("True y", "um"))
    figures.save(figure, folder, name)


# what the vertical axis of the loss figure says of each `loss` of a step record
LOSS_LABEL = {
    "trapping": "Carriers lost to trapping",
    "lifetime": "Carriers lost to lifetime decay",
    "trapping_and_lifetime": "Carriers lost to trapping and lifetime decay",
}


def draw_loss_depth(losses, edges, loss, folder):
    """The carriers each group lost in each bin of depth, as step lines.

    losses : what `drift_losses.merged_losses` gives
    edges  : (bins + 1,) [um]
    loss   : the attribute `loss` of the step record, a key of LOSS_LABEL
    """
    figure, axis = figures.new()
    for name, group in losses.items():
        axis.stairs(group["profile"], edges, label=name.replace("_", " "))
    axis.set_xlabel(figures.label("Estimated depth of the loss", "um"))
    axis.set_ylabel(figures.label(LOSS_LABEL[loss]))
    axis.set_ylim(bottom=0)
    axis.legend()
    figures.save(figure, folder, "drift_loss_depth")
