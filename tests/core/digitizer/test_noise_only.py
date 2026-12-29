import numpy as np
import pytest

from raser.core.analysis.pairs import crossing_probability, false_hit_probability
from raser.core.digitizer.noise_only import baseline_rms
from raser.core.digitizer.noise_only import (
    noise_codes,
    noise_statistics,
    noise_volts,
    prepare_sampled_power,
)
from raser.core.digitizer.quantize import to_volts
from raser.core.digitizer.settings import DigitizerSettings
from raser.core.digitizer.sampling import sample
from raser.core.readout.spectral_noise import RECORD
from raser.core.readout.spectral_noise import fft_bin_edges
from raser.core.readout.spectral_noise import noise_from_spectrum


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
        },
        4,
        10,
        0,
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


def _settings(rate, band):
    component = {"channels": 1, "bits": 14, "max_sampling_rate_GSps": rate, "response": "brickwall", "aperture_jitter_ps": 0}
    return DigitizerSettings.from_component("test", {**component, "bandwidth_GHz": band}, rate, 1.0, 0.0)


# Deliberate changes, each red: q without the 2 of Owen's T; the correlation
# of samples two periods apart.
def test_sampled_noise_crosses_10_mV_as_its_samples_say_not_as_the_continuous_rate():
    """2.6 mV rms of white noise to 3.6 GHz, 16 GS/s, windows of 1485 samples:
    1 - exp(-(K - 1) q) of them cross 10 mV upwards, not the twice as many of the
    continuous rate of Rice, nu0 exp(-z**2 / 2) with nu0 = B / sqrt(3)."""
    settings, count, level = _settings(16, 3.6), 1485, 10e-3
    frequencies = np.linspace(0.0, 20e9, 2001)
    density = np.full_like(frequencies, 2.6e-3 / np.sqrt(3.6e9))
    sigma, rho = noise_statistics(frequencies, density[None, :], settings, settings.period_s, [count])
    x = 2 * np.pi * 3.6e9 * settings.period_s
    assert (sigma[0], rho[0, 0]) == pytest.approx((2.6e-3, np.sin(x) / x), rel=1e-3)
    crossing = float(np.sum(crossing_probability(level, sigma, rho[0])))
    expected = -np.expm1(-(count - 1) * crossing)
    rice = -np.expm1(-3.6e9 / np.sqrt(3) * np.exp(-0.5 * (level / sigma[0]) ** 2) * count * settings.period_s)
    power = prepare_sampled_power(frequencies, density, "brickwall", 3.6e9)(fft_bin_edges(count, settings.period_s))
    generator, record, reached = np.random.default_rng(3), RECORD * count, []
    for _ in range(40):
        spectrum = generator.normal(0, record * np.sqrt(power) / 2) + 1j * generator.normal(0, record * np.sqrt(power) / 2)
        spectrum[[0, -1]] = generator.normal(0, record * np.sqrt(power[[0, -1]]))
        windows = np.fft.irfft(spectrum, n=record).reshape(RECORD, count)
        reached.extend(np.any((windows[:, :-1] < level) & (windows[:, 1:] >= level), axis=1))
    share, error = np.mean(reached), np.std(reached) / np.sqrt(len(reached))
    assert abs(share - expected) < 4 * error
    assert rice - share > 10 * error


def _statistics(windows, level):
    """Variance [V^2], lag-1 autocorrelation and downward crossings of `level`
    [V] per window of the rows of `windows` (samples [V])."""
    values = windows - windows.mean()
    lag_1 = np.mean(values[:, 1:] * values[:, :-1]) / np.mean(values**2)
    crossings = np.sum((windows[:, :-1] > level) & (windows[:, 1:] <= level)) / len(windows)
    return np.var(windows), lag_1, crossings


# Deliberate changes, each red: the band of the noise windows not limited by
# the response of the digitizer; their bins of the wrong width (the readout
# step in place of the sampling period); the power of the folded spectrum
# doubled.
def test_noise_windows_have_the_statistics_of_the_noise_the_signal_windows_carry():
    # the signal path: the noise readout adds on its 25 ps bins, then the
    # brick wall of the digitizer and its samples; the noise windows: drawn on
    # the samples from the folded spectrum. White noise to 8 GHz, 2 GHz, 8 GS/s.
    settings = _settings(8, 2)
    frequencies = np.linspace(0.0, 8e9, 801)
    density = np.full_like(frequencies, 1e-8)
    dt, bins, records = 25e-12, 1600, 300
    generator = np.random.default_rng(11)
    signal = np.array([
        sample(noise_from_spectrum(frequencies, density, bins, dt, generator)[None, :], dt, [0], settings,
               lambda device: generator, lambda place: generator)[1][0]
        for _ in range(records)
    ])[:, 8:-8]
    power = prepare_sampled_power(frequencies, density, settings.response, settings.bandwidth_hz)
    noise = np.array([
        noise_volts(power, signal.shape[1] + 16, settings.period_s, generator) for _ in range(records)
    ])[:, 8:-8]
    sigma, rho = noise_statistics(frequencies, density[None, :], settings, settings.period_s, [signal.shape[1] + 16])
    rho = rho[0]
    level = -sigma[0]

    variance_s, lag_s, crossings_s = _statistics(signal, level)
    variance_b, lag_b, crossings_b = _statistics(noise, level)

    assert variance_b == pytest.approx(variance_s, rel=0.05)
    assert variance_b == pytest.approx(sigma[0] ** 2, rel=0.05)
    assert lag_b == pytest.approx(lag_s, abs=0.03) and lag_b == pytest.approx(rho[0], abs=0.03)
    assert crossings_b == pytest.approx(crossings_s, rel=0.08)
    # by symmetry, the downward crossings of -sigma are the upward ones of sigma
    assert crossings_b == pytest.approx(
        (signal.shape[1] - 1) * np.sum(crossing_probability(sigma[0], sigma, rho)),
        rel=0.08,
    )


# Deliberate changes, each red: the frequency of an FFT bin the middle of its
# edges; an electrode without noise left in the sum of the crossings.
def test_noise_of_no_spread_never_crosses_a_level():
    settings = _settings(16, 3.6)
    frequencies = np.array([0.0, 1e3, 2e3])
    # all the power of [0, 1 kHz] falls into the constant of the record: the
    # windows are constant and never cross upwards
    densities = np.array([[1e-3, 1e-3, 0.0], [0.0, 0.0, 0.0]])
    sigma, rho = noise_statistics(
        frequencies, densities, settings, settings.period_s, [64]
    )
    rho = rho[0]
    assert sigma[0] > 0 and rho[0] == 1.0
    assert (sigma[1], rho[1]) == (0.0, 1.0)
    # the mean of the baseline of a constant window is the constant itself
    sigma_b = baseline_rms(
        frequencies, densities, settings, settings.period_s, [64], 16
    )[0]
    assert sigma_b == pytest.approx(sigma, abs=0)
    assert np.all(crossing_probability(3 * sigma[0], sigma, rho) == 0.0)
    # a constant window has no upward crossing, and nothing above its own
    # baseline: no false hit, with or without an edge trigger
    for trigger in (None, ("edge", 0, 3 * sigma[0])):
        assert (
            false_hit_probability((sigma, rho, sigma_b), 64, 16, 3 * sigma[0], trigger)
            == 0.0
        )


# Deliberate change: the correlation of every window length taken on the FFT
# of windows of 64 samples.
def test_the_correlation_of_a_window_is_that_of_the_record_it_is_drawn_from():
    """16 GS/s; noise in 1.0-1.1 MHz, and in the last 0.5 MHz below the Nyquist
    frequency. A window of 10 samples is drawn from a record of 2560 samples,
    whose first frequency, 6.25 MHz, is above the band: its windows are
    constant. One of 40 samples, from 10240 samples, has the band in its
    first frequency, 1.5625 MHz. The Nyquist frequency alternates the sign."""
    settings = _settings(16, 8.0)
    frequencies = np.array([0.0, 0.99e6, 1.0e6, 1.1e6, 1.11e6, 7.9994e9, 7.9995e9, 8.0e9])
    density = 1e-6 * np.array([[0, 0, 1, 1, 0, 0, 0, 0], [0, 0, 0, 0, 0, 0, 1, 1]])
    sigma, rho = noise_statistics(frequencies, density, settings, settings.period_s, [10, 40])
    assert rho[0, 0] == 1.0 and rho[1, 0] == pytest.approx(np.cos(2 * np.pi / (RECORD * 40)), abs=1e-15) and rho[1, 0] < 1.0
    assert rho[:, 1] == pytest.approx([-1.0, -1.0], abs=1e-12)
    generator = np.random.default_rng(5)
    for row, count in enumerate((10, 40)):
        low = noise_volts(prepare_sampled_power(frequencies, density[0], "brickwall", 8e9), count, settings.period_s, generator)
        high = noise_volts(prepare_sampled_power(frequencies, density[1], "brickwall", 8e9), count, settings.period_s, generator)
        assert (np.ptp(low) == 0.0) == (rho[row, 0] == 1.0)
        np.testing.assert_allclose(high[1:], -high[:-1], rtol=1e-9)
    assert np.all(sigma > 0)


# Deliberate change, red: the electrodes of sigma 0 not left out (0 / 0).
def test_an_electrode_without_noise_beside_one_with_noise_adds_no_crossing():
    with np.errstate(all="raise"):
        both = false_hit_probability(
            ([0.0, 2.6e-3], [1.0, 0.67], [0.0, 0.26e-3]), 1485, 240, 10e-3, None
        )
    alone = false_hit_probability(([2.6e-3], [0.67], [0.26e-3]), 1485, 240, 10e-3, None)
    assert both == pytest.approx(alone, rel=1e-12) and alone > 0


def test_noise_volts_and_digitizer_cache_bin_powers_bit_identically(
    tmp_path, monkeypatch
):
    from raser.core.digitizer import noise_only as noise_only_mod
    from raser.core.digitizer.digital_waveforms import read_digitized
    from raser.core.digitizer.job import write_digitized
    from raser.core.readout.waveforms import (
        EventWaveforms,
        append_waveforms,
        write_noise_spectra,
    )

    frequencies = np.linspace(0.0, 20e9, 401)
    density_a = np.full_like(frequencies, 2e-8)
    density_b = np.full_like(frequencies, 5e-8)
    settings = _settings(16, 6.0)
    sampled = prepare_sampled_power(
        frequencies, density_a, settings.response, settings.bandwidth_hz
    )

    calls = 0
    real_band_power = noise_only_mod.band_power

    def counted_band_power(*args, **kwargs):
        nonlocal calls
        calls += 1
        return real_band_power(*args, **kwargs)

    monkeypatch.setattr(noise_only_mod, "band_power", counted_band_power)
    first = noise_volts(sampled, 64, settings.period_s, np.random.default_rng(19))
    calls_after_first = calls
    assert calls_after_first >= 1
    second = noise_volts(sampled, 64, settings.period_s, np.random.default_rng(19))
    assert calls == calls_after_first
    np.testing.assert_array_equal(first, second)

    # Uncached plain callable must match bit-for-bit.
    def uncached(edges):
        return sampled(edges)

    expected = noise_volts(uncached, 64, settings.period_s, np.random.default_rng(19))
    np.testing.assert_array_equal(first, expected)

    # Different count triggers recomputation, then reuses cache again.
    other = noise_volts(sampled, 80, settings.period_s, np.random.default_rng(23))
    calls_after_other = calls
    assert calls_after_other > calls_after_first
    again = noise_volts(sampled, 80, settings.period_s, np.random.default_rng(23))
    assert calls == calls_after_other
    np.testing.assert_array_equal(other, again)

    # Across many events and electrodes in write_digitized, equal spectra share
    # one folded-power integration per (spectrum, count, period).
    readout = tmp_path / "readout.h5"
    dt = 25e-12
    for ev in range(8):
        append_waveforms(
            readout,
            ["e0", "e1", "e2", "e3"],
            dt,
            10 * dt,
            EventWaveforms(ev, 0.0, np.zeros((1, 80)), ["e0"]),
            pulse_edge=["falling"] * 4,
        )
    # e1 and e2 share density_a; e3 has density_b.
    write_noise_spectra(
        readout, frequencies, [density_a, density_a, density_a, density_b]
    )
    calls = 0
    output = tmp_path / "digitizer.h5"
    write_digitized(readout, output, settings, "test", 31, 0, tmp_path / "plots")
    # 2 unique spectra * 1 Nyquist zone (0..6 GHz < 8 GHz) for events +
    # noise_statistics (4 electrodes) + baseline_rms (4 electrodes) = 2 + 8 = 10
    # vs 8 events * 3 noise electrodes + 8 = 32 without caching.
    assert calls == 2 + 8
    dig = read_digitized(output)
    assert len(dig.events) == 8
    for ev in dig.events:
        assert ev.noise_only.tolist() == [False, True, True, True]

    # Compatibility helper bin_power caches read-only arrays per (count, period).
    bp1 = sampled.bin_power(64, settings.period_s)
    bp2 = sampled.bin_power(64, settings.period_s)
    assert bp1 is bp2 and not bp1.flags.writeable


def test_twenty_distinct_digitizer_spectra_build_plans_without_thrashing(monkeypatch):
    from raser.core.digitizer import noise_only as noise_only_mod
    from raser.core.digitizer.job import _NoisePowerCache

    settings = _settings(16, 6.0)
    freqs = np.geomspace(1e3, 20e9, 200)
    n_spectra = 20
    densities = np.array(
        [
            (1.0 + 0.05 * i)
            * 1e-8
            * np.sqrt(1.0 + 1e7 / freqs)
            / np.sqrt(1.0 + (freqs / (3e9 + 1e8 * i)) ** 2)
            for i in range(n_spectra)
        ]
    )
    cache = _NoisePowerCache((freqs, densities), settings)

    builds = 0
    real_prepare = noise_only_mod.prepare_noise_plan

    def counted_prepare(in_band, bins):
        nonlocal builds
        builds += 1
        return real_prepare(in_band, bins)

    monkeypatch.setattr(noise_only_mod, "prepare_noise_plan", counted_prepare)
    rng = np.random.default_rng(99)
    for _ in range(5):
        for place in range(n_spectra):
            wave = noise_volts(cache.for_place(place), 1600, settings.period_s, rng)
            assert wave.shape == (1600,) and np.all(np.isfinite(wave))
    assert builds == n_spectra
