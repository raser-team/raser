"""The time window the samples figures of one node share."""

import matplotlib.pyplot as plt
import numpy as np
import pytest

from raser.core.digitizer import draw
from raser.core.digitizer.draw import PulseWindow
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


def test_a_pulse_gets_one_length_of_baseline_on_each_side_and_the_zero_of_time():
    window = PulseWindow(DT, 1, PRE)
    window.add(-PRE, [0], [_pulse(-0.01)])
    start, stop = window.limits()
    # the pulse above 1 % of its peak runs from 0.5 ns to 1.5 ns
    assert start == pytest.approx(-0.5e-9, abs=2 * DT)
    assert stop == pytest.approx(2.5e-9, abs=2 * DT)


def test_a_late_pulse_keeps_the_zero_of_time_in_the_window():
    window = PulseWindow(DT, 1, PRE)
    window.add(-PRE, [0], [_pulse(0.01, shift=100)])
    start, stop = window.limits()
    # the pulse runs from 5.5 ns to 6.5 ns: its margin alone starts at 4.5 ns
    assert start == 0.0
    assert stop == pytest.approx(7.5e-9, abs=2 * DT)


def test_pulses_below_the_noise_of_one_event_are_found_in_the_mean_of_the_node():
    generator = np.random.default_rng(7)
    window = PulseWindow(DT, 2, PRE)
    for _ in range(200):
        # 3 mV pulses in 1 mV of noise on the first electrode, noise on the second
        noise = generator.normal(0.0, 1e-3, (2, BINS))
        window.add(-PRE, [0, 1], noise + [_pulse(-3e-3), np.zeros(BINS)])
    start, stop = window.limits()
    assert start <= 0.0 and stop >= 1.5e-9
    # much shorter than the record, which ends at 10 ns
    assert -1.5e-9 < start and stop < 3e-9


def test_noise_alone_shows_the_whole_record():
    generator = np.random.default_rng(11)
    window = PulseWindow(DT, 1, PRE)
    for _ in range(20):
        window.add(-PRE, [0], generator.normal(0.0, 1e-3, (1, BINS)))
    assert window.limits() == pytest.approx((-PRE, -PRE + BINS * DT))


def test_records_that_start_apart_are_averaged_on_the_same_times():
    window = PulseWindow(DT, 1, PRE)
    window.add(-PRE, [0], [_pulse(-0.01)])
    # the same pulse in a record that starts 10 bins earlier and ends earlier
    window.add(-PRE - 10 * DT, [0], [_pulse(-0.01, shift=10)[:100]])
    start, stop = window.limits()
    assert start == pytest.approx(-0.5e-9, abs=2 * DT)
    assert stop == pytest.approx(2.5e-9, abs=2 * DT)


def test_no_trace_gives_no_window():
    assert PulseWindow(DT, 1, PRE).limits() is None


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


def test_the_samples_figures_of_a_node_share_a_window_that_holds_the_pulse(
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
    # in ns: the zero of time and the pulses, which peak at 1.0 ns and 1.05 ns
    # and end by 1.55 ns; the records go on to 10 ns
    assert start <= 0.0 and 1.55 < stop < 4.0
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
