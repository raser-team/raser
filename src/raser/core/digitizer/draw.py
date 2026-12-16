"""Figures of filtered analogue traces, sample points, and ADC codes."""

import math

import numpy as np

from raser.supports import figures

ADC_CODE_COLUMNS = 4


class RecordWindow:
    """The time window all ``samples`` figures of one node share: from the
    earliest start to the latest end of the records of the node, so that no
    figure slides with its own pulse."""

    def __init__(self, dt_s):
        """``dt_s`` is the readout bin (s)."""
        self.dt = float(dt_s)
        self.start = math.inf
        self.stop = -math.inf

    def add(self, t0_s, bins):
        """Add a record of ``bins`` readout bins that starts at ``t0_s`` (s)."""
        self.start = min(self.start, float(t0_s))
        self.stop = max(self.stop, float(t0_s) + int(bins) * self.dt)

    def limits(self):
        """Return the ``(start, stop)`` of the window in s, None without a record."""
        if self.start > self.stop:
            return None
        return self.start, self.stop


def draw_samples(
    folder,
    event_number,
    times_s,
    filtered_V,
    sample_times_s,
    sample_V,
    names,
    window_s=None,
):
    """Draw ``samples_<event_number>``: analogue traces (lines) and sample points (dots).

    ``times_s`` is the bin-centre time (s) of the filtered traces, shape
    ``(bins,)``; ``filtered_V`` is ``(electrodes, bins)`` in V; ``sample_times_s``
    and ``sample_V`` are ``(electrodes, samples)`` in s and V; ``names`` has one
    electrode name per row. ``window_s`` is the ``(start, stop)`` of the time
    axis in s, the one the figures of a node share; without it the axis spans
    the traces.
    """
    colours = figures.series(len(names), ordered=False)
    figure, axis = figures.new()
    times = np.asarray(times_s, dtype=np.float64)
    shown = np.ones(times.shape, dtype=bool)
    if window_s is not None:
        shown = (times >= window_s[0]) & (times <= window_s[1])
    for row, name in enumerate(names):
        sample_times = np.asarray(sample_times_s[row], dtype=np.float64)
        dots = np.ones(sample_times.shape, dtype=bool)
        if window_s is not None:
            dots = (sample_times >= window_s[0]) & (sample_times <= window_s[1])
        axis.plot(
            times[shown] / figures.UNIT["ns"],
            np.asarray(filtered_V[row])[shown] / figures.UNIT["mV"],
            color=colours[row],
            label=name,
        )
        axis.plot(
            sample_times[dots] / figures.UNIT["ns"],
            np.asarray(sample_V[row])[dots] / figures.UNIT["mV"],
            ".",
            color=colours[row],
        )
    if window_s is not None:
        axis.set_xlim(
            window_s[0] / figures.UNIT["ns"], window_s[1] / figures.UNIT["ns"]
        )
    axis.set_xlabel(figures.label("Time", "ns"))
    axis.set_ylabel(figures.label("Amplitude", "mV"))
    axis.legend()
    return figures.save(figure, folder, "samples", event_number)


def draw_adc_code(folder, codes, names, bits):
    """Draw ``adc_code``: one panel per channel with the histogram of its
    stored ADC codes, one bin per code in ``[0, 2**bits)``.

    ``codes`` holds one array of codes per channel and ``names`` the title of
    each panel, as ``CH1``.
    """
    maximum = 1 << int(bits)
    columns = min(len(names), ADC_CODE_COLUMNS)
    rows = math.ceil(len(names) / columns)
    figure, axes = figures.new(rows, columns)
    axes = np.atleast_1d(axes).ravel()
    for axis, channel, name in zip(axes, codes, names):
        counts, _, _ = axis.hist(
            np.asarray(channel).ravel(),
            bins=np.arange(maximum + 1) - 0.5,
            color=figures.HISTOGRAM,
        )
        axis.set_xlabel("ADC code")
        figures.events(axis)
        axis.set_ylabel("Samples")
        axis.set_title(name)
    for axis in axes[len(names) :]:
        axis.set_visible(False)
    return figures.save(figure, folder, "adc_code")
