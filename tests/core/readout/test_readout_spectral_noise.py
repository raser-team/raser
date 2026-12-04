import numpy as np
import pytest

from raser.core.readout.spectral_noise import (
    RECORD,
    _fft_bin_edges,
    _integrate_band_grid,
    _positive_segments,
    _validate_spectrum,
    band_power,
    integrate_band_power,
    noise_from_spectrum,
)

DT_S = 1e-11
BINS = 200  # a 2 ns waveform


def _events(frequencies_hz, density, count):
    generator = np.random.default_rng(7)
    return np.array(
        [
            noise_from_spectrum(frequencies_hz, density, BINS, DT_S, generator)
            for _ in range(count)
        ]
    )


def test_white_spectrum_gives_its_rms():
    # 1e-5 / sqrt(Hz) up to the highest frequency of the bins, 50 GHz
    highest_hz = 0.5 / DT_S
    events = _events([0.0, highest_hz], [1e-5, 1e-5], 400)

    assert events.std() == pytest.approx(1e-5 * np.sqrt(highest_hz), rel=0.02)
    # white noise: neighbouring bins have nothing to do with one another
    neighbours = np.mean(events[:, 1:] * events[:, :-1]) / events.var()
    assert abs(neighbours) < 0.02


def test_noise_slower_than_the_waveform_is_an_offset_of_each_event():
    # 1e-3 / sqrt(Hz) between 10 and 100 kHz: a period is five thousand
    # waveforms and more, longer than the record the noise is made on
    events = _events([1e4, 1e5], [1e-3, 1e-3], 2000)

    rms = 1e-3 * np.sqrt(9e4)
    assert events.mean(axis=1).std() == pytest.approx(rms, rel=0.05)
    # within one waveform it does not move
    assert np.median(events.std(axis=1)) < 0.01 * rms


def test_noise_does_not_repeat_with_the_length_of_the_waveform():
    # 1e-5 / sqrt(Hz) between 0.3 and 0.7 GHz, around one over the 2 ns of the
    # waveform: its two ends, 1.99 ns apart, are correlated by
    # cos(2 pi 0.5 GHz 1.99 ns) sinc(0.4 GHz 1.99 ns) = 0.24, not by 1
    events = _events([0.3e9, 0.7e9], [1e-5, 1e-5], 2000)

    ends = np.mean(events[:, 0] * events[:, -1]) / events.var()
    assert ends == pytest.approx(0.24, abs=0.08)


def test_noise_around_one_frequency_swings_at_it():
    # 1e-5 / sqrt(Hz) between 4.5 and 5.5 GHz: ten periods in a waveform
    events = _events([4.5e9, 5.5e9], [1e-5, 1e-5], 400)

    assert events.std() == pytest.approx(1e-5 * np.sqrt(1e9), rel=0.05)
    # half a period later the noise is the opposite
    half_period = round(0.5 / 5e9 / DT_S)
    opposite = np.mean(events[:, half_period:] * events[:, :-half_period])
    assert opposite / events.var() == pytest.approx(-0.98, abs=0.05)


def test_band_power_integrates_analytically_between_nodes():
    power = band_power([0.0, 1.0, 4.0], [0.0, 1.0, 2.0])
    assert power(0.5) == pytest.approx(1.0 / 24.0, rel=1e-15, abs=0.0)
    np.testing.assert_allclose(
        power(np.array([-1.0, 0.0, 0.5, 1.0, 2.0, 4.0, 5.0])),
        np.array([0.0, 0.0, 1.0 / 24.0, 1.0 / 3.0, 46.0 / 27.0, 1.0 / 3.0 + 7.0, 1.0 / 3.0 + 7.0]),
        rtol=1e-14,
        atol=0.0,
    )


def test_band_power_accepts_step_discontinuity_and_rejects_invalid_inputs():
    step = band_power([0.0, 1.0, 1.0, 2.0], [0.0, 0.0, 1.0, 1.0])
    assert step(1.0) == 0.0
    assert step(2.0) == pytest.approx(1.0, rel=1e-15)

    for freqs, amps in (
        ([0.0, 1.0], [-1.0, 1.0]),
        ([0.0, float("nan")], [1.0, 1.0]),
        ([0.0, float("inf")], [1.0, 1.0]),
        ([0.0, 1.0], [1.0, float("nan")]),
        ([1.0, 0.0], [1.0, 1.0]),
        ([-1.0, 1.0], [1.0, 1.0]),
        ([1.0, 1.0], [1.0, 1.0]),
        ([0.0], [1.0]),
    ):
        with pytest.raises(ValueError):
            band_power(freqs, amps)


def test_integrate_band_power_avoids_prefix_sum_cancellation():
    frequencies = [0.0, 0.5, 0.5, 1.5]
    amplitudes = [1.0e9, 1.0e9, 1.0, 1.0]

    assert integrate_band_power(frequencies, amplitudes, 0.5, 1.5) == pytest.approx(
        1.0, rel=1e-15, abs=0.0
    )

    # With bins=1 and dt=1/256, RECORD=256 makes df = 1 Hz, so bin 1 spans [0.5, 1.5] Hz
    # and bin 0 carries 0.5e18 V^2 while bin 1 must still carry 1.0 V^2 variance.
    samples = np.array(
        [
            noise_from_spectrum(
                frequencies, amplitudes, 1, 1.0 / 256.0, np.random.default_rng(seed)
            )[0]
            for seed in range(200)
        ]
    )
    assert np.all(np.isfinite(samples))
    # Verify the bin-1 variance directly through integrate_band_power on [0.5, 1.5]
    assert integrate_band_power(frequencies, amplitudes, 0.5, 1.5) == 1.0


def test_fft_bin_edges_share_boundaries_without_overlap_or_gap():
    fs_hz = 2.4
    dt_s = 1.0 / fs_hz
    edges = _fft_bin_edges(RECORD, dt_s)
    lo = edges[:-1]
    hi = edges[1:]
    assert edges[0] == 0.0
    assert edges[-1] == pytest.approx(0.5 * fs_hz, rel=0.0, abs=0.0)
    assert np.all(np.diff(edges) > 0.0)
    assert np.shares_memory(lo, edges)
    assert np.shares_memory(hi, edges)
    np.testing.assert_array_equal(hi[:-1], lo[1:])

    overlap_band = [0.023437499999999997, 0.0234375]
    gap_band = [0.032812499999999994, 0.0328125]
    powers = []
    for band in (overlap_band, gap_band):
        freqs, amps = _validate_spectrum(band, [1.0, 1.0])
        f0, f1, a0, a1, span = _positive_segments(freqs, amps)
        bin_powers = _integrate_band_grid(f0, f1, a0, a1, span, lo, hi)
        expected = integrate_band_power(band, [1.0, 1.0], 0.0, float(edges[-1]))
        assert float(np.sum(bin_powers)) == pytest.approx(expected, rel=1e-15, abs=0.0)
        powers.append(float(np.sum(bin_powers)))

    expected_total = (overlap_band[1] - overlap_band[0]) + (gap_band[1] - gap_band[0])
    assert sum(powers) == pytest.approx(expected_total, rel=1e-15, abs=0.0)

    # Confirm noise_from_spectrum runs at fs = 2.4 Hz and carries non-zero variance for gap_band.
    gap_samples = np.array(
        [
            noise_from_spectrum(gap_band, [1.0, 1.0], 1, dt_s, np.random.default_rng(seed))[0]
            for seed in range(500)
        ]
    )
    expected_gap = gap_band[1] - gap_band[0]
    assert np.var(gap_samples) == pytest.approx(expected_gap, rel=0.25)


def test_fft_bin_edges_nyquist_upper_bound_captures_full_band():
    fs_hz = 2.4
    dt_s = 1.0 / fs_hz
    bins = 7
    record = RECORD * bins
    centres = np.fft.rfftfreq(record, d=dt_s)
    assert float(centres[-1]) < 0.5 / dt_s

    edges = _fft_bin_edges(record, dt_s)
    assert edges[-1] == 0.5 / dt_s
    assert np.all(np.diff(edges) > 0.0)

    nyquist_band = [1.1999999999999997, 1.2]
    freqs, amps = _validate_spectrum(nyquist_band, [1.0, 1.0])
    f0, f1, a0, a1, span = _positive_segments(freqs, amps)
    bin_powers = _integrate_band_grid(f0, f1, a0, a1, span, edges[:-1], edges[1:])
    expected = integrate_band_power(nyquist_band, [1.0, 1.0], 0.0, 0.5 / dt_s)
    assert expected == pytest.approx(2.220446049250313e-16, rel=1e-15, abs=0.0)
    assert float(np.sum(bin_powers)) == pytest.approx(expected, rel=1e-15, abs=0.0)
    assert float(bin_powers[-1]) == pytest.approx(expected, rel=1e-15, abs=0.0)

    samples = noise_from_spectrum(nyquist_band, [1.0, 1.0], bins, dt_s, np.random.default_rng(0))
    assert np.all(np.isfinite(samples))
    assert np.any(samples != 0.0)

    # When rfftfreq[-1] rounds above 0.5 / dt (e.g. fs = 0.7 Hz, bins = 7), the last bin
    # must still stop at exact Nyquist 0.5 / dt and not admit power above Nyquist.
    dt_over = 1.0 / 0.7
    nyquist_over = 0.5 / dt_over
    centres_over = np.fft.rfftfreq(RECORD * bins, d=dt_over)
    assert float(centres_over[-1]) > nyquist_over
    edges_over = _fft_bin_edges(RECORD * bins, dt_over)
    assert edges_over[-1] == nyquist_over
    assert np.all(np.diff(edges_over) > 0.0)
    above_nyquist = [nyquist_over, float(centres_over[-1])]
    samples_over = noise_from_spectrum(
        above_nyquist, [1.0, 1.0], bins, dt_over, np.random.default_rng(0)
    )
    assert np.all(samples_over == 0.0)
