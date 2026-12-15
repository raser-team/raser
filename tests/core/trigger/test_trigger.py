import json
from dataclasses import replace
from pathlib import Path

import h5py
import numpy as np
import pytest

from raser.core.digitizer.digital_waveforms import (
    DigitizerFileSettings,
    EventDigitized,
    append_digitized,
)
from raser.core.digitizer.digital_waveforms import read_digitized, trace_volts
from raser.core.digitizer.job import write_digitized
from raser.core.digitizer.quantize import quantize, to_volts
from raser.core.digitizer.settings import DigitizerSettings
from raser.core.readout.waveforms import EventWaveforms, append_waveforms
from raser.core.trigger.coincidence import CoincidenceSettings
from raser.core.trigger.conditions import TriggerCondition, TriggerConditions
from raser.core.trigger.crossing import crossing_time, first_crossing, state_intervals
from raser.core.digitizer.bandwidth import samples_before_pulse
from raser.core.trigger.level import align_level_to_code, level_from_waveforms
from raser.core.trigger import job
from raser.core.trigger.draw import amplitude
from raser.core.trigger.job import (
    edge_from_digitized_files,
    read_triggered,
    write_coincidence,
    write_triggered,
)


def _settings(channels=3):
    return DigitizerSettings.from_component(
        "test",
        {
            "channels": channels,
            "bits": 12,
            "max_sampling_rate_GSps": 20,
            "response": "none",
            "aperture_jitter_ps": 0,
        },
        1,
        2,
        0,
    )


def _from(values):
    """The condition of a trigger section that writes only `values`."""
    return TriggerConditions.from_settings(
        {key: values.get(key) for key in ("mode", "source", "slope", "level_V", "channels")}
    )


def _write(
    path, values, t0=None, electrodes=None, file_electrodes=None, pre_window=1.0e-9
):
    """Write one event; ``file_electrodes`` are all electrodes of the file, if more than stored."""
    config = _settings(max(3, len(values)))
    codes, clipped = quantize(np.asarray(values, dtype=float), config)
    names = ["a", "b", "c"][: len(values)] if electrodes is None else electrodes
    all_names = names if file_electrodes is None else file_electrodes
    starts = np.zeros(len(names)) if t0 is None else np.asarray(t0, dtype=float)
    append_digitized(
        path,
        all_names,
        DigitizerFileSettings.from_settings(config, "test", pre_window, "config", 0),
        EventDigitized(
            1, codes, clipped, starts, names, np.zeros(len(names), dtype=bool)
        ),
        ["falling"] * len(all_names),
    )


def test_first_crossing_interpolates_both_directions():
    assert first_crossing([1.0, 0.0], 0.25, "falling", 2.0, 4.0) == 5.0
    assert first_crossing([-1.0, 1.0], 0.25, "rising", 2.0, 4.0) == 4.5


# Page behaviour (edge trigger): a record whose first point is already beyond
# the level, on the side the signal moves to, counts only the crossing after the
# signal has returned to the near side. Deliberate changes that break these
# tests: the crossing test ignoring the direction, or accepting previous == L
# at the start (previous >= L >= current for a falling slope).
@pytest.mark.parametrize(
    "volts, slope",
    [
        ([-0.5, 0.5, -0.5], "falling"),
        ([0.5, -0.5, 0.5], "rising"),
    ],
)
def test_a_record_starting_beyond_the_level_counts_only_the_return_crossing(
    volts, slope
):
    # the second step crosses 0 half-way between the second and third point,
    # at t = 1 + 0.5 in units of the period; the first step is the wrong way
    assert first_crossing(volts, 0.0, slope, 0.0, 1.0) == 1.5


@pytest.mark.parametrize(
    "volts, slope", [([-0.5, -0.4, -0.6], "falling"), ([0.5, 0.4, 0.6], "rising")]
)
def test_a_record_that_never_returns_to_the_near_side_does_not_cross(volts, slope):
    assert first_crossing(volts, 0.0, slope, 0.0, 1.0) is None


@pytest.mark.parametrize(
    "volts, slope",
    [
        ([0.0, -0.5, 0.5, -0.5], "falling"),
        ([0.0, 0.5, -0.5, 0.5], "rising"),
    ],
)
def test_a_record_starting_on_the_level_has_no_crossing_at_its_start(volts, slope):
    # previous == L is not previous > L, so the first step is not a crossing;
    # the step from the third to the fourth point crosses at 2 + 0.5
    assert first_crossing(volts, 0.0, slope, 0.0, 1.0) == 2.5


def test_edge_trigger_records_both_directions(tmp_path):
    path = tmp_path / "digitizer.h5"
    falling = tmp_path / "falling.h5"
    rising = tmp_path / "rising.h5"
    _write(path, [[1.0, -1.0, -1.0], [-1.0, 1.0, 1.0]])
    write_triggered(
        path,
        falling,
        _from(
            {"mode": "edge", "source": "CH1", "level_V": 0.0, "slope": "falling"}
        ),
        plot_path=tmp_path / "plots",
    )
    write_triggered(
        path,
        rising,
        _from(
            {"mode": "edge", "source": "CH2", "level_V": 0.0, "slope": "rising"}
        ),
        plot_path=tmp_path / "plots",
    )
    np.testing.assert_allclose(read_triggered(falling).trigger_time, [0.5e-9])
    np.testing.assert_allclose(read_triggered(rising).trigger_time, [0.5e-9])


def test_edge_trigger_of_a_record_starting_on_the_far_side_records_the_return_crossing(
    tmp_path,
):
    path = tmp_path / "digitizer.h5"
    output = tmp_path / "trigger.h5"
    _write(path, [[-1.0, 1.0, -1.0]])
    conditions = _from(
        {"mode": "edge", "source": "CH1", "level_V": 0.0, "slope": "falling"}
    )
    write_triggered(path, output, conditions, plot_path=tmp_path / "plots")
    np.testing.assert_allclose(read_triggered(output).trigger_time, [1.5e-9])


def test_pattern_requires_all_channels_and_uses_intersection_start(tmp_path):
    path = tmp_path / "digitizer.h5"
    output = tmp_path / "trigger.h5"
    _write(path, [[1.0, -1.0, -1.0], [1.0, 1.0, -1.0]])
    conditions = _from(
        {
            "mode": "pattern",
            "channels": {
                "CH1": {"level_V": 0.0, "state": "low"},
                "CH2": {"level_V": 0.0, "state": "low"},
            },
        }
    )
    write_triggered(path, output, conditions, plot_path=tmp_path / "plots")
    np.testing.assert_allclose(read_triggered(output).trigger_time, [1.5e-9])


def test_pattern_missing_channel_does_not_record(tmp_path):
    path = tmp_path / "digitizer.h5"
    output = tmp_path / "trigger.h5"
    _write(path, [[1.0, -1.0, -1.0]], electrodes=["a"], file_electrodes=["a", "b"])
    conditions = _from(
        {
            "mode": "pattern",
            "channels": {
                "CH1": {"level_V": 0.0, "state": "low"},
                "CH2": {"level_V": 0.0, "state": "low"},
            },
        }
    )
    write_triggered(path, output, conditions, plot_path=tmp_path / "plots")
    assert read_triggered(output).event.size == 0


def test_pattern_uses_different_electrode_t0_values(tmp_path):
    path = tmp_path / "digitizer.h5"
    output = tmp_path / "trigger.h5"
    _write(path, [[1.0, -1.0], [1.0, -1.0]], t0=[0.0, 0.2e-9])
    conditions = _from(
        {
            "mode": "pattern",
            "channels": {
                "CH1": {"level_V": 0.0, "state": "low"},
                "CH2": {"level_V": 0.0, "state": "low"},
            },
        }
    )
    write_triggered(path, output, conditions, plot_path=tmp_path / "plots")
    np.testing.assert_allclose(read_triggered(output).trigger_time, [0.7e-9])


def test_pattern_starting_already_valid_must_leave_and_reenter(tmp_path):
    path = tmp_path / "digitizer.h5"
    output = tmp_path / "trigger.h5"
    _write(path, [[-1.0, -1.0, 1.0], [-1.0, -1.0, 1.0]])
    conditions = _from(
        {
            "mode": "pattern",
            "channels": {
                "CH1": {"level_V": 0.0, "state": "low"},
                "CH2": {"level_V": 0.0, "state": "low"},
            },
        }
    )
    write_triggered(path, output, conditions, plot_path=tmp_path / "plots")
    assert read_triggered(output).event.size == 0


def test_trigger_file_contains_only_documented_content(tmp_path):
    path = tmp_path / "digitizer.h5"
    output = tmp_path / "trigger.h5"
    _write(path, [[1.0, -1.0, -1.0]])
    write_triggered(
        path,
        output,
        _from(
            {"mode": "edge", "source": "CH1", "level_V": 0.0, "slope": "falling"}
        ),
        plot_path=tmp_path / "plots",
    )
    with h5py.File(output, "r") as file:
        assert set(file) == {"event", "trigger_time"}
        assert file["event"].dtype == np.dtype("int64")
        assert file["trigger_time"].dtype == np.dtype("float64")
        assert file.attrs["events_seen"] == 1


def test_pattern_valid_from_the_start_of_the_later_channel_does_not_trigger(tmp_path):
    # both channels are low throughout; the second starts 0.2 ns later, so the
    # pattern holds from the first moment both are seen and never becomes valid
    path = tmp_path / "digitizer.h5"
    output = tmp_path / "trigger.h5"
    _write(path, [[-1.0, -1.0, -1.0], [-1.0, -1.0, -1.0]], t0=[0.0, 0.2e-9])
    conditions = _from(
        {
            "mode": "pattern",
            "channels": {
                "CH1": {"level_V": 0.0, "state": "low"},
                "CH2": {"level_V": 0.0, "state": "low"},
            },
        }
    )
    write_triggered(path, output, conditions, plot_path=tmp_path / "plots")
    assert read_triggered(output).event.size == 0


def test_amplitude_is_the_extreme_towards_the_trigger_direction():
    volts = [0.2, -0.5, 0.7, 0.1]
    assert amplitude(volts, "falling") == -0.5
    assert amplitude(volts, "low") == -0.5
    assert amplitude(volts, "rising") == 0.7
    assert amplitude(volts, "high") == 0.7


def _write_events(path, traces):
    config = _settings(3)
    for number, values in traces.items():
        codes, clipped = quantize(np.asarray([values], dtype=float), config)
        append_digitized(
            path,
            ["a"],
            DigitizerFileSettings.from_settings(config, "test", 1.0e-9, "config", 0),
            EventDigitized(
                number, codes, clipped, np.zeros(1), ["a"], np.zeros(1, dtype=bool)
            ),
            ["falling"],
        )


def test_write_triggered_hands_recorded_and_discarded_amplitudes_to_the_plot(
    tmp_path, monkeypatch
):
    path = tmp_path / "digitizer.h5"
    _write_events(
        path,
        {
            1: [1.0, -0.5, 0.0],
            2: [1.0, -0.8, 0.5],
            3: [1.0, 0.25, 0.5],
        },
    )
    captured = []
    monkeypatch.setattr(
        job, "draw_trigger_amplitude", lambda folder, panels: captured.append(panels)
    )
    write_triggered(
        path,
        tmp_path / "trigger.h5",
        _from(
            {"mode": "edge", "source": "CH1", "level_V": -0.25, "slope": "falling"}
        ),
        plot_path=tmp_path / "plots",
    )
    ((panel,),) = captured
    title, recorded, discarded, level = panel
    lsb = _settings(3).lsb_V
    assert title == "CH1"
    np.testing.assert_allclose(recorded, [-0.5, -0.8], atol=lsb)
    np.testing.assert_allclose(discarded, [0.25], atol=lsb)
    assert level == -0.25


def _midpoint_level(code=2048):
    """Voltage a sample of ``code`` is read back at: exactly a level that sample sits on."""
    config = _settings(3)
    return float(to_volts(code, config.bits, config.lsb_V, config.offset_V))


def _edge(level, slope, source="CH1"):
    return _from(
        {"mode": "edge", "source": source, "level_V": level, "slope": slope}
    )


# Deliberate change that breaks the attribution tests: the crossing test of
# first_crossing read as previous >= L > current (falling) or previous <= L <
# current (rising), so that a sample sitting on the level belongs to the next step.
@pytest.mark.parametrize(
    "slope, volts, expected_step",
    [
        ("falling", [1.0, "L", 1.0, -1.0], 1.0),
        ("rising", [-1.0, "L", -1.0, 1.0], 1.0),
    ],
)
def test_a_sample_on_the_level_is_the_crossing_for_the_step_that_reaches_it(
    slope, volts, expected_step
):
    level = 0.0
    values = [level if value == "L" else value for value in volts]
    # falling: previous > L >= current, rising: previous < L <= current; the
    # step into the sample on the level crosses exactly at that sample
    assert first_crossing(values, level, slope, 0.0, 1.0) == expected_step


@pytest.mark.parametrize(
    "slope, volts",
    [("falling", [0.0, 1.0, 0.0]), ("rising", [0.0, -1.0, 0.0])],
)
def test_starting_on_the_level_and_coming_back_onto_it_crosses_at_the_return(
    slope, volts
):
    # no crossing at the start (previous == L); the step from 1 (or -1) down
    # onto the level is previous > L >= current: it crosses at the third point
    assert first_crossing(volts, 0.0, slope, 0.0, 1.0) == 2.0


@pytest.mark.parametrize(
    "slope, volts",
    [
        ("falling", [0.5, None, 0.5, -0.5]),
        ("rising", [-0.5, None, -0.5, 0.5]),
    ],
)
def test_the_written_file_attributes_a_sample_on_the_level_to_the_step_into_it(
    tmp_path, slope, volts
):
    level = _midpoint_level()
    path = tmp_path / "digitizer.h5"
    output = tmp_path / "trigger.h5"
    _write(path, [[level if value is None else value for value in volts]])
    # the stored code of the middle sample reads back at exactly the level
    assert quantize(np.array([[level]]), _settings(3))[0][0, 0] == 2048
    write_triggered(path, output, _edge(level, slope), plot_path=tmp_path / "plots")
    np.testing.assert_allclose(read_triggered(output).trigger_time, [1e-9], rtol=1e-12)


@pytest.mark.parametrize(
    "slope, volts, expected_ns",
    [
        ("falling", [None, -0.5, 0.5, -0.5], 2.5),
        ("rising", [None, 0.5, -0.5, 0.5], 2.5),
    ],
)
def test_a_record_starting_on_the_level_triggers_on_the_next_real_crossing(
    tmp_path, slope, volts, expected_ns
):
    level = _midpoint_level()
    path = tmp_path / "digitizer.h5"
    output = tmp_path / "trigger.h5"
    _write(path, [[level if value is None else value for value in volts]])
    write_triggered(path, output, _edge(level, slope), plot_path=tmp_path / "plots")
    np.testing.assert_allclose(
        read_triggered(output).trigger_time, [expected_ns * 1e-9], atol=2e-12
    )


# Deliberate change that breaks the "high" tests: the state test of
# state_intervals for "high" made the same as for "low".
def _pattern(states):
    return _from(
        {
            "mode": "pattern",
            "channels": {
                channel: {"level_V": 0.0, "state": state}
                for channel, state in states.items()
            },
        }
    )


def test_pattern_state_high_starts_when_every_channel_is_above_its_level(tmp_path):
    path = tmp_path / "digitizer.h5"
    output = tmp_path / "trigger.h5"
    # CH1 is above 0 from 0.5 ns, CH2 from 1.5 ns: both from 1.5 ns
    _write(path, [[-1.0, 1.0, 1.0], [-1.0, -1.0, 1.0]])
    write_triggered(
        path, output, _pattern({"CH1": "high", "CH2": "high"}), tmp_path / "plots"
    )
    np.testing.assert_allclose(
        read_triggered(output).trigger_time, [1.5e-9], atol=1e-12
    )


def test_pattern_state_high_does_not_trigger_on_a_channel_that_stays_low(tmp_path):
    path = tmp_path / "digitizer.h5"
    output = tmp_path / "trigger.h5"
    _write(path, [[-1.0, 1.0, 1.0], [1.0, -1.0, -1.0]])
    write_triggered(
        path, output, _pattern({"CH1": "high", "CH2": "high"}), tmp_path / "plots"
    )
    assert read_triggered(output).event.size == 0


def test_pattern_may_mix_high_and_low_states(tmp_path):
    path = tmp_path / "digitizer.h5"
    output = tmp_path / "trigger.h5"
    # CH1 high from 0.5 ns; CH2 low from 1.5 ns
    _write(path, [[-1.0, 1.0, 1.0], [1.0, 1.0, -1.0]])
    write_triggered(
        path, output, _pattern({"CH1": "high", "CH2": "low"}), tmp_path / "plots"
    )
    np.testing.assert_allclose(
        read_triggered(output).trigger_time, [1.5e-9], atol=1e-12
    )


# Deliberate change that breaks the CH9 test: device_of returning
# place % channels (CH9 would land on the first device), or the channel-to-place
# map of TriggerCondition.place shifted.
def test_channel_nine_of_eight_channel_devices_is_on_the_second_device_and_triggers(
    tmp_path,
):
    config = DigitizerSettings.from_component(
        "test",
        {
            "channels": 8,
            "bits": 12,
            "max_sampling_rate_GSps": 20,
            "response": "none",
            "aperture_jitter_ps": 0,
        },
        16,
        2,
        0,
    )
    dt, bins = 50e-12, 80
    electrodes = [f"e{number}" for number in range(1, 10)]
    centres = (np.arange(bins) + 0.5) * dt
    # CH9 falls linearly from +0.5 V to -0.5 V in 4 ns and crosses 0 V at 2 ns;
    # the others stay at 0 V
    voltage = np.zeros((9, bins))
    voltage[8] = 0.5 - 0.25e9 * centres
    readout = tmp_path / "readout.h5"
    append_waveforms(
        readout,
        electrodes,
        dt,
        10 * dt,
        EventWaveforms(1, 0.0, voltage, electrodes),
        pulse_edge=["falling"] * 9,
    )
    digitizer = tmp_path / "digitizer.h5"
    write_digitized(
        readout, digitizer, config, "test", 0, 0, tmp_path / "p"
    )
    event = read_digitized(digitizer).events[0]
    assert len(set(event.t0[:8])) == 1
    assert event.t0[8] != event.t0[0]
    output = tmp_path / "trigger.h5"
    write_triggered(
        digitizer, output, _edge(0.0, "falling", "CH9"), plot_path=tmp_path / "plots"
    )
    triggered = read_triggered(output)
    np.testing.assert_array_equal(triggered.event, [1])
    # the ramp is reproduced exactly; the code step of 0.49 mV on a slope of
    # 0.25 V/ns moves the crossing by at most 2 ps
    np.testing.assert_allclose(triggered.trigger_time, [2e-9], atol=5e-12)
    other = tmp_path / "other.h5"
    write_triggered(
        digitizer, other, _edge(0.0, "falling", "CH1"), plot_path=tmp_path / "plots"
    )
    assert read_triggered(other).event.size == 0


# Deliberate change: the first line of the number() check in
# TriggerConditions replaced so that a bool or a string level is accepted.
@pytest.mark.parametrize("level", ["0.1", True, False, None])
def test_edge_and_pattern_levels_reject_strings_and_bools(level):
    if level is not None:  # an edge level left null is set from the waveforms
        with pytest.raises(ValueError, match="level_V"):
            _from(
                {"mode": "edge", "source": "CH1", "level_V": level, "slope": "falling"}
            )
    with pytest.raises(ValueError, match="level_V"):
        _from(
            {
                "mode": "pattern",
                "channels": {"CH1": {"level_V": level, "state": "low"}},
            }
        )


# Deliberate changes: a missing mode, source or channels taken as a default;
# a key the mode does not use dropped silently.
@pytest.mark.parametrize(
    "values, named",
    [
        ({"source": "CH1"}, "trigger.mode"),
        ({"mode": "edge", "level_V": 0.0}, "trigger.source"),
        ({"mode": "pattern"}, "trigger.channels"),
        ({"mode": "edge", "source": "CH1", "channels": {"CH1": {"level_V": 0.0, "state": "low"}}}, "trigger.channels is not used"),
        ({"mode": "pattern", "slope": "falling", "channels": {"CH1": {"level_V": 0.0, "state": "low"}}}, "trigger.slope is not used"),
    ],
)
def test_a_missing_or_unused_key_is_named(values, named):
    with pytest.raises(ValueError, match=named):
        _from(values)


def test_a_missing_state_is_named():
    with pytest.raises(ValueError, match="'state'"):
        _from(
            {"mode": "pattern", "channels": {"CH1": {"level_V": 0.0}}}
        )


# Deliberate change: the check of the condition channels against the number of
# electrodes removed from write_triggered.
@pytest.mark.parametrize("plots_exists", [False, True])
@pytest.mark.parametrize("mode", ["edge", "pattern"])
def test_a_channel_beyond_the_electrodes_is_refused_before_any_event(
    tmp_path, plots_exists, mode
):
    path = tmp_path / "digitizer.h5"
    names = [f"e{number}" for number in range(1, 9)]
    _write(path, [[1.0, -1.0, -1.0]] * 8, electrodes=names)
    plots = tmp_path / "plots"
    if plots_exists:
        plots.mkdir()
    conditions = (
        _edge(0.0, "falling", "CH9")
        if mode == "edge"
        else _pattern({"CH1": "low", "CH9": "low"})
    )
    output = tmp_path / "trigger.h5"
    with pytest.raises(ValueError, match=r"CH9.*8 electrodes"):
        write_triggered(path, output, conditions, plot_path=plots)
    assert not output.exists()
    assert not plots.exists() or not list(plots.iterdir())


def _make_empty_readout(path, electrodes, dt):
    with h5py.File(path, "w") as file:
        file.attrs.create("electrodes", electrodes, dtype=h5py.string_dtype())
        file.attrs["dt"] = dt
        file.attrs["pre_window"] = 10 * dt
        file.attrs.create(
            "pulse_edge", ["falling"] * len(electrodes), dtype=h5py.string_dtype()
        )
        for name, kind in (
            ("event", "int64"),
            ("t0", "float64"),
            ("count", "int64"),
            ("stored", "int64"),
            ("index", "int64"),
            ("voltage", "float64"),
        ):
            file.create_dataset(name, shape=(0,), maxshape=(None,), dtype=kind)


# Deliberate change: create_digitized skipped when the readout has no events.
def test_a_readout_without_events_gives_zero_events_seen_and_empty_datasets(tmp_path):
    readout = tmp_path / "readout.h5"
    _make_empty_readout(readout, ["a", "b"], 50e-12)
    digitizer = tmp_path / "digitizer.h5"
    plots = tmp_path / "plots"
    write_digitized(
        readout, digitizer, _settings(), "test", 0, 2, plots
    )
    assert read_digitized(digitizer).events == []
    output = tmp_path / "trigger.h5"
    write_triggered(digitizer, output, _edge(0.0, "falling"), plot_path=plots)
    with h5py.File(output, "r") as file:
        assert file.attrs["events_seen"] == 0
        assert file["event"].shape == (0,)
        assert file["trigger_time"].shape == (0,)
    triggered = read_triggered(output)
    assert triggered.events_seen == 0
    assert triggered.event.size == 0
    assert not (plots / "trigger_amplitude.png").exists()


# Deliberate changes: the draw call of write_triggered skipped, and its guard
# "some event has a waveform" removed (so that an empty figure is drawn).
def test_write_triggered_always_draws_the_trigger_amplitude(tmp_path):
    path = tmp_path / "digitizer.h5"
    _write(path, [[1.0, -1.0, -1.0]])
    plots = tmp_path / "plots"
    write_triggered(path, tmp_path / "trigger.h5", _edge(0.0, "falling"), plots)
    assert (plots / "trigger_amplitude.png").exists()


def test_write_triggered_draws_nothing_when_no_event_has_a_waveform(tmp_path):
    path = tmp_path / "digitizer.h5"
    _write(
        path,
        np.zeros((0, 3)),
        electrodes=[],
        file_electrodes=["a", "b", "c"],
    )
    plots = tmp_path / "plots"
    output = tmp_path / "trigger.h5"
    write_triggered(path, output, _edge(0.0, "falling"), plots)
    assert read_triggered(output).events_seen == 1
    assert not plots.exists()


# Deliberate change: dropping the `elif current == level` boundary in
# state_intervals (the step that leaves a plateau then adds no boundary and
# the interval after the plateau is lost).
@pytest.mark.parametrize(
    "volts, state, expected",
    [
        # leaves the plateau on the other side
        ([1.0, 0.0, 0.0, -1.0], "low", [(2.0, 3.0)]),
        ([1.0, 0.0, 0.0, -1.0], "high", [(0.0, 1.0)]),
        # leaves the plateau on the side it came from
        ([1.0, 0.0, 0.0, 1.0], "high", [(0.0, 1.0), (2.0, 3.0)]),
        ([1.0, 0.0, 0.0, 1.0], "low", []),
        # the record starts on the plateau
        ([0.0, 0.0, 1.0], "high", [(1.0, 2.0)]),
        # a single sample on the level splits the two intervals around it
        ([-1.0, 0.0, -1.0], "low", [(0.0, 1.0), (1.0, 2.0)]),
    ],
)
def test_samples_on_the_level_bound_the_state_intervals(volts, state, expected):
    assert state_intervals(volts, 0.0, state, 0.0, 1.0) == expected


def test_pattern_triggers_when_a_channel_leaves_a_plateau_on_the_level(tmp_path):
    path = tmp_path / "digitizer.h5"
    output = tmp_path / "trigger.h5"
    # the digitizer reads 0 V back as half a step, 2**-12 V: CH1 sits on that
    # level from 1 ns to 2 ns and is low only after 2 ns
    _write(path, [[1.0, 0.0, 0.0, -1.0], [-1.0, -1.0, -1.0, -1.0]])
    conditions = _from(
        {
            "mode": "pattern",
            "channels": {
                "CH1": {"level_V": 2.0**-12, "state": "low"},
                "CH2": {"level_V": 0.0, "state": "low"},
            },
        }
    )
    write_triggered(path, output, conditions, plot_path=tmp_path / "plots")
    np.testing.assert_allclose(
        read_triggered(output).trigger_time, [2.0e-9], rtol=0, atol=1e-15
    )


# Deliberate change: `float(previous_time)` in crossing_time back to
# `previous_time` (the sum is then rounded to float32).
def test_crossing_time_of_float32_sample_times_is_computed_in_double_precision():
    previous_time, current_time = np.float32(1.0e-9), np.float32(2.0e-9)
    expected = float(previous_time) + 0.25 * (
        float(current_time) - float(previous_time)
    )
    assert crossing_time(1.0, -3.0, 0.0, previous_time, current_time) == expected


SIGMA_V = 0.5e-3  # the noise of the waveforms of the level tests
SAMPLES = 1000  # per event; the pulse is one of them, 0.1 % of the samples


def _fine_settings():
    """A digitizer whose step of 4.9 uV is far below SIGMA_V."""
    return DigitizerSettings.from_component(
        "fine",
        {"channels": 1, "bits": 14, "max_sampling_rate_GSps": 20, "response": "none", "aperture_jitter_ps": 0},
        1,
        0.08,
        0,
    )


def _waves(events, pulse_V, seed):
    """(events, SAMPLES) [V]: white noise of SIGMA_V about 0 V and one sample
    of `pulse_V` in the middle of each event."""
    volts = np.random.default_rng(seed).normal(0.0, SIGMA_V, (events, SAMPLES))
    volts[:, SAMPLES // 2] = pulse_V
    return volts


def _store(path, waves, pulse_edge, first=1):
    """The rows of `waves` as the events `first`, ... of the electrode "a"."""
    config = _fine_settings()
    pre_window = (SAMPLES // 2) * config.period_s
    for number, row in enumerate(waves, start=first):
        codes, clipped = quantize(row[np.newaxis, :], config)
        append_digitized(
            path,
            ["a"],
            DigitizerFileSettings.from_settings(config, "fine", pre_window, "config", 0),
            EventDigitized(number, codes, clipped, np.zeros(1), ["a"], np.zeros(1, dtype=bool)),
            [pulse_edge],
        )


def _delta(n):
    """The statistical error [V] of the level from n samples of noise SIGMA_V."""
    return 5.97 * SIGMA_V / np.sqrt(n)


def _attributes(path):
    with h5py.File(str(path), "r") as file:
        return dict(file.attrs)


# T1. Deliberate changes: the sign of the level reversed; the noise taken as the
# standard deviation, over the full trace, which the pulses pull wider.
def test_a_level_left_null_lies_five_noise_widths_below_the_baseline(tmp_path):
    path = tmp_path / "digitizer.h5"
    _store(path, _waves(200, -0.020, seed=1), "falling")
    output = tmp_path / "trigger.h5"
    used = write_triggered(path, output, _from({"mode": "edge", "source": "CH1"}), plot_path=tmp_path / "plots")

    expected = -5 * SIGMA_V
    assert used["level_V"] == pytest.approx(expected, rel=0, abs=5 * _delta(200 * SAMPLES))
    attributes = _attributes(output)
    assert attributes["slope"] == "falling" and attributes["slope_from"] == "pulse_edge"
    assert attributes["level_from"] == "waveforms"
    assert used["samples_used"] == 200 * (SAMPLES // 2 - 1)
    assert attributes["level_V"] == used["level_V"]
    assert read_triggered(output).event.size == 200  # every pulse of -20 mV crosses it


# T2. Deliberate change: the slope fixed to falling instead of read from pulse_edge.
@pytest.mark.parametrize("pulse_edge, pulse_V, sign", [("rising", 0.020, 1), ("falling", -0.020, -1)])
def test_a_slope_left_null_follows_the_pulse_edge_of_the_source(tmp_path, pulse_edge, pulse_V, sign):
    path = tmp_path / "digitizer.h5"
    _store(path, _waves(200, pulse_V, seed=2), pulse_edge)
    used = write_triggered(path, tmp_path / "trigger.h5", _from({"mode": "edge", "source": "CH1"}), plot_path=tmp_path / "plots")

    assert used["slope"] == pulse_edge
    assert used["level_V"] == pytest.approx(sign * 5 * SIGMA_V, rel=0, abs=5 * _delta(200 * SAMPLES))


# T3. Deliberate change: the level set from the waveforms even when written.
def test_a_written_level_is_used_as_written(tmp_path):
    path = tmp_path / "digitizer.h5"
    _store(path, _waves(20, -0.020, seed=3), "falling", first=1)
    _store(path, _waves(20, -0.005, seed=4), "falling", first=21)  # pulses that stop short of -10 mV
    output = tmp_path / "trigger.h5"
    used = write_triggered(
        path, output, _from({"mode": "edge", "source": "CH1", "slope": "falling", "level_V": -0.010}), plot_path=tmp_path / "plots"
    )

    assert used["level_V"] == -0.010 and used["level_from"] == "config" and used["slope_from"] == "config"
    assert read_triggered(output).event.tolist() == list(range(1, 21))


# T7. Deliberate change: the check of a noise of 0 dropped, so that the level is the baseline.
def test_waveforms_without_noise_ask_for_a_written_level(tmp_path):
    path = tmp_path / "digitizer.h5"
    _write(path, [[0.0] * 9 + [-1.0]], pre_window=5.0e-9)
    with pytest.raises(ValueError, match=r"CH1.*write trigger.level_V"):
        write_triggered(path, tmp_path / "trigger.h5", _from({"mode": "edge", "source": "CH1"}), plot_path=tmp_path / "plots")


# The pre-ringing of the digitizer's zero-phase brickwall filter is 1 ns; the
# floating point ratio gets the same integer tolerance as sampling.py.
@pytest.mark.parametrize(
    "pre_window, sampling_period, expected",
    [(15e-9, 1.0 / 16e9, 224), (15e-9, 1.0 / 10e9, 140)],
)
def test_samples_before_the_pulse_tolerates_a_float_ratio(
    pre_window, sampling_period, expected
):
    assert samples_before_pulse(pre_window, sampling_period) == expected


@pytest.mark.parametrize(
    "pre_window, sampling_period, message",
    [
        (1.0e-9, 1.0e-9, "pre_window"),
        (0.5e-9, 1.0e-9, "pre_window"),
        (float("nan"), 1.0e-9, "finite"),
        (15e-9, 0.0, "sampling_period"),
        (15e-9, float("inf"), "finite"),
        (15e-9, -1e-9, "sampling_period"),
    ],
)
def test_samples_before_the_pulse_refuses_bad_arguments(
    pre_window, sampling_period, message
):
    with pytest.raises(ValueError, match=message):
        samples_before_pulse(pre_window, sampling_period)


def test_the_level_needs_two_finite_samples():
    with pytest.raises(ValueError, match="at least 2"):
        level_from_waveforms([0.1], "falling")
    with pytest.raises(ValueError, match="finite"):
        level_from_waveforms([0.1, float("nan")], "falling")
    with pytest.raises(ValueError, match="sigma = 0"):
        level_from_waveforms([0.1, 0.1], "falling")


# A rounded mean can give identical nonzero samples a nonzero deviation.
@pytest.mark.parametrize("count", [2, 3, 6, 7, 12, 128])
def test_the_level_refuses_identical_samples(count):
    with pytest.raises(ValueError, match="sigma = 0"):
        level_from_waveforms(np.full(count, 9.765625e-05), "falling")


def test_the_level_refuses_noise_that_underflows_to_zero():
    with pytest.raises(ValueError, match="sigma = 0"):
        level_from_waveforms([0.0, np.finfo(np.float64).tiny], "falling")


@pytest.mark.parametrize("scale", [1.0e155, 1.0e-170, 1.0e-300])
def test_the_level_of_extreme_but_finite_samples_is_finite_and_right(scale):
    with np.errstate(all="raise"):
        level, baseline, noise = level_from_waveforms([-scale, scale], "rising")
    assert baseline == 0.0
    assert noise == pytest.approx(np.sqrt(2.0) * scale, rel=1e-15)
    assert level == pytest.approx(5 * np.sqrt(2.0) * scale, rel=1e-15)


def test_a_level_near_the_largest_float_does_not_overflow_on_the_way():
    with np.errstate(all="raise"):
        level, baseline, noise = level_from_waveforms([-1.6e308, -1.05e308], "rising")
    assert baseline == pytest.approx(-1.325e308, rel=1e-15)
    assert noise == pytest.approx(0.55e308 / np.sqrt(2.0), rel=1e-15)
    expected = (-1.325 + 5 * 0.55 / np.sqrt(2.0)) * 1e308
    assert level == pytest.approx(expected, rel=1e-14)


def test_a_level_beyond_the_largest_float_is_refused():
    big = np.finfo(np.float64).max
    with pytest.raises(ValueError, match="not finite"):
        level_from_waveforms([-big, big], "rising")


@pytest.mark.parametrize(
    ("settings", "key"),
    [
        ({"mode": []}, "trigger.mode"),
        ({"mode": {}}, "trigger.mode"),
        ({"mode": "edge", "source": "CH1", "slope": {}}, "trigger.slope"),
        ({"mode": "edge", "source": "CH1", "slope": []}, "trigger.slope"),
        (
            {"mode": "pattern", "channels": {"CH1": {"level_V": 0.1, "state": []}}},
            r"trigger\.channels\.CH1\.state",
        ),
    ],
)
def test_a_trigger_setting_of_a_list_or_mapping_names_its_key(settings, key):
    with pytest.raises(ValueError, match=key):
        _from(settings)


def test_two_zero_readout_events_cannot_set_a_trigger_level(tmp_path):
    readout = tmp_path / "readout.h5"
    digitizer = tmp_path / "digitizer.h5"
    output = tmp_path / "trigger.h5"
    dt = 1e-9
    pre_window = 65 * dt
    for number in (1, 2):
        append_waveforms(
            readout,
            ["a"],
            dt,
            pre_window,
            EventWaveforms(number, 0.0, np.zeros((1, 128))),
            pulse_edge=["falling"],
        )
    settings = replace(_settings(), bits=10, full_scale_V=0.2)
    plots = tmp_path / "plots"
    write_digitized(readout, digitizer, settings, "test", 0, 0, plots)
    with pytest.raises(ValueError, match=r"digitizer\.h5 CH1: .*sigma = 0"):
        write_triggered(
            digitizer, output, _from({"mode": "edge", "source": "CH1"}), plots
        )
    assert not output.exists()


def test_the_level_is_five_sample_deviations_from_the_mean():
    volts = np.random.default_rng(1).normal(0.1, 0.2, 2000)
    level, baseline, noise = level_from_waveforms(volts, "falling")
    assert baseline == pytest.approx(volts.mean())
    assert noise == pytest.approx(volts.std(ddof=1))
    assert level == pytest.approx(volts.mean() - 5 * volts.std(ddof=1))


# A toy digitizer file with a short waveform: the pre-window asks more samples
# than the trace holds.
def test_a_waveform_shorter_than_the_pre_window_is_refused(tmp_path):
    path = tmp_path / "digitizer.h5"
    _write(path, [[0.1, 0.1, 0.1]], pre_window=15.0e-9)
    with pytest.raises(ValueError, match=r"digitizer\.h5 CH1: event 1 on a .* fewer than the .* before the pulse"):
        write_triggered(
            path,
            tmp_path / "trigger.h5",
            _from({"mode": "edge", "source": "CH1"}),
            plot_path=tmp_path / "plots",
        )


# The pre-window holds fewer than two samples: the level step itself is refused.
def test_a_pre_window_with_one_sample_is_refused(tmp_path):
    path = tmp_path / "digitizer.h5"
    _write(path, [[0.1] * 20], pre_window=2.5e-9)
    with pytest.raises(ValueError, match="at least 2"):
        write_triggered(
            path,
            tmp_path / "trigger.h5",
            _from({"mode": "edge", "source": "CH1"}),
            plot_path=tmp_path / "plots",
        )


# A channel with no waveform at all returns an unset level before the short
# pre-window is looked at: the no-waveform check comes first.
def test_a_channel_without_a_waveform_has_no_level_even_with_a_short_pre_window(
    tmp_path,
):
    path = tmp_path / "digitizer.h5"
    _write(
        path,
        [[1.0, -1.0]],
        electrodes=["b"],
        file_electrodes=["a", "b"],
        pre_window=1.0e-9,
    )
    used = write_triggered(
        path,
        tmp_path / "trigger.h5",
        _from({"mode": "edge", "source": "CH1"}),
        plot_path=tmp_path / "plots",
    )
    assert used["level_from"] == "none" and np.isnan(used["level_V"])
    assert read_triggered(tmp_path / "trigger.h5").event.size == 0


# T8. Deliberate change: the noise estimated from the first event alone.
def test_a_level_set_per_job_stays_within_the_error_of_its_samples(tmp_path):
    jobs = 10
    waves = _waves(200, -0.020, seed=5)
    whole = tmp_path / "whole.h5"
    _store(whole, waves, "falling")
    condition = _from({"mode": "edge", "source": "CH1"})
    level = write_triggered(whole, tmp_path / "whole_trigger.h5", condition, plot_path=tmp_path / "plots")["level_V"]
    # the same waveforms, the events of each job in a file of its own
    for index, part_waves in enumerate(np.split(waves, jobs)):
        part = tmp_path / f"job{index}.h5"
        _store(part, part_waves, "falling", first=1 + index * len(part_waves))
        own = write_triggered(part, tmp_path / f"job{index}_trigger.h5", condition, plot_path=tmp_path / "plots")["level_V"]
        assert own == pytest.approx(level, rel=0, abs=5 * _delta(200 * SAMPLES / jobs))


def _pooled_before(paths):
    pooled = []
    for path in paths:
        record = read_digitized(path)
        before = samples_before_pulse(record.pre_window, record.sampling_period)
        for event in record.events:
            pooled.append(trace_volts(record, event, 0)[:before])
    return np.concatenate(pooled)


# Deliberate change: the level estimated for each job of the point on its own,
# so that the jobs of one scan point disagree.
def test_a_scan_point_triggers_every_job_with_one_level(tmp_path):
    waves = [_waves(60, -0.020, seed=11), _waves(60, -0.018, seed=12)]
    paths = []
    for index, part in enumerate(waves):
        path = tmp_path / f"job{index}.h5"
        _store(path, part, "falling", first=1 + index * len(part))
        paths.append(path)
    outputs = [tmp_path / f"trigger{index}.h5" for index in range(len(paths))]
    plot_paths = [tmp_path / f"plots{index}" for index in range(len(paths))]
    condition = _from({"mode": "edge", "source": "CH1"})

    resolved, used = edge_from_digitized_files(paths, condition.conditions[0])
    for path, output, plot_dir in zip(paths, outputs, plot_paths, strict=True):
        write_triggered(
            path, output, condition, plot_dir, resolved_edge=(resolved, used)
        )

    raw_expected, _, _ = level_from_waveforms(_pooled_before(paths), "falling")
    rec0 = read_digitized(paths[0])
    assert rec0.bits is not None
    expected = align_level_to_code(
        raw_expected, "falling", rec0.bits, rec0.lsb_V, rec0.offset_V
    )
    assert resolved.channel == "CH1"
    assert used["level_V"] == pytest.approx(expected, rel=0, abs=1e-12)
    assert used["samples_used"] == _pooled_before(paths).size
    for path, plot_dir in zip(outputs, plot_paths, strict=True):
        assert _attributes(path)["level_V"] == used["level_V"]
        assert _attributes(path)["level_from"] == "waveforms"
        assert (plot_dir / "trigger_amplitude.png").exists()


def test_a_point_refuses_files_of_different_pulse_edges_and_kinds(tmp_path):
    first = tmp_path / "first.h5"
    second = tmp_path / "second.h5"
    _write(first, [[1.0, -1.0]])
    _store(second, _waves(2, -0.020, seed=13), "rising")
    with pytest.raises(ValueError, match="pulse_edge"):
        edge_from_digitized_files(
            [first, second],
            _from({"mode": "edge", "source": "CH1"}).conditions[0],
        )


def test_write_triggered_rejects_resolved_edge_for_non_edge_modes(tmp_path):
    path = tmp_path / "digitizer.h5"
    _write(path, [[1.0, -1.0]])
    resolved = (
        _from({"mode": "edge", "source": "CH1", "slope": "falling", "level_V": 0.0}).conditions[0],
        {"pulse_edge": "falling"},
    )
    for condition in (
        _from({"mode": "all"}),
        _pattern({"CH1": "low"}),
    ):
        with pytest.raises(ValueError, match="resolved_edge is only valid for mode='edge'"):
            write_triggered(
                path,
                tmp_path / "trigger.h5",
                condition,
                plot_path=tmp_path / "plots",
                resolved_edge=resolved,
            )


def test_edge_from_digitized_files_rejects_mismatched_source_electrode_names(tmp_path):
    first = tmp_path / "first.h5"
    second = tmp_path / "second.h5"
    _write(first, [[1.0, -1.0]], electrodes=["a"], file_electrodes=["a"])
    _write(second, [[1.0, -1.0]], electrodes=["b"], file_electrodes=["b"])
    with pytest.raises(ValueError, match="source electrode name differs"):
        edge_from_digitized_files(
            [first, second],
            _from({"mode": "edge", "source": "CH1"}).conditions[0],
        )


def test_write_triggered_rejects_a_resolved_edge_of_another_channel(tmp_path):
    path = tmp_path / "digitizer.h5"
    _write(path, [[1.0, -1.0], [1.0, -1.0]])
    condition = _from({"mode": "edge", "source": "CH2"})
    resolved = (
        TriggerConditions.from_settings(
            {"mode": "edge", "source": "CH1", "slope": "falling", "level_V": 0.0, "channels": None}
        ).conditions[0],
        {"pulse_edge": "falling"},
    )
    with pytest.raises(ValueError, match="resolved edge is for CH1"):
        write_triggered(
            path,
            tmp_path / "trigger.h5",
            condition,
            plot_path=tmp_path / "plots",
            resolved_edge=resolved,
        )


@pytest.mark.parametrize("level_V", [-0.010, None])
def test_write_triggered_reuses_single_read_for_unresolved_edge(
    tmp_path, monkeypatch, level_V
):
    path = tmp_path / "digitizer.h5"
    _store(path, _waves(12, -0.020, seed=21), "falling")
    condition = _from(
        {"mode": "edge", "source": "CH1", "slope": "falling", "level_V": level_V}
    )
    resolved = edge_from_digitized_files([path], condition.conditions[0])

    calls = 0
    real_read = job.read_digitized

    def counting_read(*args, **kwargs):
        nonlocal calls
        calls += 1
        return real_read(*args, **kwargs)

    monkeypatch.setattr(job, "read_digitized", counting_read)
    out_single = tmp_path / "single.h5"
    used_single = write_triggered(
        path, out_single, condition, plot_path=tmp_path / "plots_single"
    )
    assert calls == 1

    out_resolved = tmp_path / "resolved.h5"
    used_resolved = write_triggered(
        path,
        out_resolved,
        condition,
        plot_path=tmp_path / "plots_resolved",
        resolved_edge=resolved,
    )
    assert used_single == used_resolved
    trig_single = read_triggered(out_single)
    trig_resolved = read_triggered(out_resolved)
    np.testing.assert_array_equal(trig_single.event, trig_resolved.event)
    np.testing.assert_array_equal(trig_single.trigger_time, trig_resolved.trigger_time)


def test_align_level_to_code_rounds_away_from_baseline_and_handles_boundaries() -> None:
    """5b-A: exact binary search over to_volts preserves every exact code centre
    bit-for-bit across high offsets and bit depths, matches first_crossing on
    real nextafter perturbations, clamps outer half-codes inside rails_V
    (documented <=0.5 LSB relaxation), and leaves out-of-rail levels unchanged."""
    bits = 10
    lsb = 0.04 / (1 << bits)  # 39.0625 uV
    offset = -0.01
    lower_rail = offset - (1 << (bits - 1)) * lsb
    upper_rail = offset + (1 << (bits - 1)) * lsb
    v_min = float(to_volts(0, bits, lsb, offset))
    v_max = float(to_volts((1 << bits) - 1, bits, lsb, offset))

    # Interior falling / rising
    v100 = float(to_volts(100, bits, lsb, offset))
    mid_fall = v100 + 0.7 * lsb
    snapped_fall = align_level_to_code(mid_fall, "falling", bits, lsb, offset)
    assert snapped_fall == v100
    assert snapped_fall <= mid_fall

    v900 = float(to_volts(900, bits, lsb, offset))
    v901 = float(to_volts(901, bits, lsb, offset))
    mid_rise = v900 + 0.2 * lsb
    snapped_rise = align_level_to_code(mid_rise, "rising", bits, lsb, offset)
    assert snapped_rise == v901
    assert snapped_rise >= mid_rise

    # Exhaustive exact code-centre invariance across high-offset & 15-bit grids
    for b_g, fs_g, off_g in ((10, 0.04, 1.0), (10, 0.04, 1e6), (10, 0.04, -0.01)):
        lsb_g = fs_g / (1 << b_g)
        centres = to_volts(np.arange(1 << b_g), b_g, lsb_g, off_g)
        for v_c in centres:
            vf = float(v_c)
            assert align_level_to_code(vf, "falling", b_g, lsb_g, off_g) == vf
            assert align_level_to_code(vf, "rising", b_g, lsb_g, off_g) == vf

    # 15-bit zero-offset spot & stride coverage (including reviewer-flagged codes)
    lsb15 = 0.04 / (1 << 15)
    for c in range(0, 1 << 15, 31):
        vf = float(to_volts(c, 15, lsb15, 0.0))
        assert align_level_to_code(vf, "falling", 15, lsb15, 0.0) == vf
        assert align_level_to_code(vf, "rising", 15, lsb15, 0.0) == vf

    # Reviewer exact level_from_waveforms + first_crossing regression (offset=1.0 V)
    centres_1v = to_volts(np.arange(1024), 10, 0.04 / 1024, 1.0)
    for slope_probe, idx in (("falling", 18), ("rising", 74)):
        pre = np.concatenate(
            [
                np.full(25, centres_1v[idx - 1]),
                np.full(1, centres_1v[idx]),
                np.full(25, centres_1v[idx + 1]),
            ]
        )
        raw_v, _, _ = level_from_waveforms(pre, slope_probe)
        snapped_v = align_level_to_code(raw_v, slope_probe, 10, 0.04 / 1024, 1.0)
        assert snapped_v == raw_v
        assert first_crossing(np.array([centres_1v[idx], raw_v]), snapped_v, slope_probe, 0.0, 1.0) == 1.0

    # Real nextafter perturbations (explicitly asserting perturbed input != v_c)
    v767 = float(to_volts(767, bits, lsb, offset))
    v766 = float(to_volts(766, bits, lsb, offset))
    v768 = float(to_volts(768, bits, lsb, offset))
    above_767 = float(np.nextafter(v767, np.inf))
    below_767 = float(np.nextafter(v767, -np.inf))
    assert above_767 > v767 and below_767 < v767
    assert align_level_to_code(above_767, "falling", bits, lsb, offset) == v767
    assert align_level_to_code(below_767, "falling", bits, lsb, offset) == v766
    assert align_level_to_code(below_767, "rising", bits, lsb, offset) == v767
    assert align_level_to_code(above_767, "rising", bits, lsb, offset) == v768

    # Outer half-code (within rails_V, beyond extreme code centre) clamps to v_min / v_max
    assert align_level_to_code(lower_rail + 0.1 * lsb, "falling", bits, lsb, offset) == v_min
    assert align_level_to_code(upper_rail - 0.1 * lsb, "rising", bits, lsb, offset) == v_max
    # 3-bit crossing regression documenting the outer half-code <=0.5 LSB clamp
    pre_3b = np.array([0.5] * 5 + [1.5] * 5)
    raw_3b_r, _, _ = level_from_waveforms(pre_3b, "rising")
    assert 3.5 < raw_3b_r <= 4.0
    clamped_3b_r = align_level_to_code(raw_3b_r, "rising", 3, 1.0, 0.0)
    assert clamped_3b_r == 3.5
    assert first_crossing(np.array([2.5, 3.5]), raw_3b_r, "rising", 0.0, 1.0) is None
    assert first_crossing(np.array([2.5, 3.5]), clamped_3b_r, "rising", 0.0, 1.0) == 1.0
    raw_3b_f, _, _ = level_from_waveforms(-pre_3b, "falling")
    assert -4.0 <= raw_3b_f < -3.5
    clamped_3b_f = align_level_to_code(raw_3b_f, "falling", 3, 1.0, 0.0)
    assert clamped_3b_f == -3.5
    assert first_crossing(np.array([-2.5, -3.5]), raw_3b_f, "falling", 0.0, 1.0) is None
    assert first_crossing(np.array([-2.5, -3.5]), clamped_3b_f, "falling", 0.0, 1.0) == 1.0

    # Strictly outside rails_V stays unchanged so require_representable handles it
    too_low = float(np.nextafter(lower_rail, -np.inf))
    too_high = float(np.nextafter(upper_rail, np.inf))
    assert align_level_to_code(too_low, "falling", bits, lsb, offset) == too_low
    assert align_level_to_code(too_high, "rising", bits, lsb, offset) == too_high


def test_auto_level_aligns_on_real_adc_while_explicit_level_stays_exact(tmp_path: Path) -> None:
    """End-to-end check on write_triggered, edge_from_digitized_files (shared range),
    and write_coincidence: auto 5-sigma aligns to an exact ADC code centre away from
    baseline, whereas an explicit non-grid level_V is written unchanged."""
    rng = np.random.default_rng(2026)
    dt_s = 50e-12
    bins = 400
    pre_s = 5e-9
    comp = json.loads(
        (Path(__file__).resolve().parents[3] / "src/raser/components/digitizer/MXR608A.json").read_text(
            encoding="utf-8"
        )
    )
    ds = DigitizerSettings.from_component("MXR608A", comp, 16, 0.04, -0.01)

    dig_paths = []
    for tag in ("ref", "dut"):
        rdo = tmp_path / f"readout_{tag}.h5"
        for ev in range(4):
            volts = rng.normal(0.0, 1.5e-3, (1, bins))
            volts[0, 200:240] -= 0.015
            append_waveforms(rdo, ["a"], dt_s, pre_s, EventWaveforms(ev, 0.0, volts), pulse_edge=["falling"])
        dig = tmp_path / f"digitizer_{tag}.h5"
        write_digitized(rdo, dig, ds, "MXR608A", 11 if tag == "ref" else 12, 0, tmp_path / f"p_{tag}")
        dig_paths.append(dig)

    rec0 = read_digitized(dig_paths[0])
    # 1) Single-file write_triggered auto 5-sigma aligns to an exact code centre <= b - 5s
    trig_auto = tmp_path / "trigger_auto.h5"
    used_auto = write_triggered(
        dig_paths[0],
        trig_auto,
        TriggerConditions("edge", (TriggerCondition("CH1", None, slope=None),)),
        tmp_path / "tp_auto",
    )
    raw_5s = used_auto["baseline_V"] - 5.0 * used_auto["noise_V"]
    lvl_auto = used_auto["level_V"]
    assert lvl_auto <= raw_5s + 1e-15
    assert raw_5s - lvl_auto < rec0.lsb_V + 1e-15
    code_idx = round((lvl_auto - rec0.offset_V) / rec0.lsb_V + (1 << (rec0.bits - 1)) - 0.5)
    assert lvl_auto == pytest.approx(float(to_volts(code_idx, rec0.bits, rec0.lsb_V, rec0.offset_V)), abs=1e-15)

    # 2) Explicit non-grid level_V is NOT snapped
    explicit_V = -0.002123456
    trig_exp = tmp_path / "trigger_exp.h5"
    used_exp = write_triggered(
        dig_paths[0],
        trig_exp,
        TriggerConditions("edge", (TriggerCondition("CH1", explicit_V, slope="falling"),)),
        tmp_path / "tp_exp",
    )
    assert used_exp["level_V"] == explicit_V

    # 3) Multi-file edge_from_digitized_files with shared range aligns on common lsb_V
    edge_shared, used_shared = edge_from_digitized_files(
        dig_paths, TriggerCondition("CH1", None, slope=None)
    )
    raw_shared = used_shared["baseline_V"] - 5.0 * used_shared["noise_V"]
    assert edge_shared.level_V <= raw_shared + 1e-15
    assert raw_shared - edge_shared.level_V < rec0.lsb_V + 1e-15
    c_sh = round((edge_shared.level_V - rec0.offset_V) / rec0.lsb_V + (1 << (rec0.bits - 1)) - 0.5)
    assert edge_shared.level_V == pytest.approx(float(to_volts(c_sh, rec0.bits, rec0.lsb_V, rec0.offset_V)), abs=1e-15)

    # 4) Coincidence write_coincidence with level_V=None aligns each slot to its own lsb_V grid
    coinc_cfg = CoincidenceSettings.from_component(
        {"require": "all", "slope": None, "level_V": None, "coincidence_window_ns": None},
        ("ref", "dut"),
    )
    used_coinc = write_coincidence(
        {"ref": dig_paths[0], "dut": dig_paths[1]},
        {"ref": tmp_path / "c_ref.h5", "dut": tmp_path / "c_dut.h5"},
        coinc_cfg,
        tmp_path / "cp",
    )
    for slot_name, dpath in (("ref", dig_paths[0]), ("dut", dig_paths[1])):
        rec_s = read_digitized(dpath)
        u_s = used_coinc[slot_name]
        raw_s = u_s["baseline_V"] - 5.0 * u_s["noise_V"]
        assert u_s["level_V"] <= raw_s + 1e-15
        assert raw_s - u_s["level_V"] < rec_s.lsb_V + 1e-15
        c_s = round((u_s["level_V"] - rec_s.offset_V) / rec_s.lsb_V + (1 << (rec_s.bits - 1)) - 0.5)
        assert u_s["level_V"] == pytest.approx(float(to_volts(c_s, rec_s.bits, rec_s.lsb_V, rec_s.offset_V)), abs=1e-15)

    # 5) Ideal digitizer still forbids auto 5-sigma and keeps explicit level_V exact
    rdo_ideal = tmp_path / "readout_ideal.h5"
    for ev in range(4):
        volts = rng.normal(0.0, 1.5e-3, (1, bins))
        volts[0, 200:240] -= 0.015
        append_waveforms(rdo_ideal, ["a"], dt_s, pre_s, EventWaveforms(ev, 0.0, volts), pulse_edge=["falling"])
    dig_ideal = tmp_path / "digitizer_ideal.h5"
    ds_ideal = DigitizerSettings.from_component(
        "ideal", {"ideal": True}, None, None, None
    )
    write_digitized(rdo_ideal, dig_ideal, ds_ideal, "ideal", 13, 0, tmp_path / "p_ideal")
    with pytest.raises(ValueError, match="only for a real digitizer"):
        write_triggered(
            dig_ideal,
            tmp_path / "trigger_ideal_auto.h5",
            TriggerConditions("edge", (TriggerCondition("CH1", None, slope=None),)),
            tmp_path / "tp_ideal_auto",
        )
    used_ideal_exp = write_triggered(
        dig_ideal,
        tmp_path / "trigger_ideal_exp.h5",
        TriggerConditions("edge", (TriggerCondition("CH1", explicit_V, slope="falling"),)),
        tmp_path / "tp_ideal_exp",
    )
    assert used_ideal_exp["level_V"] == explicit_V

    # 6) Heterogeneous-range multi-file call keeps the pooled continuous 5-sigma level
    ds_wide = DigitizerSettings.from_component("MXR608A", comp, 16, 0.16, -0.04)
    dig_wide = tmp_path / "digitizer_wide.h5"
    rdo_wide = tmp_path / "readout_ref.h5"
    write_digitized(rdo_wide, dig_wide, ds_wide, "MXR608A", 14, 0, tmp_path / "p_wide")
    edge_het, used_het = edge_from_digitized_files(
        [dig_paths[0], dig_wide], TriggerCondition("CH1", None, slope=None)
    )
    raw_het = used_het["baseline_V"] - 5.0 * used_het["noise_V"]
    assert edge_het.level_V == pytest.approx(raw_het, rel=0, abs=1e-15)
