"""Discrete 1/K conditional sampling of noise-only windows."""

import copy
import math
import sys
import time
from typing import Any

import numpy as np
import pytest
from scipy.stats import kstest, norm

from raser.core.digitizer.conditional_noise import (
    require_fixed_range_settings,
    sample_conditional_noise_volts,
    sample_truncated_standard_normal_ge,
    stationary_autocovariance,
)
from raser.core.digitizer.noise_only import noise_statistics, prepare_sampled_power
from raser.core.digitizer.settings import DigitizerSettings
from raser.core.readout.spectral_noise import (
    RECORD,
    fft_bin_edges,
    noise_from_bin_power,
)

BINS = 16
PERIOD = 62.5e-12
FREQUENCIES = np.array([1e3, 1e9, 3e9, 8e9])
DENSITY = np.array([4e-8, 4e-8, 3e-8, 1e-9])  # V/sqrt(Hz), sigma about 2.4 mV


def fixed_settings(**changes):
    values: dict[str, Any] = dict(
        channels=4,
        bits=10,
        max_sampling_rate_GSps=16.0,
        response="brickwall",
        bandwidth_GHz=6.0,
        aperture_jitter_ps=0.15,
        sampling_rate_GSps=16.0,
        full_scale_V=0.04,
        offset_V=-0.01,
    )
    values.update(changes)
    return DigitizerSettings(**values)


def powers(bins=BINS):
    sampled = prepare_sampled_power(FREQUENCIES, DENSITY, "brickwall", 6e9)
    return sampled(fft_bin_edges(bins, PERIOD))


def truncated_cdf(z0):
    tail = norm.logsf(z0)
    return lambda x: -np.expm1(norm.logsf(np.maximum(x, z0)) - tail)


def test_autocovariance_is_that_of_the_drawn_windows():
    power = powers()
    lags = stationary_autocovariance(power, BINS)
    sigma, rho = noise_statistics(
        FREQUENCIES, DENSITY, fixed_settings(), PERIOD, [BINS]
    )
    assert lags[0] == pytest.approx(sigma[0] ** 2, rel=1e-12)
    assert lags[1] / lags[0] == pytest.approx(rho[0, 0], rel=1e-10)
    generator = np.random.default_rng(7)
    windows = np.array(
        [noise_from_bin_power(power, BINS, generator) for _ in range(6000)]
    )
    empirical = [np.mean(windows[:, 0] * windows[:, lag]) for lag in range(4)]
    assert np.allclose(empirical, lags[:4], atol=4 * lags[0] / math.sqrt(6000))


@pytest.mark.parametrize(
    "power, bins",
    [
        (np.ones(5), BINS),
        (-powers(), BINS),
        (powers(), 0),
        (np.full(powers().size, np.nan), BINS),
        (1j * np.ones(powers().size), BINS),
        (np.ones(powers().size, dtype=bool), BINS),
        (np.ma.array(powers(), mask=[True] + [False] * (powers().size - 1)), BINS),
        (np.full(powers().size, np.timedelta64(1, "ns")), BINS),
        (powers(), True),
        (powers(), np.bool_(True)),
        (powers(), np.timedelta64(1, "s")),
        (powers(), 2.5),
    ],
)
def test_autocovariance_rejects_bad_input(power, bins):
    with pytest.raises(ValueError):
        stationary_autocovariance(power, bins)


def test_autocovariance_of_huge_finite_powers_stays_finite():
    # two-sample windows: 257 bins, white inner bins and a DC power of 1e306 V^2
    power = np.full(257, 1.0 / 256)
    power[[0, -1]] = 1.0 / 512
    power[0] = 1e306
    lags = stationary_autocovariance(power, 2)
    cosines = np.cos(2 * np.pi * np.outer(np.arange(2), np.arange(257)) / 512)
    assert np.all(np.isfinite(lags))
    assert np.allclose(lags, cosines @ power, rtol=1e-12)


def test_fixed_range_settings_give_the_calibration():
    bits, lsb, offset = require_fixed_range_settings(
        fixed_settings(), range_from="config"
    )
    assert (bits, lsb, offset) == (10, 0.04 / 1024, -0.01)


@pytest.mark.parametrize("range_from", ["waveforms", "none", "ideal"])
def test_automatic_range_is_rejected(range_from):
    with pytest.raises(ValueError, match="range_from 'config'"):
        require_fixed_range_settings(fixed_settings(), range_from=range_from)


def test_unset_range_and_ideal_are_rejected():
    with pytest.raises(ValueError, match="explicit full_scale_V and offset_V"):
        require_fixed_range_settings(
            fixed_settings(full_scale_V=None, offset_V=None), range_from="config"
        )
    no_offset = copy.copy(fixed_settings())
    object.__setattr__(no_offset, "offset_V", None)
    with pytest.raises(ValueError, match="explicit full_scale_V and offset_V"):
        require_fixed_range_settings(no_offset, range_from="config")
    ideal = DigitizerSettings(
        None, None, None, "none", None, 0.0, None, None, None, ideal=True
    )
    with pytest.raises(ValueError, match="ideal digitizer"):
        require_fixed_range_settings(ideal, range_from="config")
    for field_name, bad_value in (
        ("bits", True),
        ("bits", np.bool_(True)),
        ("bits", 16),
        ("bits", None),
        ("full_scale_V", True),
        ("full_scale_V", "bad"),
        ("full_scale_V", -1.0),
        ("full_scale_V", 1e-20),
        ("full_scale_V", 10**400),
        ("offset_V", True),
        ("offset_V", math.nan),
        ("offset_V", 1e25),
        ("bandwidth_GHz", "6"),
        ("bandwidth_GHz", True),
        ("bandwidth_GHz", 0.0),
        ("bandwidth_GHz", None),
        ("response", "unknown"),
    ):
        broken = copy.copy(fixed_settings())
        object.__setattr__(broken, field_name, bad_value)
        with pytest.raises(ValueError):
            require_fixed_range_settings(broken, range_from="config")
    none_with_bw = copy.copy(fixed_settings())
    object.__setattr__(none_with_bw, "response", "none")
    with pytest.raises(ValueError, match="bandwidth_hz"):
        require_fixed_range_settings(none_with_bw, range_from="config")


@pytest.mark.parametrize("z0", [-2.0, 0.0, 2.0, 3.0, 4.0, 5.0, 8.0, 10.0])
def test_truncated_normal_follows_the_exact_tail(z0):
    generator = np.random.default_rng(int(10 * z0) + 50)
    draws = np.array(
        [sample_truncated_standard_normal_ge(z0, generator) for _ in range(4000)]
    )
    assert np.all(np.isfinite(draws)) and np.all(draws >= z0)
    assert kstest(draws, truncated_cdf(z0)).pvalue > 1e-3
    mean = math.exp(norm.logpdf(z0) - norm.logsf(z0))  # inverse Mills ratio
    assert np.mean(draws) == pytest.approx(mean, rel=0.02, abs=0.02)


def test_truncated_normal_is_finite_where_the_tail_underflows():
    generator = np.random.default_rng(3)
    assert norm.sf(40.0) == 0.0
    draws = [sample_truncated_standard_normal_ge(40.0, generator) for _ in range(200)]
    assert all(40.0 <= draw < 41.0 for draw in draws)
    with pytest.raises(ValueError):
        sample_truncated_standard_normal_ge(math.inf, generator)
    for bad in (True, False, np.bool_(True), np.timedelta64(1, "s")):
        invalid: Any = bad
        with pytest.raises(ValueError):
            sample_truncated_standard_normal_ge(invalid, generator)


class _BudgetedGenerator:
    """Wrap a NumPy Generator with a strict draw budget so runaway rejection
    loops fail immediately instead of hanging the test process."""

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


@pytest.mark.parametrize("z0", [1e155, sys.float_info.max])
def test_truncated_normal_returns_beyond_the_root_of_the_float_range(
    z0,
):
    generator: Any = _BudgetedGenerator(4, budget=1000)
    start = time.perf_counter()
    draws = [sample_truncated_standard_normal_ge(z0, generator) for _ in range(100)]
    assert time.perf_counter() - start < 0.5
    assert all(math.isfinite(draw) and draw >= z0 for draw in draws)


class _Uniforms:
    """A generator whose random() gives fixed values, for the endpoint u = 0."""

    def __init__(self, values):
        self.values = list(values)

    def random(self):
        return self.values.pop(0)


@pytest.mark.parametrize(
    "z0", [-40.0, -2.0, 0.0, 1.0, float(np.nextafter(3.0, -np.inf))]
)
def test_inverse_survival_redraws_instead_of_clamping_to_the_threshold(z0):
    # random() = 0 is skipped across all z0 < _TAIL_FROM (both where isf(1)
    # rounds to -inf and where it would otherwise return the endpoint z0)
    generator: Any = _Uniforms([0.0, 0.5])
    value = sample_truncated_standard_normal_ge(z0, generator)
    assert math.isfinite(value) and value > z0
    assert generator.values == []


@pytest.mark.parametrize("sign", [1.0, -1.0])
def test_weighted_windows_reproduce_free_exceedance(sign):
    power = powers()
    sigma = math.sqrt(stationary_autocovariance(power, BINS)[0])
    threshold = 2.0 * sigma
    sample = sample_conditional_noise_volts(
        power, BINS, threshold, 3000, np.random.default_rng(11), sign=sign
    )
    z = sign * sample.waveforms
    assert np.all(sample.exceedance_counts >= 1)
    assert np.array_equal(sample.exceedance_counts, np.sum(z >= threshold, axis=1))
    assert sample.expected_exceedances == pytest.approx(BINS * norm.sf(2.0))
    assert np.allclose(
        sample.envelope_weights, sample.expected_exceedances * sample.inv_k
    )
    # each sample keeps its marginal exceedance probability: S E[1(Z_i >= u)/K] = p
    marginal = sample.expected_exceedances * np.mean(
        (z >= threshold) * sample.inv_k[:, None], axis=0
    )
    assert np.allclose(marginal, norm.sf(2.0), atol=0.004)
    generator = np.random.default_rng(12)
    free = np.array(
        [sign * noise_from_bin_power(power, BINS, generator) for _ in range(20000)]
    )
    expected = np.mean(np.any(free >= threshold, axis=1))
    weighted = np.mean(sample.envelope_weights)
    error = math.hypot(
        np.std(sample.envelope_weights) / math.sqrt(3000), math.sqrt(expected / 20000)
    )
    assert abs(weighted - expected) < 4 * error


def test_the_conditioning_sample_lies_on_its_exact_conditional_line():
    power = powers()
    lags = stationary_autocovariance(power, BINS)
    sample = sample_conditional_noise_volts(
        power, BINS, 0.0, 4000, np.random.default_rng(5)
    )
    # with u = 0 the conditioned window is a free window given Z_J >= 0 at a
    # uniform J; it is no longer zero-mean, but by the symmetry X -> -X its
    # uncentered second moment at lag 1, E[X_i X_(i+1)], stays R[1]
    z = sample.waveforms
    assert np.mean(z[:, :-1] * z[:, 1:]) == pytest.approx(lags[1], rel=0.06)


@pytest.mark.parametrize("z0", [8.0, 10.0])
def test_extreme_thresholds_stay_finite(z0):
    power = powers()
    sigma = math.sqrt(stationary_autocovariance(power, BINS)[0])
    sample = sample_conditional_noise_volts(
        power, BINS, z0 * sigma, 200, np.random.default_rng(1)
    )
    assert np.all(np.isfinite(sample.waveforms))
    assert np.all(sample.exceedance_counts >= 1)
    assert 0.0 < sample.expected_exceedances < 1e-14
    assert np.all(np.isfinite(sample.envelope_weights))


def test_the_expected_count_and_the_error_survive_tiny_tails():
    power = powers()
    sigma = math.sqrt(stationary_autocovariance(power, BINS)[0])
    sample = sample_conditional_noise_volts(
        power, BINS, 38.0 * sigma, 20, np.random.default_rng(9)
    )
    reference = math.exp(math.log(BINS) + norm.logsf(38.0 * sigma / sigma))
    assert sample.expected_exceedances > 0.0
    assert sample.expected_exceedances == pytest.approx(reference, rel=1e-6, abs=0.0)
    assert np.all(sample.envelope_weights > 0.0)


def test_float16_powers_share_float64_precision_without_nan():
    # 256-sample DC power in float16 overflows record * sqrt(p) if not promoted
    # to float64 before calling noise_from_bin_power
    low = np.zeros(RECORD * 256 // 2 + 1, dtype=np.float16)
    low[0] = np.float16(2.0**-18)
    sample = sample_conditional_noise_volts(low, 256, 0.0, 3, np.random.default_rng(10))
    ref = sample_conditional_noise_volts(
        low.astype(np.float64), 256, 0.0, 3, np.random.default_rng(10)
    )
    assert np.all(np.isfinite(sample.waveforms))
    assert np.array_equal(sample.waveforms, ref.waveforms)
    assert np.all(sample.exceedance_counts == 256)
    assert np.all(sample.envelope_weights == pytest.approx(0.5, rel=1e-12, abs=0.0))
    pair = np.zeros(RECORD * 2 // 2 + 1, dtype=np.float16)
    pair[0] = np.float16(16384.0)
    pair_sample = sample_conditional_noise_volts(
        pair, 2, 0.0, 3, np.random.default_rng(11)
    )
    assert np.all(np.isfinite(pair_sample.waveforms))
    assert np.all(pair_sample.exceedance_counts == 2)


def test_subnormal_bin_powers_keep_exact_correlation_in_conditioning():
    # single inner bin k = 85 at m = 2^-1074 V^2: true lag-1 correlation is
    # cos(2 pi * 85 / 512) = 0.503538..., which would collapse to 1.0 if
    # scaled back to subnormal covariance before dividing by variance
    sub = np.zeros(257, dtype=np.float64)
    sub[85] = np.nextafter(0.0, 1.0)
    assert sub[85] == 2.0**-1074
    sample = sample_conditional_noise_volts(
        sub, 2, 0.0, 6000, np.random.default_rng(41)
    )
    rho = math.cos(2.0 * math.pi * 85 / 512)
    expected_upcross = math.acos(rho) / (2.0 * math.pi)
    upcross = (sample.waveforms[:, 0] < 0.0) & (sample.waveforms[:, 1] >= 0.0)
    weighted = sample.envelope_weights * upcross
    est = float(np.mean(weighted))
    se = float(np.std(weighted, ddof=1) / math.sqrt(len(weighted)))
    assert abs(est - expected_upcross) < 4 * se


def test_unrepresentable_standardized_threshold_is_rejected():
    with pytest.raises(ValueError, match="beyond the float range"):
        sample_conditional_noise_volts(
            powers(), BINS, 1e308, 1, np.random.default_rng(0)
        )


def test_noise_free_windows_have_explicit_weights():
    zero = np.zeros(powers().size)
    above = sample_conditional_noise_volts(
        zero, BINS, 1e-3, 3, np.random.default_rng(0)
    )
    assert above.expected_exceedances == 0.0
    assert np.all(above.exceedance_counts == 0) and np.all(
        above.envelope_weights == 0.0
    )
    below = sample_conditional_noise_volts(
        zero, BINS, -1e-3, 3, np.random.default_rng(0)
    )
    assert below.expected_exceedances == BINS
    assert np.all(below.exceedance_counts == BINS) and np.all(
        below.envelope_weights == 1.0
    )
    assert not np.any(below.waveforms)
    wide = sample_conditional_noise_volts(
        np.zeros(RECORD * 49 // 2 + 1), 49, 0.0, 2, np.random.default_rng(0)
    )
    assert np.all(wide.envelope_weights == 1.0)


@pytest.mark.parametrize(
    "changes",
    [
        dict(sign=2.0),
        dict(n_draws=0),
        dict(threshold_V=math.nan),
        dict(threshold_V=True),
        dict(threshold_V=np.bool_(True)),
        dict(threshold_V=np.timedelta64(1, "s")),
        dict(sign=True),
        dict(sign=np.bool_(True)),
        dict(sign=np.array(True)),
        dict(sign=1.0 + 0.0j),
        dict(sign=np.timedelta64(1, "s")),
        dict(n_draws=True),
        dict(n_draws=np.bool_(True)),
        dict(n_draws=np.timedelta64(1, "s")),
        dict(bins=True),
        dict(bins=np.bool_(True)),
        dict(bins=np.timedelta64(1, "s")),
        dict(bins=2.5),
        dict(bins=0),
        dict(powers=-powers()),
        dict(powers=powers()[:-1]),
        dict(powers=1j * powers()),
        dict(powers=np.full(powers().size, np.nan)),
        dict(powers=np.full(powers().size, True, dtype=object)),
        dict(powers=[True] + [0.0] * (powers().size - 1)),
        dict(powers=np.full(powers().size, 1.0 + 0.0j, dtype=object)),
        dict(powers=np.ma.array(powers(), mask=[True] + [False] * (powers().size - 1))),
        dict(powers=np.full(powers().size, np.timedelta64(1, "ns"))),
    ],
)
def test_conditional_sampling_rejects_bad_arguments(changes):
    arguments: dict[str, Any] = dict(
        powers=powers(),
        bins=BINS,
        threshold_V=1e-3,
        n_draws=2,
        generator=np.random.default_rng(0),
    )
    arguments.update(changes)
    with pytest.raises(ValueError):
        sample_conditional_noise_volts(**arguments)
