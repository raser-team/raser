"""The range of a digitizer: from the waveforms, from config.json, or unset."""

import re
import warnings

import numpy as np
import pytest

from raser.core.digitizer.digital_waveforms import read_digitized
from raser.core.digitizer.job import (
    range_from_readout_files,
    write_digitized,
)
from raser.core.digitizer.quantize import quantize
from raser.core.digitizer.range_from_waveforms import range_from_waveforms
from raser.core.digitizer.sampling import sample
from raser.core.digitizer.settings import DigitizerSettings
from raser.core.readout.waveforms import (
    EventWaveforms,
    append_waveforms,
    read_waveforms,
    write_noise_spectra,
)

DT = 50e-12
BINS = 100
SEED = 0
# Ten small pulses from +10 mV to +26 mV plus one +1 V extreme pulse so
# full-sampled extrema must span the whole range without clipping any event.
PEAKS = [0.010, 0.011, 0.012, 0.013, 0.014, 0.015, 0.016, 0.017, 0.018, 0.026, 1.0]


def _settings(full_scale_V=None, offset_V=None):
    # range unset: the job takes it from the waveforms, or leaves it unset
    return DigitizerSettings.from_component(
        "test",
        {
            "channels": 4,
            "bits": 8,
            "max_sampling_rate_GSps": 16,
            "response": "none",
            "aperture_jitter_ps": 0,
        },
        16,
        full_scale_V,
        offset_V,
    )


def _pulse(peak_V):
    """One raised cosine over the record: zero at both ends, peak in the middle.

    It is a DC term and the first harmonic of the record, so the band-limited
    interpolation reproduces it exactly: the baseline stays at zero instead of
    ringing below it.
    """
    centres = (np.arange(BINS) + 0.5) * DT
    return peak_V * 0.5 * (1 - np.cos(2 * np.pi * centres / (BINS * DT)))


def _append(path, number, voltage, electrodes=None):
    append_waveforms(
        path,
        ["a"],
        DT,
        10 * DT,
        EventWaveforms(number, 0.0, np.asarray(voltage, dtype=float), electrodes),
        pulse_edge=["falling"],
    )


def _readout(path, peaks=PEAKS):
    for number, peak in enumerate(peaks, start=1):
        _append(path, number, _pulse(peak)[None, :])
    return path


def _digitize(readout, output, settings):
    write_digitized(
        readout,
        output,
        settings,
        "test",
        SEED,
        0,
        None,
    )


def _sampled(readout, settings):
    """Sample every event with the generators job.py seeds."""
    result = []
    for event in readout.events:
        places = [readout.electrodes.index(name) for name in event.electrodes]

        def rng_device(device, number=event.event):
            return np.random.default_rng([SEED, number, 0, device])

        def rng_electrode(place, number=event.event):
            return np.random.default_rng([SEED, number, 1, place])

        _, samples = sample(
            event.voltage, readout.dt, places, settings, rng_device, rng_electrode
        )
        result.append(samples)
    return result


# Deliberate change: dropping the largest pulse from the range or dropping the
# half-code margin at the ends so the extreme sample clips.
def test_the_range_comes_from_all_sampled_extrema_without_clipping(tmp_path, capsys):
    settings = _settings()
    readout_path = _readout(tmp_path / "readout.h5")
    output = tmp_path / "digitizer.h5"
    _digitize(readout_path, output, settings)

    readout = read_waveforms(readout_path)
    sampled = _sampled(readout, settings)
    maxima = [float(values.max()) for values in sampled]
    minima = [float(values.min()) for values in sampled]
    assert len(maxima) == 11
    upper = max(maxima)
    lower = min(minima)
    codes = 1 << settings.bits
    # The half-code margins push the required span just past the 1 V step.
    assert 1.0 < (upper - lower) * codes / (codes - 1) < 1.01
    expected_lsb = 2.0 / codes
    expected_offset = 0.5

    result = read_digitized(output)
    assert result.range_from == "waveforms"
    assert result.range_beyond == 0
    assert result.lsb_V == pytest.approx(expected_lsb, rel=1e-12, abs=0)
    assert result.offset_V == pytest.approx(expected_offset, rel=1e-12, abs=0)

    expected = _settings(2.0, 0.5)
    for event, values in zip(result.events, sampled, strict=True):
        np.testing.assert_array_equal(event.code, quantize(values, expected)[0])
    clipped = [int(event.clipped[0]) for event in result.events]
    assert all(count == 0 for count in clipped)
    assert "0 of 11 events go beyond it" in capsys.readouterr().out


# Deliberate change: the range from config.json ignored in favour of the
# waveform range, or the codes quantised with a range the file does not name.
def test_a_given_range_is_used_as_it_is(tmp_path):
    settings = _settings(0.04, -0.01)
    readout_path = _readout(tmp_path / "readout.h5")
    output = tmp_path / "digitizer.h5"
    _digitize(readout_path, output, settings)

    sampled = _sampled(read_waveforms(readout_path), settings)
    result = read_digitized(output)
    assert result.range_from == "config"
    assert result.range_beyond == 0
    assert result.lsb_V == pytest.approx(0.04 / (1 << settings.bits), rel=1e-12, abs=0)
    assert result.offset_V == pytest.approx(-0.01, rel=1e-12, abs=0)
    for event, values in zip(result.events, sampled, strict=True):
        codes, _ = quantize(values, settings)
        np.testing.assert_array_equal(event.code, codes)


@pytest.mark.parametrize(
    "lower,upper,full_scale,offset",
    [
        (-0.237, 0.2, 0.5, -0.025),
        (-0.2, 0.237, 0.5, 0.025),
        (-0.2, 0.225, 0.5, 0.025),  # exactly half a centre step
        (-0.25, 0.245, 0.5, 0.0),  # inclusive lower rail
        (-0.245, 0.25, 0.8, 0.0),  # exclusive upper rail after rounding
        (-0.26, 0.24, 0.8, 0.0),  # one code of margin needs the next step
        (0.117, 0.198, 0.1, 0.16),
    ],
)
def test_standard_range_holds_both_extrema_after_rounding_the_centre(
    lower, upper, full_scale, offset
):
    assert range_from_waveforms([upper], [lower], 8) == (
        full_scale, offset, lower, upper, 0
    )
    settings = _settings(full_scale, offset)
    values = np.array([[lower, upper]])
    raw = np.floor((values - offset) / settings.lsb_V) + 128
    assert 0 <= raw.min() <= raw.max() < 256
    codes, clipped = quantize(values, settings)
    np.testing.assert_array_equal(codes, raw)
    assert clipped.tolist() == [0]


def test_scale_advances_even_when_one_twentieth_underflows():
    lower = float(np.nextafter(0.0, -np.inf))
    span, offset, _, _, beyond = range_from_waveforms([0.0], [lower], 1)
    assert span == 2e-323 and offset - span / 2 <= lower < 0 < offset + span / 2
    assert beyond == 0


# Deliberate change: the both-or-neither check accepting one unset value.
@pytest.mark.parametrize(
    "full_scale_V, offset_V", [(None, -0.01), (0.04, None)]
)
def test_only_one_of_the_two_range_values_left_null_is_refused(
    full_scale_V, offset_V
):
    with pytest.raises(ValueError) as error:
        _settings(full_scale_V, offset_V)
    message = str(error.value)
    assert "digitizer.full_scale_V" in message
    assert "digitizer.offset_V" in message


# Deliberate change: the panel keys of the digitizer component not refused when
# they are still there.
@pytest.mark.parametrize(
    "key", ["sampling_rate_GSps", "full_scale_V", "offset_V"]
)
def test_a_component_that_still_has_a_panel_key_is_refused(key):
    values = {
        "channels": 4,
        "bits": 8,
        "max_sampling_rate_GSps": 16,
        "response": "none",
        "aperture_jitter_ps": 0,
        key: 1.0,
    }
    with pytest.raises(ValueError, match=re.escape(f"digitizer.{key}")):
        DigitizerSettings.from_component("test", values, 16, 0.04, 0.0)


# Deliberate change: the finite, order, bit count, and narrow-span checks of
# the range dropped.
@pytest.mark.parametrize(
    "maxima, minima, bits, message",
    [
        ([np.nan], [0.0], 8, "finite"),
        ([1.0], [np.inf], 8, "finite"),
        ([0.0], [1.0], 8, "minimum is above"),
        ([1.0], [0.0], 0, "bits"),
        ([1.0], [0.0], 16, "bits"),
        ([1.0], [0.0], 8.0, "bits"),
        ([1.0], [0.0], True, "bits"),
        ([np.nextafter(1.0, np.inf)], [1.0], 8, "too narrow"),
    ],
)
def test_range_from_waveforms_refuses_bad_bounds(maxima, minima, bits, message):
    with pytest.raises(ValueError, match=message):
        range_from_waveforms(maxima, minima, bits)


def test_a_scan_point_writes_one_range_into_every_job(tmp_path):
    settings = _settings()
    first = _readout(tmp_path / "first.h5", PEAKS[:6])
    second = _readout(tmp_path / "second.h5", PEAKS[6:])
    seeds = [SEED, SEED + 1]
    resolved = range_from_readout_files([first, second], settings, seeds)
    outputs = [tmp_path / "first_digitized.h5", tmp_path / "second_digitized.h5"]

    for readout_path, digitizer_path, seed in zip(
        [first, second], outputs, seeds, strict=True
    ):
        write_digitized(
            readout_path,
            digitizer_path,
            settings,
            "test",
            seed,
            0,
            None,
            resolved_range=resolved,
        )

    records = [read_digitized(path) for path in outputs]
    codes = 1 << settings.bits
    for record in records:
        assert record.range_from == "waveforms"
        assert record.lsb_V == pytest.approx(resolved.full_scale_V / codes, rel=1e-12)
        assert record.offset_V == pytest.approx(resolved.offset_V, rel=1e-12)
        assert record.range_beyond == resolved.beyond
    assert records[0].lsb_V == records[1].lsb_V
    assert records[0].offset_V == records[1].offset_V


def test_a_scan_point_refuses_bad_inputs(tmp_path):
    settings = _settings()
    path = _readout(tmp_path / "readout.h5")
    with pytest.raises(ValueError, match="no readout file"):
        range_from_readout_files([], settings, [])
    with pytest.raises(ValueError, match="one seed"):
        range_from_readout_files([path], settings, [0, 1])
    with pytest.raises(ValueError, match="integer"):
        range_from_readout_files([path], settings, [True])
    ideal = DigitizerSettings.from_component("ideal", {"ideal": True}, None, None, None)
    with pytest.raises(ValueError, match="ideal digitizer"):
        range_from_readout_files([path], ideal, [0])
    resolved = range_from_readout_files([path], settings, [0])
    with pytest.raises(ValueError, match="ideal digitizer has no finite range"):
        write_digitized(
            path,
            tmp_path / "ideal.h5",
            ideal,
            "ideal",
            0,
            0,
            None,
            resolved_range=resolved,
        )
    write_digitized(
        path,
        tmp_path / "ideal_pt.h5",
        ideal,
        "ideal",
        0,
        0,
        None,
    )
    assert read_digitized(tmp_path / "ideal_pt.h5").ideal is True


def test_a_waveform_of_one_sampling_point_is_refused_when_setting_the_range(
    tmp_path,
):
    readout_path = tmp_path / "readout.h5"
    append_waveforms(
        readout_path,
        ["a"],
        DT,
        10 * DT,
        EventWaveforms(1, 0.0, np.array([[0.1]])),
        pulse_edge=["falling"],
    )
    with pytest.raises(ValueError, match="needs at least 2"):
        _digitize(readout_path, tmp_path / "digitizer.h5", _settings())


# Deliberate change: excluding pure-noise windows from the automatic range, or
# accepting an explicit "none" resolved range when noise-only channels exist.
def test_pure_noise_node_sets_auto_range_and_explicit_none_range_is_refused(tmp_path):
    from raser.core.digitizer.job import DigitizerRange

    readout_path = tmp_path / "readout.h5"
    for number in range(1, 4):
        _append(readout_path, number, np.empty((0, BINS)), electrodes=[])
    write_noise_spectra(readout_path, [1e3, 1e10], [[1e-15, 1e-15]])

    auto_out = tmp_path / "digitizer_auto.h5"
    _digitize(readout_path, auto_out, _settings())
    result = read_digitized(auto_out)
    assert result.range_from == "waveforms"
    assert result.range_beyond == 0
    assert all(int(ev.clipped[0]) == 0 and bool(ev.noise_only[0]) for ev in result.events)

    none_range = DigitizerRange(float("nan"), float("nan"), float("nan"), float("nan"), 0, 0, "none")
    with pytest.raises(ValueError, match="noise-only electrodes need a range"):
        write_digitized(
            readout_path,
            tmp_path / "digitizer_none.h5",
            _settings(),
            "test",
            SEED,
            0,
            None,
            resolved_range=none_range,
        )


# Deliberate change: the check that lower and upper land in code 0 and the top
# code removed, so a span of one ulp quantises upper beyond the top code.
def test_a_span_too_narrow_for_the_end_codes_is_refused():
    lower = 1000.0
    upper = float(np.nextafter(lower, np.inf))
    with pytest.raises(ValueError, match=re.escape("digitizer.full_scale_V")):
        range_from_waveforms([upper], [lower], 8)


# Deliberate change: the count check dropped from the first pass, so the event
# of one sampling point reaches the range as a flat waveform.
def test_an_event_of_one_sampling_point_is_refused_for_its_count(tmp_path):
    readout_path = tmp_path / "readout.h5"
    # two bins of 50 ps hold one sampling period of 62.5 ps
    _append(readout_path, 1, np.array([[0.01, 0.02]]))
    with pytest.raises(ValueError, match="needs at least 2"):
        _digitize(readout_path, tmp_path / "digitizer.h5", _settings())


# Deliberate change: casting float codes to int64 before clipping (wrapping
# large pulses on a narrow fixed range), or clipping extreme pulses under
# full-extrema auto-range.
def test_narrow_fixed_range_clips_large_outliers_and_auto_range_holds_all_extrema(
    tmp_path,
):
    limit = 1.0e-24
    readout_path = tmp_path / "narrow-readout.h5"
    for number in range(10):
        append_waveforms(
            readout_path,
            ["a", "b"],
            DT,
            0.0,
            EventWaveforms(
                number, 0.0, np.array([[-limit] * 4, [limit] * 4], dtype=float)
            ),
            pulse_edge=["falling", "rising"],
        )
    append_waveforms(
        readout_path,
        ["a", "b"],
        DT,
        0.0,
        EventWaveforms(10, 0.0, np.array([[-0.02] * 4, [0.02] * 4], dtype=float)),
        pulse_edge=["falling", "rising"],
    )
    auto_out = tmp_path / "auto-digitizer.h5"
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        _digitize(readout_path, auto_out, _settings())

    assert not [w for w in caught if issubclass(w.category, RuntimeWarning)]
    result = read_digitized(auto_out)
    assert result.range_from == "waveforms"
    assert result.range_beyond == 0
    assert all(int(ev.clipped.sum()) == 0 for ev in result.events)
    assert result.lsb_V == 0.05 / 256
    assert result.events[-1].code.tolist() == [[25] * 3, [230] * 3]

    fixed_out = tmp_path / "fixed-digitizer.h5"
    with warnings.catch_warnings(record=True) as caught_fixed:
        warnings.simplefilter("always")
        _digitize(readout_path, fixed_out, _settings(2 * limit * 256 / 255, 0.0))
    assert not [w for w in caught_fixed if issubclass(w.category, RuntimeWarning)]
    fixed = read_digitized(fixed_out)
    assert fixed.range_from == "config"
    assert fixed.events[-1].code.tolist() == [[0] * 3, [255] * 3]
    assert fixed.events[-1].clipped.tolist() == [3, 3]


# Deliberate change: single-job automatic range errors drop the readout file
# path prefix, or duplicate it when range_from_readout_files already added it.
def test_single_job_auto_range_errors_name_readout_path_once(tmp_path):
    flat_path = tmp_path / "flat-readout.h5"
    _append(flat_path, 0, np.zeros((1, 4), dtype=float))
    with pytest.raises(ValueError) as flat_exc:
        _digitize(flat_path, tmp_path / "flat-digitizer.h5", _settings())
    flat_message = str(flat_exc.value)
    assert flat_message.startswith(f"{flat_path}: ")
    assert flat_message.count(str(flat_path)) == 1
    assert "flat" in flat_message

    short_path = tmp_path / "short-readout.h5"
    _append(short_path, 0, np.array([[0.01, 0.02]], dtype=float))
    with pytest.raises(ValueError) as short_exc:
        _digitize(short_path, tmp_path / "short-digitizer.h5", _settings())
    short_message = str(short_exc.value)
    assert short_message.startswith(f"{short_path}: ")
    assert short_message.count(str(short_path)) == 1
    assert "needs at least 2" in short_message


# Deliberate change: range_from_waveforms only checks floored end codes and
# misses endpoints that still hit the float64 upper rail and count as clipped.
@pytest.mark.parametrize(
    ("lower", "upper"),
    [
        (1.0, float(np.nextafter(np.nextafter(1.0, np.inf), np.inf))),
        (
            float.fromhex("0x1.0000000000000p-1020"),
            float.fromhex("0x1.00000000004fep-1020"),
        ),
    ],
)
def test_range_from_waveforms_refuses_endpoints_that_clip_at_rails(
    lower: float, upper: float
) -> None:
    with pytest.raises(ValueError, match="too narrow"):
        range_from_waveforms([upper], [lower], 10)


# Deliberate change: the spectra read whenever other positions are given.
def test_a_position_that_holds_every_event_of_the_others_needs_no_spectra(tmp_path):
    here, there = _readout(tmp_path / "readout.C1.h5", PEAKS[:3]), _readout(tmp_path / "readout.C2.h5", PEAKS[:3])
    write_digitized(here, tmp_path / "digitizer.h5", _settings(), "test", SEED, 0, None, others=[there])
    digitized = read_digitized(tmp_path / "digitizer.h5")
    assert [event.event for event in digitized.events] == [1, 2, 3]
    assert not any(np.any(event.noise_only) for event in digitized.events)


@pytest.mark.parametrize(
    ("maxima", "minima"),
    [([0.0], [0.0]), ([np.nextafter(1.0, np.inf)], [1.0])],
    ids=("flat", "too-narrow"),
)
def test_a_failed_range_names_the_keys_it_is_given_or_the_common_ones(maxima, minima):
    slot = {
        "full_scale_key": "digitizer.Device.full_scale_V",
        "offset_key": "digitizer.Device.offset_V",
    }
    with pytest.raises(
        ValueError,
        match=r"digitizer\.Device\.full_scale_V and digitizer\.Device\.offset_V",
    ):
        range_from_waveforms(maxima, minima, 8, **slot)
    with pytest.raises(
        ValueError, match=r"digitizer\.full_scale_V and digitizer\.offset_V"
    ):
        range_from_waveforms(maxima, minima, 8)
