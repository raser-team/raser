"""Noise of a given spectrum on the time bins of a waveform."""

import numpy as np

# the record the noise is made on is this many times longer than the waveform,
# so that frequencies far below one over its length are in it
RECORD = 256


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
    frequencies_hz = np.asarray(frequencies_hz, dtype=np.float64)
    amplitude = np.asarray(density, dtype=np.float64)
    if (
        frequencies_hz.ndim != 1
        or amplitude.ndim != 1
        or frequencies_hz.shape != amplitude.shape
    ):
        raise ValueError(
            "frequencies_hz and density must be one-dimensional arrays of equal length"
        )
    if frequencies_hz.size < 2:
        raise ValueError("A noise spectrum needs at least two frequencies")
    if not np.all(np.isfinite(frequencies_hz)) or np.any(frequencies_hz < 0.0):
        raise ValueError(
            "frequencies_hz must contain finite non-negative values"
        )
    if not np.all(np.isfinite(amplitude)) or np.any(amplitude < 0.0):
        raise ValueError("density must contain finite non-negative values")
    steps = np.diff(frequencies_hz)
    if np.any(steps < 0.0) or frequencies_hz[-1] <= frequencies_hz[0]:
        raise ValueError(
            "frequencies_hz must be non-decreasing with a positive frequency span"
        )
    left, right = amplitude[:-1], amplitude[1:]
    cumulative = np.concatenate(
        ([0.0], np.cumsum(steps * (left * left + left * right + right * right) / 3.0))
    )

    def _cumulative_at(frequency):
        freq_arr = np.asarray(frequency, dtype=np.float64)
        scalar = freq_arr.ndim == 0
        f = np.atleast_1d(freq_arr)
        out = np.empty_like(f, dtype=np.float64)
        nan_mask = np.isnan(f)
        low_mask = f <= frequencies_hz[0]
        high_mask = f >= frequencies_hz[-1]
        mid_mask = (~low_mask) & (~high_mask) & (~nan_mask)
        out[low_mask] = 0.0
        out[high_mask] = cumulative[-1]
        out[nan_mask] = np.nan
        if np.any(mid_mask):
            fm = f[mid_mask]
            idx = np.searchsorted(frequencies_hz, fm, side="right") - 1
            f0 = frequencies_hz[idx]
            f1 = frequencies_hz[idx + 1]
            a0 = amplitude[idx]
            a1 = amplitude[idx + 1]
            df = fm - f0
            af = a0 + (df / (f1 - f0)) * (a1 - a0)
            out[mid_mask] = cumulative[idx] + df * (a0 * a0 + a0 * af + af * af) / 3.0
        return float(out[0]) if scalar else out

    return _cumulative_at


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
    record = RECORD * bins
    step_hz = 1.0 / (record * dt)
    centres = np.fft.rfftfreq(record, d=dt)
    power = band_power(frequencies_hz, density)
    # power between the edges half a step below and above each frequency
    in_band = power(centres + step_hz / 2) - power(np.maximum(centres - step_hz / 2, 0))
    # numpy's inverse transform of a one-sided spectrum X gives the variance
    # 4 <Re X^2> / record^2 at an inner frequency and <X^2> / record^2 at the
    # constant and at the highest frequency
    sigma = record * np.sqrt(in_band) / 2
    spectrum = generator.normal(0.0, sigma) + 1j * generator.normal(0.0, sigma)
    spectrum[0] = generator.normal(0.0, record * np.sqrt(in_band[0]))
    if record % 2 == 0:
        spectrum[-1] = generator.normal(0.0, record * np.sqrt(in_band[-1]))
    return np.fft.irfft(spectrum, n=record)[:bins]
