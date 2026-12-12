import json
from pathlib import Path

import h5py
import numpy as np
import pytest

from raser.core.trigger.job import read_triggered
from raser.stages.digitizer import digitized
from raser.stages.trigger import coincident
from raser.stages.trigger import triggered, triggered_point
from raser.core.readout.waveforms import EventWaveforms
from raser.core.readout.waveforms import append_waveforms

DT_S = 50e-12
BINS = 200
# the pulse begins at the bin 50, in V
PULSE_V = -0.010
FLAT_V = 0.0


def write_readout(path: Path, amplitudes_V: dict[int, float]) -> None:
    """A readout file of the electrode "a", one event of the pulse of each amplitude [V]."""
    for number, amplitude_V in amplitudes_V.items():
        volts = np.zeros((1, BINS))
        volts[0, 50:] = amplitude_V
        append_waveforms(
            path,
            ["a"],
            DT_S,
            10 * DT_S,
            EventWaveforms(number, 0.0, volts),
            pulse_edge=["falling"],
        )


def make_kwargs(tmp_path: Path, *names: str) -> dict:
    """The arguments of a slice whose nodes are the folders of tmp_path, one per name."""
    paths = {}
    for name in ("readout", "digitizer", "trigger", *names):
        folder = tmp_path / name
        folder.mkdir(exist_ok=True)
        paths[name] = str(folder)
    return {
        "_node_paths": paths,
        "_files": {
            "digitizer": json.loads(
                Path("src/raser/components/digitizer/toy.json").read_text(
                    encoding="utf-8"
                )
            )
        },
        "device": "toy",
        "sampling_rate_GSps": 20,
        "full_scale_V": 1.0,
        "offset_V": 0.0,
        "plots": 2,
        "seed": 7,
        "job_index": 0,
        "mode": "edge",
        "source": "CH1",
        "slope": "falling",
        "level_V": -0.002,
        "channels": None,
    }


def _digitize(
    tmp_path: Path, kwargs: dict, amplitudes_V: dict[int, float], position: str | None
) -> None:
    suffix = "" if position is None else f".{position}"
    write_readout(tmp_path / f"readout{suffix}" / f"readout{suffix}.h5", amplitudes_V)
    digitized(kwargs, position)


# Deliberate changes: the level of the condition ignored so that every event is
# recorded, the event index recorded instead of the event number, the trigger
# of another channel read.
def test_the_events_whose_pulse_crosses_the_level_are_recorded(tmp_path: Path) -> None:
    kwargs = make_kwargs(tmp_path)
    _digitize(tmp_path, kwargs, {3: PULSE_V, 5: FLAT_V, 8: PULSE_V}, None)

    assert triggered(kwargs) == {"events": 2}

    record = read_triggered(tmp_path / "trigger" / "trigger.h5")
    # the level is -2 mV, falling; the pulse of 10 mV begins at bin 50
    assert record.event.tolist() == [3, 8]
    assert record.events_seen == 3
    assert record.trigger_time == pytest.approx([50 * DT_S, 50 * DT_S], abs=DT_S)
    assert (tmp_path / "trigger" / "plots" / "trigger_amplitude.png").exists()
    assert not (tmp_path / "digitizer" / "trigger.h5").exists()


def write_noisy_readout(path: Path, events: list[int], pre_window: float) -> None:
    """A readout file of the electrode "a": white noise then a falling pulse."""
    rng = np.random.default_rng(5)
    for number in events:
        volts = rng.normal(0.0, 0.5e-3, (1, BINS))
        volts[0, 100:] = PULSE_V
        append_waveforms(
            path,
            ["a"],
            DT_S,
            pre_window,
            EventWaveforms(number, 0.0, volts),
            pulse_edge=["falling"],
        )


def write_readout_rising(path: Path, events: list[int]) -> None:
    """A readout file of the electrode "a" whose pulse goes rising: the baseline
    is -10 mV and steps to 0 V at bin 50, though pulse_edge says falling."""
    for number in events:
        volts = np.full((1, BINS), -0.010)
        volts[0, 50:] = 0.0
        append_waveforms(
            path,
            ["a"],
            DT_S,
            10 * DT_S,
            EventWaveforms(number, 0.0, volts),
            pulse_edge=["falling"],
        )


# Deliberate change: removing the slope != pulse_edge check in
# stages/trigger.py fails this test.
def test_a_slope_against_the_pulse_edge_is_used_as_written_and_told(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    kwargs = make_kwargs(tmp_path)
    kwargs["slope"] = "rising"
    kwargs["level_V"] = -0.005
    write_readout_rising(tmp_path / "readout" / "readout.h5", [2, 4])
    digitized(kwargs)

    assert triggered(kwargs) == {"events": 2}
    assert read_triggered(tmp_path / "trigger" / "trigger.h5").event.tolist() == [2, 4]
    trigger_path = tmp_path / "trigger" / "trigger.h5"
    lines = capsys.readouterr().out.splitlines()
    notice = (
        f"{trigger_path}: trigger.slope rising is against the pulses of CH1, "
        "which go falling (pulse_edge)"
    )
    assert lines.count(notice) == 1


@pytest.mark.parametrize("slope", ["falling", None])
def test_no_notice_when_the_slope_agrees_with_the_pulse_edge(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], slope: str | None
) -> None:
    kwargs = make_kwargs(tmp_path)
    kwargs["slope"] = slope
    kwargs["level_V"] = -0.002
    # a falling pulse for a falling pulse_edge agrees with the pulses
    _digitize(tmp_path, kwargs, {3: PULSE_V}, None)

    triggered(kwargs)

    assert "against the pulses" not in capsys.readouterr().out


# Deliberate change: the conditions list read for the printed lines although
# the all trigger has no condition; the all mode evaluated as edge.
def test_the_all_mode_records_every_event_of_an_ideal_digitizer(tmp_path: Path) -> None:
    kwargs = make_kwargs(tmp_path)
    kwargs["device"] = "ideal"
    kwargs["_files"]["digitizer"] = json.loads(
        Path("src/raser/components/digitizer/ideal.json").read_text(encoding="utf-8")
    )
    kwargs["sampling_rate_GSps"] = None
    kwargs["full_scale_V"] = None
    kwargs["offset_V"] = None
    kwargs["mode"] = "all"
    kwargs["source"] = None
    kwargs["slope"] = None
    kwargs["level_V"] = None
    _digitize(tmp_path, kwargs, {3: PULSE_V, 5: FLAT_V}, None)

    assert triggered(kwargs) == {"events": 2}

    record = read_triggered(tmp_path / "trigger" / "trigger.h5")
    assert record.event.tolist() == [3, 5]
    assert np.isnan(record.trigger_time).all()
    with h5py.File(tmp_path / "trigger" / "trigger.h5", "r") as file:
        assert file.attrs["mode"] == "all"
    assert not (tmp_path / "trigger" / "plots").exists()


# Deliberate change: the level of each job set on its own, so the jobs of one
# scan point trigger at different levels.
def test_a_scan_point_triggers_every_job_with_one_level(tmp_path: Path) -> None:
    jobs = []
    for index in range(2):
        root = tmp_path / f"job{index}"
        root.mkdir()
        kwargs = make_kwargs(root)
        kwargs["slope"] = "falling"
        kwargs["level_V"] = None
        write_noisy_readout(
            root / "readout" / "readout.h5",
            list(range(1 + index * 10, 11 + index * 10)),
            5.0e-9,
        )
        digitized(kwargs)
        jobs.append(kwargs)

    resolved = triggered_point(jobs)

    levels = []
    for index in range(2):
        path = tmp_path / f"job{index}" / "trigger" / "trigger.h5"
        with h5py.File(path, "r") as file:
            levels.append(float(file.attrs["level_V"]))
        assert read_triggered(path).event.size == 10
    assert resolved[1]["level_V"] == levels[0] == levels[1]
    assert resolved[1]["level_from"] == "waveforms"


# Deliberate change: a missing trigger.mode answered with a default condition.
def test_a_trigger_section_without_a_mode_is_refused(tmp_path: Path) -> None:
    kwargs = make_kwargs(tmp_path)
    _digitize(tmp_path, kwargs, {1: PULSE_V}, None)
    kwargs["mode"] = None

    with pytest.raises(ValueError, match="no trigger.mode"):
        triggered(kwargs)
    assert not (tmp_path / "trigger" / "trigger.h5").exists()


# Deliberate change: the check of the position dropped.
def test_a_position_without_digitized_waveforms_returns_no_events_and_writes_nothing(
    tmp_path: Path,
) -> None:
    kwargs = make_kwargs(tmp_path, "digitizer.B", "trigger.B")

    assert triggered(kwargs, "B") == {"events": 0}
    assert list((tmp_path / "trigger.B").iterdir()) == []


# Deliberate change: the slice of the position reading digitizer.h5 or writing trigger.h5.
def test_a_position_reads_and_writes_the_files_named_with_it(tmp_path: Path) -> None:
    kwargs = make_kwargs(tmp_path, "readout.A", "digitizer.A", "trigger.A")
    _digitize(tmp_path, kwargs, {1: PULSE_V, 2: FLAT_V}, "A")

    assert triggered(kwargs, "A") == {"events": 1}

    assert read_triggered(tmp_path / "trigger.A" / "trigger.A.h5").event.tolist() == [1]


def _two_positions(
    tmp_path: Path, a: dict[int, float], b: dict[int, float] | None
) -> dict:
    kwargs = make_kwargs(
        tmp_path,
        "readout.A",
        "readout.B",
        "digitizer.A",
        "digitizer.B",
        "trigger.A",
        "trigger.B",
    )
    kwargs["_files"]["trigger"] = json.loads(
        Path("src/raser/components/trigger/coincidence.json").read_text(
            encoding="utf-8"
        )
    )
    _digitize(tmp_path, kwargs, a, "A")
    if b is not None:
        _digitize(tmp_path, kwargs, b, "B")
    return kwargs


# Deliberate changes: "all" evaluated as "any", only one position read, the
# trigger file written for one position only.
def test_only_the_events_over_the_level_in_both_positions_are_recorded(
    tmp_path: Path,
) -> None:
    kwargs = _two_positions(
        tmp_path,
        {1: PULSE_V, 2: PULSE_V, 3: FLAT_V},
        {1: PULSE_V, 2: FLAT_V, 3: PULSE_V},
    )

    assert coincident(kwargs, ["A", "B"]) == {"events": 1}

    for position in ("A", "B"):
        record = read_triggered(
            tmp_path / f"trigger.{position}" / f"trigger.{position}.h5"
        )
        assert record.event.tolist() == [1]
        assert record.events_seen == 3
    assert (tmp_path / "trigger" / "plots" / "trigger_amplitude.png").exists()


# Deliberate change: the slot of a position without a file counted as hit, or
# the missing file opened.
def test_a_position_without_a_file_is_hit_in_no_event(tmp_path: Path) -> None:
    kwargs = _two_positions(tmp_path, {1: PULSE_V, 2: PULSE_V}, None)

    assert coincident(kwargs, ["A", "B"]) == {"events": 0}

    assert read_triggered(tmp_path / "trigger.A" / "trigger.A.h5").events_seen == 2

    # the same events with any of the slots enough
    kwargs["_files"]["trigger"]["require"] = "any"

    assert coincident(kwargs, ["A", "B"]) == {"events": 2}


# Deliberate change: the component of trigger.device read with .get() and a default.
def test_a_missing_trigger_key_is_named_in_the_error(tmp_path: Path) -> None:
    kwargs = _two_positions(tmp_path, {1: PULSE_V}, {1: PULSE_V})
    del kwargs["_files"]["trigger"]

    with pytest.raises(ValueError, match="trigger"):
        coincident(kwargs, ["A", "B"])


# Deliberate changes: the print removed, or the condition left out of it.
def test_pulses_the_trigger_condition_never_meets_are_told_with_the_condition(
    tmp_path: Path, capsys
) -> None:
    kwargs = make_kwargs(tmp_path)
    _digitize(tmp_path, kwargs, {1: 0.010, 2: 0.010}, None)

    assert triggered(kwargs) == {"events": 0}

    assert (
        f"{tmp_path / 'digitizer' / 'digitizer.h5'}: the trigger recorded 0 of 2 "
        "events: edge CH1 falling at -0.002 V"
    ) in capsys.readouterr().out


# Deliberate change: the path of the first position listed, which has no file.
def test_a_coincidence_that_records_nothing_names_the_first_position_with_a_file(
    tmp_path: Path, capsys
) -> None:
    kwargs = _two_positions(tmp_path, {1: FLAT_V, 2: FLAT_V}, None)

    assert coincident(kwargs, ["B", "A"]) == {"events": 0}

    assert (
        f"{tmp_path / 'digitizer.A' / 'digitizer.A.h5'}: the trigger recorded 0 of 2 "
        "events: the coincidence of trigger.device"
    ) in capsys.readouterr().out


# Deliberate change: triggered_point(..., position=None) skips missing
# digitizer files instead of raising before writing any job.
def test_triggered_point_refuses_missing_digitizer_when_position_is_none(
    tmp_path: Path,
) -> None:
    present = tmp_path / "job_present"
    absent = tmp_path / "job_absent"
    present.mkdir()
    absent.mkdir()
    kw_present = make_kwargs(present)
    kw_absent = make_kwargs(absent)
    _digitize(present, kw_present, {1: PULSE_V}, None)

    with pytest.raises(FileNotFoundError, match="digitizer.h5"):
        triggered_point([kw_present, kw_absent])
    assert not (present / "trigger" / "trigger.h5").exists()
