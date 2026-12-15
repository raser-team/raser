"""Noise of a given spectrum on the time bins of a waveform."""

import numpy as np

# the record the noise is made on is this many times longer than the waveform,
# so that frequencies far below one over its length are in it
RECORD = 256


def fft_bin_edges(bins, dt):
    """Edges [Hz] of the extended real FFT, including DC and Nyquist."""
    if bins <= 0 or not np.isfinite(dt) or dt <= 0:
        raise ValueError("Noise synthesis needs positive bins and a finite positive dt")
    nyquist = 0.5 / dt
    half_record = RECORD * bins // 2
    interior = np.arange(0.5, half_record) * (nyquist / half_record)
    return np.concatenate(([0.0], interior, [nyquist]))


def power_spectrum(frequencies_hz, density):
    """Validate a one-sided amplitude spectrum and square its sampled values."""
    frequencies = np.asarray(frequencies_hz, dtype=np.float64)
    values = np.asarray(density, dtype=np.float64)
    if frequencies.ndim != 1 or frequencies.shape != values.shape:
        raise ValueError("Frequencies and density must be equally sized 1-D arrays")
    if (
        frequencies.size < 2
        or not np.isfinite(frequencies).all()
        or frequencies[0] < 0
        or np.any(np.diff(frequencies) <= 0)
    ):
        raise ValueError(
            "A noise spectrum needs increasing non-negative finite frequencies"
        )
    if not np.isfinite(values).all() or np.any(values < 0):
        raise ValueError("Noise density must be finite and non-negative")
    return frequencies, values**2


def band_power(frequencies_hz, power_density, edges_hz, cutoff_hz=np.inf):
    """Integrate a piecewise-linear PSD within each interval of ordered edges."""
    low = max(frequencies_hz[0], edges_hz[0])
    high = min(frequencies_hz[-1], edges_hz[-1], cutoff_hz)
    count = len(edges_hz) - 1
    if low >= high:
        return np.zeros(count)
    # Each segment of the combined grid lies in one FFT bin and one PSD interval.
    spectrum_inner = frequencies_hz[(frequencies_hz > low) & (frequencies_hz < high)]
    bin_inner = edges_hz[(edges_hz > low) & (edges_hz < high)]
    points = np.unique(np.concatenate(([low], bin_inner, spectrum_inner, [high])))
    levels = np.interp(points, frequencies_hz, power_density)
    areas = np.diff(points) * (levels[:-1] / 2 + levels[1:] / 2)
    indices = np.searchsorted(edges_hz, points[:-1], side="right") - 1
    return np.bincount(indices, weights=areas, minlength=count)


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
    frequencies, power_density = power_spectrum(frequencies_hz, density)
    in_band = band_power(frequencies, power_density, fft_bin_edges(bins, dt))
    return noise_from_bin_power(in_band, bins, generator)


def noise_from_bin_power(in_band, bins, generator):
    """Draw a waveform from the one-sided FFT bin powers of an extended record."""
    record = RECORD * bins
    # numpy's inverse transform of a one-sided spectrum X gives the variance
    # 4 <Re X^2> / record^2 at an inner frequency and <X^2> / record^2 at the
    # constant and at the highest frequency
    sigma = record * np.sqrt(in_band) / 2
    spectrum = generator.normal(0.0, sigma) + 1j * generator.normal(0.0, sigma)
    spectrum[0] = generator.normal(0.0, record * np.sqrt(in_band[0]))
    if record % 2 == 0:
        spectrum[-1] = generator.normal(0.0, record * np.sqrt(in_band[-1]))
    return np.fft.irfft(spectrum, n=record)[:bins].copy()
