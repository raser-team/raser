"""A trigger level beyond the rails of a range set from the waveforms is
judged by the rail the pulses go to: falling the lower, rising the upper.
Clipped there, the level is refused; not clipped there, the job records
nothing, whichever rail the level lies beyond."""

import json
from pathlib import Path

import h5py
import numpy as np
import pytest

from raser.core.digitizer.digital_waveforms import (
    clipped_toward,
    read_digitized,
    trace_volts,
)
from raser.core.digitizer.job import DigitizerRange, write_digitized
from raser.core.digitizer.settings import DigitizerSettings
from raser.core.readout.waveforms import EventWaveforms, append_waveforms
from raser.core.trigger.coincidence import CoincidenceSettings
from raser.core.trigger.conditions import TriggerConditions
from raser.core.trigger.job import read_triggered, write_coincidence, write_triggered

DT_S = 50e-12
BINS = 400  # 20 ns
PRE_WINDOW_S = 5e-9
MXR608A = json.loads(
    Path("src/raser/components/digitizer/MXR608A.json").read_text(encoding="utf-8")
)
SETTINGS = DigitizerSettings.from_component("MXR608A", MXR608A, 16, None, None)


def _digitized(tmp_path, pulse_V, outlier_V, *, auto_range: bool = False):
    """Twelve events of one electrode, a Gaussian pulse of pulse_V at 9 ns in
    0.2 mV of noise; event 10 has a transient of outlier_V at 14.5 ns as well.

    When ``auto_range`` is False, a narrow ``range_from="waveforms"`` range
    (covering the 4 mV bulk but leaving ``outlier_V`` outside) is passed as
    ``resolved_range`` so that single-sided clipping on a waveform-ranged file
    can be exercised explicitly. When ``auto_range`` is True, the current
    full-sampled extrema automatic range is used and leaves nothing clipped."""
    readout = tmp_path / "readout.h5"
    generator = np.random.default_rng(9)
    bins = np.arange(BINS, dtype=float)
    edge = "falling" if pulse_V < 0 else "rising"
    for number in range(12):
        volts = generator.normal(0.0, 2e-4, (1, BINS))
        volts[0] += pulse_V * np.exp(-(((bins - 180.0) / 25.0) ** 2))
        if number == 10:
            volts[0] += outlier_V * np.exp(-(((bins - 290.0) / 21.0) ** 2))
        append_waveforms(
            readout,
            ["top"],
            DT_S,
            PRE_WINDOW_S,
            EventWaveforms(number, 0.0, volts),
            pulse_edge=[edge],
        )
    digitizer = tmp_path / "digitizer.h5"
    resolved_range = None
    if not auto_range:
        lower_V = min(pulse_V, 0.0) - 2e-3
        upper_V = max(pulse_V, 0.0) + 2e-3
        full_scale_V = (upper_V - lower_V) * (1024 / 1023)
        offset_V = 0.5 * (upper_V + lower_V)
        resolved_range = DigitizerRange(
            full_scale_V, offset_V, lower_V, upper_V, 1, 12, "waveforms"
        )
    write_digitized(
        readout,
        digitizer,
        SETTINGS,
        "MXR608A",
        3,
        0,
        tmp_path / "p",
        resolved_range=resolved_range,
    )
    return digitizer


def _edge(digitizer, tmp_path, slope, level_V):
    conditions = TriggerConditions.from_settings(
        {
            "mode": "edge",
            "source": "CH1",
            "slope": slope,
            "level_V": level_V,
            "channels": None,
        }
    )
    write_triggered(digitizer, tmp_path / "trigger.h5", conditions, tmp_path / "t")
    return read_triggered(tmp_path / "trigger.h5").event.tolist()


def _coincidence(digitizer, tmp_path, slope, level_V):
    settings = CoincidenceSettings.from_component(
        {
            "require": "all",
            "slope": slope,
            "level_V": level_V,
            "coincidence_window_ns": None,
        },
        ("ref", "dut"),
    )
    paths = {slot: tmp_path / f"trigger.{slot}.h5" for slot in ("ref", "dut")}
    write_coincidence(
        {"ref": digitizer, "dut": digitizer}, paths, settings, tmp_path / "c"
    )
    return read_triggered(paths["ref"]).event.tolist()


CASES = [
    # (pulse, outlier, the rail it clips at, slope of the trigger)
    (-4e-3, -0.08, "low", "falling"),
    (-4e-3, +0.08, "high", "falling"),
    (+4e-3, +0.08, "high", "rising"),
    (+4e-3, -0.08, "low", "rising"),
]


# Deliberate change: require_representable judging the rail the level lies
# beyond instead of the rail of the pulse direction (the rows whose level is
# beyond the other rail then turn red: one raises, one records nothing).
@pytest.mark.parametrize("pulse_V, outlier_V, clipped, slope", CASES)
@pytest.mark.parametrize("level_V", [-0.05, +0.05])
@pytest.mark.parametrize("trigger", [_edge, _coincidence])
def test_a_level_beyond_a_rail_is_judged_by_the_rail_of_the_pulse_direction(
    tmp_path, pulse_V, outlier_V, clipped, slope, level_V, trigger
):
    digitizer = _digitized(tmp_path, pulse_V, outlier_V)
    digitized = read_digitized(digitizer)
    lower, upper = digitized.rails_V
    assert digitized.range_from == "waveforms" and digitized.range_beyond == 1
    assert clipped_toward(digitized) == {clipped}
    assert digitized.events[10].clipped[0] > 0
    assert not lower <= level_V <= upper
    toward = {"falling": "low", "rising": "high"}[slope]
    if clipped == toward:
        with pytest.raises(ValueError, match="the ADC of the slot represents"):
            trigger(digitizer, tmp_path, slope, level_V)
    else:
        assert trigger(digitizer, tmp_path, slope, level_V) == []


# Deliberate change: a level inside the rails also stopped by the rail check
# (the pulses of 4 mV then record nothing).
@pytest.mark.parametrize("trigger", [_edge, _coincidence])
def test_a_level_inside_the_rails_records_the_pulses_whatever_is_clipped(
    tmp_path, trigger
):
    digitizer = _digitized(tmp_path, -4e-3, -0.08)
    assert len(trigger(digitizer, tmp_path, "falling", -2e-3)) == 12


def _pattern_digitized(tmp_path):
    """One event of two electrodes, each with a falling pulse of 12 mV in
    0.1 mV of noise: the range set from it clips nothing."""
    readout = tmp_path / "readout.h5"
    volts = np.random.default_rng(42).normal(0.0, 1e-4, (2, BINS))
    volts[:, 180:260] -= 0.012
    append_waveforms(
        readout,
        ["a", "b"],
        DT_S,
        PRE_WINDOW_S,
        EventWaveforms(0, 0.0, volts),
        pulse_edge=["falling", "falling"],
    )
    digitizer = tmp_path / "digitizer.h5"
    write_digitized(
        readout, digitizer, SETTINGS, "MXR608A", 3, 0, tmp_path / "p"
    )
    return digitizer


def _pattern(digitizer, tmp_path, first, second):
    conditions = TriggerConditions.from_settings(
        {
            "mode": "pattern",
            "source": None,
            "slope": None,
            "level_V": None,
            "channels": {
                "CH1": {"state": first[0], "level_V": first[1]},
                "CH2": {"state": second[0], "level_V": second[1]},
            },
        }
    )
    write_triggered(digitizer, tmp_path / "trigger.h5", conditions, tmp_path / "t")
    return read_triggered(tmp_path / "trigger.h5").event.tolist()


# Deliberate change: the pattern trigger going on to intersect the states of
# its channels after a level beyond an unclipped rail passed the check (CH1
# "low" below +50 mV holds over the whole record, so CH2 alone records the
# event).
@pytest.mark.parametrize(
    "first", [("low", +0.05), ("high", -0.05), ("low", -0.05), ("high", +0.05)]
)
def test_a_pattern_with_one_level_beyond_an_unclipped_rail_records_nothing(
    tmp_path, first
):
    digitizer = _pattern_digitized(tmp_path)
    digitized = read_digitized(digitizer)
    lower, upper = digitized.rails_V
    assert clipped_toward(digitized) == set()
    assert lower > -0.05 and upper < 0.05
    # The same pattern with CH1 inside the rails records the event.
    assert _pattern(digitizer, tmp_path, ("low", -0.005), ("low", -0.005)) == [0]
    assert _pattern(digitizer, tmp_path, first, ("low", -0.005)) == []


# Deliberate change: a negative clipped count read back and taken as a
# clipped sample, so a corrupt file refuses a level the pulses never clip at.
def test_a_negative_clipped_count_is_refused_on_reading(tmp_path):
    digitizer = _digitized(tmp_path, -4e-3, -80e-3)
    assert clipped_toward(read_digitized(digitizer)) == {"low"}
    with h5py.File(digitizer, "r+") as file:
        clipped = file["clipped"][()]
        clipped[clipped > 0] = -1
        file["clipped"][...] = clipped
    with pytest.raises(ValueError, match="clipped count is negative"):
        read_digitized(digitizer)


@pytest.mark.parametrize("pulse_V, outlier_V, _, slope", CASES)
def test_full_extrema_auto_range_holds_outlier_unclipped_and_preserves_amplitude(
    tmp_path, pulse_V, outlier_V, _, slope
):
    digitizer = _digitized(tmp_path, pulse_V, outlier_V, auto_range=True)
    record = read_digitized(digitizer)
    assert record.range_from == "waveforms" and record.range_beyond == 0
    assert clipped_toward(record) == set()
    assert all(int(ev.clipped.sum()) == 0 for ev in record.events)
    volts = trace_volts(record, record.events[10])[0]
    extreme = float(volts.min() if outlier_V < 0 else volts.max())
    assert extreme == pytest.approx(outlier_V, rel=0.05)
    # A level beyond the unclipped rails records nothing rather than raising.
    far_level = -0.2 if slope == "falling" else 0.2
    assert _edge(digitizer, tmp_path, slope, far_level) == []
