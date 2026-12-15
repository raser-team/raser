import hashlib

import h5py
import numpy as np
import pytest

from raser.core.analysis.collection import efficiency_spread
from raser.core.analysis.collection import event_collection
from raser.stages.analysis import _current_tables
from raser.stages.analysis import point_tables
from raser.core.reconstruction.event_table import EventTable
from raser.core.reconstruction.event_table import write_event_table
from raser.core.current.currents import EventCurrents
from raser.core.current.currents import append_currents
from raser.core.deposit.deposits import Deposits
from raser.core.deposit.deposits import EventDeposits
from raser.core.deposit.deposits import write_deposits

E = 1.602176634e-19


def _nodes(folder, index):
    """The node of each slice of job `index` of the experiment folder
    `folder`: twelve hex digits, a different one for each file."""
    return {
        name: hashlib.sha1(f"{folder}/{index}/{name}".encode()).hexdigest()[:12]
        for name in ("deposit", "current", "readout", "reconstruction")
    }


def _of(folder, index):
    """Job `index` of the experiment folder `folder`, as lifecycle hands it
    out: the experiment folder and the node of each of its slices."""
    return (folder, _nodes(folder, index))


def _slice(folder, index, name):
    """The file of the slice `name` of job `index` of the experiment folder
    `folder`: in the node of the slice."""
    path = folder / "nodes" / name / _nodes(folder, index)[name] / f"{name}.h5"
    path.parent.mkdir(parents=True, exist_ok=True)
    return path


def _job(folder, index, efficiencies):
    """A job whose events have 1000 pairs each and these efficiencies, and
    a reconstruction table of the same events."""
    folder.mkdir(parents=True, exist_ok=True)
    for number, efficiency in enumerate(efficiencies):
        charge = np.array([-1000 * E * efficiency])
        append_currents(
            _slice(folder, index, "current"),
            ["top"],
            1.0e-11,
            EventCurrents(number, 0.0, np.zeros((1, 2)), charge, 1000.0, sensitive_pairs=1000.0),
        )
    table = EventTable(["top"], 3.0e-3, 5.0e-3, (0.5,), ["falling"], {"event": np.arange(len(efficiencies))})
    write_event_table(_slice(folder, index, "reconstruction"), table)


def _drifted_job(folder, index, pairs, drifted, efficiency):
    """A job of one event that gave `pairs` pairs, of which `drifted` entered
    the drift, and whose charge is `efficiency` times the charge of those
    `drifted` pairs."""
    folder.mkdir(parents=True, exist_ok=True)
    charge = np.array([-drifted * E * efficiency])
    append_currents(
        _slice(folder, index, "current"),
        ["top"],
        1.0e-11,
        EventCurrents(
            0, 0.0, np.zeros((1, 2)), charge, pairs, sensitive_pairs=drifted
        ),
    )
    table = EventTable(["top"], 3.0e-3, 5.0e-3, (0.5,), ["falling"], {"event": np.arange(1)})
    write_event_table(_slice(folder, index, "reconstruction"), table)


def point_efficiency(jobs):
    return efficiency_spread(event_collection(_current_tables(point_tables(jobs)))[0])


def _empty_job(folder, index, events):
    folder.mkdir(parents=True, exist_ok=True)
    write_deposits(str(_slice(folder, index, "deposit")), Deposits(50, {}, "any", None, events))


def test_point_takes_the_events_of_all_its_jobs(tmp_path) -> None:
    first, second = tmp_path / "seed_1", tmp_path / "seed_2"
    _job(first, 0, [0.8, 1.0])
    _job(first, 1, [0.9])
    _job(second, 0, [0.9, 0.9])
    _job(second, 3, [5.0])  # not among the finished jobs
    _empty_job(second, 1, [])

    result = point_efficiency([_of(first, 0), _of(first, 1), _of(second, 0), _of(second, 1)])

    values = [0.8, 1.0, 0.9, 0.9, 0.9]
    assert result["events"] == 5
    assert result["mean"] == pytest.approx(0.9)
    assert result["spread"] == pytest.approx(np.std(values, ddof=1))
    assert result["mean_error"] == pytest.approx(np.std(values, ddof=1) / np.sqrt(5))


def test_job_with_events_but_no_reconstruction_file_is_an_error(tmp_path) -> None:
    folder = tmp_path / "seed_1"
    _job(folder, 0, [0.8, 1.0])
    event = EventDeposits(4, ["Device"], [0.0], [0.0], [1.0], [0.0], [0.1], [1000.0])
    _empty_job(folder, 1, [event])

    with pytest.raises(FileNotFoundError, match="the job recorded 1 events but left no reconstruction file"):
        point_efficiency([_of(folder, 0), _of(folder, 1)])


def test_efficiency_divides_by_the_pairs_that_entered_the_drift(tmp_path) -> None:
    folder = tmp_path / "seed_1"
    # 1000 pairs of the event, 250 of them born where the drift moves them,
    # and a charge worth 0.8 of those 250
    _drifted_job(folder, 0, pairs=1000.0, drifted=250.0, efficiency=0.8)

    assert event_collection(_current_tables(point_tables([_of(folder, 0)])))[0] == pytest.approx([0.8])


def test_currents_row_of_nan_in_the_pairs_that_entered_the_drift_is_an_error(tmp_path) -> None:
    folder = tmp_path / "seed_1"
    _drifted_job(folder, 0, pairs=1000.0, drifted=250.0, efficiency=0.8)
    path = _slice(folder, 0, "current")
    append_currents(
        path,
        ["top"],
        1.0e-11,
        EventCurrents(1, 0.0, np.zeros((1, 2)), np.array([-500 * E * 0.9]), 1000.0, sensitive_pairs=500.0),
    )
    # the column is there, and a row of it is NaN, as a file of another writer leaves it
    with h5py.File(path, "r+") as file:
        file["sensitive_pairs"][1] = np.nan
    table = EventTable(["top"], 3.0e-3, 5.0e-3, (0.5,), ["falling"], {"event": np.arange(2)})
    write_event_table(_slice(folder, 0, "reconstruction"), table)

    with pytest.raises(ValueError, match="event 1: sensitive_pairs is None"):
        event_collection(_current_tables(point_tables([_of(folder, 0)])))
