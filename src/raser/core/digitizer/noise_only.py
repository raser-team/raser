"""Direct sampling of stationary noise-only channels."""

import numpy as np

from raser.core.readout.spectral_noise import noise_from_spectrum

from .bandwidth import response_values
from .quantize import quantize
from .settings import DigitizerSettings, number


def noise_only_channels(deposited_keV, trigger_places, cut_keV):
    """Return non-trigger channels whose deposited energy is below ``cut_keV``.

    ``deposited_keV`` has one energy per electrode, ``trigger_places`` is a
    sequence of electrode indices (possibly empty), ``cut_keV`` is a finite number.
    """
    cut = number(cut_keV, "cut_keV")
    energies = np.asarray(deposited_keV, dtype=np.float64)
    if energies.ndim != 1:
        raise ValueError("deposited_keV must be one-dimensional")
    trigger = {int(place) for place in trigger_places}
    return [
        place
        for place, energy in enumerate(energies)
        if place not in trigger and energy < cut
    ]


def _validate_spectrum(frequencies_hz, density):
    frequencies = np.asarray(frequencies_hz, dtype=np.float64)
    values = np.asarray(density, dtype=np.float64)
    if frequencies.ndim != 1 or values.ndim != 1 or frequencies.shape != values.shape:
        raise ValueError(
            "frequencies_hz and density must be one-dimensional arrays of equal length"
        )
    if (
        frequencies.size < 2
        or np.any(~np.isfinite(frequencies))
        or np.any(frequencies < 0)
        or np.any(np.diff(frequencies) <= 0)
    ):
        raise ValueError(
            "frequencies_hz must contain at least two increasing non-negative finite values"
        )
    if np.any(~np.isfinite(values)) or np.any(values < 0):
        raise ValueError("density must contain finite non-negative values")
    return frequencies, values


def sampled_density(frequencies_hz, density, response, bandwidth_hz, sampling_rate_hz):
    """Fold an analogue one-sided density through equation (6).

    The part of the input band that passes the response is clipped first, so
    a band that only touches the brickwall (a zero-width passband) carries no
    power. Each clipped piece is then mapped to the sampling band alias by
    alias; pieces of zero width in the result are left out instead of becoming
    a lone grid point that the trapezoid rule would spread over its neighbour.
    """
    frequencies, values = _validate_spectrum(frequencies_hz, density)
    sampling_rate = float(sampling_rate_hz)
    if not np.isfinite(sampling_rate) or sampling_rate <= 0:
        raise ValueError("sampling_rate_hz must be positive and finite")
    nyquist = 0.5 * sampling_rate
    response_values(np.zeros(1), response, bandwidth_hz)
    low = float(frequencies[0])
    high = float(frequencies[-1])
    if response == "brickwall":
        high = min(high, float(bandwidth_hz))
    if high <= low:
        return np.array([0.0, nyquist]), np.zeros(2)
    maximum = max(high, nyquist)
    aliases = np.arange(
        -int(np.ceil(maximum / sampling_rate)) - 2,
        int(np.ceil(maximum / sampling_rate)) + 3,
        dtype=np.int64,
    )
    intervals = []
    for alias in aliases:
        offset = float(alias) * sampling_rate
        for sign in (1.0, -1.0):
            first = sign * low - offset
            second = sign * high - offset
            start = max(0.0, min(first, second))
            stop = min(nyquist, max(first, second))
            if stop > start:
                intervals.append((start, stop, offset, sign))
    if not intervals:
        return np.array([0.0, nyquist]), np.zeros(2)
    # The folded amplitude is piecewise linear between the edges of each
    # mapped piece and the images of the input frequencies. A node just
    # outside either side of an edge keeps the jump from leaking into the
    # neighbouring cell through the linear interpolation of the caller.
    points = {0.0, nyquist}
    for start, stop, offset, sign in intervals:
        for edge in (start, stop):
            points.add(edge)
            for step in (-1.0, 1.0):
                neighbour = float(np.nextafter(edge, step * np.inf))
                if 0.0 <= neighbour <= nyquist:
                    points.add(neighbour)
        for frequency in frequencies:
            mapped = sign * float(frequency) - offset
            if start < mapped < stop:
                points.add(float(mapped))
    base = np.asarray(sorted(points), dtype=np.float64)
    grid = np.unique(np.concatenate((base, 0.5 * (base[:-1] + base[1:]))))
    total_power = np.zeros_like(grid)
    for start, stop, offset, sign in intervals:
        inside = (grid >= start) & (grid < stop)
        if not np.any(inside):
            continue
        argument = sign * (grid[inside] + offset)
        source = np.interp(argument, frequencies, values, left=0.0, right=0.0)
        total_power[inside] += source * source
    return grid, np.sqrt(total_power)


def noise_codes(sampled, count, period, settings: DigitizerSettings, generator):
    """Draw and quantise one stationary noise-only waveform."""
    frequencies_hz, density = sampled
    count = int(count)
    if count < 0:
        raise ValueError("count must be non-negative")
    values = noise_from_spectrum(
        frequencies_hz, density, count, float(period), generator
    )
    codes, clipped = quantize(values[None, :], settings)
    return codes[0], int(clipped[0])
