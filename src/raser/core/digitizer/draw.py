"""Figures of filtered analogue traces, sample points, and ADC codes."""

import math

import numpy as np

from raser.supports import figures

# a mean pulse counts where it stands this many times above the noise of the
# mean, measured in the baseline before the earliest pulse of the node
NOISE_GUARD = 5.0
# the baseline shown in front of the mean pulse and behind it, in pulse lengths
PULSE_MARGIN = 1.0
ADC_CODE_COLUMNS = 4


class PulseWindow:
    """The time window all ``samples`` figures of one node share.

    The analogue traces of every event of the node are averaged per electrode
    on the readout bins, counted from the zero of time, so that the noise
    averages out. ``limits`` gives the window of that mean pulse.
    """

    def __init__(self, dt_s, electrodes, pre_window_s):
        """``dt_s`` is the readout bin (s), ``electrodes`` their number and
        ``pre_window_s`` the baseline (s) in front of every record."""
        self.dt = float(dt_s)
        self.pre_window = float(pre_window_s)
        self.total = np.zeros((int(electrodes), 0))
        self.hits = np.zeros((int(electrodes), 0))
        self.origin = 0
        self.pulse_start = math.inf

    def add(self, t0_s, places, voltage_V):
        """Add the traces of one event: ``voltage_V`` is ``(len(places), bins)``
        in V, starts at ``t0_s`` (s) and belongs to the electrodes ``places``."""
        voltage = np.asarray(voltage_V, dtype=np.float64)
        first = round(float(t0_s) / self.dt)
        if not self.total.shape[1]:
            self.origin = first
        before = max(self.origin - first, 0)
        after = max(first + voltage.shape[1] - self.origin - self.total.shape[1], 0)
        if before or after:
            self.total = np.pad(self.total, ((0, 0), (before, after)))
            self.hits = np.pad(self.hits, ((0, 0), (before, after)))
            self.origin -= before
        span = slice(first - self.origin, first - self.origin + voltage.shape[1])
        self.total[list(places), span] += voltage
        self.hits[list(places), span] += 1
        self.pulse_start = min(self.pulse_start, float(t0_s) + self.pre_window)

    def limits(self):
        """Return the ``(start, stop)`` of the window in s, None without a trace.

        Per electrode the baseline, the mean before the earliest pulse of the
        node, is taken off the mean trace, and the mean pulse is kept where it
        stands ``NOISE_GUARD`` times above the noise of the mean there. The
        pulse runs from the first to the last bin where an electrode exceeds
        ``figures.SIGNAL_FRACTION`` of the largest mean pulse; the window adds
        ``PULSE_MARGIN`` of that length on each side, stays inside the records
        and holds the zero of time. Without any pulse above the noise it is
        the whole record.
        """
        if not self.total.shape[1]:
            return None
        times = (self.origin + np.arange(self.total.shape[1]) + 0.5) * self.dt
        quiet = times < self.pulse_start
        pulses = np.zeros_like(self.total)
        for row, (total, hits) in enumerate(zip(self.total, self.hits)):
            seen = hits > 0
            base = quiet & seen
            if not seen.any():
                continue
            if base.any():
                total = total - hits * (total[base].sum() / hits[base].sum())
            # total / sqrt(hits) has the noise of one event wherever it is seen
            scaled = np.divide(
                total, np.sqrt(hits), out=np.zeros_like(total), where=seen
            )
            guard = (
                NOISE_GUARD * math.sqrt(np.mean(scaled[base] ** 2))
                if base.any()
                else 0.0
            )
            mean = np.divide(total, hits, out=np.zeros_like(total), where=seen)
            pulses[row] = np.where(np.abs(scaled) > guard, mean, 0.0)
        amplitude = np.abs(pulses).max(axis=0)
        edges = (self.origin * self.dt, (self.origin + len(times)) * self.dt)
        if not amplitude.any():
            return edges
        above = np.flatnonzero(amplitude > figures.SIGNAL_FRACTION * amplitude.max())
        first, last = times[above[0]], times[above[-1]]
        margin = PULSE_MARGIN * max(last - first, self.dt)
        start = max(edges[0], min(first - margin, 0.0))
        return float(start), float(max(min(edges[1], last + margin), start + self.dt))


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
        figures.events(axis, counts=counts)
        axis.set_ylabel("Samples")
        axis.set_title(name)
    for axis in axes[len(names) :]:
        axis.set_visible(False)
    return figures.save(figure, folder, "adc_code")
