"""The ideal oscilloscope: pass-through voltages, no range, no quantisation."""

import h5py
import numpy as np
import pytest

from raser.core.digitizer.digital_waveforms import read_digitized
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
