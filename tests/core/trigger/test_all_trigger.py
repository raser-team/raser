"""The pass-through trigger and the ideal oscilloscope's trigger rules."""

import h5py
import numpy as np
import pytest

from raser.core.digitizer.digital_waveforms import (
    DigitizerFileSettings,
    EventDigitized,
    append_digitized,
    create_digitized,
)
from raser.core.trigger.conditions import TriggerConditions
from raser.core.trigger.job import read_triggered, write_triggered

PERIOD = 1.0e-9
PRE_WINDOW = 10.0e-9


def _conditions(**values):
    return TriggerConditions.from_settings(
        {
            key: values.get(key)
            for key in ("mode", "source", "slope", "level_V", "channels")
        }
    )


def _ideal_file(path, events):
    """An ideal digitizer file of the electrode "a"; each event is its trace
    (a ``(rows, count)`` array), its electrode names, and its noise flags."""
    settings = DigitizerFileSettings(
        PERIOD,
        float("nan"),
        float("nan"),
        0,
        0,
        "ideal",
        PRE_WINDOW,
        "ideal",
        0,
        ideal=True,
    )
    create_digitized(path, ["a"], settings, ["falling"])
    for number, voltage, names, noise in events:
        rows = len(names)
        values = np.asarray(voltage, dtype=np.float64)
        if rows:
            values = values.reshape(rows, -1)
        append_digitized(
            path,
            ["a"],
            settings,
            EventDigitized(
                number,
                None,
                np.zeros(rows, dtype=np.int64),
                np.zeros(rows),
                names,
                np.asarray(noise, dtype=bool),
                values,
            ),
            ["falling"],
        )


def test_all_records_every_valid_event_and_writes_nan_times(tmp_path):
    path = tmp_path / "digitizer.h5"
    _ideal_file(
        path,
        [
            (1, [[1.0, -1.0]], ["a"], [False]),
            (2, np.empty((0, 2)), [], []),
            (3, [[1.0, -1.0]], ["a"], [True]),
            (4, [[0.5, 0.0]], ["a"], [False]),
        ],
    )
    plots = tmp_path / "plots"

    assert (
        write_triggered(path, tmp_path / "trigger.h5", _conditions(mode="all"), plots)
        is None
    )

    trigger = read_triggered(tmp_path / "trigger.h5")
    assert trigger.event.tolist() == [1, 4]
    assert np.all(np.isnan(trigger.trigger_time))
    assert trigger.events_seen == 4
    with h5py.File(tmp_path / "trigger.h5", "r") as file:
        assert file.attrs["mode"] == "all"
    assert not (plots / "trigger_amplitude.png").exists()


@pytest.mark.parametrize(
    "key, value",
    [
        ("source", "CH1"),
        ("slope", "falling"),
        ("level_V", 0.0),
        ("channels", {"CH1": {"level_V": 0.0, "state": "low"}}),
    ],
)
def test_all_refuses_a_key_it_does_not_use(key, value):
    with pytest.raises(ValueError, match=f"trigger.{key} is not used by the all"):
        _conditions(mode="all", **{key: value})


def test_an_ideal_signal_refuses_the_automatic_level(tmp_path):
    path = tmp_path / "digitizer.h5"
    _ideal_file(path, [(1, [[1.0, -1.0]], ["a"], [False])])

    with pytest.raises(ValueError, match="only for a real digitizer"):
        write_triggered(
            path,
            tmp_path / "trigger.h5",
            _conditions(mode="edge", source="CH1"),
            tmp_path / "plots",
        )


def test_an_ideal_signal_triggers_on_a_written_level(tmp_path):
    path = tmp_path / "digitizer.h5"
    _ideal_file(path, [(1, [[1.0, -1.0, -1.0]], ["a"], [False])])

    write_triggered(
        path,
        tmp_path / "trigger.h5",
        _conditions(mode="edge", source="CH1", level_V=0.0, slope="falling"),
        tmp_path / "plots",
    )

    trigger = read_triggered(tmp_path / "trigger.h5")
    np.testing.assert_allclose(trigger.trigger_time, [0.5e-9], rtol=1e-12)
