"""A real digitizer file whose range is set has to carry the scale its codes
are decoded with: a positive finite lsb_V and a finite offset_V. A scale
that is not would decode every code to NaN, which the reconstruction table
would count as a pulse below threshold, a missed event; reading refuses it.
The ideal file and the file whose range is not set keep their NaN scale."""

import json
import re
import warnings
from dataclasses import replace
from pathlib import Path

import h5py
import numpy as np
import pytest

from raser.core.digitizer.digital_waveforms import (
    append_digitized,
    read_digitized,
    trace_volts,
)
from raser.core.digitizer.job import write_digitized
from raser.core.digitizer.settings import DigitizerSettings
from raser.core.readout.waveforms import EventWaveforms, Waveforms, append_waveforms
from raser.core.reconstruction.event_table import event_table

DT_S = 50e-12
BINS = 400  # 20 ns
PRE_WINDOW_S = 5e-9
MXR608A = json.loads(
    Path("src/raser/components/digitizer/MXR608A.json").read_text(encoding="utf-8")
)
# A fixed range of 0.1 V about 0 V
SETTINGS = DigitizerSettings.from_component("MXR608A", MXR608A, 16, 0.1, 0.0)


def _digitized(tmp_path):
    """Three events of one electrode, a 20 mV rising pulse at 9 ns."""
    readout = tmp_path / "readout.h5"
    bins = np.arange(BINS, dtype=float)
    for number in range(3):
        volts = 20e-3 * np.exp(-(((bins - 180.0) / 25.0) ** 2))[None, :]
        append_waveforms(
            readout,
            ["top"],
            DT_S,
            PRE_WINDOW_S,
            EventWaveforms(number, 0.0, volts),
            pulse_edge=["rising"],
        )
    digitizer = tmp_path / "digitizer.h5"
    write_digitized(
        readout, digitizer, SETTINGS, "MXR608A", 3, 0, tmp_path / "p"
    )
    return digitizer


def _above(digitized):
    """The above flags of the table of a read file, 5 mV threshold."""
    events = [
        EventWaveforms(
            record.event,
            record.t0 - 0.5 * digitized.sampling_period,
            trace_volts(digitized, record),
            list(record.electrodes),
        )
        for record in digitized.events
    ]
    waveforms = Waveforms(
        list(digitized.electrodes),
        digitized.sampling_period,
        events,
        list(digitized.pulse_edge),
        digitized.pre_window,
    )
    table = event_table(waveforms, 5e-3, 5e-3, (0.5,), list(digitized.pulse_edge))
    return table.columns["above"][:, 0].tolist()


def test_a_sound_scale_reads_the_pulses_as_hits(tmp_path):
    digitized = read_digitized(_digitized(tmp_path))
    assert digitized.range_from == "config"
    assert _above(digitized) == [True, True, True]


@pytest.mark.parametrize(
    "name, value",
    [
        ("lsb_V", np.nan),
        ("lsb_V", np.inf),
        ("lsb_V", 0.0),
        ("lsb_V", -1e-3),
        ("offset_V", np.nan),
        ("offset_V", -np.inf),
        ("sampling_period", np.nan),
        ("sampling_period", 0.0),
        ("pre_window", np.nan),
        ("pre_window", -1e-9),
        ("bits", 0),
        ("bits", 16),
    ],
)
def test_a_bad_scale_of_a_set_range_is_refused_on_reading(tmp_path, name, value):
    digitizer = _digitized(tmp_path)
    with h5py.File(digitizer, "r+") as file:
        file.attrs[name] = value
    with pytest.raises(ValueError, match=f"digitizer.top.*{name}"):
        read_digitized(digitizer, "digitizer.top")


def _legacy(digitizer):
    """The same file without its range attributes: a file of the layout
    before range_from, read as a fixed range."""
    with h5py.File(digitizer, "r+") as file:
        del file.attrs["range_from"]
        del file.attrs["range_beyond"]
    return digitizer


def _refusal(digitizer, name, value):
    """The error of reading `digitizer` with `name` set to `value`; a
    warning on the way is an error too, so a value is never coerced."""
    with h5py.File(digitizer, "r+") as file:
        file.attrs[name] = value
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        with pytest.raises(ValueError) as error:
            read_digitized(digitizer, "digitizer.top")
    return str(error.value)


@pytest.mark.parametrize(
    "layout, head",
    [
        (lambda path: path, "{path}: slot digitizer.top: digitizer attribute"),
        (
            _legacy,
            "{path}: slot digitizer.top is missing digitizer attribute "
            "'range_from' and has invalid",
        ),
    ],
)
def test_a_bad_scale_names_the_file_slot_electrodes_value_and_range(
    tmp_path, layout, head
):
    digitizer = layout(_digitized(tmp_path))
    message = _refusal(digitizer, "lsb_V", 0.0)
    expected = head.format(path=digitizer) + (
        " lsb_V 0.0, not a finite positive voltage, for electrodes ['top']: "
        "run the digitizer again"
    )
    assert re.fullmatch(re.escape(expected), message)


@pytest.mark.parametrize("layout", [lambda path: path, _legacy])
def test_bits_0_is_refused_as_bits_when_every_code_is_0(tmp_path, layout):
    # with code 0 only, no code lies outside the 0 to 0 of 0 bits
    digitizer = layout(_digitized(tmp_path))
    with h5py.File(digitizer, "r+") as file:
        file["code"][...] = 0
    message = _refusal(digitizer, "bits", 0)
    assert "bits 0, not an integer from 1 to 15, for electrodes ['top']" in message


@pytest.mark.parametrize("layout", [lambda path: path, _legacy])
@pytest.mark.parametrize(
    "name, value",
    [
        ("bits", True),
        ("bits", 15.9),
        ("bits", 10.0),
        ("bits", "10"),
        ("bits", np.inf),
        ("bits", np.nan),
        ("bits", np.array([10, 10])),
        ("channels", True),
        ("channels", 0),
        ("channels", 2.5),
        ("lsb_V", complex(1e-6, np.inf)),
        ("lsb_V", True),
        ("lsb_V", "bad"),
        ("lsb_V", np.array([], dtype=float)),
        ("offset_V", True),
        ("offset_V", complex(0.0, 1.0)),
        ("sampling_period", True),
        ("sampling_period", "6.25e-11"),
        ("pre_window", True),
        ("pre_window", np.array([1e-9, 2e-9])),
    ],
)
def test_a_scale_that_is_not_one_real_number_is_refused_before_conversion(
    tmp_path, layout, name, value
):
    digitizer = layout(_digitized(tmp_path))
    message = _refusal(digitizer, name, value)
    assert "slot digitizer.top" in message and f" {name} " in message
    assert "for electrodes ['top']" in message


@pytest.mark.parametrize("value", [True, -1, 1.0, "0"])
def test_a_range_beyond_that_is_not_a_count_is_refused(tmp_path, value):
    message = _refusal(_digitized(tmp_path), "range_beyond", value)
    assert " range_beyond " in message and "for electrodes ['top']" in message


@pytest.mark.parametrize(
    "value",
    [
        np.array([], dtype="S5"),
        np.array([b"config", b"config"]),
        "bad",
        "ideal",
        7,
        np.bytes_(b"\xff"),
    ],
)
def test_a_range_from_that_is_not_a_source_of_a_real_adc_is_refused(tmp_path, value):
    # an empty array is neither "none" nor not "none": NaN lsb_V and
    # offset_V would decode every code to NaN
    digitizer = _digitized(tmp_path)
    with h5py.File(digitizer, "r+") as file:
        file.attrs["lsb_V"] = np.nan
    message = _refusal(digitizer, "range_from", value)
    assert " range_from " in message
    assert "not one of ('config', 'waveforms', 'none')" in message


def test_a_fixed_length_range_from_is_read_by_its_text(tmp_path):
    digitizer = _digitized(tmp_path)
    with h5py.File(digitizer, "r+") as file:
        file.attrs["range_from"] = np.bytes_(b"config")
    assert read_digitized(digitizer).range_from == "config"


def _without_codes(digitizer):
    """The file with every event left without a stored trace and its range
    not set."""
    with h5py.File(digitizer, "r+") as file:
        for name in ("index", "t0", "clipped", "noise_only", "code"):
            file[name].resize(0, axis=0)
        file["stored"][...] = 0
        file.attrs["range_from"] = "none"
        file.attrs["lsb_V"] = np.nan
        file.attrs["offset_V"] = np.nan
    return digitizer


def test_a_range_not_set_keeps_its_nan_scale(tmp_path):
    digitized = read_digitized(_without_codes(_digitized(tmp_path)))
    assert digitized.range_from == "none" and len(digitized.events) == 3
    assert np.isnan(digitized.lsb_V) and np.isnan(digitized.offset_V)


@pytest.mark.parametrize("lsb, offset", [(-np.inf, np.inf), (0.01, 0.0)])
def test_a_range_not_set_with_a_scale_is_refused(tmp_path, lsb, offset):
    digitizer = _without_codes(_digitized(tmp_path))
    with h5py.File(digitizer, "r+") as file:
        file.attrs["offset_V"] = offset
    message = _refusal(digitizer, "lsb_V", lsb)
    assert " lsb_V " in message and "NaN" in message


def test_a_variable_length_range_from_that_is_not_utf8_is_refused(tmp_path):
    digitizer = _digitized(tmp_path)
    with h5py.File(digitizer, "r+") as file:
        file.attrs.create("range_from", b"\xff", dtype=h5py.string_dtype())
    with pytest.raises(ValueError, match="slot digitizer.top: digitizer attribute range_from"):
        read_digitized(digitizer, "digitizer.top")


@pytest.mark.parametrize("layout", [lambda path: path, _legacy])
@pytest.mark.parametrize(
    "lsb, offset",
    [
        (1e-22, 0.01),  # both rails round to the offset
        (1e308, 0.0),  # the rails overflow to -inf and inf
        (0.1 / 1024, 1e16),  # both rails round to the offset
    ],
)
def test_a_scale_whose_rails_do_not_bracket_the_offset_is_refused(
    tmp_path, layout, lsb, offset
):
    # each value is finite and of its sign; the rails they give are not
    digitizer = layout(_digitized(tmp_path))
    with h5py.File(digitizer, "r+") as file:
        file.attrs["offset_V"] = offset
    message = _refusal(digitizer, "lsb_V", lsb)
    assert "lsb_V and offset_V" in message and "for electrodes ['top']" in message


@pytest.mark.parametrize("layout", [lambda path: path, _legacy])
@pytest.mark.parametrize("offset", [1.0, -1.0])
def test_a_scale_with_one_rail_on_the_offset_is_refused(tmp_path, layout, offset):
    # 2**-62 * 2**10 / 2 is below half an ulp of 1 V: one rail rounds to
    # the offset, the other does not
    digitizer = layout(_digitized(tmp_path))
    with h5py.File(digitizer, "r+") as file:
        file.attrs["offset_V"] = offset
    message = _refusal(digitizer, "lsb_V", 2.0**-62)
    assert "lsb_V and offset_V" in message and "for electrodes ['top']" in message


def test_a_range_not_set_with_only_an_offset_is_refused(tmp_path):
    message = _refusal(_without_codes(_digitized(tmp_path)), "offset_V", 0.0)
    assert " offset_V 0.0, not NaN" in message
    assert "for electrodes ['top']" in message


def test_codes_with_a_range_not_set_and_a_nan_scale_are_refused(tmp_path):
    digitizer = _digitized(tmp_path)
    with h5py.File(digitizer, "r+") as file:
        file.attrs["lsb_V"] = np.nan
        file.attrs["offset_V"] = np.nan
    message = _refusal(digitizer, "range_from", "none")
    assert message.startswith(
        f"{digitizer}: slot digitizer.top: digitizer attribute range_from 'none', "
        "not 'config' or 'waveforms' of a file that holds 960 code samples"
    )
    assert "range is not set" in message and "for electrodes ['top']" in message


IDEAL = DigitizerSettings.from_component("ideal", {"ideal": True}, None, None, None)


def _ideal(tmp_path):
    """The readout of _digitized through the ideal oscilloscope."""
    _digitized(tmp_path)
    ideal = tmp_path / "ideal.h5"
    write_digitized(
        tmp_path / "readout.h5", ideal, IDEAL, "ideal", 3, 0, tmp_path / "q",
    )
    return ideal


@pytest.mark.parametrize("name", ["bits", "channels", "range_beyond"])
def test_an_ideal_count_of_float_zero_is_refused_on_reading(tmp_path, name):
    message = _refusal(_ideal(tmp_path), name, 0.0)
    assert "slot digitizer.top" in message
    assert "not those of an ideal digitizer" in message
    assert f" {name} 0.0, not the integer 0, for electrodes ['top']" in message


def test_an_ideal_file_with_bits_names_the_slot_electrodes_and_value(tmp_path):
    ideal = _ideal(tmp_path)
    message = _refusal(ideal, "bits", 12)
    assert message == (
        f"{ideal}: slot digitizer.top is an ideal digitizer file whose settings "
        "are not those of an ideal digitizer: digitizer attribute bits 12, not "
        "the integer 0, for electrodes ['top']: run the digitizer again"
    )


@pytest.mark.parametrize("name", ["bits", "channels", "range_beyond"])
def test_a_first_append_of_an_ideal_count_of_float_zero_leaves_no_file(
    tmp_path, name
):
    sound = read_digitized(_ideal(tmp_path))
    path = tmp_path / "new.h5"
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        with pytest.raises(ValueError, match="not those of an ideal digitizer"):
            append_digitized(
                path,
                sound.electrodes,
                replace(sound.file_settings, **{name: 0.0}),
                sound.events[0],
                sound.pulse_edge,
            )
    assert not path.exists()


def _sizes(path):
    with h5py.File(path, "r") as file:
        trace = "voltage" if "voltage" in file else "code"
        return file["event"][()].tolist(), file[trace].size


AUTO = DigitizerSettings.from_component("MXR608A", MXR608A, 16, None, None)


def _auto(tmp_path):
    """The readout of _digitized with the range set from its waveforms."""
    _digitized(tmp_path)
    auto = tmp_path / "auto.h5"
    write_digitized(
        tmp_path / "readout.h5", auto, AUTO, "MXR608A", 3, 0, tmp_path / "r",
    )
    return auto


@pytest.mark.parametrize(
    "make, name, value",
    [
        (make, name, value)
        for make in (_digitized, _auto)
        for name, value in (
            ("bits", 10.9),
            ("channels", 8.9),
            ("range_beyond", 0.5),
            ("lsb_V", complex(1e-4, np.inf)),
        )
    ]
    + [(_ideal, name, 0.0) for name in ("bits", "channels", "range_beyond")],
)
def test_an_append_to_a_file_read_would_refuse_adds_nothing(
    tmp_path, make, name, value
):
    path = make(tmp_path)
    sound = read_digitized(path)
    before = _sizes(path)
    assert before[0] == [0, 1, 2] and before[1] > 0
    with h5py.File(path, "r+") as file:
        file.attrs[name] = value
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        with pytest.raises(ValueError, match=f" {name} "):
            append_digitized(
                path,
                sound.electrodes,
                sound.file_settings,
                replace(sound.events[-1], event=3),
                sound.pulse_edge,
            )
    assert _sizes(path) == before


@pytest.mark.parametrize("make", [_digitized, _auto, _ideal])
def test_an_append_to_a_sound_file_adds_the_event(tmp_path, make):
    path = make(tmp_path)
    sound = read_digitized(path)
    append_digitized(
        path,
        sound.electrodes,
        sound.file_settings,
        replace(sound.events[-1], event=3),
        sound.pulse_edge,
    )
    assert [record.event for record in read_digitized(path).events] == [0, 1, 2, 3]


@pytest.mark.parametrize(
    "layout, head",
    [
        (lambda path: path, "slot digitizer.top has attribute pulse_edge item 7"),
        (
            _legacy,
            "slot digitizer.top is missing digitizer attribute 'range_from' and "
            "has invalid pulse_edge item 7",
        ),
    ],
)
def test_a_pulse_edge_item_that_is_not_text_names_the_electrodes(
    tmp_path, layout, head
):
    digitizer = layout(_digitized(tmp_path))
    message = _refusal(digitizer, "pulse_edge", [7])
    assert head in message
    assert "not text: one text for each of the electrodes ['top']" in message


@pytest.mark.parametrize("existing", [False, True])
@pytest.mark.parametrize("has_code", [True, False])
def test_an_append_to_a_none_range_file_refuses_codes_and_keeps_empty_events(
    tmp_path, existing, has_code
):
    none_dir = tmp_path / "none"
    coded_dir = tmp_path / "coded"
    none_dir.mkdir()
    coded_dir.mkdir()
    none_path = _without_codes(_auto(none_dir))
    sound_none = read_digitized(none_path, "digitizer.top")
    coded = read_digitized(_auto(coded_dir), "digitizer.top")
    dest = none_path if existing else tmp_path / "fresh.h5"
    before = _sizes(dest) if existing else None
    record = replace(
        (coded if has_code else sound_none).events[0], event=3 if existing else 0
    )
    if has_code:
        with pytest.raises(ValueError, match="range is not set"):
            append_digitized(
                dest,
                sound_none.electrodes,
                sound_none.file_settings,
                record,
                sound_none.pulse_edge,
            )
        if existing:
            assert _sizes(dest) == before
            assert [e.event for e in read_digitized(dest).events] == [0, 1, 2]
        else:
            assert not dest.exists()
    else:
        append_digitized(
            dest,
            sound_none.electrodes,
            sound_none.file_settings,
            record,
            sound_none.pulse_edge,
        )
        expected = [0, 1, 2, 3] if existing else [0]
        assert [e.event for e in read_digitized(dest).events] == expected
