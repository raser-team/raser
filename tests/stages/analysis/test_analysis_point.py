import errno
import hashlib
import json
import os

import h5py
import numpy as np
import pytest

from raser.lifecycle import nodes
from raser.lifecycle import workflow
from raser.stages import analysis as ana
from raser.stages.analysis.point import write_point
from raser.core.readout.waveforms import read_waveforms
from raser.stages.reconstruction import tabulate
from raser.core.current.currents import EventCurrents
from raser.core.current.currents import append_currents
from raser.core.reconstruction.event_table import empty_signal_event_table
from raser.core.reconstruction.event_table import write_event_table
from raser.core.readout.waveforms import EventWaveforms
from raser.core.readout.waveforms import append_waveforms
from raser.core.deposit.deposits import Deposits
from raser.core.deposit.deposits import EventDeposits
from raser.core.deposit.deposits import write_deposits

E = 1.602176634e-19
_PAD_DEVICE = {
    "det_name": "TestPad",
    "det_model": "ilgad_planar",
    "material": "Silicon",
    "electrodes": "pad",
    "l_x": 1000.0,
    "l_y": 1000.0,
    "l_z": 50.0,
    "bias": {"voltage": -100.0},
    "default_dimension": 1,
    "read_out_contact": [{"name": "top"}],
}
# a negative triangle [V]: 2 mV per bin up to 10 mV in bin 6, then down again;
# its half height is 4 ns after its start
TRIANGLE = 1.0e-3 * np.array([0.0, 0, -2, -4, -6, -8, -10, -8, -6, -4, -2, 0, 0])
DT = 1.0e-9
BEFORE = 200  # bins before the triangle


def _generation(root, view=False):
    """The generation of the views of a run of the experiment `root`, made
    the first time; with `view`, its folder."""
    pointer = root / "points" / ".seed_1"
    if not pointer.is_symlink():
        with workflow.views_lock(root):
            workflow._new_generation(root, "seed_1")
    return root / "points" / os.readlink(pointer) if view else os.readlink(pointer)


def _nodes(folder, index):
    """The node of each slice of job `index` of the experiment folder
    `folder`: twelve hex digits, a different one for each file. `index`
    is the number of the job, or a name that tells apart the jobs of
    several runs and points of one experiment, whose nodes are all in its
    nodes/ as those of a run are."""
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


def _job(folder, index, scale, count, seed, amplitude_threshold=5, jitter=3.0e-11, spread=1.0e-9, fractions=(0.2, 0.5, 0.8), sensitive=1000.0):
    """A job `index` of `count` events of the experiment folder `folder`, its slices in the nodes there. Each
    event has 1000 pairs, `sensitive` of them in the drift, collects 90 % of
    those and gives the triangle times
    `scale`; the pulse starts within 30 ps of the deposit, and the deposits
    are spread over 1 ns. Its reconstruction has the thresholds 3 mV and
    `amplitude_threshold` mV, on the falling edge, and the constant
    fractions `fractions`."""
    folder.mkdir(parents=True, exist_ok=True)
    rng = np.random.default_rng(seed)
    truths = rng.normal(0.0, spread, count)
    starts = truths + rng.normal(0.0, jitter, count)
    deposits = []
    for number in range(count):
        deposits.append(
            EventDeposits(number, ["Device"], [0.0], [0.0], [1.0], [truths[number]], [0.1], [1000.0])
        )
        append_currents(
            _slice(folder, index, "current"),
            ["top"],
            1.0e-11,
            EventCurrents(
                number,
                0.0,
                np.zeros((1, 2)),
                np.array([-0.9 * E * (sensitive or 0.0)]),
                1000.0,
                sensitive_pairs=sensitive,
            ),
        )
        samples = np.concatenate([np.zeros(BEFORE), scale * TRIANGLE])
        append_waveforms(
            _slice(folder, index, "readout"),
            ["top"],
            DT,
            BEFORE * DT,
            EventWaveforms(number, starts[number] - BEFORE * DT, np.array([samples])),
            pulse_edge=["falling"],
        )
    deposit_path = _slice(folder, index, "deposit")
    write_deposits(str(deposit_path), Deposits(50, {}, "any", None, deposits))
    job_nodes = _nodes(folder, index)
    (deposit_path.parent / "node.json").write_text(
        json.dumps({"inputs": {"components": {"device": _PAD_DEVICE}}})
    )
    (_slice(folder, index, "current").parent / "node.json").write_text(
        json.dumps({"inputs": {"upstream": {"deposit": job_nodes["deposit"], "field": "0" * 12}}})
    )
    if count:
        tabulate(
            read_waveforms(_slice(folder, index, "readout")), _slice(folder, index, "readout"), _slice(folder, index, "reconstruction"), 3, amplitude_threshold, fractions, "falling"
        )


@pytest.mark.root
def test_point_takes_its_events_from_the_reconstruction_tables(tmp_path) -> None:
    seed = tmp_path / "seed_1"
    _job(seed, 0, 1.0, 300, seed=4)  # 10 mV
    _job(seed, 1, 0.4, 300, seed=5)  # 4 mV, below the amplitude threshold
    # the waveforms are not read again: only the tables hold the times
    for index in (0, 1):
        _slice(seed, index, "readout").unlink()

    error = write_point([_of(seed, 0), _of(seed, 1)], tmp_path / "out")

    assert error is None
    result = json.loads((tmp_path / "out" / "result.json").read_text())
    assert result["reconstruction"] == {"threshold": 3.0, "amplitude_threshold": 5.0, "fractions": [0.2, 0.5, 0.8], "edge": ["falling"]}
    assert set(result["timing"]["times"]) == {"ToA", "CoG", "CFD20", "CFD50", "CFD80"}
    assert result["collection"]["events"] == 600
    assert result["collection"]["mean"] == pytest.approx(0.9)
    timing = result["timing"]
    assert (timing["events"], timing["selected"], timing["polarity"]) == (600, 300, -1.0)
    half = timing["times"]["CFD50"]
    assert half["mean"] == pytest.approx(4.0e-9, abs=5 * half["mean_error"])
    assert half["sigma"] == pytest.approx(3.0e-11, abs=5 * half["sigma_error"])
    assert half["sigma_error"] < 5.0e-12
    # one row per selected event: those of the first job
    with h5py.File(tmp_path / "out" / "events.h5", "r") as file:
        assert list(file["job"][:]) == [0] * 300
        assert list(file["event"][:]) == list(range(300))
        assert file["amplitude"][:] == pytest.approx(np.full(300, 10.0e-3))


@pytest.mark.root
def test_events_without_a_pair_in_the_drift_are_left_out_and_counted(tmp_path) -> None:
    seed = tmp_path / "seed_1"
    _job(seed, 0, 1.0, 300, seed=4)
    # four events whose pairs all lie where the device conducts enter no
    # drift and have no collection efficiency
    _job(seed, 1, 1.0, 4, seed=5, sensitive=0.0)

    error = write_point([_of(seed, 0), _of(seed, 1)], tmp_path / "out")

    assert error is None
    result = json.loads((tmp_path / "out" / "result.json").read_text())
    assert result["collection"]["events"] == 300
    assert result["collection"]["left_out"] == 4
    assert result["collection"]["mean"] == pytest.approx(0.9)


@pytest.mark.parametrize("sensitive", [None, -1.0])
def test_currents_without_the_pairs_that_entered_the_drift_are_an_error(tmp_path, sensitive) -> None:
    seed = tmp_path / "seed_1"
    _job(seed, 0, 1.0, 30, seed=4, sensitive=sensitive)

    with pytest.raises(ValueError, match=f"event 0: sensitive_pairs is {sensitive}"):
        write_point([_of(seed, 0)], tmp_path / "out")


@pytest.mark.root
def test_point_where_no_event_drifts_keeps_the_timing_of_its_recorded_events(tmp_path) -> None:
    seed = tmp_path / "seed_1"
    _job(seed, 0, 1.0, 30, seed=4, sensitive=0.0)

    write_point([_of(seed, 0)], tmp_path / "out")

    result = json.loads((tmp_path / "out" / "result.json").read_text())
    assert (result["collection"]["events"], result["collection"]["left_out"]) == (0, 30)
    assert (result["timing"]["events"], result["timing"]["selected"]) == (30, 30)
    assert result["energy_resolution"]["amplitude"]["events"] == 30
    with h5py.File(tmp_path / "out" / "events.h5", "r") as file:
        assert file["amplitude"][:] == pytest.approx(np.full(30, 10.0e-3))
    assert result["energy_resolution"]["charge"] == {"events": 30, "error": "30 values, all of them 0"}


def test_point_whose_tables_hold_no_row_writes_no_timing(tmp_path) -> None:
    seed = tmp_path / "seed_1"
    _job(seed, 0, 1.0, 30, seed=4, sensitive=0.0)
    # the trigger recorded none of the events: the table of the job has no row
    write_event_table(
        _slice(seed, 0, "reconstruction"),
        empty_signal_event_table(
            threshold=3.0e-3, amplitude_threshold=5.0e-3, fractions=(0.2, 0.5, 0.8), electrodes=["top"], edges=["falling"]
        ),
    )

    error = write_point([_of(seed, 0)], tmp_path / "out")

    assert "no time resolution: the jobs recorded no event" in error
    result = json.loads((tmp_path / "out" / "result.json").read_text())
    assert result["timing"] == {"events": 0, "selected": 0, "error": "the jobs recorded no event"}
    assert (result["collection"]["events"], result["collection"]["left_out"]) == (0, 30)
    assert "amplitude" not in result["energy_resolution"]
    assert not (tmp_path / "out" / "events.h5").exists()
    assert not (tmp_path / "out" / "plots" / "amplitude.png").exists()


@pytest.mark.root
def test_analysis_node_of_an_earlier_form_is_analysed_anew(tmp_path, monkeypatch, capsys) -> None:
    root = tmp_path / "work" / "device" / "signal"
    _job(root / "seed_1", 0, 1.0, 30, seed=4)
    _job(root / "seed_1", 1, 1.0, 4, seed=5, sensitive=0.0)
    jobs = [_of(root / "seed_1", 0), _of(root / "seed_1", 1)]
    monkeypatch.setattr(ana, "batches", lambda jobs: "seed 1: 2 jobs")
    monkeypatch.setattr(ana, "jobs_of_points", lambda folder, generation: [("default", {}, jobs, [])])
    monkeypatch.setattr(ana, "complete_points", lambda folder, generation: ["default"])
    # the node an analysis of form 2 left, over every pair of the events
    with monkeypatch.context() as earlier:
        earlier.setattr(ana, "RESULT_FORM", 2)
        ana.collect(root, _generation(root))
    view = _generation(root, view=True) / "default" / "analysis"
    old = view.resolve()
    stale = json.loads((old / "result.json").read_text())
    stale["collection"] = {"left_out": 0, "events": 34, "mean": 0.79, "mean_error": 0.05, "spread": 0.3}
    (old / "result.json").write_text(json.dumps(stale))
    capsys.readouterr()

    ana.collect(root, _generation(root))

    assert view.resolve() != old
    collection = json.loads((view.resolve() / "result.json").read_text())["collection"]
    assert (collection["events"], collection["left_out"]) == (30, 4)
    assert collection["mean"] == pytest.approx(0.9)
    assert "default: seed 1: 2 jobs: efficiency of 30 events, 4 left out" in capsys.readouterr().out


def test_point_with_too_few_selected_events_keeps_its_efficiency_and_tells_why(tmp_path) -> None:
    seed = tmp_path / "seed_1"
    _job(seed, 0, 1.0, 10, seed=4)
    _job(seed, 1, 0.4, 300, seed=5)

    error = write_point([_of(seed, 0), _of(seed, 1)], tmp_path / "out")

    assert error == "no time resolution: 10 values, fewer than 20"
    result = json.loads((tmp_path / "out" / "result.json").read_text())
    assert result["collection"]["events"] == 310
    assert result["timing"] == {"events": 310, "selected": 10, "polarity": -1.0, "error": "10 values, fewer than 20"}
    assert not (tmp_path / "out" / "time_difference.png").exists()


def test_point_without_selected_events_is_a_result_not_a_failure(tmp_path, monkeypatch, capsys) -> None:
    root = tmp_path / "work" / "device" / "signal"
    _job(root, "seed_1/0", 0.4, 100, seed=5)  # 4 mV, below the amplitude threshold
    monkeypatch.setattr(ana, "batches", lambda jobs: "seed 1: 1 jobs")
    monkeypatch.setattr(ana, "jobs_of_points", lambda folder, generation: [("default", {}, [_of(root, "seed_1/0")], [])])
    monkeypatch.setattr(ana, "complete_points", lambda folder, generation: ["default"])

    ana.collect(root, _generation(root))

    # the result is in the analysis node of the point, which its view links to
    timing = json.loads((_generation(root, view=True) / "default" / "analysis" / "result.json").read_text())["timing"]
    assert timing == {"events": 100, "selected": 0, "polarity": -1.0, "error": "0 values, fewer than 20"}
    assert (_generation(root, view=True) / "default" / "analysis").resolve().parent == (root / "nodes" / "analysis").resolve()
    assert "no time resolution: 0 values, fewer than 20" in capsys.readouterr().out


@pytest.mark.parametrize(("count", "why"), [(0, "the jobs recorded no event"), (1, "1 values, fewer than 20")])
def test_point_with_fewer_than_two_events_is_a_result_not_a_failure(tmp_path, monkeypatch, capsys, count, why) -> None:
    root = tmp_path / "work" / "device" / "timeres"
    _job(root, "seed_1/0", 1.0, count, seed=4)
    monkeypatch.setattr(ana, "batches", lambda jobs: "seed 1: 1 jobs")
    monkeypatch.setattr(ana, "jobs_of_points", lambda folder, generation: [("default", {}, [_of(root, "seed_1/0")], [])])
    monkeypatch.setattr(ana, "complete_points", lambda folder, generation: ["default"])

    ana.collect(root, _generation(root))

    result = json.loads((_generation(root, view=True) / "default" / "analysis" / "result.json").read_text())
    assert result["collection"] == {"events": count, "error": f"{count} events in the point, a mean and a spread need at least 2"}
    assert (result["timing"]["events"], result["timing"]["selected"], result["timing"]["error"]) == (count, count, why)
    printed = capsys.readouterr().out
    assert f"no efficiency: {count} events in the point" in printed and f"no time resolution: {why}" in printed


@pytest.mark.parametrize(
    ("others", "after"),
    [([], ""), ([(1, {})], "; 1 job measured something else and is not counted: other files or another field")],
)
def test_point_whose_jobs_are_done_but_none_measures_it_is_an_error(tmp_path, monkeypatch, others, after) -> None:
    root = tmp_path / "work" / "device" / "timeres"
    monkeypatch.setattr(ana, "batches", lambda jobs: "")
    # a point without jobs of its own: the jobs set apart have no settings of the point to differ from
    monkeypatch.setattr(ana, "jobs_of_points", lambda folder, generation: [("default", {}, [], others)])
    monkeypatch.setattr(ana, "complete_points", lambda folder, generation: ["default"])

    with pytest.raises(ValueError) as raised:
        ana.collect(root, _generation(root))

    assert str(raised.value) == f"{root}: default: its jobs are done, but no finished job in nodes/ measures it{after}"
    assert not (root / "nodes" / "analysis").exists()
    assert not (_generation(root, view=True) / "default" / "analysis").exists()


def _positioned_nodes(folder):
    """The node of each slice of a job with the positions `a` and `b`: twelve
    hex digits, a different one for each file."""
    return {
        name: hashlib.sha1(f"{folder}/{name}".encode()).hexdigest()[:12]
        for name in (
            "deposit",
            "current.a", "readout.a", "reconstruction.a",
            "current.b", "readout.b", "reconstruction.b",
        )
    }


def _positioned_slice(folder, nodes, name):
    """The file of the slice `name` of a job with positions, in the node of
    the slice: reconstruction.a is in nodes/reconstruction/<node>/."""
    path = folder / "nodes" / name.split(".")[0] / nodes[name] / f"{name}.h5"
    path.parent.mkdir(parents=True, exist_ok=True)
    return path


def _position(folder, nodes, position, scale, count, seed):
    """The currents, waveforms and reconstruction of `count` events at
    `position`, as in `_job`: 1000 pairs, 90 % collected, the triangle times
    `scale`, the pulse within 30 ps of a deposit spread over 1 ns."""
    rng = np.random.default_rng(seed)
    truths = rng.normal(0.0, 1.0e-9, count)
    starts = truths + rng.normal(0.0, 3.0e-11, count)
    for number in range(count):
        append_currents(
            _positioned_slice(folder, nodes, f"current.{position}"),
            ["top"],
            1.0e-11,
            EventCurrents(
                number,
                0.0,
                np.zeros((1, 2)),
                np.array([-900 * E]),
                1000.0,
                sensitive_pairs=1000.0,
            ),
        )
        samples = np.concatenate([np.zeros(BEFORE), scale * TRIANGLE])
        append_waveforms(
            _positioned_slice(folder, nodes, f"readout.{position}"),
            ["top"],
            DT,
            BEFORE * DT,
            EventWaveforms(number, starts[number] - BEFORE * DT, np.array([samples])),
            pulse_edge=["falling"],
        )
    (_positioned_slice(folder, nodes, f"current.{position}").parent / "node.json").write_text(
        json.dumps({"inputs": {"upstream": {"deposit": nodes["deposit"], f"field.{position}": "0" * 12}}})
    )
    tabulate(
        read_waveforms(_positioned_slice(folder, nodes, f"readout.{position}")),
        _positioned_slice(folder, nodes, f"readout.{position}"),
        _positioned_slice(folder, nodes, f"reconstruction.{position}"),
        3, 5, (0.2, 0.5, 0.8), "falling",
    )


def test_each_position_has_its_own_statistics(tmp_path) -> None:
    seed = tmp_path / "seed_1"
    seed.mkdir()
    nodes = _positioned_nodes(seed)
    deposit_path = _positioned_slice(seed, nodes, "deposit")
    write_deposits(
        str(deposit_path),
        Deposits(50, {}, "any", None, [
            EventDeposits(number, ["Device"], [0.0], [0.0], [1.0], [0.0], [0.1], [1000.0])
            for number in range(5)
        ]),
    )
    (deposit_path.parent / "node.json").write_text(
        json.dumps({"inputs": {"components": {"a": {"device": _PAD_DEVICE}, "b": {"device": _PAD_DEVICE}}}})
    )
    _position(seed, nodes, "a", 1.0, 3, seed=4)
    _position(seed, nodes, "b", 1.0, 5, seed=5)

    write_point([(seed, nodes)], tmp_path / "out")

    result = json.loads((tmp_path / "out" / "result.json").read_text())
    assert "timing" not in result
    positions = result["positions"]
    assert positions["a"]["timing"]["events"] == 3
    assert positions["b"]["timing"]["events"] == 5
    assert positions["a"]["collection"]["events"] == 3
    assert positions["b"]["collection"]["events"] == 5
    assert (tmp_path / "out" / "events.a.h5").exists()
    assert (tmp_path / "out" / "events.b.h5").exists()


def test_enough_events_whose_fit_fails_are_an_error(tmp_path) -> None:
    # every deposit at 0 and every pulse starting there: time - truth is one value
    seed = tmp_path / "seed_1"
    _job(seed, 0, 1.0, 30, seed=4, jitter=0.0, spread=0.0)

    with pytest.raises(ValueError, match=r"the window \[.*\] is empty"):
        write_point([_of(seed, 0)], tmp_path / "out")


# Deliberate change: the efficiency of the recorded events only, or the charges of all the currents.
@pytest.mark.root
def test_the_efficiency_counts_every_current_and_the_charge_the_recorded_events(tmp_path) -> None:
    seed = tmp_path / "seed_1"
    _job(seed, 0, 1.0, 30, seed=4)
    other = tmp_path / "other"
    _job(other, 0, 1.0, 31, seed=4)
    # the currents of events 0 ... 30 next to the reconstruction of 0 ... 29:
    # event 30 was not recorded by the trigger
    _slice(seed, 0, "current").write_bytes(_slice(other, 0, "current").read_bytes())

    write_point([_of(seed, 0)], tmp_path / "out")

    result = json.loads((tmp_path / "out" / "result.json").read_text())
    assert result["collection"]["events"] == 31
    assert result["energy_resolution"]["charge"]["events"] == 30


# Deliberate change: the check dropped, so that a table of other currents is taken.
def test_a_reconstruction_of_events_not_in_the_currents_is_refused(tmp_path) -> None:
    seed = tmp_path / "seed_1"
    _job(seed, 0, 1.0, 30, seed=4)
    other = tmp_path / "other"
    _job(other, 0, 1.0, 31, seed=4)
    # the reconstruction of events 0 ... 30 next to the currents of 0 ... 29
    _slice(seed, 0, "reconstruction").write_bytes(_slice(other, 0, "reconstruction").read_bytes())

    with pytest.raises(ValueError, match=r"events \[30\] are in the reconstruction of the job, not in its currents"):
        write_point([_of(seed, 0)], tmp_path / "out")


def test_jobs_reconstructed_with_other_thresholds_are_refused(tmp_path) -> None:
    seed = tmp_path / "seed_1"
    _job(seed, 0, 1.0, 30, seed=4)
    _job(seed, 1, 1.0, 30, seed=5, amplitude_threshold=6)

    with pytest.raises(ValueError, match="reconstructed with different settings"):
        write_point([_of(seed, 0), _of(seed, 1)], tmp_path / "out")


@pytest.mark.root
def test_the_result_of_other_jobs_is_another_node_and_the_one_of_these_jobs_is_not_written_twice(
    tmp_path, monkeypatch, capsys
) -> None:
    root = tmp_path / "work" / "device" / "signal"
    _job(root, "seed_1/0", 1.0, 100, seed=4)
    _job(root, "seed_2/0", 1.0, 60, seed=5)
    first, second = _of(root, "seed_1/0"), _of(root, "seed_2/0")
    asked: list = [[first]]
    written: list = []
    monkeypatch.setattr(ana, "batches", lambda jobs: "seed 1: 1 job")
    monkeypatch.setattr(ana, "jobs_of_points", lambda folder, generation: [("default", {}, asked[0], [(1, {"source": "alpha"})])])

    def counted(jobs, folder):
        written.append(len(jobs))
        return write_point(jobs, folder)

    monkeypatch.setattr(ana, "complete_points", lambda folder, generation: ["default"])
    view = _generation(root, view=True) / "default" / "analysis"

    ana.collect(root, _generation(root), write=counted)
    one = view.resolve()
    asked[0] = [second]  # the point measures something else now
    ana.collect(root, _generation(root), write=counted)
    other = view.resolve()
    asked[0] = [first]
    ana.collect(root, _generation(root), write=counted)

    assert one != other and view.resolve() == one
    assert json.loads((one / "result.json").read_text())["collection"]["events"] == 100
    assert json.loads((other / "result.json").read_text())["collection"]["events"] == 60
    assert written == [1, 1]  # the third command found its node
    printed = capsys.readouterr().out
    assert "default: seed 1: 1 job: efficiency of 100 events, 0 left out" in printed
    assert "default: 1 job measured something else and is not counted: source=alpha" in printed


# Deliberate change: no `nodes.code_differs` in the reuse branch of collect:
# a result of another code version is reused in silence.
@pytest.mark.root
def test_the_result_of_another_code_version_is_reused_and_noted(tmp_path, monkeypatch, capsys) -> None:
    root = tmp_path / "work" / "device" / "signal"
    _job(root, "seed_1/0", 1.0, 100, seed=4)
    written: list = []

    def counted(jobs, folder):
        written.append(len(jobs))
        return write_point(jobs, folder)

    monkeypatch.setattr(ana, "batches", lambda jobs: "seed 1: 1 job")
    monkeypatch.setattr(ana, "jobs_of_points", lambda folder, generation: [("default", {}, [_of(root, "seed_1/0")], [])])
    monkeypatch.setattr(ana, "complete_points", lambda folder, generation: ["default"])
    monkeypatch.setattr(ana.workflow, "_commit", lambda: "the old code")
    ana.collect(root, _generation(root), write=counted)
    monkeypatch.setattr(ana.workflow, "_commit", lambda: "the new code")
    ana.collect(root, _generation(root), write=counted)

    assert written == [1]  # the second command found the node of the first
    assert "was written by the old code, the code is the new code now" in capsys.readouterr().out


# Deliberate change: `"form": RESULT_FORM` left out of the inputs of the node
# in collect (the node of the earlier form is the node of voltage_300, whose
# row has CFD20 where the row of voltage_100 has CFD20.1: KeyError in the trend).
@pytest.mark.root
def test_a_result_of_an_earlier_form_stays_and_its_point_is_analysed_anew(tmp_path, monkeypatch) -> None:
    root = tmp_path / "work" / "device" / "timeres"
    _job(root, "seed_1/0", 1.0, 100, seed=4, fractions=(0.201, 0.5))
    _job(root, "voltage_100/seed_1/0", 0.4, 100, seed=5, amplitude_threshold=2, fractions=(0.201, 0.5))
    (root / "config.json").write_text(json.dumps({"workflow": "timeres", "device": "device"}))
    points: list[tuple[str, dict, list, list]] = [
        ("voltage_300", {"voltage": 300.0}, [_of(root, "seed_1/0")], []),
        ("voltage_100", {"voltage": 100.0}, [_of(root, "voltage_100/seed_1/0")], []),
    ]
    # what an earlier analysis left for voltage_300: a node without the form
    # among its inputs, the time at 20.1 % under the rounded key CFD20
    jobs = points[0][2]
    inputs = {"slice": "analysis", "jobs": sorted(sorted(chain.items()) for _, chain in jobs)}
    earlier = nodes.node_dir(root, "analysis", nodes.node_of(inputs))
    part = nodes.start(earlier, "analysis", inputs, {"code": "earlier"})
    write_point(jobs, part)
    result = json.loads((part / "result.json").read_text())
    result["timing"]["times"]["CFD20"] = result["timing"]["times"].pop("CFD20.1")
    (part / "result.json").write_text(json.dumps(result))
    nodes.finish(part, notes={"error": None})
    left = (earlier / "result.json").read_text()
    monkeypatch.setattr(ana, "batches", lambda jobs: "seed 1: 1 jobs")
    monkeypatch.setattr(ana, "jobs_of_points", lambda folder, generation: points)
    monkeypatch.setattr(ana, "complete_points", lambda folder, generation: ["voltage_300", "voltage_100"])

    ana.collect(root, _generation(root))

    view = _generation(root, view=True) / "voltage_300" / "analysis"
    assert view.resolve() != earlier.resolve()
    assert set(json.loads((view / "result.json").read_text())["timing"]["times"]) == {"ToA", "CoG", "CFD20.1", "CFD50"}
    assert (earlier / "result.json").read_text() == left
    rows = json.loads((_generation(root, view=True) / "analysis" / "points.json").read_text())
    assert [sorted(key for key in row if key.startswith("CFD")) for row in rows] == [["CFD20.1", "CFD50"]] * 2
    assert (_generation(root, view=True) / "analysis" / "trend.png").is_file()


@pytest.mark.root
def test_a_writer_whose_result_lacks_an_item_collect_reads_is_an_error(tmp_path, monkeypatch) -> None:
    root = tmp_path / "work" / "device" / "signal"
    _job(root, "seed_1/0", 1.0, 100, seed=4)
    monkeypatch.setattr(ana, "batches", lambda jobs: "seed 1: 1 job")
    monkeypatch.setattr(ana, "jobs_of_points", lambda folder, generation: [("default", {}, [_of(root, "seed_1/0")], [])])
    monkeypatch.setattr(ana, "complete_points", lambda folder, generation: ["default"])

    def without_selected(jobs, folder):
        write_point(jobs, folder)
        path = folder / "result.json"
        result = json.loads(path.read_text())
        del result["timing"]["selected"]
        path.write_text(json.dumps(result))
        return None

    with pytest.raises(ValueError, match=r"no timing\.selected"):
        ana.collect(root, _generation(root), write=without_selected)

    view = _generation(root, view=True) / "default" / "analysis"
    assert not view.exists()
    assert not [
        node
        for node in (root / "nodes" / "analysis").iterdir()
        if not node.name.endswith(".part") and not node.name.startswith(".")
    ]

    # After fixing the writer, the same inputs retry and publish a finished node
    called = []

    def fixed_writer(jobs, folder):
        called.append(folder)
        return write_point(jobs, folder)

    ana.collect(root, _generation(root), write=fixed_writer)
    assert len(called) == 1
    published = view.resolve()
    assert json.loads((published / "node.json").read_text())["state"] == "done"
    assert json.loads((published / "result.json").read_text())["timing"]["selected"] == 100


@pytest.mark.root
def test_analysis_holds_the_results_of_the_points_whose_jobs_are_done(tmp_path, monkeypatch, capsys) -> None:
    root = tmp_path / "work" / "device" / "timeres"
    _job(root, "seed_1/0", 1.0, 100, seed=4)
    _job(root, "voltage_100/seed_1/0", 0.4, 100, seed=5, amplitude_threshold=2)  # 4 mV
    (root / "config.json").write_text(json.dumps({"workflow": "timeres", "device": "device"}))
    points: list[tuple[str, dict, list, list]] = [
        ("voltage_300", {"voltage": 300.0, "plots": 0}, [_of(root, "seed_1/0")], []),
        ("voltage_100", {"voltage": 100.0, "plots": 0}, [_of(root, "voltage_100/seed_1/0")], []),
        ("voltage_200", {"voltage": 200.0, "plots": 0}, [], []),
    ]
    monkeypatch.setattr(ana, "batches", lambda jobs: "seed 1: 1 jobs")
    monkeypatch.setattr(ana, "jobs_of_points", lambda folder, generation: points)

    monkeypatch.setattr(ana, "complete_points", lambda folder, generation: ["voltage_300", "voltage_100"])

    ana.collect(root, _generation(root))

    assert "voltage_200: no analysis yet, its jobs are not all done" in capsys.readouterr().out
    place = _generation(root, view=True) / "analysis"
    views = {name: _generation(root, view=True) / name / "analysis" for name in ("voltage_300", "voltage_100")}
    results = {name: json.loads((view / "result.json").read_text()) for name, view in views.items()}
    assert {name: result["timing"]["selected"] for name, result in results.items()} == {"voltage_300": 100, "voltage_100": 100}
    assert results["voltage_100"]["reconstruction"]["amplitude_threshold"] == 2.0
    assert views["voltage_300"].resolve() != views["voltage_100"].resolve()  # a node for each point
    assert (views["voltage_100"] / "plots" / "time_difference.png").is_file()
    assert not (_generation(root, view=True) / "voltage_200").exists()
    assert {name: result["deposited_energy"] for name, result in results.items()} == {
        name: {"events": 100, "mean": pytest.approx(0.1), "std": pytest.approx(0.0, abs=1e-12)} for name in ("voltage_300", "voltage_100")
    }
    assert (place / "currents.png").exists()
    assert (place / "deposited_energy.png").exists()
    # one row per point that ran, with the option that differs between them
    rows = json.loads((place / "points.json").read_text())
    assert [(row["point"], row["voltage"], row["events"]) for row in rows] == [
        ("voltage_300", 300.0, 100),
        ("voltage_100", 100.0, 100),
    ]
    assert "plots" not in rows[0]
    half = results["voltage_100"]["timing"]["times"]["CFD50"]
    assert rows[1]["CFD50"] == {key: half[key] for key in ("sigma68", "sigma", "sigma_error")}
    assert rows[1]["efficiency"] == pytest.approx(0.9)


@pytest.mark.root
def test_the_points_side_by_side_are_a_node_named_by_the_points_and_their_analyses(tmp_path, monkeypatch) -> None:
    root = tmp_path / "work" / "device" / "timeres"
    _job(root, "seed_1/0", 1.0, 100, seed=4)
    _job(root, "voltage_100/seed_1/0", 0.4, 100, seed=5, amplitude_threshold=2)
    points: list[tuple[str, dict, list, list]] = [
        ("voltage_300", {"voltage": 300.0}, [_of(root, "seed_1/0")], []),
        ("voltage_100", {"voltage": 100.0}, [_of(root, "voltage_100/seed_1/0")], []),
    ]
    monkeypatch.setattr(ana, "batches", lambda jobs: "seed 1: 1 jobs")
    monkeypatch.setattr(ana, "jobs_of_points", lambda folder, generation: points)
    monkeypatch.setattr(ana, "complete_points", lambda folder, generation: ["voltage_300", "voltage_100"])

    ana.collect(root, _generation(root))

    place = (_generation(root, view=True) / "analysis").resolve()
    assert (_generation(root, view=True) / "analysis").is_symlink() and place.parent == (root / "nodes" / "across").resolve()
    analysed = [(_generation(root, view=True) / name / "analysis").resolve().name for name in ("voltage_300", "voltage_100")]
    assert nodes.read(place)["inputs"]["points"] == [
        ["voltage_300", {"voltage": 300}, analysed[0]],
        ["voltage_100", {"voltage": 100}, analysed[1]],
    ]
    written = (place / "points.json").stat().st_mtime_ns

    ana.collect(root, _generation(root))  # the same points: the node that is there
    assert (_generation(root, view=True) / "analysis").resolve() == place and (place / "points.json").stat().st_mtime_ns == written

    points.reverse()  # another order of the table is another node, the link follows it
    ana.collect(root, _generation(root))
    assert (_generation(root, view=True) / "analysis").resolve() != place
    assert [row["point"] for row in json.loads((_generation(root, view=True) / "analysis" / "points.json").read_text())] == ["voltage_100", "voltage_300"]
    assert place.is_dir()  # the node of the first order stays


@pytest.mark.root
def test_a_late_analysis_of_fewer_points_leaves_the_points_side_by_side_of_more(tmp_path, monkeypatch) -> None:
    root = tmp_path / "work" / "device" / "timeres"
    _job(root, "seed_1/0", 1.0, 100, seed=4)
    _job(root, "voltage_100/seed_1/0", 0.4, 100, seed=5, amplitude_threshold=2)
    _job(root, "voltage_200/seed_1/0", 0.7, 100, seed=6)
    points: list[tuple[str, dict, list, list]] = [
        ("voltage_300", {"voltage": 300.0}, [_of(root, "seed_1/0")], []),
        ("voltage_100", {"voltage": 100.0}, [_of(root, "voltage_100/seed_1/0")], []),
        ("voltage_200", {"voltage": 200.0}, [_of(root, "voltage_200/seed_1/0")], []),
    ]
    done = ["voltage_300", "voltage_100", "voltage_200"]
    monkeypatch.setattr(ana, "batches", lambda jobs: "seed 1: 1 jobs")
    monkeypatch.setattr(ana, "jobs_of_points", lambda folder, generation: points)
    monkeypatch.setattr(ana, "complete_points", lambda folder, generation: list(done))
    view = _generation(root, view=True) / "analysis"

    ana.collect(root, _generation(root))
    three = os.readlink(view)
    assert [row["point"] for row in json.loads((view / "points.json").read_text())] == done

    # a job that found two points done, and reaches the points side by side after the one that found three
    del done[2]
    ana.collect(root, _generation(root))
    assert os.readlink(view) == three

    # where the views cannot be locked, no analysis writes them
    flock = workflow.fcntl.flock

    def no_locks(handle, operation):
        if str(handle.name).endswith("latest.lock"):
            raise OSError(errno.ENOLCK, "No locks available")
        flock(handle, operation)

    monkeypatch.setattr(workflow.fcntl, "flock", no_locks)
    with pytest.raises(RuntimeError, match="cannot be locked"):
        ana.collect(root, _generation(root))
    assert os.readlink(view) == three


@pytest.mark.root
def test_a_collector_that_found_fewer_jobs_leaves_the_analyses_of_one_that_found_more(tmp_path, monkeypatch) -> None:
    root = tmp_path / "work" / "device" / "timeres"
    for index in (0, 1):
        _job(root, f"seed_1/{index}", 1.0, 100, seed=4 + index)
        _job(root, f"voltage_100/seed_1/{index}", 0.4, 100, seed=6 + index, amplitude_threshold=2)

    def points(jobs):
        return [
            ("voltage_300", {"voltage": 300.0}, [_of(root, f"seed_1/{index}") for index in range(jobs)], []),
            ("voltage_100", {"voltage": 100.0}, [_of(root, f"voltage_100/seed_1/{index}") for index in range(jobs)], []),
        ]

    def earlier(folder, generation):
        # it analyses the first point with one job each; before it reaches the
        # second, a later collector that finds two jobs each runs whole
        first, second = points(1)
        yield first
        monkeypatch.setattr(ana, "jobs_of_points", lambda folder, generation: points(2))
        ana.collect(root, generation)
        yield second

    monkeypatch.setattr(ana, "batches", lambda jobs: f"seed 1: {len(jobs)} jobs")
    monkeypatch.setattr(ana, "jobs_of_points", earlier)
    monkeypatch.setattr(ana, "complete_points", lambda folder, generation: ["voltage_300", "voltage_100"])
    view = _generation(root, view=True)

    ana.collect(root, _generation(root))

    linked = {name: (view / name / "analysis").resolve() for name in ("voltage_300", "voltage_100")}
    assert {name: len(nodes.read(place)["inputs"]["jobs"]) for name, place in linked.items()} == {"voltage_300": 2, "voltage_100": 2}
    rows = nodes.read((view / "analysis").resolve())["inputs"]["points"]
    assert [[row[0], row[2]] for row in rows] == [[name, place.name] for name, place in linked.items()]


# Deliberate change: the second `nodes.found` of collect outside the try that
# closes the lock: the traceback of its error keeps the lock of the node held.
@pytest.mark.root
def test_the_node_lock_is_released_when_reading_the_node_again_fails(tmp_path, monkeypatch) -> None:
    root = tmp_path / "work" / "device" / "signal"
    _job(root, "seed_1/0", 1.0, 100, seed=4)
    monkeypatch.setattr(ana, "jobs_of_points", lambda folder, generation: [("default", {}, [_of(root, "seed_1/0")], [])])
    monkeypatch.setattr(ana, "complete_points", lambda folder, generation: ["default"])
    places: list = []

    def found(place, inputs):
        places.append(place)
        if len(places) == 1:
            return None  # no node yet, so collect takes the lock and looks again
        raise OSError("node.json cannot be read")

    monkeypatch.setattr(ana.nodes, "found", found)
    # `failed` keeps the traceback, and with it the frame of collect
    with pytest.raises(OSError, match="cannot be read") as failed:
        ana.collect(root, _generation(root))
    again = ana.nodes.lock(places[0])  # raises nodes.Running while the lock is held

    assert failed.traceback and again is not None
    again.close()


@pytest.mark.root
def test_a_second_collect_failing_midway_keeps_published_single_and_across_views_consistent(tmp_path, monkeypatch) -> None:
    root = tmp_path / "work" / "device" / "timeres"
    for index in (0, 1):
        _job(root, f"seed_1/{index}", 1.0, 100, seed=4 + index)
        _job(root, f"voltage_100/seed_1/{index}", 0.4, 100, seed=6 + index, amplitude_threshold=2)

    names = ("voltage_100", "voltage_300")

    def snapshot(jobs_count: int):
        return [
            ("voltage_100", {"voltage": 100.0}, [_of(root, f"voltage_100/seed_1/{i}") for i in range(jobs_count)], []),
            ("voltage_300", {"voltage": 300.0}, [_of(root, f"seed_1/{i}") for i in range(jobs_count)], []),
        ]

    rows = {
        "voltage_100": {"values": {"voltage": 100.0}, "nodes": {"deposit": [_of(root, "voltage_100/seed_1/0")[1]["deposit"]]}},
        "voltage_300": {"values": {"voltage": 300.0}, "nodes": {"deposit": [_of(root, "seed_1/0")[1]["deposit"]]}},
    }
    generation = _generation(root)
    table = workflow._table_node(root, rows) / "points.json"
    assert workflow.show(root, generation, [(("points.json",), table)])

    monkeypatch.setattr(ana, "batches", lambda jobs: f"seed 1: {len(jobs)} jobs")
    monkeypatch.setattr(ana, "complete_points", lambda folder, gen: list(names))
    monkeypatch.setattr(workflow, "complete_points", lambda folder, gen, pieces=None: list(names))
    monkeypatch.setattr(ana, "jobs_of_points", lambda folder, gen: snapshot(1))

    ana.collect(root, generation)

    view = _generation(root, view=True)
    assert os.readlink(root / "points" / "latest") == generation
    first_ids = [(view / name / "analysis").resolve().name for name in names]
    first_across = (view / "analysis").resolve().name
    assert [len(nodes.read(view / name / "analysis")["inputs"]["jobs"]) for name in names] == [1, 1]
    assert [row[2] for row in nodes.read(root / "analysis")["inputs"]["points"]] == first_ids
    assert workflow.publish_latest(root, generation, analysed=True)

    # Second collect finds 2 jobs per point, then fails on the 2nd point writer.
    monkeypatch.setattr(ana, "jobs_of_points", lambda folder, gen: snapshot(2))

    def fail_second(jobs, folder):
        if len(jobs) == 2 and jobs == snapshot(2)[1][2]:
            raise RuntimeError("injected point writer error")
        return write_point(jobs, folder)

    with pytest.raises(RuntimeError, match="injected point writer error"):
        ana.collect(root, generation, write=fail_second)

    assert os.readlink(root / "points" / "latest") == generation
    assert [(view / name / "analysis").resolve().name for name in names] == first_ids
    assert (view / "analysis").resolve().name == first_across
    assert [len(nodes.read(root / "points" / "latest" / name / "analysis")["inputs"]["jobs"]) for name in names] == [1, 1]
    assert [row[2] for row in nodes.read(root / "analysis")["inputs"]["points"]] == first_ids
    assert workflow.publish_latest(root, generation, analysed=True)

    # Also failing during across writing keeps all single-point links at [1, 1].
    def fail_across(*args, **kwargs):
        raise RuntimeError("injected across writer error")

    monkeypatch.setattr(ana, "write_points", fail_across)
    with pytest.raises(RuntimeError, match="injected across writer error"):
        ana.collect(root, generation)

    assert [(view / name / "analysis").resolve().name for name in names] == first_ids
    assert (view / "analysis").resolve().name == first_across
    assert workflow.publish_latest(root, generation, analysed=True)

    # Once healthy, second collect atomically updates both points and across to [2, 2].
    monkeypatch.undo()
    monkeypatch.setattr(ana, "batches", lambda jobs: f"seed 1: {len(jobs)} jobs")
    monkeypatch.setattr(ana, "complete_points", lambda folder, gen: list(names))
    monkeypatch.setattr(workflow, "complete_points", lambda folder, gen, pieces=None: list(names))
    monkeypatch.setattr(ana, "jobs_of_points", lambda folder, gen: snapshot(2))

    ana.collect(root, generation)

    second_ids = [(view / name / "analysis").resolve().name for name in names]
    assert second_ids != first_ids
    assert [len(nodes.read(root / "points" / "latest" / name / "analysis")["inputs"]["jobs"]) for name in names] == [2, 2]
    assert [row[2] for row in nodes.read(root / "analysis")["inputs"]["points"]] == second_ids
    published = json.loads((root / "points.json").read_text())
    assert [published[name]["nodes"]["analysis"] for name in names] == second_ids
    assert workflow.publish_latest(root, generation, analysed=True)


def test_form_4_reanalyses_a_node_written_with_form_3(tmp_path, monkeypatch) -> None:
    assert ana.RESULT_FORM == 4
    root = tmp_path / "work" / "device" / "signal"
    _job(root, "seed_1/0", 1.0, 10, seed=4)
    jobs = [_of(root, "seed_1/0")]
    monkeypatch.setattr(ana, "batches", lambda j: "seed 1: 1 job")
    monkeypatch.setattr(ana, "jobs_of_points", lambda folder, generation: [("default", {}, jobs, [])])
    monkeypatch.setattr(ana, "complete_points", lambda folder, generation: ["default"])

    old_inputs = {"slice": "analysis", "form": 3, "jobs": sorted(sorted(chain.items()) for _, chain in jobs)}
    old_dir = nodes.node_dir(root, "analysis", nodes.node_of(old_inputs))
    part = nodes.start(old_dir, "analysis", old_inputs, {"code": "form3"})
    write_point(jobs, part)
    old_result = json.loads((part / "result.json").read_text())
    del old_result["landau"]
    (part / "result.json").write_text(json.dumps(old_result))
    nodes.finish(part, notes={"error": None})

    ana.collect(root, _generation(root))

    view = (_generation(root, view=True) / "default" / "analysis").resolve()
    assert view != old_dir.resolve()
    assert "landau" in json.loads((view / "result.json").read_text())
