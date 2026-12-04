"""Noise of a given spectrum on the time bins of a waveform."""

import math

import numpy as np

# the record the noise is made on is this many times longer than the waveform,
# so that frequencies far below one over its length are in it
RECORD = 256


def _validate_spectrum(frequencies_hz, density):
    """Validate and normalize one-sided amplitude spectral density arrays."""
    frequencies = np.asarray(frequencies_hz, dtype=np.float64)
    amplitude = np.asarray(density, dtype=np.float64)
    if (
        frequencies.ndim != 1
        or amplitude.ndim != 1
        or frequencies.shape != amplitude.shape
    ):
        raise ValueError(
            "frequencies_hz and density must be one-dimensional arrays of equal length"
        )
    if frequencies.size < 2:
        raise ValueError("A noise spectrum needs at least two frequencies")
    if not np.all(np.isfinite(frequencies)) or np.any(frequencies < 0.0):
        raise ValueError(
            "frequencies_hz must contain finite non-negative values"
        )
    if not np.all(np.isfinite(amplitude)) or np.any(amplitude < 0.0):
        raise ValueError("density must contain finite non-negative values")
    steps = np.diff(frequencies)
    if np.any(steps < 0.0) or frequencies[-1] <= frequencies[0]:
        raise ValueError(
            "frequencies_hz must be non-decreasing with a positive frequency span"
        )
    return frequencies, amplitude


def _positive_segments(frequencies, amplitude):
    """Return strictly positive-width piecewise-linear segments."""
    steps = np.diff(frequencies)
    pos = steps > 0.0
    return (
        frequencies[:-1][pos],
        frequencies[1:][pos],
        amplitude[:-1][pos],
        amplitude[1:][pos],
        steps[pos],
    )


def _integrate_band_scalar(f0, f1, a0, a1, span, f_lo: float, f_hi: float) -> float:
    """Directly integrate ``a(f)^2`` over ``[f_lo, f_hi]`` without prefix-sum subtraction."""
    if f_hi <= f_lo or f_hi <= f0[0] or f_lo >= f1[-1]:
        return 0.0
    start = int(np.searchsorted(f1, f_lo, side="right"))
    stop = int(np.searchsorted(f0, f_hi, side="left"))
    if stop <= start:
        return 0.0
    s_f0 = f0[start:stop]
    s_f1 = f1[start:stop]
    s_a0 = a0[start:stop]
    s_a1 = a1[start:stop]
    s_span = span[start:stop]
    a = np.maximum(s_f0, f_lo)
    b = np.minimum(s_f1, f_hi)
    valid = b > a
    if not np.any(valid):
        return 0.0
    a, b = a[valid], b[valid]
    s_f0, s_f1 = s_f0[valid], s_f1[valid]
    s_a0, s_a1 = s_a0[valid], s_a1[valid]
    s_span = s_span[valid]
    aa = np.where(a == s_f0, s_a0, s_a0 + ((a - s_f0) / s_span) * (s_a1 - s_a0))
    ab = np.where(b == s_f1, s_a1, s_a0 + ((b - s_f0) / s_span) * (s_a1 - s_a0))
    pieces = (b - a) * (aa * aa + aa * ab + ab * ab) / 3.0
    return float(math.fsum(pieces))


def _integrate_band_grid(f0, f1, a0, a1, span, lo: np.ndarray, hi: np.ndarray) -> np.ndarray:
    """Directly integrate ``a(f)^2`` over each bin ``[lo[k], hi[k]]``."""
    out = np.zeros(lo.shape, dtype=np.float64)
    active = (hi > f0[0]) & (lo < f1[-1]) & (hi > lo)
    if not np.any(active):
        return out
    lo_a = lo[active]
    hi_a = hi[active]
    i_start = np.searchsorted(f1, lo_a, side="right")
    i_stop = np.searchsorted(f0, hi_a, side="left")
    out_active = np.zeros(lo_a.shape, dtype=np.float64)

    single = i_stop == i_start + 1
    if np.any(single):
        idx = i_start[single]
        a = np.maximum(lo_a[single], f0[idx])
        b = np.minimum(hi_a[single], f1[idx])
        aa = np.where(
            a == f0[idx],
            a0[idx],
            a0[idx] + ((a - f0[idx]) / span[idx]) * (a1[idx] - a0[idx]),
        )
        ab = np.where(
            b == f1[idx],
            a1[idx],
            a0[idx] + ((b - f0[idx]) / span[idx]) * (a1[idx] - a0[idx]),
        )
        out_active[single] = np.maximum(b - a, 0.0) * (aa * aa + aa * ab + ab * ab) / 3.0

    multi_indices = np.flatnonzero(i_stop > i_start + 1)
    for k in multi_indices:
        s0, s1 = int(i_start[k]), int(i_stop[k])
        sf0, sf1 = f0[s0:s1], f1[s0:s1]
        sa0, sa1 = a0[s0:s1], a1[s0:s1]
        sspan = span[s0:s1]
        a = np.maximum(sf0, lo_a[k])
        b = np.minimum(sf1, hi_a[k])
        valid = b > a
        if not np.any(valid):
            continue
        a, b = a[valid], b[valid]
        sf0, sf1 = sf0[valid], sf1[valid]
        sa0, sa1 = sa0[valid], sa1[valid]
        sspan = sspan[valid]
        aa = np.where(a == sf0, sa0, sa0 + ((a - sf0) / sspan) * (sa1 - sa0))
        ab = np.where(b == sf1, sa1, sa0 + ((b - sf0) / sspan) * (sa1 - sa0))
        out_active[k] = math.fsum((b - a) * (aa * aa + aa * ab + ab * ab) / 3.0)

    out[active] = out_active
    return out


def integrate_band_power(frequencies_hz, density, f_lo: float, f_hi: float) -> float:
    """Directly integrate ``density(f)^2`` over ``[f_lo, f_hi]``.

    Each piecewise-linear spectral segment is clipped to ``[f_lo, f_hi]`` and
    integrated analytically via ``(b - a) / 3 * (A(a)^2 + A(a) A(b) + A(b)^2)``
    without subtracting global cumulative prefix sums.
    """
    if isinstance(f_lo, bool) or isinstance(f_hi, bool):
        raise ValueError("f_lo and f_hi must be finite real numbers")
    lo = float(f_lo)
    hi = float(f_hi)
    if not math.isfinite(lo) or not math.isfinite(hi):
        raise ValueError("f_lo and f_hi must be finite real numbers")
    frequencies, amplitude = _validate_spectrum(frequencies_hz, density)
    f0, f1, a0, a1, span = _positive_segments(frequencies, amplitude)
    return _integrate_band_scalar(f0, f1, a0, a1, span, lo, hi)


def band_power(frequencies_hz, density):
    """Function giving the power of the spectrum from zero to a frequency.

    frequencies_hz : non-decreasing non-negative finite frequencies [Hz],
        spanning a positive frequency range (repeated adjacent frequencies may
        represent step discontinuities).
    density : non-negative finite one-sided amplitude spectral density at them
        [unit / sqrt(Hz)]; the spectrum is zero outside the frequencies given.

    The density is taken piecewise linear between the frequencies. The power
    of each piece (and any partial piece up to a query frequency) is its exact
    integral

        int a(f)^2 df = (f1 - f0) / 3 * (a0^2 + a0 a1 + a1^2),

    so a narrow triangular amplitude spectrum does not gain the 50 % that the
    trapezoid rule of the squared samples would add, and sub-node queries do
    not linearly interpolate the cumulative power.
    """
    frequencies, amplitude = _validate_spectrum(frequencies_hz, density)
    f0, f1, a0, a1, span = _positive_segments(frequencies, amplitude)
    f_min = float(frequencies[0])

    def _cumulative_at(frequency):
        freq_arr = np.asarray(frequency, dtype=np.float64)
        scalar = freq_arr.ndim == 0
        f = np.atleast_1d(freq_arr)
        out = np.empty_like(f, dtype=np.float64)
        nan_mask = np.isnan(f)
        out[nan_mask] = np.nan
        valid_mask = ~nan_mask
        if np.any(valid_mask):
            out[valid_mask] = [
                _integrate_band_scalar(f0, f1, a0, a1, span, f_min, float(val))
                for val in f[valid_mask]
            ]
        return float(out[0]) if scalar else out

    return _cumulative_at


def _fft_bin_edges(record: int, dt: float) -> np.ndarray:
    """Return a single shared monotonic array of ``rfft`` bin boundaries."""
    nyquist = 0.5 / float(dt)
    centres = np.fft.rfftfreq(record, d=dt)
    edges = np.empty(centres.size + 1, dtype=np.float64)
    edges[0] = 0.0
    edges[1:-1] = np.minimum(0.5 * (centres[:-1] + centres[1:]), nyquist)
    edges[-1] = nyquist
    return edges


def noise_from_branches(branches, bins, dt, generator):
    """One realisation of Gaussian noise summed across independent spectral branches.

    Each branch ``(frequencies_hz, density)`` is clipped and analytically
    integrated over every FFT bin ``[edges[k], edges[k + 1]]`` using a single
    shared monotonic boundary array ``edges`` without prefix-sum subtraction or
    merging overlapping branches into one density.
    """
    record = RECORD * bins
    edges = _fft_bin_edges(record, dt)
    lo = edges[:-1]
    hi = edges[1:]
    in_band = np.zeros(lo.shape, dtype=np.float64)
    for frequencies_hz, density in branches:
        frequencies, amplitude = _validate_spectrum(frequencies_hz, density)
        f0, f1, a0, a1, span = _positive_segments(frequencies, amplitude)
        in_band += _integrate_band_grid(f0, f1, a0, a1, span, lo, hi)
    # numpy's inverse transform of a one-sided spectrum X gives the variance
    # 4 <Re X^2> / record^2 at an inner frequency and <X^2> / record^2 at the
    # constant and at the highest frequency
    sigma = record * np.sqrt(in_band) / 2
    spectrum = generator.normal(0.0, sigma) + 1j * generator.normal(0.0, sigma)
    spectrum[0] = generator.normal(0.0, record * np.sqrt(in_band[0]))
    if record % 2 == 0:
        spectrum[-1] = generator.normal(0.0, record * np.sqrt(in_band[-1]))
    return np.fft.irfft(spectrum, n=record)[:bins]


def noise_from_spectrum(frequencies_hz, density, bins, dt, generator):
    """One realisation of the noise on `bins` time bins of width dt [s], in
    the unit of the density.

    The noise is stationary and Gaussian. It is made on a record RECORD times
    longer than the waveform, of which the waveform is the beginning: each
    frequency of the record gets the power the spectrum has around it, and
    the constant gets the power below the lowest one, so a waveform carries
    the slow part of the noise as an offset that differs from event to event.

    generator : numpy random Generator.
    """
    return noise_from_branches([(frequencies_hz, density)], bins, dt, generator)
