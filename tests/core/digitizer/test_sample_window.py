"""The time window the samples figures of one node share."""

import matplotlib.pyplot as plt
import numpy as np
import pytest

from raser.core.digitizer import draw
from raser.core.digitizer.draw import RecordWindow
from raser.core.digitizer.job import write_digitized
from raser.core.digitizer.settings import DigitizerSettings
from raser.core.readout.waveforms import EventWaveforms, append_waveforms

DT = 50e-12
PRE = 40 * DT  # 2 ns of baseline in front of every record
BINS = 240  # 12 ns


def _pulse(amplitude_V, shift=0):
    """A record that starts at -PRE with a half sine from 0.5 ns to 1.5 ns,
    ``shift`` bins later."""
    trace = np.zeros(BINS)
    start = 50 + shift
    trace[start : start + 20] = amplitude_V * np.sin(np.pi * (np.arange(20) + 0.5) / 20)
    return trace


def test_the_window_spans_every_record_of_the_node():
    window = RecordWindow(DT)
    window.add(-PRE, BINS)
    # a record that starts 10 bins earlier and ends earlier
    window.add(-PRE - 10 * DT, 100)
    # one that starts 5 bins later and so ends later
    window.add(-PRE + 5 * DT, BINS)
    assert window.limits() == pytest.approx((-PRE - 10 * DT, -PRE + 5 * DT + BINS * DT))


def test_no_record_gives_no_window():
    assert RecordWindow(DT).limits() is None


def _settings():
    # range [-0.02 V, +0.02 V), period 62.5 ps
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
        0.04,
        0.0,
    )


def test_the_samples_figures_of_a_node_share_the_whole_record(
    tmp_path, monkeypatch
):
    saved = {}

    def keep(figure, folder, name, *suffixes):
        saved[(name, *suffixes)] = figure

    monkeypatch.setattr(draw.figures, "save", keep)
    readout = tmp_path / "readout.h5"
    # three events of different height; the second starts its record one bin late
    for number, amplitude, late in ((3, -0.010, 0), (5, -0.006, 1), (8, -0.008, 0)):
        append_waveforms(
            readout,
            ["a", "b"],
            DT,
            PRE,
            EventWaveforms(
                number,
                -PRE + late * DT,
                np.array([_pulse(amplitude), np.zeros(BINS)]),
            ),
            pulse_edge=["falling", "falling"],
        )
    write_digitized(
        readout, tmp_path / "digitizer.h5", _settings(), "test", 0, 3, tmp_path / "p"
    )

    samples = {key: figure for key, figure in saved.items() if key[0] == "samples"}
    assert sorted(samples) == [("samples", 3), ("samples", 5), ("samples", 8)]
    windows = [figure.axes[0].get_xlim() for figure in samples.values()]
    assert windows[0] == windows[1] == windows[2]
    start, stop = windows[0]
    # in ns: from the start of the records, 2 ns before the zero of time, to
    # the end of the latest one, which starts one bin late and lasts 12 ns
    assert start == pytest.approx(-PRE / 1e-9)
    assert stop == pytest.approx((-PRE + DT + BINS * DT) / 1e-9)
    for figure in samples.values():
        for line in figure.axes[0].get_lines():
            times = line.get_xdata()
            assert len(times) and times.min() >= start and times.max() <= stop
    # the peak of each event is among the points drawn
    for key, amplitude in ((("samples", 3), -10.0), (("samples", 8), -8.0)):
        trace = samples[key].axes[0].get_lines()[0]
        assert trace.get_ydata().min() == pytest.approx(amplitude, rel=0.01)

    panels = saved[("adc_code",)].axes
    assert [axis.get_title() for axis in panels] == ["CH1", "CH2"]
    assert all(axis.get_xlabel() == "ADC code" for axis in panels)
    assert all(axis.get_ylabel() == "Samples" for axis in panels)
    for figure in saved.values():
        plt.close(figure)
