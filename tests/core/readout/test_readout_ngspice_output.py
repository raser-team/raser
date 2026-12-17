"""What solve makes of the file ngspice wrote: ngspice itself is left out, and
the file is what a test says it wrote."""

import subprocess
from pathlib import Path

import numpy as np
import pytest

from raser.core.field.device_circuit import planar_circuit
from raser.core.field.device_circuit import side_by_side
from raser.core.readout import spice
from raser.core.readout.circuit import named_chain

DT_S = 1e-9
BINS = 4
LOAD = {
    "ports": {"in": "a"},
    "elements": {"R1": {"between": ["a", "0"], "ohm": 50.0}},
}


def _complete():
    """The file of a run of 4 bins of 1 ns that went to its end, 5 ns: the
    time before each of two vectors, which rise by 1 mV and by 2 mV per ns.
    One time is written twice, as times closer than the digits of the file."""
    times_s = np.array([0.0, 1.0, 2.0, 2.0, 3.0, 4.0, 5.0]) * 1e-9
    return np.column_stack([times_s, 1e6 * times_s, times_s, 2e6 * times_s])


def _solve(monkeypatch, written):
    """solve of two electrodes on 4 bins of 1 ns, with `written` as the file
    of ngspice."""

    def run(command, **_):
        np.savetxt(Path(command[-1]).with_name("out.raw"), written)
        return subprocess.CompletedProcess(command, 0)

    monkeypatch.setattr(spice, "_ngspice", lambda: "ngspice")
    monkeypatch.setattr(spice.subprocess, "run", run)
    circuit = side_by_side(
        [planar_circuit("left", 1e-12), planar_circuit("right", 1e-12)]
    )
    return spice.solve(
        named_chain("SantaCruz+Termination50"),
        ["left", "right"],
        DT_S,
        np.zeros((2, BINS)),
        circuit,
    )


def test_a_transient_that_went_to_its_end_is_read_at_the_centres_of_the_bins(
    monkeypatch,
):
    # the run starts one bin before the first bin: the centres are at 1.5 ns to 4.5 ns
    voltage = _solve(monkeypatch, _complete())

    assert voltage[0] == pytest.approx(
        [1.5e-3, 2.5e-3, 3.5e-3, 4.5e-3], rel=1e-12, abs=0
    )
    assert voltage[1] == pytest.approx([3e-3, 5e-3, 7e-3, 9e-3], rel=1e-12, abs=0)


def _stopped_early(written):
    return written[:-1]  # at 4 ns, before the centre of the last bin


def _not_a_number(written):
    written[4, 3] = np.nan
    return written


def _time_going_back(written):
    return written[[0, 1, 4, 2, 3, 5, 6]]


def _vectors_at_other_times(written):
    written[4, 2] += 0.5e-9
    return written


def _one_time_for_both_vectors(written):
    return written[:, [0, 1, 3]]  # the table of wr_singlescale


@pytest.mark.parametrize(
    ("spoil", "said"),
    [
        (_stopped_early, "to 4e-09 s: the bins are from 1.5e-09 s to 4.5e-09 s"),
        (_not_a_number, "not finite"),
        (_time_going_back, "go back"),
        (_vectors_at_other_times, "differ"),
        (_one_time_for_both_vectors, "3 columns"),
    ],
)
def test_a_transient_that_cannot_be_read_on_the_bins_is_refused(
    monkeypatch, spoil, said
):
    with pytest.raises(RuntimeError, match=said):
        _solve(monkeypatch, spoil(_complete()))


def test_currents_without_a_time_bin_are_refused_before_ngspice_is_run(monkeypatch):
    def run(command, **_):
        raise AssertionError("ngspice was run")

    monkeypatch.setattr(spice.subprocess, "run", run)
    circuit = planar_circuit("top", 1e-12)

    for solved in (
        lambda: spice.solve(
            {"stages": {}, "load": LOAD}, ["top"], DT_S, np.zeros((1, 0)), circuit
        ),
        lambda: spice.short_circuit_currents(["top"], DT_S, np.zeros((1, 0)), circuit),
    ):
        with pytest.raises(ValueError, match="no time bin"):
            solved()
