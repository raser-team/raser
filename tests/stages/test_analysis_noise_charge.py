"""Noise charge and strip capacitances from the readout files of a point."""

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


def _readout(job, name, charges, noise=True, circuit=None):
    """The readout file of the slice `name`: no event, the ENC `charges`."""
    folder, nodes = job
    path = folder / "nodes" / "readout" / nodes[name] / f"{name}.h5"
    path.parent.mkdir(parents=True)
    create_waveforms(path, list(charges), 1.0e-11, 0.0, circuit_values=circuit)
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


def _strip_row():
    return {
        "junction_capacitance": {"farad": {"s2": 5e-13, "s1": 6e-13}},
        "between_electrodes": {"farad": [1.25e-13, 3.125e-14]},
        "coupling_capacitance": {"farad": 5e-12},
    }


def test_strip_capacitances_come_from_the_circuit_even_without_noise(tmp_path) -> None:
    jobs = [_job(tmp_path, name, ["readout"]) for name in "abc"]
    for job, circuit in zip(jobs, [None, _strip_row(), _strip_row()]):
        _readout(job, "readout", {"s1": 0.0, "s2": 0.0}, noise=False, circuit=circuit)

    for order in (jobs, jobs[::-1]):
        result: dict = {}
        write_enc(result, order)
        assert result == {
            "strip_capacitance_pF": {
                "total": {"s1": 0.6, "s2": 0.5},
                "nearest_neighbour": 0.125,
                "ac_coupling": 5.0,
            }
        }


def test_a_direct_connection_and_no_neighbour_give_null_values(tmp_path) -> None:
    job = _job(tmp_path, "a", ["readout"])
    circuit = _strip_row()
    circuit["between_electrodes"] = {"farad": []}
    circuit["coupling_capacitance"] = None
    _readout(job, "readout", {"s1": 640.0, "s2": 710.0}, circuit=circuit)
    result: dict = {}

    write_enc(result, [job])

    assert result["equivalent_noise_charge"] == {"s1": 640.0, "s2": 710.0}
    assert result["strip_capacitance_pF"] == {
        "total": {"s2": 0.5, "s1": 0.6},
        "nearest_neighbour": None,
        "ac_coupling": None,
    }


@pytest.mark.parametrize(
    "circuit",
    [
        {"junction_capacitance": {"farad": {"top": 5e-13}}, "between_electrodes": None},
        {"rc_node_capacitance": {"farad": 5e-13}, "coupling_per_area_f_m2": 1.2e-5},
    ],
)
def test_a_pad_or_a_resistive_layer_has_no_strip_row(tmp_path, circuit) -> None:
    job = _job(tmp_path, "a", ["readout"])
    _readout(job, "readout", {"top": 0.0}, noise=False, circuit=circuit)
    result: dict = {}

    write_enc(result, [job])

    assert result == {}


def test_inconsistent_strip_capacitances_at_one_point_are_an_error(tmp_path) -> None:
    jobs = [_job(tmp_path, name, ["readout"]) for name in "ab"]
    for job, value in zip(jobs, [5e-12, 6e-12]):
        circuit = _strip_row()
        circuit["coupling_capacitance"] = {"farad": value}
        _readout(job, "readout", {"s1": 640.0, "s2": 710.0}, circuit=circuit)

    for order in (jobs, jobs[::-1]):
        with pytest.raises(ValueError, match="strip capacitances") as error:
            write_enc({}, order)
        assert "readout.h5" in str(error.value)
