"""The equivalent noise charge of a point, from the readout files of its jobs."""

import hashlib
import json
import math

import h5py
import pytest

from raser.core.deposit.deposits import Deposits
from raser.core.deposit.deposits import EventDeposits
from raser.core.deposit.deposits import write_deposits
from raser.core.readout.waveforms import _write_enc_to_file
from raser.core.readout.waveforms import create_waveforms
from raser.stages.analysis import write_enc


def _job(folder, name, slices, events=1):
    """A job of `events` recorded events with a node for each of `slices`,
    and the file of its deposits."""
    nodes = {
        piece: hashlib.sha1(f"{name}/{piece}".encode()).hexdigest()[:12]
        for piece in ("deposit", *slices)
    }
    path = folder / "nodes" / "deposit" / nodes["deposit"] / "deposit.h5"
    path.parent.mkdir(parents=True)
    hits = [
        EventDeposits(number, ["a"], [0.0], [0.0], [1.0], [0.0], [0.1], [1000.0])
        for number in range(events)
    ]
    write_deposits(str(path), Deposits(events, {}, "any", None, hits))
    return folder, nodes


def _readout(job, name, charges, noise=True):
    """The readout file of the slice `name`: no event, the ENC `charges`."""
    folder, nodes = job
    path = folder / "nodes" / "readout" / nodes[name] / f"{name}.h5"
    path.parent.mkdir(parents=True)
    create_waveforms(path, list(charges), 1.0e-11, 0.0)
    if noise:
        with h5py.File(path, "a") as file:
            _write_enc_to_file(file, [(math.nan, -1)], list(charges.values()))


# Deliberate changes, each red: the largest of the jobs; the last job; a NaN of
# one job taken over the value of the other; NaN written as it is.
def test_each_electrode_has_the_smallest_value_of_the_jobs(tmp_path) -> None:
    jobs = [_job(tmp_path, name, ["readout"]) for name in "abc"]
    _readout(jobs[0], "readout", {"s1": 640.0, "s2": math.nan, "off": math.nan})
    # the record of this job is long enough for the peak
    _readout(jobs[1], "readout", {"s1": 610.0, "s2": 700.0, "off": math.nan})
    _readout(jobs[2], "readout", {"s1": 655.0, "s2": 705.0, "off": math.nan})
    result: dict = {}

    write_enc(result, jobs)

    assert result == {
        "equivalent_noise_charge": {"s1": 610.0, "s2": 700.0, "off": None}
    }
    assert json.loads(json.dumps(result, allow_nan=False)) == result


def test_each_position_has_the_value_of_its_own_front_end(tmp_path) -> None:
    job = _job(tmp_path, "a", ["readout.dut", "readout.ref"])
    _readout(job, "readout.dut", {"top": 900.0})
    _readout(job, "readout.ref", {"top": 1500.0})
    found = {}
    for position in ("dut", "ref"):
        result: dict = {}
        write_enc(result, [job], position)
        found[position] = result["equivalent_noise_charge"]

    assert found == {"dut": {"top": 900.0}, "ref": {"top": 1500.0}}


def test_a_point_without_noise_or_without_a_readout_has_no_value(tmp_path) -> None:
    quiet = _job(tmp_path, "a", ["readout"])
    _readout(quiet, "readout", {"top": 0.0}, noise=False)
    ended = _job(tmp_path, "b", [], events=0)
    result: dict = {}

    write_enc(result, [quiet, ended])

    assert result == {}


def test_a_recorded_job_that_lost_its_readout_file_is_an_error(tmp_path) -> None:
    job = _job(tmp_path, "a", ["readout"])

    with pytest.raises(
        FileNotFoundError, match="recorded 1 events but left no readout file"
    ):
        write_enc({}, [job])
