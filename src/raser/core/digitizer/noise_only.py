"""Direct sampling of stationary noise-only channels."""

import numpy as np

from raser.core.readout.spectral_noise import (
    band_power,
    fft_bin_edges,
    noise_from_bin_power,
    power_spectrum,
)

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


def prepare_sampled_power(frequencies_hz, density, response, bandwidth_hz):
    """Return a function integrating the folded power for baseband bin edges."""
    frequencies, power_density = power_spectrum(frequencies_hz, density)
    response_values(
        0.0, response, bandwidth_hz
    )  # validate the same response as sampling
    cutoff = np.inf if bandwidth_hz is None else float(bandwidth_hz)
    low, high = frequencies[0], min(frequencies[-1], cutoff)

    def sampled_power(edges_hz):
        nyquist = edges_hz[-1]
        total = np.zeros(len(edges_hz) - 1)
        if low >= high:
            return total
        for zone in range(int(low / nyquist), int(high / nyquist) + 1):
            left, right = zone * nyquist, (zone + 1) * nyquist
            # Odd Nyquist zones are reflected, even zones are translated.
            reflected = zone % 2
            analogue_edges = right - edges_hz[::-1] if reflected else left + edges_hz
            analogue_edges[0], analogue_edges[-1] = left, right
            powers = band_power(frequencies, power_density, analogue_edges, cutoff)
            total += powers[::-1] if reflected else powers
        return total

    return sampled_power


def noise_volts(sampled_power, count, period, generator):
    """Draw one stationary noise-only waveform in volts."""
    in_band = sampled_power(fft_bin_edges(count, period))
    return noise_from_bin_power(in_band, count, generator)


def noise_codes(sampled_power, count, period, settings: DigitizerSettings, generator):
    """Draw and quantise one stationary noise-only waveform."""
    values = noise_volts(sampled_power, count, period, generator)
    codes, clipped = quantize(values[None, :], settings)
    return codes[0], int(clipped[0])
