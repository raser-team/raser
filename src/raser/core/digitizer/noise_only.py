"""Direct sampling of stationary noise-only channels."""

import math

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
    steps = np.diff(frequencies)
    if (
        frequencies.size < 2
        or np.any(~np.isfinite(frequencies))
        or np.any(frequencies < 0)
        or np.any(steps < 0)
        or frequencies[-1] <= frequencies[0]
    ):
        raise ValueError(
            "frequencies_hz must contain non-decreasing non-negative finite values "
            "spanning a positive frequency range"
        )
    if np.any(~np.isfinite(values)) or np.any(values < 0):
        raise ValueError("density must contain finite non-negative values")
    return frequencies, values


def _piecewise_linear_segments(frequencies, values, low, high):
    """Clip piecewise-linear input segments to ``[low, high]``."""
    pieces = []
    for f0, f1, v0, v1 in zip(
        frequencies[:-1], frequencies[1:], values[:-1], values[1:]
    ):
        if f1 <= f0 or f1 <= low or f0 >= high:
            continue
        fa = max(float(f0), low)
        fb = min(float(f1), high)
        if fb <= fa:
            continue
        span = float(f1 - f0)
        va = float(v0) if fa == f0 else float(v0) + ((fa - f0) / span) * float(v1 - v0)
        vb = float(v1) if fb == f1 else float(v0) + ((fb - f0) / span) * float(v1 - v0)
        pieces.append((fa, fb, va, vb))
    return pieces


def sampled_density(frequencies_hz, density, response, bandwidth_hz, sampling_rate_hz):
    """Fold an analogue one-sided density through equation (6).

    The part of the input band that passes the response is clipped first, so
    a band that only touches the brickwall (a zero-width passband) carries no
    power. Each clipped linear segment is mapped alias by alias into
    ``[0, nyquist]`` without merging jump discontinuities or assuming that a
    root-sum-square of overlapping aliases is itself piecewise linear; the
    power of each branch is integrated analytically and summed per interval.
    """
    frequencies, values = _validate_spectrum(frequencies_hz, density)
    sampling_rate = float(sampling_rate_hz)
    nyquist = 0.5 * sampling_rate
    if not np.isfinite(sampling_rate) or nyquist <= 0.0:
        raise ValueError(
            "sampling_rate_hz must be finite with a positive Nyquist frequency"
        )
    response_values(np.zeros(1), response, bandwidth_hz)
    low = float(frequencies[0])
    high = float(frequencies[-1])
    if response == "brickwall":
        high = min(high, float(bandwidth_hz))
    if high <= low:
        return np.array([0.0, nyquist]), np.zeros(2)
    clipped_pieces = _piecewise_linear_segments(frequencies, values, low, high)
    if not clipped_pieces:
        return np.array([0.0, nyquist]), np.zeros(2)
    maximum = max(high, nyquist)
    max_alias = int(math.ceil(maximum / sampling_rate)) + 2
    branches = []
    for alias in range(-max_alias, max_alias + 1):
        offset = float(alias) * sampling_rate
        for sign in (1.0, -1.0):
            bound_a = sign * low - offset
            bound_b = sign * high - offset
            if max(bound_a, bound_b) <= 0.0 or min(bound_a, bound_b) >= nyquist:
                continue
            for fa, fb, va, vb in clipped_pieces:
                if sign > 0.0:
                    u0, u1, a0, a1 = fa - offset, fb - offset, va, vb
                else:
                    u0, u1, a0, a1 = -fb - offset, -fa - offset, vb, va
                if u1 <= 0.0 or u0 >= nyquist or u1 <= u0:
                    continue
                c0 = max(u0, 0.0)
                c1 = min(u1, nyquist)
                if c1 <= c0:
                    continue
                span = u1 - u0
                ca0 = a0 if c0 == u0 else a0 + ((c0 - u0) / span) * (a1 - a0)
                ca1 = a1 if c1 == u1 else a0 + ((c1 - u0) / span) * (a1 - a0)
                branches.append((c0, c1, ca0, ca1))
    if not branches:
        return np.array([0.0, nyquist]), np.zeros(2)

    knots = sorted(
        {0.0, nyquist, *(branch[0] for branch in branches), *(branch[1] for branch in branches)}
    )
    segments = []
    for k0, k1 in zip(knots, knots[1:]):
        if k1 <= k0:
            continue
        active = []
        for u0, u1, a0, a1 in branches:
            if u0 <= k0 and u1 >= k1:
                span = u1 - u0
                ak0 = a0 if k0 == u0 else a0 + ((k0 - u0) / span) * (a1 - a0)
                ak1 = a1 if k1 == u1 else a0 + ((k1 - u0) / span) * (a1 - a0)
                active.append((ak0, ak1))
        if not active:
            segments.append((k0, k1, 0.0, 0.0))
        elif len(active) == 1:
            segments.append((k0, k1, active[0][0], active[0][1]))
        else:
            km = 0.5 * (k0 + k1)
            if k0 < km < k1:
                s0 = math.sqrt(sum(a * a for a, _ in active))
                s1 = math.sqrt(sum(b * b for _, b in active))
                q = sum((a + b) * (a + b) for a, b in active)
                s_sum = s0 + s1
                midpoint = (-s_sum + math.sqrt(s_sum * s_sum + 8.0 * q)) / 4.0
                segments.append((k0, km, s0, midpoint))
                segments.append((km, k1, midpoint, s1))
            else:
                power = sum(
                    (k1 - k0) * (a * a + a * b + b * b) / 3.0 for a, b in active
                )
                level = math.sqrt(power / (k1 - k0))
                segments.append((k0, k1, level, level))

    out_f = [segments[0][0], segments[0][1]]
    out_d = [segments[0][2], segments[0][3]]
    for s0, s1, y0, y1 in segments[1:]:
        if y0 != out_d[-1]:
            out_f.append(s0)
            out_d.append(y0)
        out_f.append(s1)
        out_d.append(y1)
    return np.asarray(out_f, dtype=np.float64), np.asarray(out_d, dtype=np.float64)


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
