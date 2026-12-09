import numpy as np
import pytest

from raser.core.digitizer.noise_only import (
    noise_codes,
    noise_only_channels,
    prepare_sampled_power,
)
from raser.core.digitizer.quantize import to_volts
from raser.core.digitizer.settings import DigitizerSettings
from raser.core.readout.spectral_noise import fft_bin_edges


def test_white_noise_power_after_brickwall_filter():
    frequencies = np.linspace(0.0, 20e9, 1001)
    density = np.full_like(frequencies, 2e-6)
    sampled = prepare_sampled_power(frequencies, density, "brickwall", 2e9)
    result = sampled(fft_bin_edges(16, 1 / 8e9))
    expected = density[0] ** 2 * 2e9
    assert result.sum() == pytest.approx(expected, rel=1e-12)


def test_none_response_keeps_high_frequency_line_in_sampling_band():
    frequencies = np.array([1.9e9, 2.0e9, 2.1e9])
    density = np.array([0.0, 1.0, 0.0])
    edges = fft_bin_edges(16, 1 / 8e9)
    result = prepare_sampled_power(frequencies, density, "none", None)(edges)
    assert edges[np.argmax(result)] < 2e9 < edges[np.argmax(result) + 1]


def test_noise_codes_have_spectrum_power():
    settings = DigitizerSettings.from_component(
        "test",
        {
            "channels": 1,
            "bits": 14,
            "max_sampling_rate_GSps": 20,
            "response": "brickwall",
            "aperture_jitter_ps": 0,
            "bandwidth_GHz": 1,
            "sampling_rate_GSps": 4,
            "full_scale_V": 10,
            "offset_V": 0,
        },
    )
    frequencies = np.linspace(0.0, 8e9, 1001)
    density = np.full_like(frequencies, 1e-5)
    sampled = prepare_sampled_power(
        frequencies, density, settings.response, settings.bandwidth_hz
    )
    values = []
    for seed in range(12):
        codes, _ = noise_codes(
            sampled, 3000, settings.period_s, settings, np.random.default_rng(seed)
        )
        values.extend(to_volts(codes, settings.bits, settings.lsb_V, settings.offset_V))
    assert np.var(values) == pytest.approx(density[0] ** 2 * 1e9, rel=0.05)


def test_noise_only_channel_selection():
    assert noise_only_channels([0.2, 3.0, 0.1], [1], 1.0) == [0, 2]
    assert noise_only_channels([0.2, 0.3], [], 0.25) == [0]
    assert noise_only_channels([0.0, 0.0, 5.0], [0], 1.0) == [1]


# Deliberate change that breaks the folding tests: the alias sum of equation (6)
# reduced to the term m = 0 only (nothing above the sampling Nyquist is folded).
@pytest.mark.parametrize("bandwidth, kept", [(None, 1.0), (6.0e9, 0.5)])
def test_a_band_between_half_and_full_sampling_rate_folds_and_conserves_power(
    bandwidth, kept
):
    sampling_rate = 8e9
    low, width, level = 5.5e9, 1.0e9, 1e-6
    frequencies = np.linspace(0.0, 7e9, 1401)
    inside = (frequencies >= low) & (frequencies <= low + width)
    density = np.where(
        inside, level * np.sin(np.pi * (frequencies - low) / width) ** 2, 0.0
    )
    response = "none" if bandwidth is None else "brickwall"
    edges = fft_bin_edges(16, 1 / sampling_rate)
    result = prepare_sampled_power(frequencies, density, response, bandwidth)(edges)
    # integral of S^2 |H|^2 df over the input band; the band is symmetric about
    # 6 GHz, so a brickwall at 6 GHz keeps exactly half of it
    expected = level**2 * width * 3 / 8 * kept
    assert result.sum() == pytest.approx(expected, rel=1e-12)
    # the power of the input at f appears at fs - f, inside [1.5, 2.5] GHz
    outside = (edges[1:] <= sampling_rate - low - width) | (
        edges[:-1] >= sampling_rate - low
    )
    assert result[outside].sum() == pytest.approx(0, abs=1e-16)
    if bandwidth is None:
        peak = sampling_rate - (low + width / 2)
        assert edges[np.argmax(result)] < peak < edges[np.argmax(result) + 1]


@pytest.mark.parametrize(
    "bandwidth, expected",
    [(10.25, [8, 12, 3, 6, 8]), (1, [0, 0, 0, 0, 0])],
)
def test_multiple_alias_branches_add_without_leaking_at_band_edges(bandwidth, expected):
    # A flat 4 V²/Hz spectrum. [1, 2] in baseband receives three 1 Hz
    # contributions from [1, 2], [6, 7] and [9, 10] when B = 10.25 Hz.
    sampled = prepare_sampled_power([1, 11], [2, 2], "brickwall", bandwidth)
    powers = sampled(np.array([0, 1, 2, 2.25, 3, 4]))
    np.testing.assert_array_equal(powers, expected)
    assert powers.sum() == 4 * (bandwidth - 1)
