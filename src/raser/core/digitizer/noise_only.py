"""Direct sampling of stationary noise-only channels."""

from dataclasses import dataclass
import math

import numpy as np

from raser.core.readout.spectral_noise import (
    _validate_spectrum,
    integrate_band_power,
    noise_from_branches,
)

from .bandwidth import response_values
from .quantize import quantize
from .settings import DigitizerSettings, number


@dataclass(frozen=True)
class SampledSpectrum:
    """Folded noise spectrum carrying exact per-alias branches on ``[0, nyquist]``.

    Unpacks as ``(frequencies, density)`` for pointwise inspection while keeping
    ``branches`` separate so each FFT bin integrates every alias branch directly.
    """

    frequencies: np.ndarray
    density: np.ndarray
    branches: tuple[tuple[np.ndarray, np.ndarray], ...]

    def __iter__(self):
        yield self.frequencies
        yield self.density

    def __len__(self) -> int:
        return 2

    def __getitem__(self, index):
        return (self.frequencies, self.density)[index]

    def band_power(self, f_lo: float, f_hi: float) -> float:
        """Exact integrated power in ``[f_lo, f_hi]`` summed across all alias branches."""
        return float(
            math.fsum(
                integrate_band_power(branch_f, branch_a, f_lo, f_hi)
                for branch_f, branch_a in self.branches
            )
        )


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


def _fold_alias_branches(clipped_pieces, low: float, high: float, sampling_rate: float, nyquist: float):
    """Map clipped linear segments into ``[0, nyquist]`` as separate alias branches."""
    maximum = max(high, nyquist)
    max_alias = int(math.ceil(maximum / sampling_rate)) + 2
    branches: list[tuple[np.ndarray, np.ndarray]] = []
    raw_segments: list[tuple[float, float, float, float]] = []
    for alias in range(-max_alias, max_alias + 1):
        offset = float(alias) * sampling_rate
        for sign in (1.0, -1.0):
            bound_a = sign * low - offset
            bound_b = sign * high - offset
            if max(bound_a, bound_b) <= 0.0 or min(bound_a, bound_b) >= nyquist:
                continue
            branch_pieces: list[tuple[float, float, float, float]] = []
            piece_iter = clipped_pieces if sign > 0.0 else reversed(clipped_pieces)
            for fa, fb, va, vb in piece_iter:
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
                if branch_pieces and c0 < branch_pieces[-1][1]:
                    c0 = branch_pieces[-1][1]
                    if c1 <= c0:
                        continue
                    ca0 = a0 if c0 == u0 else a0 + ((c0 - u0) / span) * (a1 - a0)
                branch_pieces.append((c0, c1, ca0, ca1))
            if not branch_pieces:
                continue
            raw_segments.extend(branch_pieces)
            bf = [branch_pieces[0][0], branch_pieces[0][1]]
            ba = [branch_pieces[0][2], branch_pieces[0][3]]
            for c0, c1, ca0, ca1 in branch_pieces[1:]:
                if c0 > bf[-1]:
                    bf.extend([bf[-1], c0, c0])
                    ba.extend([0.0, 0.0, ca0])
                elif ca0 != ba[-1]:
                    bf.append(c0)
                    ba.append(ca0)
                bf.append(c1)
                ba.append(ca1)
            branches.append(
                (np.asarray(bf, dtype=np.float64), np.asarray(ba, dtype=np.float64))
            )
    return tuple(branches), raw_segments


def _pointwise_density_curve(raw_segments, nyquist: float):
    """Pointwise root-sum-square amplitude density on ``[0, nyquist]`` for inspection."""
    if not raw_segments:
        return np.array([0.0, nyquist]), np.zeros(2)
    knots = sorted(
        {0.0, nyquist, *(seg[0] for seg in raw_segments), *(seg[1] for seg in raw_segments)}
    )
    out_f: list[float] = []
    out_d: list[float] = []
    for k0, k1 in zip(knots, knots[1:]):
        if k1 <= k0:
            continue
        left_sq = 0.0
        right_sq = 0.0
        for u0, u1, a0, a1 in raw_segments:
            if u0 <= k0 and u1 >= k1:
                span = u1 - u0
                ak0 = a0 if k0 == u0 else a0 + ((k0 - u0) / span) * (a1 - a0)
                ak1 = a1 if k1 == u1 else a0 + ((k1 - u0) / span) * (a1 - a0)
                left_sq += ak0 * ak0
                right_sq += ak1 * ak1
        d0 = math.sqrt(left_sq)
        d1 = math.sqrt(right_sq)
        if not out_f:
            out_f.extend([k0, k1])
            out_d.extend([d0, d1])
        else:
            if d0 != out_d[-1]:
                out_f.append(k0)
                out_d.append(d0)
            out_f.append(k1)
            out_d.append(d1)
    return np.asarray(out_f, dtype=np.float64), np.asarray(out_d, dtype=np.float64)


def sampled_density(frequencies_hz, density, response, bandwidth_hz, sampling_rate_hz):
    """Fold an analogue one-sided density through equation (6).

    The part of the input band that passes the response is clipped first, so
    a band that only touches the brickwall (a zero-width passband) carries no
    power. Each clipped linear segment is mapped alias by alias into
    ``[0, nyquist]`` and preserved as its own branch without merging overlapping
    aliases or collapsing narrow jump segments, so every FFT bin integrates each
    branch directly and sums their powers.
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
        return SampledSpectrum(np.array([0.0, nyquist]), np.zeros(2), ())
    clipped_pieces = _piecewise_linear_segments(frequencies, values, low, high)
    if not clipped_pieces:
        return SampledSpectrum(np.array([0.0, nyquist]), np.zeros(2), ())
    branches, raw_segments = _fold_alias_branches(
        clipped_pieces, low, high, sampling_rate, nyquist
    )
    if not branches:
        return SampledSpectrum(np.array([0.0, nyquist]), np.zeros(2), ())
    out_f, out_d = _pointwise_density_curve(raw_segments, nyquist)
    return SampledSpectrum(out_f, out_d, branches)


def noise_codes(sampled, count, period, settings: DigitizerSettings, generator):
    """Draw and quantise one stationary noise-only waveform."""
    count = int(count)
    if count < 0:
        raise ValueError("count must be non-negative")
    if isinstance(sampled, SampledSpectrum):
        branches = sampled.branches
    else:
        frequencies_hz, density = sampled
        branches = ((frequencies_hz, density),)
    values = noise_from_branches(branches, count, float(period), generator)
    codes, clipped = quantize(values[None, :], settings)
    return codes[0], int(clipped[0])
