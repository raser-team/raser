import json
from importlib.resources import files
from unittest.mock import patch

import numpy as np
import pytest

from raser.core.digitizer import sampling
from raser.core.digitizer.bandwidth import bandlimited_interpolate, filter_waveform
from raser.core.digitizer.quantize import quantize
from raser.core.digitizer.settings import DigitizerSettings


BINS = 1000
DT = 1e-12
# fractions of a bin, none of them a bin centre (which is fraction 0)
OFFSETS = (0.1, 0.37, 0.5, 0.83)


def _record_cosine(periods):
    """Return a cosine with ``periods`` whole periods in the record, sampled at the bin centres.

    A cosine is used because its first and last bin centre have the same value,
    so the linear trend removed before the transform is zero. Returns the
    frequency in Hz, the voltage of shape ``(1, BINS)`` and a function that
    evaluates the cosine at any time in s.
    """
    frequency = periods / (BINS * DT)

    def analytic(time):
        return np.cos(2 * np.pi * frequency * time)

    centres = (np.arange(BINS) + 0.5) * DT
    return frequency, analytic(centres)[None, :], analytic


def _fractional_times():
    bins = np.arange(100, BINS - 100, 37)
    return np.concatenate([(bins + 0.5 + fraction) * DT for fraction in OFFSETS])


# Deliberate changes that break the tests below, each in bandlimited_interpolate:
# the weights w_j of the one-sided sum all set to 1 (the interior terms count
# half), and the reference time t_c of the first bin centre replaced by t_0 = 0
# (the waveform shifts by half a bin).
def test_none_response_follows_a_record_periodic_sine_between_bin_centres():
    frequency, voltage, analytic = _record_cosine(40)
    assert frequency < 1 / (2 * DT)
    times = _fractional_times()
    actual = bandlimited_interpolate(voltage, DT, "none", None, times)[0]
    np.testing.assert_allclose(actual, analytic(times), rtol=1e-9, atol=1e-9)


def test_brickwall_passes_a_sine_below_the_bandwidth_unchanged():
    frequency, voltage, analytic = _record_cosine(40)
    bandwidth = 2 * frequency
    times = _fractional_times()
    actual = bandlimited_interpolate(voltage, DT, "brickwall", bandwidth, times)[0]
    np.testing.assert_allclose(actual, analytic(times), rtol=1e-9, atol=1e-9)


def test_brickwall_removes_a_sine_above_the_bandwidth():
    frequency, voltage, _ = _record_cosine(200)
    bandwidth = frequency / 2
    assert frequency < 1 / (2 * DT)
    times = _fractional_times()
    actual = bandlimited_interpolate(voltage, DT, "brickwall", bandwidth, times)[0]
    np.testing.assert_allclose(actual, 0.0, rtol=0, atol=1e-9)


def test_brickwall_step_has_documented_rise_time_and_overshoot():
    dt = 1e-12
    bandwidth = 1e9
    time = (np.arange(100_000) + 0.5) * dt
    step = (time > 40e-9).astype(float)[None, :]
    filtered = filter_waveform(step, dt, "brickwall", bandwidth)[0]
    rising = np.interp([0.1, 0.9], filtered, time)
    assert rising[1] - rising[0] == pytest.approx(0.446 / bandwidth, rel=0.03)
    assert filtered.max() - 1.0 == pytest.approx(0.089, rel=0.03)


def test_bandlimited_interpolation_matches_filtered_bin_centres():
    voltage = np.sin(2 * np.pi * 2e9 * (np.arange(4000) + 0.5) * 1e-12)[None, :]
    centres = (np.arange(voltage.shape[1]) + 0.5) * 1e-12
    filtered = filter_waveform(voltage, 1e-12, "brickwall", 6e9)
    interpolated = bandlimited_interpolate(voltage, 1e-12, "brickwall", 6e9, centres)
    np.testing.assert_allclose(interpolated, filtered, rtol=1e-12, atol=1e-12)


@pytest.mark.parametrize(
    ("bins", "k", "margin"),
    [(31, 15, 0.25), (32, 5, 0.25), (32, 5, 0.0)],
    ids=["odd-last", "even-truncated", "exact-interior"],
)
def test_brickwall_last_interior_tone_keeps_both_frequency_components(bins, k, margin):
    dt = 2.0**-38
    frequency = k / (bins * dt)
    cutoff = (k + margin) / (bins * dt)
    assert np.fft.rfftfreq(bins, dt)[k] <= cutoff < 0.5 / dt
    centres = (np.arange(bins) + 0.5) * dt
    voltage = np.cos(2 * np.pi * frequency * centres)[None, :]
    times = centres[:-1] + 0.37 * dt
    actual = bandlimited_interpolate(
        voltage, dt, "brickwall", cutoff, times, chunk_size=7
    )[0]
    expected = np.cos(2 * np.pi * frequency * times)
    # Halving the last retained weight halves the AC tone, leaving its
    # subtracted endpoint value as the other half of the result.
    half_weight = (expected + voltage[0, 0]) / 2
    assert np.max(np.abs(actual - half_weight)) > 0.4
    np.testing.assert_allclose(actual, expected, rtol=0, atol=1e-12)


@pytest.mark.parametrize("response", ["brickwall", "none"])
def test_nyquist_component_is_present_exactly_once(response):
    dt = 2.0**-38
    centres = (np.arange(32) + 0.5) * dt
    voltage = (-1.0) ** np.arange(32)[None, :]
    cutoff = 0.5 / dt if response == "brickwall" else None
    actual = bandlimited_interpolate(voltage, dt, response, cutoff, centres)
    np.testing.assert_allclose(actual, voltage, rtol=0, atol=1e-12)


def _direct(voltage, dt, response, bandwidth_hz, times):
    """Equation (7) evaluated one frequency by one time, without folding."""
    bins = voltage.shape[1]
    centres = (np.arange(bins) + 0.5) * dt
    slope = (voltage[:, -1:] - voltage[:, :1]) / ((bins - 1) * dt)

    def trend(t):
        return voltage[:, :1] + slope * (t - centres[0])

    spectrum = np.fft.rfft(voltage - trend(centres), axis=1)
    frequencies = np.fft.rfftfreq(bins, dt)
    weights = np.full(frequencies.size, 2.0)
    weights[0] = 1.0
    if bins % 2 == 0:
        weights[-1] = 1.0
    if response == "brickwall":
        keep = frequencies <= bandwidth_hz
        frequencies, weights, spectrum = (
            frequencies[keep],
            weights[keep],
            spectrum[:, keep],
        )
    phase = np.exp(2j * np.pi * frequencies[:, None] * (times - centres[0]))
    return trend(times) + np.einsum("ek,kj->ej", spectrum * weights, phase).real / bins


@pytest.mark.parametrize("bins", [95, 96])
@pytest.mark.parametrize("response", ["none", "brickwall"])
@pytest.mark.parametrize("jitter_ps", [0.0, 0.15, 20.0])
def test_aliases_and_trend_across_record_boundary(bins, response, jitter_ps):
    dt = 10e-12
    rng = np.random.default_rng(42)
    voltage = rng.normal(size=(3, bins))
    # Continue past one period. The residual repeats, the linear trend does not.
    times = (np.arange(41) + 0.37) * (bins * dt / 23)
    times += rng.normal(0.0, jitter_ps * 1e-12, times.size)
    cutoff = 31.25 / (bins * dt) if response == "brickwall" else None
    expected = _direct(voltage, dt, response, cutoff, times)
    with patch.object(np.fft, "ifft", wraps=np.fft.ifft) as transform:
        actual = bandlimited_interpolate(voltage, dt, response, cutoff, times)
    assert np.max(np.abs(actual - expected)) < 1e-13 * np.max(np.abs(voltage))
    if jitter_ps == 0:
        assert transform.call_count == 1
    elif jitter_ps == 0.15:
        assert transform.call_count > 1
    else:
        assert transform.call_count == 0


@pytest.mark.parametrize("periods", [31.01, 1_000_000])
def test_incommensurate_or_short_excerpt_uses_direct_sum(periods):
    voltage = np.random.default_rng(42).normal(size=(2, 128))
    times = (np.arange(30) + 0.37) * (128 * DT / periods)
    expected = _direct(voltage, DT, "none", None, times)
    actual = bandlimited_interpolate(voltage, DT, "none", None, times, chunk_size=7)
    np.testing.assert_array_equal(actual, expected)


def test_broadband_record_preserves_large_phase_rounding():
    # Thousands of radians at the last sample: an ulp of phase at the
    # highest frequencies is already larger than the voltage error budget.
    voltage = np.random.default_rng(42).normal(size=(1, 2000))
    times = (np.arange(200) + 0.37) * (10 * DT)
    expected = _direct(voltage, DT, "none", None, times)
    actual = bandlimited_interpolate(voltage, DT, "none", None, times)
    np.testing.assert_array_equal(actual, expected)


def test_jittered_scope_retains_sub_bin_offsets_at_end_of_record():
    dt = 5e-12
    rng = np.random.default_rng(42)
    voltage = filter_waveform(rng.normal(size=(1, 20000)), dt, "brickwall", 3.5e9)
    times = 30e-12 + np.arange(1600) / 16e9 + rng.normal(0.0, 0.15e-12, 1600)
    expected = _direct(voltage, dt, "brickwall", 6e9, times)
    with patch.object(np.fft, "ifft", wraps=np.fft.ifft) as transform:
        actual = bandlimited_interpolate(voltage, dt, "brickwall", 6e9, times)
    assert transform.call_count > 1
    assert np.max(np.abs(actual - expected)) < 1e-13 * np.max(np.abs(voltage))


def test_empty_inputs_and_single_bin():
    times = np.arange(20) * DT
    assert bandlimited_interpolate(np.empty((2, 0)), DT, "none", None, times).shape == (
        2,
        20,
    )
    voltage = np.array([[0.5], [-0.75]])
    for t in (times[:0], times[:1], times):
        actual = bandlimited_interpolate(voltage, DT, "none", None, t)
        np.testing.assert_array_equal(actual, np.repeat(voltage, t.size, axis=1))


@pytest.mark.parametrize(
    ("name", "rate", "bandwidth"),
    [("MXR608A", 16, 6), ("MXR608A", 10, 2.5), ("toy", 20, None)],
)
def test_sampling_and_adc_match_direct_sum(monkeypatch, name, rate, bandwidth):
    component = files("raser.components") / "digitizer" / f"{name}.json"
    values = json.loads(component.read_text(encoding="utf-8"))
    if bandwidth is not None:
        values["bandwidth_GHz"] = bandwidth
    settings = DigitizerSettings.from_component(name, values, rate, 0.2, -0.08)
    dt = 5e-12
    bins = 20000 if name == "MXR608A" else 2000
    t = (np.arange(bins) + 0.5) * dt
    voltage = np.random.default_rng(7).normal(0, 0.001, size=(2, bins))
    voltage -= np.array([[0.05], [0.2]]) * np.exp(-0.5 * ((t - 4e-9) / 0.3e-9) ** 2)

    def sample_and_quantize():
        _, samples = sampling.sample(
            voltage,
            dt,
            [0, 1],
            settings,
            lambda device: np.random.default_rng([7, 0, device]),
            lambda place: np.random.default_rng([7, 1, place]),
        )
        return samples, *quantize(samples, settings)

    actual, codes, clipped = sample_and_quantize()
    monkeypatch.setattr(sampling, "bandlimited_interpolate", _direct)
    expected, expected_codes, expected_clipped = sample_and_quantize()
    assert np.max(np.abs(actual - expected)) < 1e-13 * np.max(np.abs(voltage))
    np.testing.assert_array_equal(codes, expected_codes)
    np.testing.assert_array_equal(clipped, expected_clipped)
