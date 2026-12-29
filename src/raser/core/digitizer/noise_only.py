"""Direct sampling of stationary noise-only channels."""

from collections import OrderedDict
import math

import numpy as np

from raser.core.readout.spectral_noise import (
    RECORD,
    band_power,
    fft_bin_edges,
    noise_from_bin_power,
    power_spectrum,
)

from .bandwidth import response_values
from .quantize import quantize
from .settings import DigitizerSettings

_BIN_POWER_CACHE_LIMIT = 32


class _SampledPower:
    """Folded baseband PSD integrator with bounded per-(count, period) cache."""

    def __init__(self, frequencies, power_density, low, high, cutoff):
        self._frequencies = frequencies
        self._power_density = power_density
        self._low = low
        self._high = high
        self._cutoff = cutoff
        self._cache: OrderedDict[tuple[int, float], np.ndarray] = OrderedDict()

    def __call__(self, edges_hz):
        nyquist = edges_hz[-1]
        total = np.zeros(len(edges_hz) - 1)
        if self._low >= self._high:
            return total
        for zone in range(int(self._low / nyquist), int(self._high / nyquist) + 1):
            left, right = zone * nyquist, (zone + 1) * nyquist
            # Odd Nyquist zones are reflected, even zones are translated.
            reflected = zone % 2
            analogue_edges = right - edges_hz[::-1] if reflected else left + edges_hz
            analogue_edges[0], analogue_edges[-1] = left, right
            powers = band_power(
                self._frequencies, self._power_density, analogue_edges, self._cutoff
            )
            total += powers[::-1] if reflected else powers
        return total

    def bin_power(self, count, period):
        """Return cached folded bin powers for valid ``(count, period)``."""
        if (
            isinstance(count, (int, np.integer))
            and not isinstance(count, bool)
            and isinstance(period, (int, float, np.integer, np.floating))
            and not isinstance(period, bool)
            and count > 0
            and math.isfinite(float(period))
            and float(period) > 0.0
        ):
            key = (int(count), float(period))
            cached = self._cache.get(key)
            if cached is not None:
                self._cache.move_to_end(key)
                return cached
            powers = self(fft_bin_edges(key[0], key[1]))
            powers.flags.writeable = False
            if len(self._cache) >= _BIN_POWER_CACHE_LIMIT:
                self._cache.popitem(last=False)
            self._cache[key] = powers
            return powers
        return self(fft_bin_edges(count, period))


def prepare_sampled_power(frequencies_hz, density, response, bandwidth_hz):
    """Return a function integrating the folded power for baseband bin edges."""
    frequencies, power_density = power_spectrum(frequencies_hz, density)
    response_values(
        0.0, response, bandwidth_hz
    )  # validate the same response as sampling
    cutoff = np.inf if bandwidth_hz is None else float(bandwidth_hz)
    low, high = frequencies[0], min(frequencies[-1], cutoff)
    return _SampledPower(frequencies, power_density, low, high, cutoff)


def noise_volts(sampled_power, count, period, generator):
    """Draw one stationary noise-only waveform in volts."""
    if isinstance(sampled_power, _SampledPower):
        in_band = sampled_power.bin_power(count, period)
    else:
        in_band = sampled_power(fft_bin_edges(count, period))
    return noise_from_bin_power(in_band, count, generator)


def noise_codes(sampled_power, count, period, settings: DigitizerSettings, generator):
    """Draw and quantise one stationary noise-only waveform."""
    values = noise_volts(sampled_power, count, period, generator)
    codes, clipped = quantize(values[None, :], settings)
    return codes[0], int(clipped[0])


def noise_statistics(frequencies_hz, densities, settings: DigitizerSettings, period, counts):
    """Rms sigma [V] of the noise of each electrode as the digitizer samples
    it every ``period`` [s], from its spectrum (one row of ``densities``
    each), and the correlation rho of two neighbouring samples of a window
    of each of ``counts`` samples: with the folded power P_k of the FFT bin
    k of the record a window of K samples is drawn from (``noise_volts``,
    RECORD * K samples), sigma**2 = sum of P_k and rho = sum of
    P_k cos(2 pi k / (RECORD K)) / sigma**2 (Wiener-Khinchin). An electrode
    without noise power draws a constant 0: sigma 0, rho 1.

    Returns sigma, shape (electrodes,), and rho, shape (counts, electrodes)."""
    densities = np.atleast_2d(densities)
    sigma = np.zeros(len(densities))
    correlation = np.ones((len(counts), len(densities)))
    for place, density in enumerate(densities):
        sampled_power = prepare_sampled_power(
            frequencies_hz, density, settings.response, settings.bandwidth_hz
        )
        for row, count in enumerate(counts):
            power = sampled_power(fft_bin_edges(count, period))
            total = power.sum()
            sigma[place] = np.sqrt(total)
            if total > 0:
                correlation[row, place] = np.sum(np.cos(2 * np.pi * np.arange(len(power)) / (RECORD * count)) * power) / total
    return sigma, correlation


def baseline_rms(
    frequencies_hz, densities, settings: DigitizerSettings, period, counts, baseline
):
    """The standard deviation [V] of the mean of the first ``baseline``
    samples of a window of each of ``counts`` samples, per electrode, from
    the same folded powers P_k as ``noise_statistics``: the variance of the
    mean of N samples is sum of P_k sin(N w_k / 2)**2 / (N sin(w_k / 2))**2,
    w_k = 2 pi k / (RECORD K), the Fejer kernel of the autocovariance
    (Wiener-Khinchin), 1 at k = 0.

    Returns shape (counts, electrodes)."""
    densities = np.atleast_2d(densities)
    rms = np.zeros((len(counts), len(densities)))
    for place, density in enumerate(densities):
        sampled_power = prepare_sampled_power(
            frequencies_hz, density, settings.response, settings.bandwidth_hz
        )
        for row, count in enumerate(counts):
            power = sampled_power(fft_bin_edges(count, period))
            half = np.pi * np.arange(len(power)) / (RECORD * count)
            kernel = np.ones(len(power))
            kernel[1:] = (
                np.sin(baseline * half[1:]) / (baseline * np.sin(half[1:]))
            ) ** 2
            rms[row, place] = np.sqrt(np.sum(kernel * power))
    return rms
