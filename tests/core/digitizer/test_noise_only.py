import math

import numpy as np
import pytest
from scipy.integrate import trapezoid

from raser.core.digitizer.noise_only import (
    noise_codes,
    noise_only_channels,
    sampled_density,
)
from raser.core.digitizer.quantize import to_volts
from raser.core.digitizer.settings import DigitizerSettings
from raser.core.readout.spectral_noise import band_power


def test_white_noise_power_after_brickwall_filter():
    frequencies = np.linspace(0.0, 20e9, 1001)
    density = np.full_like(frequencies, 2e-6)
    sampled, result = sampled_density(frequencies, density, "brickwall", 2e9, 8e9)
    expected = density[0] ** 2 * 2e9
    assert trapezoid(result**2, sampled) == pytest.approx(expected, rel=2e-3)


def test_sparse_spectrum_with_a_narrow_brickwall_keeps_its_power():
    # S = 1 from 1 kHz to 500 MHz; only 1 kHz ... 2 kHz passes the filter
    frequencies = np.array([1e3, 5e8])
    density = np.array([1.0, 1.0])
    sampled, result = sampled_density(frequencies, density, "brickwall", 2e3, 1e9)

    assert trapezoid(result**2, sampled) == pytest.approx(1e3, rel=2e-3)


def test_a_band_that_only_touches_the_brickwall_has_no_power():
    # the input band starts at the cutoff and the sampling rate equals it:
    # the passband has zero width, so the folded power is exactly zero
    frequencies = np.array([8.0, 9.0])
    density = np.array([1.0, 1.0])

    sampled, result = sampled_density(frequencies, density, "brickwall", 8.0, 8.0)

    assert not np.any(result)
    assert trapezoid(result**2, sampled) == 0.0


def test_band_power_integrates_the_square_of_a_triangle_exactly():
    # a triangular amplitude spectrum: the trapezoid rule of the squared
    # samples gives 1, while the exact integral of the squared interpolant
    # is 2/3, the 50 % overestimate of the review
    frequencies = np.array([0.0, 1.0, 2.0])
    density = np.array([0.0, 1.0, 0.0])

    cumulative = band_power(frequencies, density)

    assert trapezoid(density**2, frequencies) == pytest.approx(1.0)
    assert cumulative(2.0) - cumulative(0.0) == pytest.approx(2.0 / 3.0)


def test_none_response_keeps_high_frequency_line_in_sampling_band():
    frequencies = np.array([1.9e9, 2.0e9, 2.1e9])
    density = np.array([0.0, 1.0, 0.0])
    sampled, result = sampled_density(frequencies, density, "none", None, 8e9)
    assert sampled[np.argmax(result)] == 2e9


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
    sampled = sampled_density(
        frequencies,
        density,
        settings.response,
        settings.bandwidth_hz,
        1 / settings.period_s,
    )
    values = []
    for seed in range(12):
        codes, _ = noise_codes(
            sampled, 3000, settings.period_s, settings, np.random.default_rng(seed)
        )
        values.extend(to_volts(codes, settings.bits, settings.lsb_V, settings.offset_V))
    assert np.var(values) == pytest.approx(
        trapezoid(sampled[1] ** 2, sampled[0]), rel=0.05
    )


def test_noise_only_channel_selection():
    assert noise_only_channels([0.2, 3.0, 0.1], [1], 1.0) == [0, 2]
    assert noise_only_channels([0.2, 0.3], [], 0.25) == [0]
    assert noise_only_channels([0.0, 0.0, 5.0], [0], 1.0) == [1]


def _integral_of_squared_interpolant(frequencies, density):
    """Exact integral of the square of the piecewise-linear interpolant of a spectrum."""
    widths = np.diff(frequencies)
    left, right = density[:-1], density[1:]
    return float(np.sum(widths * (left**2 + left * right + right**2) / 3))


# Deliberate change that breaks the folding tests: the alias sum of equation (6)
# reduced to the term m = 0 only (nothing above the sampling Nyquist is folded).
# the brickwall edge falls inside one cell of the sampled grid, which the
# trapezoid rule of the check resolves to about one percent
@pytest.mark.parametrize(
    "bandwidth, kept, tolerance", [(None, 1.0, 1e-3), (6.0e9, 0.5, 2e-2)]
)
def test_a_band_between_half_and_full_sampling_rate_folds_and_conserves_power(
    bandwidth, kept, tolerance
):
    sampling_rate = 8e9
    low, width, level = 5.5e9, 1.0e9, 1e-6
    frequencies = np.linspace(0.0, 7e9, 1401)
    inside = (frequencies >= low) & (frequencies <= low + width)
    density = np.where(
        inside, level * np.sin(np.pi * (frequencies - low) / width) ** 2, 0.0
    )
    response = "none" if bandwidth is None else "brickwall"
    sampled, result = sampled_density(
        frequencies, density, response, bandwidth, sampling_rate
    )
    # integral of S^2 |H|^2 df over the input band; the band is symmetric about
    # 6 GHz, so a brickwall at 6 GHz keeps exactly half of it
    expected = level**2 * width * 3 / 8 * kept
    assert _integral_of_squared_interpolant(frequencies, density) == pytest.approx(
        level**2 * width * 3 / 8, rel=1e-4
    )
    assert trapezoid(result**2, sampled) == pytest.approx(expected, rel=tolerance)
    # the power of the input at f appears at fs - f, inside [1.5, 2.5] GHz
    folded = (sampled >= sampling_rate - low - width) & (sampled <= sampling_rate - low)
    assert trapezoid(result[folded] ** 2, sampled[folded]) == pytest.approx(
        trapezoid(result**2, sampled), rel=1e-9
    )
    if bandwidth is None:
        assert sampled[np.argmax(result)] == pytest.approx(
            sampling_rate - (low + width / 2), abs=2e6
        )


def test_overlapping_aliases_sum_branch_powers_exactly():
    folded = sampled_density([0.0, 4.0, 8.0], [0.0, 1.0, 1.0], "none", None, 8.0)
    assert folded.band_power(0.0, 4.0) == pytest.approx(16.0 / 3.0, rel=1e-15, abs=0.0)
    # 1-point FFT DC bin [0, fs / (2 * 256)] = [0, 1/64] Hz for fs = 8 Hz:
    # branch 0 contributes (1/64)^3 / 48 and branch 1 contributes 1/64.
    dc_hi = 8.0 / (2.0 * 256.0)
    expected_dc = (dc_hi**3) / 48.0 + dc_hi
    assert expected_dc == pytest.approx(0.0156250794728597, rel=1e-15, abs=0.0)
    assert folded.band_power(0.0, dc_hi) == pytest.approx(expected_dc, rel=1e-15, abs=0.0)


def test_jump_spectrum_of_one_ulp_keeps_full_power():
    upper = math.nextafter(1.0, math.inf)
    folded = sampled_density([1.0, upper], [1.0, 1.0], "none", None, 8.0)
    assert folded.band_power(0.0, 4.0) == pytest.approx(upper - 1.0, rel=1e-15, abs=0.0)

    e = math.ulp(1.0)
    freqs = [1.0, 1.0 + 3.0 * e, 1.0 + 3.0 * e, 2.0 - 3.0 * e, 2.0 - 3.0 * e, 2.0]
    amps = [0.0, 1.0, 0.0, 0.0, 1.0, 1.0]
    folded_narrow = sampled_density(freqs, amps, "none", None, 3.0)
    assert folded_narrow.band_power(0.0, 1.5) == pytest.approx(4.0 * e, rel=1e-15, abs=0.0)


def test_subnormal_sampling_rate_without_positive_nyquist_is_refused():
    with pytest.raises(ValueError, match="Nyquist"):
        sampled_density([0.0, 1.0], [1.0, 1.0], "none", None, 5e-324)
