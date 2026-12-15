import itertools

import numpy as np
import pytest
from scipy.stats import norm

from raser.core.analysis.pairs import code_level
from raser.core.analysis.pairs import crossing_probability
from raser.core.analysis.pairs import false_hit_probability
from raser.core.digitizer.quantize import quantize
from raser.core.digitizer.quantize import to_volts
from raser.core.digitizer.settings import DigitizerSettings
from raser.core.trigger.crossing import first_crossing


# Deliberate change, red: q without the 2 of Owen's T.
def test_two_independent_samples_cross_upwards_with_the_product_of_their_sides():
    """K = 2, rho = 0: the first below u, the second at or above it,
    (1 - Q) Q, the four sides of two samples counted one by one."""
    for z in (0.0, 1.0, 2.5, -1.0):
        q = norm.sf(z)
        assert crossing_probability(z * 2e-3, 2e-3, 0.0) == pytest.approx(
            (1 - q) * q, rel=1e-12
        )


# Deliberate changes, each red: u the midpoint of the code c* instead of its
# lower edge; a falling edge of u not turned in sign; the code found by
# rounding (level - offset) / lsb instead of on the midpoints to_volts gives.
@pytest.mark.parametrize("offset", [0.5e-3, 10e-3])
def test_the_edge_of_the_codes_is_the_edge_the_trigger_finds_on_them(offset):
    """3 bits of 1 mV about `offset`: every pair of analog samples on a grid
    of 0.1 mV over the range and beyond (off the edges of the codes),
    quantized, converted back and given to first_crossing, triggers exactly
    when the analog pair crosses u; for levels between, beyond and exactly
    at the midpoints of the codes, the end codes included."""
    component = {
        "channels": 1,
        "bits": 3,
        "max_sampling_rate_GSps": 1.0,
        "response": "brickwall",
        "aperture_jitter_ps": 0,
        "bandwidth_GHz": 0.5,
    }
    settings = DigitizerSettings.from_component("test", component, 1.0, 8e-3, offset)
    grid = offset + (np.arange(-50, 50) + 0.5) * 1e-4
    volts = to_volts(quantize(grid[None, :], settings)[0][0], 3, settings.lsb_V, settings.offset_V)
    midpoints = to_volts(np.arange(8), 3, settings.lsb_V, settings.offset_V)
    levels = [offset + x for x in (-2.3e-3, 0.0, 0.55e-3, 3.9e-3, 4.6e-3, -3.6e-3, 9e-3)] + list(midpoints)
    for slope, level in itertools.product(("rising", "falling"), levels):
        u = code_level(level, slope, 3, settings.lsb_V, settings.offset_V)
        for (x, a), (y, b) in itertools.product(zip(grid, volts), repeat=2):
            fired = first_crossing(np.array([a, b]), level, slope, 0.0, 1e-9) is not None
            # a falling edge: x at or above -u, y below it
            if slope == "rising":
                crossed = u is not None and x < u <= y
            else:
                crossed = u is not None and -x <= u < -y
            assert fired == crossed, (slope, level, x, y, u)
    assert code_level(midpoints[0], "rising", 3, settings.lsb_V, offset) is None
    assert code_level(midpoints[-1], "falling", 3, settings.lsb_V, offset) is None
    assert code_level(2e-3, "rising", None, None, None) == 2e-3


def _windows(sigma, count, baseline, windows, seed):
    """White noise of `sigma` [V] on two electrodes, `windows` windows of
    `count` samples; the mean of the first `baseline` of each its baseline."""
    noise = np.random.default_rng(seed).normal(0.0, sigma, (2, windows, count))
    return noise, noise - noise[:, :, :baseline].mean(axis=2, keepdims=True)


# Deliberate changes, each red: the selection of the source electrode left
# out of the joint (max(u, a + b) as u);
# the other electrode left out of the selection.
@pytest.mark.parametrize("level, amplitude", [(3.5, 3.0), (3.0, 3.5)])
def test_a_window_is_a_false_hit_as_often_as_its_samples_say(level, amplitude):
    """Two electrodes of white noise, an edge trigger on the first, the
    amplitude threshold on both, a baseline of 100 of 400 samples: the share
    of 20 000 drawn windows that cross the trigger level upwards on the first
    electrode and reach the threshold above their baseline on either agrees
    with false_hit_probability; without a trigger, the share that reach the
    threshold."""
    sigma, count, baseline, windows = 1e-3, 400, 100, 20_000
    raw, net = _windows(sigma, count, baseline, windows, seed=1)
    u, a = level * sigma, amplitude * sigma
    triggered = np.any((raw[0, :, :-1] < u) & (raw[0, :, 1:] >= u), axis=1)
    selected = np.any(net.max(axis=2) >= a, axis=0)
    noise = ([sigma, sigma], [0.0, 0.0], [sigma / np.sqrt(baseline)] * 2)
    for share, trigger in (
        (np.mean(triggered & selected), ("edge", 0, u)),
        (np.mean(selected), None),
    ):
        error = np.sqrt(share * (1 - share) / windows)
        assert false_hit_probability(
            noise, count, baseline, a, trigger
        ) == pytest.approx(share, abs=4 * error)


def test_a_trigger_that_records_only_signal_or_never_fires_makes_no_false_hit():
    noise = ([1e-3], [0.5], [0.3e-3])
    assert false_hit_probability(noise, 100, 10, 2e-3, "all") == 0.0
    assert false_hit_probability(noise, 100, 10, 2e-3, ("edge", 0, None)) == 0.0
    assert false_hit_probability(noise, 100, 10, 2e-3, None) > 0


# Deliberate change, red: the mean of the baseline taken as 0 (b = 0).
def test_a_trigger_on_the_raw_samples_does_not_see_the_baseline():
    """One electrode of white noise, a threshold every window passes, a
    baseline of 10 of 20 samples: the share of 40 000 drawn windows that
    cross the trigger level upwards is that of the raw samples, though the
    steps inside the baseline are counted about its mean b."""
    sigma, count, baseline, windows = 1e-3, 20, 10, 40_000
    raw, _ = _windows(sigma, count, baseline, windows, seed=2)
    for level in (2.5, 3.0):
        u = level * sigma
        share = np.mean(np.any((raw[0, :, :-1] < u) & (raw[0, :, 1:] >= u), axis=1))
        error = np.sqrt(share * (1 - share) / windows)
        noise = ([sigma], [0.0], [sigma / np.sqrt(baseline)])
        assert false_hit_probability(
            noise, count, baseline, -1.0, ("edge", 0, u)
        ) == pytest.approx(share, abs=4 * error)


# Deliberate change, red: the baseline of two samples, whose correlation
# rounds below -1, taken by Owen's T.
def test_two_samples_of_baseline_cross_as_one_sample_and_its_opposite():
    """N_base = 2: X - B is (X1 - X2) / 2 and its opposite; within rounding
    below -1 a correlation is -1, q = Q(|z|); far beyond it is an error."""
    for z in (2.0, -1.0):
        assert crossing_probability(z, 1.0, -1 - 1e-15) == pytest.approx(norm.sf(abs(z)), rel=1e-12)
    with pytest.raises(ValueError, match="beyond -1 or 1"):
        crossing_probability(2.0, 1.0, -1.01)
    assert np.isfinite(false_hit_probability(([1.0], [0.0], [np.sqrt(0.5)]), 40, 2, 2.0, None))


# Deliberate change, red: the samples after the baseline taken through the
# Poisson sum of their crossings, not as independent of its mean b.
@pytest.mark.parametrize("count, baseline", [(40, 4), (40, 10)])
def test_a_short_baseline_selects_as_often_as_its_samples_say(count, baseline):
    """Two electrodes of white noise, an amplitude threshold of 3 sigma
    above a baseline of `baseline` of `count` samples: the share of 40 000
    drawn windows that reach it on either."""
    sigma, windows = 1e-3, 40_000
    _, net = _windows(sigma, count, baseline, windows, seed=3)
    share = np.mean(np.any(net.max(axis=2) >= 3 * sigma, axis=0))
    error = np.sqrt(share * (1 - share) / windows)
    noise = ([sigma] * 2, [0.0] * 2, [sigma / np.sqrt(baseline)] * 2)
    assert false_hit_probability(noise, count, baseline, 3 * sigma, None) == pytest.approx(share, abs=4 * error)


# Deliberate change, red: the probabilities taken from 1 by exp, not expm1.
def test_a_rare_false_hit_is_not_lost_to_rounding():
    """a = 10 sigma: at least the first sample alone, at most every sample."""
    sigma_in, sigma_out = np.sqrt(1 - 0.01), np.sqrt(1 + 0.01)
    p = false_hit_probability(([1.0], [0.0], [0.1]), 400, 100, 10.0, None)
    assert norm.sf(10 / sigma_in) <= p <= 400 * norm.sf(10 / sigma_out)


def test_a_trigger_level_below_the_mean_of_the_noise_is_not_computed():
    """Upwards through -4 sigma is no crossing of one level from below: the
    joint would exceed the 399 Phi(-4) Phi(4) of any crossing."""
    with pytest.raises(ValueError, match="below the mean of the noise"):
        false_hit_probability(([1.0], [0.0], [0.1]), 400, 100, 3.0, ("edge", 0, -4.0))
    with pytest.raises(ValueError, match="below the mean of the noise"):
        false_hit_probability(([1.0], [0.0], [0.1]), 400, 100, 3.0, ("coincidence", -4.0))


def test_coincidence_trigger_keeps_32_point_quadrature_for_one_and_two_electrodes():
    sigma, count, baseline, windows = 1e-3, 40, 10, 40_000
    noise1 = ([sigma], [0.5], [sigma / np.sqrt(baseline)])
    assert false_hit_probability(noise1, count, baseline, 2.5 * sigma, ("coincidence", 2.0 * sigma)) == pytest.approx(
        false_hit_probability(noise1, count, baseline, 2.5 * sigma, ("edge", 0, 2.0 * sigma)),
        rel=1e-12,
    )
    assert false_hit_probability(noise1, count, baseline, 2.5 * sigma, ("coincidence", None)) == 0.0
    raw, net = _windows(sigma, count, baseline, windows, seed=4)
    u, a = 2.5 * sigma, 3.0 * sigma
    triggered = np.any((raw[:, :, :-1] < u) & (raw[:, :, 1:] >= u), axis=(0, 2))
    selected = np.any(net.max(axis=2) >= a, axis=0)
    share = float(np.mean(triggered & selected))
    error = np.sqrt(share * (1 - share) / windows)
    noise2 = ([sigma] * 2, [0.0] * 2, [sigma / np.sqrt(baseline)] * 2)
    assert false_hit_probability(noise2, count, baseline, a, ("coincidence", u)) == pytest.approx(
        share, abs=4 * error
    )
