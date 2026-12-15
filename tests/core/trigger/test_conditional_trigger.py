"""Edge triggers on noise-only windows by discrete 1/K conditional sampling."""

from dataclasses import replace
from fractions import Fraction
import copy
import math
import sys
import time
from typing import Any

import numpy as np
import pytest
from numpy.polynomial.legendre import leggauss
from scipy.stats import norm

from raser.core.analysis import pairs
from raser.core.digitizer.conditional_noise import (
    sample_conditional_noise_volts,
    stationary_autocovariance,
)
from raser.core.digitizer.noise_only import prepare_sampled_power
from raser.core.digitizer.quantize import quantize, to_volts
from raser.core.digitizer.settings import DigitizerSettings
from raser.core.readout.spectral_noise import fft_bin_edges, noise_from_bin_power
from raser.core.readout.waveforms import EventWaveforms, Waveforms
from raser.core.reconstruction.event_table import event_table
from raser.core.trigger.conditional import (
    _quantized_analog_threshold,
    code_level,
    sample_conditional_triggered_noise,
    weighted_conditional_mean,
    weighted_mean_and_se,
)
from raser.core.trigger.crossing import first_crossing

PERIOD = 62.5e-12
FREQUENCIES = np.array([1e3, 1e9, 3e9, 8e9])
DENSITY = np.array([4e-8, 4e-8, 3e-8, 1e-9])  # V/sqrt(Hz), sigma about 2.4 mV
SETTINGS = DigitizerSettings(4, 10, 16.0, "brickwall", 6.0, 0.15, 16.0, 0.04, -0.01)
BITS, LSB, OFFSET = 10, 0.04 / 1024, -0.01


def powers(bins):
    sampled = prepare_sampled_power(FREQUENCIES, DENSITY, "brickwall", 6e9)
    return sampled(fft_bin_edges(bins, PERIOD))


def sigma(bins=16):
    return math.sqrt(stationary_autocovariance(powers(bins), bins)[0])


def draw(level, slope, n_draws, seed, bins=16, **changes):
    arguments: dict[str, Any] = dict(enabled=True, range_from="config")
    arguments.update(changes)
    return sample_conditional_triggered_noise(
        FREQUENCIES,
        DENSITY,
        bins,
        PERIOD,
        SETTINGS,
        level,
        slope,
        n_draws,
        np.random.default_rng(seed),
        **arguments,
    )


def free_volts(bins, n_draws, seed, scale=1.0):
    generator = np.random.default_rng(seed)
    power = powers(bins)
    analog = scale * np.array(
        [noise_from_bin_power(power, bins, generator) for _ in range(n_draws)]
    )
    codes, _ = quantize(analog, SETTINGS)
    return analog, to_volts(codes, BITS, LSB, OFFSET)


def bivariate_sf(a, b, rho, nodes=48):
    """P(Z1 >= a, Z2 >= b) of standard normals with correlation rho (Plackett)."""
    x, w = leggauss(nodes)
    half = 0.5 * np.arcsin(rho)
    theta = half[:, None] * (x[None, :] + 1.0)
    r, c2 = np.sin(theta), np.cos(theta) ** 2
    exponent = -(a * a - 2.0 * r * a * b + b * b) / (2.0 * c2)
    return norm.sf(a) * norm.sf(b) + half / (2 * np.pi) * np.sum(
        np.exp(exponent) * w, axis=1
    )


def edge_bounds(bins, threshold):
    """Exact bounds of P(exists j >= 1: Z_{j-1} < u <= Z_j) of the analog noise."""
    lags = stationary_autocovariance(powers(bins), bins)
    z = threshold / math.sqrt(lags[0])
    rho = lags / lags[0]
    p = norm.sf(z)
    pairs_ = sum(
        (bins - lag) * bivariate_sf(z, z, np.array([rho[lag]]))[0]
        for lag in range(1, bins)
    )
    upper = (bins - 1) * (p - bivariate_sf(z, z, np.array([rho[1]]))[0])
    return bins * p - pairs_ - p, upper


@pytest.mark.parametrize(
    "level, settings, changes, message",
    [
        (-0.005, SETTINGS, dict(enabled=False), "off by default"),
        (-0.005, SETTINGS, dict(range_from="waveforms"), "range_from 'config'"),
        (-0.005, SETTINGS, dict(range_from="none"), "range_from 'config'"),
        (
            -0.005,
            DigitizerSettings(4, 10, 16.0, "brickwall", 6.0, 0.15, 16.0, None, None),
            {},
            "full_scale_V",
        ),
        (None, SETTINGS, {}, "5-sigma"),
        (math.nan, SETTINGS, {}, "level_V must be finite"),
        (True, SETTINGS, {}, "level_V must be a real number"),
        (
            -0.005,
            DigitizerSettings(
                None, None, None, "none", None, 0.0, None, None, None, ideal=True
            ),
            {},
            "ideal",
        ),
    ],
)
def test_hard_rejections(level, settings, changes, message):
    arguments: dict[str, Any] = dict(enabled=True, range_from="config")
    arguments.update(changes)
    with pytest.raises(ValueError, match=message):
        sample_conditional_triggered_noise(
            FREQUENCIES,
            DENSITY,
            16,
            PERIOD,
            settings,
            level,
            "falling",
            4,
            np.random.default_rng(0),
            **arguments,
        )


def test_off_by_default_and_checked_first():
    ideal = DigitizerSettings(
        None, None, None, "none", None, 0.0, None, None, None, ideal=True
    )
    with pytest.raises(ValueError, match="off by default"):
        sample_conditional_triggered_noise(
            FREQUENCIES,
            DENSITY,
            16,
            PERIOD,
            ideal,
            None,
            "falling",
            4,
            np.random.default_rng(0),
        )
    with pytest.raises(ValueError, match="range_from 'config'"):
        sample_conditional_triggered_noise(
            FREQUENCIES,
            DENSITY,
            16,
            PERIOD,
            SETTINGS,
            None,
            "falling",
            4,
            np.random.default_rng(0),
            enabled=True,
        )


@pytest.mark.parametrize("enabled", ["False", "0", 1, 2, math.nan, np.bool_(True)])
def test_only_the_literal_true_enables(enabled):
    generator = np.random.default_rng(1)
    before = copy.deepcopy(generator.bit_generator.state)
    with pytest.raises(ValueError, match="off by default"):
        sample_conditional_triggered_noise(
            FREQUENCIES,
            DENSITY,
            2,
            PERIOD,
            SETTINGS,
            -0.005,
            "falling",
            2,
            generator,
            enabled=enabled,
            range_from="config",
        )
    assert generator.bit_generator.state == before


def test_missing_offset_is_rejected():
    no_offset = copy.copy(SETTINGS)
    object.__setattr__(no_offset, "offset_V", None)
    with pytest.raises(ValueError, match="offset_V"):
        sample_conditional_triggered_noise(
            FREQUENCIES,
            DENSITY,
            16,
            PERIOD,
            no_offset,
            -0.005,
            "falling",
            4,
            np.random.default_rng(0),
            enabled=True,
            range_from="config",
        )


@pytest.mark.parametrize(
    "slope, bins, period, n_draws, t0_s",
    [
        ("both", 16, PERIOD, 4, 0.0),
        ([], 16, PERIOD, 4, 0.0),
        ("falling", 1, PERIOD, 4, 0.0),
        ("falling", 16, 0.0, 4, 0.0),
        ("falling", 16, PERIOD, 0, 0.0),
        ("falling", 16, True, 4, 0.0),
        ("falling", 16, np.timedelta64(1, "ns"), 4, 0.0),
        ("falling", True, PERIOD, 4, 0.0),
        ("falling", 16, PERIOD, True, 0.0),
        ("falling", 16, PERIOD, 4, True),
        ("falling", 16, PERIOD, 4, math.nan),
    ],
)
def test_bad_arguments_are_rejected(slope, bins, period, n_draws, t0_s):
    with pytest.raises(ValueError):
        sample_conditional_triggered_noise(
            FREQUENCIES,
            DENSITY,
            bins,
            period,
            SETTINGS,
            -0.005,
            slope,
            n_draws,
            np.random.default_rng(0),
            enabled=True,
            range_from="config",
            t0_s=t0_s,
        )


@pytest.mark.parametrize(
    "bits, lsb, offset", [(10, LSB, OFFSET), (3, 0.25, 0.1), (12, 1e-4, -0.2)]
)
def test_code_level_equals_the_analysis_code_level(bits, lsb, offset):
    half = (1 << (bits - 1)) * lsb
    levels = np.concatenate(
        (
            np.linspace(offset - 1.2 * half, offset + 1.2 * half, 1501),
            to_volts(np.arange(1 << bits), bits, lsb, offset),
        )
    )
    for slope in ("rising", "falling"):
        for level in levels:
            assert code_level(level, slope, bits, lsb, offset) == pairs.code_level(
                level, slope, bits, lsb, offset
            )


@pytest.mark.parametrize(
    "arguments",
    [
        ("rising", "x", 10, LSB, OFFSET),
        (0.0, "up", 10, LSB, OFFSET),
        (0.0, [], 10, LSB, OFFSET),
        (0.0, "rising", 0, LSB, OFFSET),
        (0.0, "rising", 10, -LSB, OFFSET),
        (0.0, "rising", 10, LSB, math.inf),
        (math.nan, "rising", 10, LSB, OFFSET),
        (False, "rising", 10, LSB, OFFSET),
        (0.0, "rising", 16, LSB, OFFSET),
        (0.0, "rising", True, LSB, OFFSET),
        (0.0, "rising", 10, None, OFFSET),
        (0.0, "rising", 10, LSB, True),
    ],
)
def test_code_level_rejects_bad_arguments(arguments):
    level, slope, bits, lsb, offset = arguments
    with pytest.raises(ValueError):
        code_level(level, slope, bits, lsb, offset)


def code_trigger(window, level, slope):
    codes, _ = quantize(np.array([window]), SETTINGS)
    volts = to_volts(codes, BITS, LSB, OFFSET)[0]
    return first_crossing(volts, level, slope, 0.0, 1.0) is not None


@pytest.mark.parametrize(
    "slope, level, window, triggers, nominal_k",
    [
        ("rising", 0.0, [-0.001, -1e-19], True, 0),
        (
            "rising",
            0.005,
            [-0.030039062499999998, 0.004999999999999998],
            True,
            0,
        ),
        (
            "falling",
            -0.0020117187500000005,
            [0.0100390625, -0.0019921875000000005],
            True,
            0,
        ),
        ("falling", -0.0077933040393108974, [0.0, -0.0078125], False, 1),
    ],
)
def test_the_sampling_boundary_is_that_of_the_float_adc(
    slope, level, window, triggers, nominal_k
):
    # two-sample windows where the nominal edge of code_level and the float
    # quantize disagree; the sampling boundary counts K by the real codes
    sign = 1.0 if slope == "rising" else -1.0
    z = sign * np.array(window)
    nominal = code_level(level, slope, BITS, LSB, OFFSET)
    threshold = _quantized_analog_threshold(level, slope, SETTINGS)
    assert nominal is not None and threshold is not None
    assert code_trigger(window, level, slope) is triggers
    assert np.sum(z >= nominal) == nominal_k
    assert np.sum(z >= threshold) == int(triggers)
    assert abs(threshold - nominal) <= 4 * np.spacing(max(abs(nominal), 0.01))


def test_the_sampling_boundary_splits_the_codes_at_every_level():
    # every code midpoint and 0 V, both slopes: the second sample just below,
    # at and just above u after a first sample beyond the other rail
    levels = np.append(to_volts(np.arange(1 << BITS), BITS, LSB, OFFSET), 0.0)
    windows, expected, cases = [], [], []
    for slope, sign in (("rising", 1.0), ("falling", -1.0)):
        for level in levels:
            threshold = _quantized_analog_threshold(float(level), slope, SETTINGS)
            if threshold is None:
                continue
            for z in (
                np.nextafter(threshold, -np.inf),
                threshold,
                np.nextafter(threshold, np.inf),
            ):
                windows.append([-sign, sign * z])
                expected.append(z >= threshold)
                cases.append((float(level), slope))
    codes, _ = quantize(np.array(windows), SETTINGS)
    volts = to_volts(codes, BITS, LSB, OFFSET)
    found = [
        first_crossing(row, level, slope, 0.0, 1.0) is not None
        for row, (level, slope) in zip(volts, cases)
    ]
    assert len(found) == 3 * 2 * 1024
    assert found == expected


def test_scaled_noise_at_zero_volts_triggers_as_the_float_adc_does():
    # sigma = h, half the float spacing at 0.01 V: rounding in quantize moves
    # the 0 V edge to about -1 sigma, so the nominal u = 0 would miss most
    # triggers
    h = np.spacing(0.01) / 2
    scale = h / sigma(2)
    batch = sample_conditional_triggered_noise(
        FREQUENCIES,
        scale * DENSITY,
        2,
        PERIOD,
        SETTINGS,
        0.0,
        "rising",
        6000,
        np.random.default_rng(9521),
        enabled=True,
        range_from="config",
    )
    lags = scale**2 * stationary_autocovariance(powers(2), 2)
    assert batch.analog_threshold_V is not None
    a = batch.analog_threshold_V / math.sqrt(lags[0])
    assert -1.01 < a < -0.99
    exact = norm.sf(a) - bivariate_sf(a, a, np.array([lags[1] / lags[0]]))[0]
    assert np.all(batch.exceedance_counts[batch.triggered] >= 1)
    assert abs(batch.trigger_probability - exact) < 4 * batch.trigger_probability_se
    assert exact > 0.07


class _BudgetedGenerator:
    """Wrap a NumPy Generator with a strict draw budget so runaway rejection
    loops fail immediately instead of hanging."""

    def __init__(self, seed: int, budget: int):
        self._rng = np.random.default_rng(seed)
        self._remaining = budget

    def _spend(self) -> None:
        self._remaining -= 1
        if self._remaining < 0:
            raise RuntimeError("random draw budget exhausted")

    def random(self):
        self._spend()
        return self._rng.random()

    def exponential(self, scale=1.0):
        self._spend()
        return self._rng.exponential(scale)

    def integers(self, low, high=None):
        self._spend()
        return self._rng.integers(low, high)

    def normal(self, loc=0.0, scale=1.0, size=None):
        self._spend()
        return self._rng.normal(loc, scale, size=size)


def test_a_threshold_beyond_the_root_of_the_float_range_returns():
    scale = 0.005 / sigma(2) / 1.6e154
    generator: Any = _BudgetedGenerator(1, budget=200)
    start = time.perf_counter()
    batch = sample_conditional_triggered_noise(
        FREQUENCIES,
        scale * DENSITY,
        2,
        PERIOD,
        SETTINGS,
        -0.005,
        "falling",
        3,
        generator,
        enabled=True,
        range_from="config",
    )
    assert time.perf_counter() - start < 1.0
    lags = stationary_autocovariance(scale**2 * powers(2), 2)
    assert batch.analog_threshold_V is not None
    assert batch.analog_threshold_V / math.sqrt(lags[0]) > 1e154
    assert np.all(np.isfinite(to_volts(batch.codes, BITS, LSB, OFFSET)))
    assert np.all(batch.exceedance_counts >= 1)
    assert batch.trigger_probability == 0.0  # S is below the smallest float


def test_subnormal_bin_power_triggers_at_exact_theory_rate():
    # single bin k = 85 of 512 at m = 2^-1074 V^2 with offset 0 V: exact
    # zero-upcrossing probability is arccos(cos(2 pi * 85 / 512)) / (2 pi) = 85/512
    centered = DigitizerSettings(4, 10, 16.0, "brickwall", 6.0, 0.15, 16.0, 0.04, 0.0)
    freqs = np.array([2656250000.0, 2656250000.5])
    dens = np.full(2, math.sqrt(1e-323))
    batch = sample_conditional_triggered_noise(
        freqs,
        dens,
        2,
        PERIOD,
        centered,
        0.0,
        "rising",
        6000,
        np.random.default_rng(4121),
        enabled=True,
        range_from="config",
    )
    theory = 85.0 / 512.0
    assert abs(batch.trigger_probability - theory) < 4 * batch.trigger_probability_se
    scaled = sample_conditional_triggered_noise(
        freqs,
        np.full(2, math.sqrt(2.0) * 2.0**-9),
        2,
        PERIOD,
        centered,
        0.0,
        "rising",
        6000,
        np.random.default_rng(4121),
        enabled=True,
        range_from="config",
    )
    assert abs(scaled.trigger_probability - theory) < 4 * scaled.trigger_probability_se


@pytest.mark.parametrize(
    "frequencies, density",
    [
        (FREQUENCIES, np.ones_like(DENSITY, dtype=bool)),
        (FREQUENCIES, 1j * DENSITY),
        ([False, True], [1e-3, 1e-3]),
        (FREQUENCIES, [True] + [1e-8] * (len(DENSITY) - 1)),
        (np.array([np.timedelta64(1, "ns"), np.timedelta64(2, "ns")]), [1e-8, 1e-8]),
        (
            FREQUENCIES,
            np.ma.array(DENSITY, mask=[False, True, False, False]),
        ),
    ],
)
def test_public_entry_rejects_boolean_and_complex_spectra(frequencies, density):
    with pytest.raises(ValueError):
        sample_conditional_triggered_noise(
            frequencies,
            density,
            2,
            PERIOD,
            SETTINGS,
            -0.005,
            "falling",
            2,
            np.random.default_rng(1),
            enabled=True,
            range_from="config",
        )


@pytest.mark.parametrize(
    "offset, slope, level, density_val",
    [
        (0.0, "rising", 0.0078125, 7.8125e-12),
        (-0.01, "falling", 0.0, 8.673617379884036e-28),
    ],
)
def test_pure_dc_spectrum_never_produces_spurious_edges(
    offset, slope, level, density_val
):
    # pure DC bin only: every sample in a window is identical, so K == bins
    # and an edge trigger is impossible even at huge z0
    settings = DigitizerSettings(
        4, 10, 16.0, "brickwall", 6.0, 0.15, 16.0, 0.04, offset
    )
    batch = sample_conditional_triggered_noise(
        [0.0, 1.0],
        [density_val, density_val],
        2,
        PERIOD,
        settings,
        level,
        slope,
        2000,
        np.random.default_rng(10),
        enabled=True,
        range_from="config",
    )
    assert np.all(batch.exceedance_counts == 2)
    assert not np.any(batch.triggered)


def test_long_dc_and_nyquist_windows_preserve_exact_identities():
    # deterministic PCG64 states where 997-sample irfft rounding previously
    # broke constant DC (causing a spurious rising edge) and alternating Nyquist
    for is_dc, pcg_seed, pcg_state, expected_k, expected_trig in (
        (True, 0, 17438253124412611994598057651652501594, 997, False),
        (False, 3, 101603624364430546983961845126511681398, 498, True),
    ):
        gen = np.random.default_rng(pcg_seed)
        state = gen.bit_generator.state
        state["state"]["state"] = pcg_state
        gen.bit_generator.state = state
        rate = 16.0 if is_dc else 8.0
        st = DigitizerSettings(4, 10, 16.0, "brickwall", 6.0, 0.15, rate, 0.04, 0.0)
        batch = sample_conditional_triggered_noise(
            [0.0, 1.0] if is_dc else [4e9 - 1.0, 4e9],
            [0.001, 0.001],
            997,
            st.period_s,
            st,
            0.0,
            "rising",
            1,
            gen,
            enabled=True,
            range_from="config",
        )
        assert int(batch.exceedance_counts[0]) == expected_k
        assert bool(batch.triggered[0]) is expected_trig
        if is_dc:
            assert np.all(batch.codes[0] == 512)


def test_short_periodic_bin_keeps_exact_five_sample_period():
    # 10-sample window, 16 GS/s: only bin 512 of N=2560 is active -> X_{i+5} == X_i
    st = DigitizerSettings(4, 10, 16.0, "brickwall", 6.0, 0.15, 16.0, 0.04, 0.0)
    batch = sample_conditional_triggered_noise(
        [3.2e9, 3.2e9 + 1.0],
        [7.8125e-12, 7.8125e-12],
        10,
        st.period_s,
        st,
        0.0078125,
        "rising",
        2000,
        np.random.default_rng(10),
        enabled=True,
        range_from="config",
    )
    assert np.array_equal(batch.codes[:, :5], batch.codes[:, 5:])
    assert np.all(batch.exceedance_counts >= 2)
    assert np.all(batch.triggered)


@pytest.mark.parametrize("q", [26, 27])
def test_non_degenerate_near_one_correlation_does_not_collapse_to_one(q):
    # DC + Nyquist only with ratio r = P_Ny / P_DC = 2^(-2q): at q = 27 (r = 2^-54),
    # 1 - r and 1 + r both round to 1.0 in float64, yet the exact 1 - rho = 2^-53
    # keeps 1,022 / 2,000 triggers distinct from the degenerate rho == 1 case
    st = DigitizerSettings(4, 10, 16.0, "brickwall", 6.0, 0.15, 8.0, 0.04, 0.0)
    nyquist = 0.5 / st.period_s
    amp = 7.8125e-13
    batch = sample_conditional_triggered_noise(
        [0.0, 2.0, nyquist - 2.0, nyquist],
        [amp, 0.0, 0.0, amp * 2.0 ** (-q)],
        2,
        st.period_s,
        st,
        0.0078125,
        "rising",
        2000,
        np.random.default_rng(10),
        enabled=True,
        range_from="config",
    )
    assert np.all(batch.exceedance_counts == 1)
    assert int(np.sum(batch.triggered)) == 1022


@pytest.mark.parametrize(
    "settings_changes, match",
    [
        (dict(response="none", bandwidth_GHz=6.0), "bandwidth_hz"),
        (dict(bandwidth_GHz=None), "bandwidth_hz"),
        (dict(response="unknown"), "response"),
    ],
)
def test_response_errors_are_checked_before_level_slope_and_spectrum(
    settings_changes, match
):
    bad = replace(SETTINGS, **settings_changes)
    bad_cases: tuple[tuple[float | None, Any, np.ndarray], ...] = (
        (None, "falling", DENSITY),
        (-0.005, [], DENSITY),
        (-0.005, "falling", -DENSITY),
    )
    for extra_level, extra_slope, extra_density in bad_cases:
        with pytest.raises(ValueError, match=match):
            sample_conditional_triggered_noise(
                FREQUENCIES,
                extra_density,
                2,
                PERIOD,
                bad,
                extra_level,
                extra_slope,
                2,
                np.random.default_rng(1),
                enabled=True,
                range_from="config",
            )


@pytest.mark.parametrize(
    "freqs, dens, settings_changes",
    [
        (FREQUENCIES, -DENSITY, {}),
        (FREQUENCIES, np.full_like(DENSITY, np.nan), {}),
        (FREQUENCIES[::-1], DENSITY, {}),
        (FREQUENCIES[:2], DENSITY, {}),
        (FREQUENCIES, DENSITY, dict(bandwidth_GHz=None)),
        (FREQUENCIES, DENSITY, dict(response="none", bandwidth_GHz=6.0)),
        (FREQUENCIES, DENSITY, dict(response="unknown")),
    ],
)
def test_no_crossing_level_still_validates_spectrum_and_response(
    freqs, dens, settings_changes
):
    chosen = copy.copy(SETTINGS)
    for key, value in settings_changes.items():
        object.__setattr__(chosen, key, value)
    with pytest.raises(ValueError):
        sample_conditional_triggered_noise(
            freqs,
            dens,
            2,
            PERIOD,
            chosen,
            -0.05,
            "falling",
            2,
            np.random.default_rng(1),
            enabled=True,
            range_from="config",
        )


def test_float16_bandwidth_does_not_overflow_to_inf():
    narrow_bw = copy.copy(SETTINGS)
    object.__setattr__(narrow_bw, "bandwidth_GHz", np.float16(6.0))
    batch = sample_conditional_triggered_noise(
        FREQUENCIES,
        DENSITY,
        16,
        PERIOD,
        narrow_bw,
        -0.005,
        "falling",
        4,
        np.random.default_rng(2),
        enabled=True,
        range_from="config",
    )
    ref = draw(-0.005, "falling", 4, 2)
    assert np.array_equal(batch.codes, ref.codes)


def test_the_error_of_a_tiny_trigger_probability_does_not_underflow():
    scale = 0.005 / sigma(2) / 28.0
    batch = sample_conditional_triggered_noise(
        FREQUENCIES,
        scale * DENSITY,
        2,
        PERIOD,
        SETTINGS,
        -0.005,
        "falling",
        400,
        np.random.default_rng(9),
        enabled=True,
        range_from="config",
    )
    assert 0.0 < batch.expected_exceedances < 1e-160
    assert 0.0 < batch.trigger_probability_se < batch.trigger_probability


@pytest.mark.parametrize(
    "level, slope",
    [
        (0.0104, "rising"),  # above the top rail
        (-0.035, "falling"),  # below the bottom rail
        (float(to_volts(0, BITS, LSB, OFFSET)), "rising"),  # the lowest code midpoint
        (
            float(to_volts(0, BITS, LSB, OFFSET)) - 0.25 * LSB,
            "rising",
        ),  # inside lower rail but below lowest code midpoint
        (
            float(to_volts(1023, BITS, LSB, OFFSET)),
            "falling",
        ),  # the highest code midpoint
        (
            float(to_volts(1023, BITS, LSB, OFFSET)) + 0.25 * LSB,
            "falling",
        ),  # inside upper rail but above highest code midpoint
    ],
)
def test_levels_without_a_crossing_never_trigger(level, slope):
    batch = draw(level, slope, 10, 0)
    assert batch.analog_threshold_V is None
    assert batch.trigger_probability == 0.0 and batch.trigger_probability_se == 0.0
    assert batch.codes.shape == (0, 16) and batch.triggered.shape == (0,)
    _, volts = free_volts(16, 500, 1, scale=8.0)
    ramps = np.array([np.linspace(-0.05, 0.05, 16), np.linspace(0.05, -0.05, 16)])
    codes, _ = quantize(ramps, SETTINGS)
    windows = np.concatenate((volts, to_volts(codes, BITS, LSB, OFFSET)))
    assert (
        sum(
            first_crossing(row, level, slope, 0.0, PERIOD) is not None
            for row in windows
        )
        == 0
    )


@pytest.mark.parametrize("slope", ["rising", "falling"])
def test_low_level_matches_free_sampling(slope):
    level = (2.0 if slope == "rising" else -2.0) * sigma()
    batch = draw(level, slope, 3000, 21)
    _, volts = free_volts(16, 20000, 22)
    free = np.mean(
        [first_crossing(row, level, slope, 0.0, PERIOD) is not None for row in volts]
    )
    error = math.hypot(
        batch.trigger_probability_se, math.sqrt(free * (1 - free) / 20000)
    )
    assert 0.2 < free < 0.8
    assert abs(batch.trigger_probability - free) < 4 * error


@pytest.mark.parametrize(
    "slope, k", [("rising", 3.0), ("falling", 3.0), ("rising", 4.0), ("falling", 5.0)]
)
def test_high_levels_fall_within_the_exact_discrete_bounds(slope, k):
    level = (k if slope == "rising" else -k) * sigma()
    batch = draw(level, slope, 3000, int(10 * k))
    lower, upper = edge_bounds(16, batch.analog_threshold_V)
    assert 0.0 < lower <= upper
    tolerance = 4 * batch.trigger_probability_se
    assert lower - tolerance <= batch.trigger_probability <= upper + tolerance
    assert batch.trigger_probability == pytest.approx(0.5 * (lower + upper), rel=0.05)


@pytest.mark.parametrize("z0", [8.0, 10.0])
def test_extreme_levels_are_finite(z0):
    batch = draw(-z0 * sigma(), "falling", 200, 4)
    assert np.isfinite(batch.trigger_probability) and np.isfinite(
        batch.trigger_probability_se
    )
    assert 0.0 < batch.trigger_probability < batch.expected_exceedances * 1.0001
    assert np.all(batch.exceedance_counts >= 1)


@pytest.mark.parametrize("slope, k", [("rising", 2.0), ("falling", 3.0)])
def test_codes_trigger_exactly_when_the_analog_noise_crosses(slope, k):
    level = (k if slope == "rising" else -k) * sigma()
    batch = draw(level, slope, 1000, 8)
    sign = 1.0 if slope == "rising" else -1.0
    again = sample_conditional_noise_volts(
        powers(16),
        16,
        batch.analog_threshold_V,
        1000,
        np.random.default_rng(8),
        sign=sign,
    )
    assert np.array_equal(quantize(again.waveforms, SETTINGS)[0], batch.codes)
    analog = [
        first_crossing(sign * row, batch.analog_threshold_V, "rising", 0.0, PERIOD)
        is not None
        for row in again.waveforms
    ]
    assert np.array_equal(analog, batch.triggered)
    assert np.array_equal(
        batch.trigger_weights, batch.envelope_weights * batch.triggered
    )
    # every free window that triggers has K >= 1: the envelope leaks nothing
    analog_free, volts = free_volts(16, 5000, 9)
    triggered = [
        first_crossing(row, level, slope, 0.0, PERIOD) is not None for row in volts
    ]
    exceed = np.sum(sign * analog_free >= batch.analog_threshold_V, axis=1)
    assert np.sum(triggered) > 0 and np.all(exceed[triggered] >= 1)


def selected(volts, threshold, bins, pre):
    events = [
        EventWaveforms(i, -0.5 * PERIOD, row[None, :], ["CH1"])
        for i, row in enumerate(volts)
    ]
    waveforms = Waveforms(["CH1"], PERIOD, events, ["falling"], pre * PERIOD)
    table = event_table(waveforms, threshold, threshold, (0.5,), ["falling"])
    return np.asarray(table.columns["selected"], dtype=bool)


def test_trigger_and_reconstruction_match_free_sampling():
    bins, pre = 32, 8
    level = -2.5 * sigma(bins)
    threshold = 2.5 * sigma(bins)
    _, volts = free_volts(bins, 20000, 31)
    hit = np.array(
        [
            first_crossing(row, level, "falling", 0.0, PERIOD) is not None
            for row in volts
        ]
    )
    free = np.zeros(len(volts), dtype=bool)
    free[hit] = selected(volts[hit], threshold, bins, pre)
    batch = draw(level, "falling", 3000, 32, bins=bins)
    chosen = np.zeros(3000, dtype=bool)
    conditioned = to_volts(batch.codes, BITS, LSB, OFFSET)
    chosen[batch.triggered] = selected(
        conditioned[batch.triggered], threshold, bins, pre
    )
    probability, error = weighted_mean_and_se(
        chosen.astype(float), batch.envelope_weights
    )
    expected = np.mean(free)
    assert 0.05 < expected < 0.5
    assert abs(probability - expected) < 4 * math.hypot(
        error, math.sqrt(expected * (1 - expected) / 20000)
    )


def test_weighted_estimators():
    mean, error = weighted_mean_and_se(
        np.array([1.0, 0.0, 1.0, 1.0]), np.array([0.5, 2.0, 0.5, 1.0])
    )
    assert mean == pytest.approx(0.5)
    assert error == pytest.approx(np.std([0.5, 0.0, 0.5, 1.0], ddof=1) / 2)
    assert math.isnan(weighted_mean_and_se(np.array([1.0]), np.array([2.0]))[1])
    assert weighted_conditional_mean(
        np.array([3.0, 5.0]), np.array([1.0, 3.0])
    ) == pytest.approx(4.5)
    assert math.isnan(weighted_conditional_mean(np.array([3.0]), np.array([0.0])))
    with pytest.raises(ValueError):
        weighted_mean_and_se(np.array([1.0]), np.array([-1.0]))
    tiny = weighted_mean_and_se(np.array([1.0, 0.0, 1.0]), np.full(3, 1e-170))
    assert tiny[0] > 0.0 and tiny[1] > 0.0
    assert tiny[0] == pytest.approx(2e-170 / 3, rel=1e-12, abs=0.0)
    assert tiny[1] == pytest.approx(
        np.std([1.0, 0.0, 1.0], ddof=1) * 1e-170 / 3**0.5, rel=1e-12, abs=0.0
    )
    huge_mean, huge_se = weighted_mean_and_se(
        np.array([1.4e308, -1.4e308]), np.array([1.0, 1.0])
    )
    assert huge_mean == 0.0
    assert math.isfinite(huge_se) and huge_se == pytest.approx(
        1.4e308, rel=1e-12, abs=0.0
    )
    huge_cond = weighted_conditional_mean(
        np.array([1e308, 1e308]), np.array([0.5, 0.5])
    )
    assert math.isfinite(huge_cond) and huge_cond == pytest.approx(
        1e308, rel=1e-12, abs=0.0
    )
    # 20 equal weights at DBL_MAX must stay finite (never round above 1 * DBL_MAX)
    max_twenty = weighted_conditional_mean([sys.float_info.max] * 20, [0.5] * 20)
    assert math.isfinite(max_twenty) and max_twenty == sys.float_info.max
    assert weighted_conditional_mean([True] * 20, [0.5] * 20) == 1.0
    # zero-weighted entries must not dominate the data scale
    assert weighted_conditional_mean([1e308, 1e-20], [0.0, 1e-316]) == pytest.approx(
        1e-20, rel=1e-12, abs=0.0
    )
    assert weighted_conditional_mean([1e308, 1e-20], [0.0, 1.0]) == pytest.approx(
        1e-20, rel=1e-12, abs=0.0
    )
    # positive-weight extreme dynamic range and exact cancellation must not underflow
    for vals, wts in (
        ([1e308, 1e-20], [math.ulp(0.0), 2.0]),
        ([1e308, -1e308, 1e-20], [1.0, 1.0, 1.0]),
    ):
        exact = float(
            sum(Fraction(v) * Fraction(w) for v, w in zip(vals, wts))
            / sum(Fraction(w) for w in wts)
        )
        got = weighted_conditional_mean(vals, wts)
        assert got > 0.0 and got == exact
    for weight_scale in (1e-170, 1e-316):
        assert weighted_conditional_mean(
            np.array([1e-10, 3e-10]), np.array([weight_scale, 3.0 * weight_scale])
        ) == pytest.approx(2.5e-10, rel=1e-12, abs=0.0)
    # boolean values (indicators) are accepted, boolean/masked/timedelta weights rejected
    bool_mean, _ = weighted_mean_and_se(
        np.array([True, False, True]), np.array([0.5, 1.0, 0.5])
    )
    assert bool_mean == pytest.approx(1.0 / 3.0)
    assert weighted_conditional_mean(
        np.array([True, False]), np.array([3.0, 1.0])
    ) == pytest.approx(0.75)
    for bad_weights in (
        np.array([True, False]),
        [True, False],
        np.ma.array([1.0, 10.0], mask=[False, True]),
        np.array([np.timedelta64(1, "s"), np.timedelta64(2, "s")]),
    ):
        with pytest.raises(ValueError):
            weighted_mean_and_se(np.array([1.0, 0.0]), bad_weights)
        with pytest.raises(ValueError):
            weighted_conditional_mean(np.array([1.0, 0.0]), bad_weights)
    # constant f = 1 is nonzero where K = 0, so E[w * 1] = P(K > 0) = 3/4, not 1
    white = np.full(257, 1.0 / 256)
    white[[0, -1]] = 1.0 / 512
    sample = sample_conditional_noise_volts(
        white, 2, 0.0, 4000, np.random.default_rng(77)
    )
    covered, covered_se = weighted_mean_and_se(np.ones(4000), sample.envelope_weights)
    assert abs(covered - 0.75) < 4 * covered_se
    # conditional mean of trigger_times_s needs filtering out untriggered NaN rows
    batch = draw(-2.0 * sigma(), "falling", 200, 19)
    assert np.any(~batch.triggered) and np.any(batch.triggered)
    with pytest.raises(ValueError):
        weighted_conditional_mean(batch.trigger_times_s, batch.trigger_weights)
    mean_time = weighted_conditional_mean(
        batch.trigger_times_s[batch.triggered], batch.trigger_weights[batch.triggered]
    )
    assert math.isfinite(mean_time) and 0.0 <= mean_time <= 16 * PERIOD
