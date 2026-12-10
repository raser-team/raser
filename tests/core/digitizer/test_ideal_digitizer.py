"""The ideal oscilloscope: pass-through voltages, no range, no quantisation."""

import warnings
from dataclasses import replace

import h5py
import numpy as np
import pytest

from raser.core.digitizer.digital_waveforms import (
    DigitizerFileSettings,
    EventDigitized,
    append_digitized,
    read_digitized,
)
from raser.core.digitizer.job import write_digitized
from raser.core.digitizer.quantize import quantize
from raser.core.digitizer.settings import DigitizerSettings
from raser.core.readout.waveforms import EventWaveforms, append_waveforms

DT_S = 50e-12
BINS = 64
PRE_WINDOW = 10 * DT_S


def _settings(sampling_rate=None):
    return DigitizerSettings.from_component(
        "ideal", {"ideal": True}, sampling_rate, None, None
    )


def _readout(path, traces, starts):
    for number, (volts, start) in enumerate(zip(traces, starts, strict=True)):
        append_waveforms(
            path,
            ["a", "b"][: volts.shape[0]],
            DT_S,
            PRE_WINDOW,
            EventWaveforms(number, start, volts),
            pulse_edge=["falling"] * volts.shape[0],
        )


def test_the_readout_bins_pass_through_without_a_range_or_a_code(tmp_path):
    readout = tmp_path / "readout.h5"
    trace = np.zeros((2, BINS))
    # nine orders of magnitude, none of them clipped or quantised
    trace[0] = np.linspace(1e-9, 1e3, BINS)
    trace[1] = np.linspace(-1e-9, -1e3, BINS)
    _readout(readout, [trace], [2.0e-9])
    digitized_path = tmp_path / "digitizer.h5"

    write_digitized(
        readout,
        digitized_path,
        _settings(),
        "ideal",
        3,
        0,
        tmp_path / "plots",
        lambda event: [],
    )

    result = read_digitized(digitized_path)
    assert result.ideal is True
    event = result.events[0]
    assert event.code is None
    np.testing.assert_array_equal(event.voltage, trace)
    np.testing.assert_array_equal(event.t0, [2.0e-9 + 0.5 * DT_S] * 2)
    np.testing.assert_array_equal(event.clipped, [0, 0])
    assert result.sampling_period == pytest.approx(DT_S, rel=1e-15)
    assert np.isnan(result.lsb_V) and np.isnan(result.offset_V)
    assert result.bits == 0 and result.channels == 0
    assert result.range_from == "ideal" and result.range_beyond == 0
    with h5py.File(digitized_path, "r") as file:
        assert bool(file.attrs["ideal"]) is True
        assert "code" not in file
        assert file["voltage"].dtype == np.dtype("float64")
        assert set(file) == {
            "event",
            "count",
            "stored",
            "index",
            "t0",
            "clipped",
            "noise_only",
            "voltage",
        }


def test_a_written_sampling_rate_resamples_without_clipping(tmp_path):
    readout = tmp_path / "readout.h5"
    trace = np.full((1, BINS), 1e3)
    trace[0, BINS // 2 :] = -1e3
    _readout(readout, [trace], [0.0])
    digitized_path = tmp_path / "digitizer.h5"

    write_digitized(
        readout,
        digitized_path,
        _settings(20.0),
        "ideal",
        3,
        0,
        tmp_path / "plots",
        lambda event: [],
    )

    result = read_digitized(digitized_path)
    event = result.events[0]
    assert event.voltage.min() == pytest.approx(-1e3, rel=1e-12)
    assert event.voltage.max() == pytest.approx(1e3, rel=1e-12)
    np.testing.assert_array_equal(event.clipped, [0])
    # 20 GS/s on a 50 ps readout: one sample per bin, at the bin centres
    assert event.voltage.shape == (1, BINS)


def test_a_real_file_keeps_its_code_dataset(tmp_path):
    readout = tmp_path / "readout.h5"
    _readout(readout, [np.zeros((1, BINS))], [0.0])
    digitized_path = tmp_path / "digitizer.h5"
    settings = DigitizerSettings.from_component(
        "toy",
        {
            "channels": 1,
            "bits": 12,
            "max_sampling_rate_GSps": 20,
            "response": "none",
            "aperture_jitter_ps": 0,
        },
        20,
        1.0,
        0.0,
    )

    write_digitized(
        readout,
        digitized_path,
        settings,
        "toy",
        3,
        0,
        tmp_path / "plots",
        lambda event: [],
    )

    with h5py.File(digitized_path, "r") as file:
        assert bool(file.attrs["ideal"]) is False
        assert "voltage" not in file
        assert file["code"].dtype == np.dtype("int16")
        assert set(file) == {
            "event",
            "count",
            "stored",
            "index",
            "t0",
            "clipped",
            "noise_only",
            "code",
        }


def test_quantize_refuses_ideal_settings():
    settings = DigitizerSettings.from_component("ideal", {"ideal": True}, None, None, None)
    with pytest.raises(ValueError, match="ideal digitizer does not quantize"):
        quantize(np.zeros((1, 4)), settings)


_IDEAL = DigitizerFileSettings.from_settings(
    _settings(), "ideal", PRE_WINDOW, "ideal", 0, sampling_period=DT_S
)
_EVENT = EventDigitized(
    7,
    None,
    np.array([0]),
    np.array([1.0e-9]),
    ["a"],
    np.array([False]),
    np.array([[0.0, 1.0, 2.0, 3.0]]),
)


def _ideal_file(path, change):
    """A valid two-event ideal file, then changed by ``change(file)``."""
    for number in (7, 8):
        append_digitized(path, ["a"], _IDEAL, replace(_EVENT, event=number), ["rising"])
    with h5py.File(path, "r+") as file:
        change(file)
    return path


def _append_third(path):
    append_digitized(path, ["a"], _IDEAL, replace(_EVENT, event=9), ["rising"])


@pytest.mark.parametrize(
    "flag", ["false", "true", 2, 0, 1, float("nan"), np.array([True])]
)
def test_an_ideal_flag_that_is_not_a_boolean_is_neither_read_nor_appended_to(
    tmp_path, flag
):
    path = _ideal_file(
        tmp_path / "flag.h5", lambda file: file.attrs.__setitem__("ideal", flag)
    )
    with pytest.raises(ValueError, match="attribute 'ideal' .*not a boolean"):
        read_digitized(path)
    with pytest.raises(ValueError, match="attribute 'ideal' .*not a boolean"):
        _append_third(path)
    with h5py.File(path, "r") as file:
        assert file["event"][()].tolist() == [7, 8]


def test_an_ideal_file_that_also_holds_code_is_neither_read_nor_appended_to(tmp_path):
    path = _ideal_file(
        tmp_path / "both.h5",
        lambda file: file.create_dataset("code", data=np.zeros(8, "int16")),
    )
    with pytest.raises(ValueError, match="both voltage and code"):
        read_digitized(path)
    with pytest.raises(ValueError, match="both voltage and code"):
        _append_third(path)


def test_a_real_file_that_also_holds_voltage_is_refused(tmp_path):
    path = _ideal_file(tmp_path / "real.h5", lambda file: None)
    with h5py.File(path, "r+") as file:
        file.attrs["ideal"] = False
        file.create_dataset("code", data=np.zeros(8, "int16"))
    with pytest.raises(ValueError, match="both code and voltage"):
        read_digitized(path)


@pytest.mark.parametrize(
    ("attr", "value"),
    [
        ("range_from", "config"),
        ("range_beyond", 2),
        ("bits", 12),
        ("channels", 4),
        ("lsb_V", 1.0e-3),
        ("offset_V", 0.0),
    ],
)
def test_an_ideal_file_with_settings_of_a_quantizing_digitizer_is_refused(
    tmp_path, attr, value
):
    path = _ideal_file(
        tmp_path / "settings.h5", lambda file: file.attrs.__setitem__(attr, value)
    )
    with pytest.raises(ValueError, match="not those of an ideal digitizer"):
        read_digitized(path)


def test_an_ideal_file_without_its_range_attributes_is_not_read_as_a_legacy_file(
    tmp_path,
):
    def drop_range(file):
        del file.attrs["range_from"]
        del file.attrs["range_beyond"]

    path = _ideal_file(tmp_path / "no-range.h5", drop_range)
    with pytest.raises(ValueError, match="not those of an ideal digitizer"):
        read_digitized(path)


@pytest.mark.parametrize(
    ("dataset", "value"),
    [("voltage", np.nan), ("voltage", np.inf), ("clipped", 2)],
)
def test_an_ideal_record_with_a_bad_voltage_or_clipped_count_is_not_read(
    tmp_path, dataset, value
):
    def spoil(file):
        file[dataset][0] = value

    path = _ideal_file(tmp_path / "record.h5", spoil)
    with pytest.raises(ValueError, match="not finite or a clipped count that is not 0"):
        read_digitized(path)


@pytest.mark.parametrize("clipped", [[0.9], [True], [-1], [np.nan], [1]])
def test_an_ideal_event_with_a_clipped_count_other_than_zero_is_not_appended(
    tmp_path, clipped
):
    path = tmp_path / "append.h5"
    with pytest.raises(ValueError, match="clipped|cannot clip"):
        append_digitized(
            path, ["a"], _IDEAL, replace(_EVENT, clipped=np.array(clipped)), ["rising"]
        )
    assert not path.exists()


def test_a_big_endian_ideal_voltage_is_read_as_its_values(tmp_path):
    def big_endian(file):
        data = file["voltage"][()]
        del file["voltage"]
        file.create_dataset("voltage", data=data, dtype=">f8", maxshape=(None,))

    path = _ideal_file(tmp_path / "be.h5", big_endian)
    result = read_digitized(path)
    assert [event.event for event in result.events] == [7, 8]
    np.testing.assert_array_equal(result.events[1].voltage, [[0.0, 1.0, 2.0, 3.0]])
    assert result.events[1].voltage.dtype == np.dtype("float64")


_REAL = DigitizerFileSettings(1e-9, 0.001, 0.0, 12, 4, "real", 3e-9, "config")
_REAL_EVENT = EventDigitized(
    7,
    np.array([[0, 1000], [2500, 4095]], dtype="int16"),
    np.zeros(2, dtype="int64"),
    np.zeros(2),
    ["a", "b"],
    np.zeros(2, dtype=bool),
)


@pytest.mark.parametrize(
    "clipped",
    [
        [False, 0],
        [0, True],
        np.array([False, 0], dtype=object),
        np.array([2**63, 0], dtype="uint64"),
        np.array([2.0**63, 0.0]),
        [2**63, 0],
        [0, np.inf],
        np.array([1, 0], dtype="datetime64[ns]"),
        np.array([1, 0], dtype="timedelta64[ns]"),
        np.array([np.datetime64(1, "ns"), 0], dtype=object),
    ],
)
def test_a_clipped_count_that_is_a_boolean_or_beyond_int64_is_not_appended(
    tmp_path, clipped
):
    path = tmp_path / "clip.h5"
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        with pytest.raises(ValueError, match="clipped must hold whole sample counts"):
            append_digitized(
                path,
                ["a", "b"],
                _REAL,
                replace(_REAL_EVENT, clipped=clipped),
                ["rising", "rising"],
            )
    assert not path.exists()


def test_the_largest_int64_clipped_count_is_kept(tmp_path):
    path = tmp_path / "clip.h5"
    clipped = np.array([2**63 - 1, 3], dtype="uint64")
    append_digitized(
        path,
        ["a", "b"],
        _REAL,
        replace(_REAL_EVENT, clipped=clipped),
        ["rising", "rising"],
    )
    assert read_digitized(path).events[0].clipped.tolist() == [2**63 - 1, 3]


def test_a_refused_first_append_leaves_no_file_and_a_retry_succeeds(tmp_path):
    path = tmp_path / "retry.h5"
    with pytest.raises(ValueError, match="not those of an ideal digitizer"):
        append_digitized(path, ["a"], replace(_IDEAL, bits=12), _EVENT, ["rising"])
    assert not path.exists()
    append_digitized(path, ["a"], _IDEAL, _EVENT, ["rising"])
    assert [event.event for event in read_digitized(path).events] == [7]


def test_a_fixed_length_range_from_is_read_and_appended_to(tmp_path):
    path = _ideal_file(
        tmp_path / "fixed.h5",
        lambda file: file.attrs.__setitem__("range_from", np.bytes_("ideal")),
    )
    with h5py.File(path, "r") as file:
        assert (
            h5py.check_string_dtype(file.attrs.get_id("range_from").dtype).length == 5
        )
    result = read_digitized(path)
    assert (result.ideal, result.range_from) == (True, "ideal")
    np.testing.assert_array_equal(result.events[1].voltage, [[0.0, 1.0, 2.0, 3.0]])
    _append_third(path)
    assert [event.event for event in read_digitized(path).events] == [7, 8, 9]
