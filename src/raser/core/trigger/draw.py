"""Figure of the amplitudes of recorded and discarded events."""

import numpy as np

from raser.core.digitizer.digital_waveforms import trace_volts
from raser.supports import figures

_MINIMUM = {"falling", "low"}
_MAXIMUM = {"rising", "high"}


def amplitude(volts, direction):
    """Return the extreme of ``volts`` (V, shape ``(samples,)``) towards the trigger direction.

    ``direction`` is ``"falling"`` or ``"low"`` for the minimum, ``"rising"`` or
    ``"high"`` for the maximum.
    """
    if direction in _MINIMUM:
        return float(np.min(volts))
    if direction in _MAXIMUM:
        return float(np.max(volts))
    raise ValueError(
        f"direction must be 'falling', 'low', 'rising' or 'high', got {direction!r}"
    )


def split_amplitudes(digitized, place, direction, recorded):
    """Return ``(recorded_V, discarded_V)``: the amplitudes (V) towards
    ``direction`` of the trace of electrode ``place`` of every event of
    ``digitized`` that stored it, split by whether its event number is in
    ``recorded``."""
    name = digitized.electrodes[place]
    kept: list[float] = []
    dropped: list[float] = []
    for event in digitized.events:
        names = list(event.electrodes)
        if name not in names:
            continue
        value = amplitude(trace_volts(digitized, event, names.index(name)), direction)
        (kept if event.event in recorded else dropped).append(value)
    return kept, dropped


def draw_trigger_amplitude(folder, panels, bins=20):
    """Draw ``trigger_amplitude``, one panel per trigger channel or slot.

    ``panels`` is a list of ``(title, recorded_V, discarded_V, level_V)``: the
    amplitudes (V, shape ``(events,)``) of the recorded and discarded events
    and the trigger level (V), None or NaN for a slot whose level is unset,
    which draws no level line. ``level_V`` may also be a sequence, the levels
    of several jobs: equal values draw one dashed line, different ones shade
    the band from the lowest to the highest. The legend gives the level in
    mV. ``bins`` bins span the amplitudes and the levels.
    """
    figure, axes = figures.new(1, len(panels))
    axes = np.atleast_1d(axes)
    for axis, (title, recorded_V, discarded_V, level_V) in zip(axes, panels):
        recorded = np.asarray(recorded_V, dtype=np.float64) / figures.UNIT["mV"]
        discarded = np.asarray(discarded_V, dtype=np.float64) / figures.UNIT["mV"]
        levels = (
            np.atleast_1d(
                np.asarray(np.nan if level_V is None else level_V, dtype=np.float64)
            )
            / figures.UNIT["mV"]
        )
        levels = levels[np.isfinite(levels)]
        values = np.concatenate([recorded, discarded, levels])
        values = values[np.isfinite(values)]
        edges = np.histogram_bin_edges(values, bins=bins)
        recorded_counts, _, _ = axis.hist(
            recorded, bins=edges, color=figures.HISTOGRAM, label="recorded"
        )
        discarded_counts, _, _ = axis.hist(
            discarded,
            bins=edges,
            histtype="step",
            color="black",
            label="discarded",
        )
        if levels.size and levels.min() == levels.max():
            axis.axvline(
                levels[0],
                color="black",
                linestyle="--",
                label=f"level {levels[0]:.3g} mV",
            )
        elif levels.size:
            axis.axvspan(
                levels.min(),
                levels.max(),
                color="0.75",
                label=f"level {levels.min():.3g} to {levels.max():.3g} mV",
            )
        axis.set_xlabel(figures.label("Amplitude", "mV"))
        figures.events(axis)
        axis.set_title(title)
        axis.legend()
    return figures.save(figure, folder, "trigger_amplitude")
