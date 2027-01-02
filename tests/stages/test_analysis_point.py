import collections
import csv
import errno
import hashlib
import json
import os
import sys
from pathlib import Path

import h5py
import numpy as np
import pytest
from matplotlib.axes import Axes
from scipy.stats import multivariate_normal, norm

from raser.lifecycle import nodes
from raser.lifecycle import workflow
from raser.stages import analysis as ana
from raser.stages.analysis import write_point
from raser.core.readout.waveforms import read_waveforms
from raser.core.reconstruction.event_table import tabulate
from raser.core.current.currents import EventCurrents
from raser.core.current.currents import append_currents
from raser.core.reconstruction.event_table import empty_signal_event_table
from raser.core.reconstruction.event_table import read_event_table
from raser.core.reconstruction.event_table import write_event_table
from raser.core.readout.waveforms import EventWaveforms
from raser.core.readout.waveforms import _write_enc_to_file
from raser.core.readout.waveforms import append_waveforms
from raser.core.readout.waveforms import create_waveforms
from raser.cli.raser import build_parser
from raser.supports import figures
from raser.core.deposit.deposits import Deposits
from raser.core.deposit.deposits import EventDeposits
from raser.core.deposit.deposits import read_deposits
from raser.core.deposit.deposits import write_deposits
from raser.core.analysis.signals import energy_spread
from raser.core.analysis.signals import event_energies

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
    pointer = root / ".views" / ".seed_1"
    if not pointer.is_symlink():
        with workflow.views_lock(root):
            workflow._new_generation(root, "seed_1")
    return root / ".views" / os.readlink(pointer) if view else os.readlink(pointer)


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
        create_waveforms(_slice(seed, index, "readout"), ["top"], DT, BEFORE * DT)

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
    with h5py.File(_slice(seed, 0, "readout"), "a") as file:
        _write_enc_to_file(file, [(np.nan, -1)] * 30, [812.5])

    error = write_point([_of(seed, 0)], tmp_path / "out")

    assert "no time resolution: the jobs recorded no event" in error
    result = json.loads((tmp_path / "out" / "result.json").read_text())
    # the noise charge is that of the circuit and needs no recorded event
    assert result["equivalent_noise_charge"] == {"top": 812.5}
    assert result["timing"] == {"events": 0, "selected": 0, "error": "the jobs recorded no event"}
    assert (result["collection"]["events"], result["collection"]["left_out"]) == (0, 30)
    assert "amplitude" not in result["energy_resolution"]
    assert not (tmp_path / "out" / "events.h5").exists()
    assert not (tmp_path / "out" / "plots" / "amplitude.png").exists()


@pytest.mark.parametrize("hits", ["charge", "deposit"])
def test_point_checks_its_tables_before_it_reads_the_deposits(tmp_path, hits) -> None:
    seed = tmp_path / "seed_1"
    _job(seed, 0, 1.0, 30, seed=4)
    table = read_event_table(_slice(seed, 0, "reconstruction"))
    table.hits = hits
    write_event_table(_slice(seed, 0, "reconstruction"), table)
    _slice(seed, 0, "deposit").unlink()

    with pytest.raises(ValueError, match=f"hits = '{hits}'; waveform timing requires hits = 'signal'"):
        write_point([_of(seed, 0)], tmp_path / "out")
    assert not (tmp_path / "out" / "result.json").exists()


def test_point_rejects_currents_with_a_job_seed_but_no_event_seeds(tmp_path) -> None:
    seed = tmp_path / "seed_1"
    _job(seed, 0, 1.0, 35, seed=4)
    with h5py.File(_slice(seed, 0, "current"), "a") as file:
        file.attrs["seed"] = 123

    with pytest.raises(ValueError, match="'seed' attribute and the 'event_seed' dataset must be present together"):
        write_point([_of(seed, 0)], tmp_path / "out")
    assert not (tmp_path / "out" / "result.json").exists()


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
    view = _generation(root, view=True) / "analysis"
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
    timing = json.loads(
        (_generation(root, view=True) / "analysis" / "result.json").read_text()
    )["timing"]
    assert timing == {"events": 100, "selected": 0, "polarity": -1.0, "error": "0 values, fewer than 20"}
    assert (_generation(root, view=True) / "analysis").resolve().parent == (
        root / "nodes" / "analysis"
    ).resolve()
    assert "no time resolution: 0 values, fewer than 20" in capsys.readouterr().out


@pytest.mark.parametrize(("count", "why"), [(0, "the jobs recorded no event"), (1, "1 values, fewer than 20")])
def test_point_with_fewer_than_two_events_is_a_result_not_a_failure(tmp_path, monkeypatch, capsys, count, why) -> None:
    root = tmp_path / "work" / "device" / "timeres"
    _job(root, "seed_1/0", 1.0, count, seed=4)
    monkeypatch.setattr(ana, "batches", lambda jobs: "seed 1: 1 jobs")
    monkeypatch.setattr(ana, "jobs_of_points", lambda folder, generation: [("default", {}, [_of(root, "seed_1/0")], [])])
    monkeypatch.setattr(ana, "complete_points", lambda folder, generation: ["default"])

    ana.collect(root, _generation(root))

    result = json.loads(
        (_generation(root, view=True) / "analysis" / "result.json").read_text()
    )
    assert result["collection"] == {"events": count, "error": f"{count} events in the point, a mean and a spread need at least 2"}
    assert (result["timing"]["events"], result["timing"]["selected"], result["timing"]["error"]) == (count, count, why)
    analysis_view = _generation(root, view=True) / "default" / "analysis"
    assert not (analysis_view / "plots" / "amplitude.png").exists()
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
    assert not (_generation(root, view=True) / "analysis").exists()


def _positioned_nodes(folder, positions=("a", "b")):
    """The node of each slice of a job with the positions `positions`: twelve
    hex digits, a different one for each file."""
    return {
        name: hashlib.sha1(f"{folder}/{name}".encode()).hexdigest()[:12]
        for name in (
            "deposit",
            *(
                f"{stage}.{position}"
                for position in positions
                for stage in ("current", "readout", "digitizer", "reconstruction")
            ),
        )
    }


def _positioned_slice(folder, nodes, name):
    """The file of the slice `name` of a job with positions, in the node of
    the slice: reconstruction.a is in nodes/reconstruction/<node>/."""
    path = folder / "nodes" / name.split(".")[0] / nodes[name] / f"{name}.h5"
    path.parent.mkdir(parents=True, exist_ok=True)
    return path


def _position(folder, nodes, position, scale, count, seed, noise=(), untriggered=(), small=()):
    """The currents, waveforms and reconstruction of `count` events at
    `position`, as in `_job`: 1000 pairs, 90 % collected, the triangle times
    `scale`, the pulse within 30 ps of a deposit spread over 1 ns. The events
    `noise` are windows the digitizer filled with noise only: no currents.
    The digitizer wrote the windows of the events `untriggered`, the trigger
    did not record them. The pulses of the events `small` are a fifth as
    high, 2 mV, below the threshold: recorded, not selected."""
    rng = np.random.default_rng(seed)
    truths = rng.normal(0.0, 1.0e-9, count)
    starts = truths + rng.normal(0.0, 3.0e-11, count)
    traces = []
    create_waveforms(
        _positioned_slice(folder, nodes, f"readout.{position}"), ["top"], DT, BEFORE * DT, pulse_edge=["falling"]
    )
    for number in range(count):
        samples = np.concatenate([np.zeros(BEFORE), scale * (0.2 if number in small else 1.0) * TRIANGLE])
        traces.append(samples)
        if number not in untriggered:
            append_waveforms(
                _positioned_slice(folder, nodes, f"readout.{position}"),
                ["top"],
                DT,
                BEFORE * DT,
                EventWaveforms(number, starts[number] - BEFORE * DT, np.array([samples])),
                pulse_edge=["falling"],
            )
        if number in noise:
            continue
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
    with h5py.File(_positioned_slice(folder, nodes, f"digitizer.{position}"), "w") as file:
        file["event"], file["count"], file["stored"] = np.arange(count), np.full(count, len(samples)), np.ones(count, dtype=int)
        file["noise_only"] = np.isin(np.arange(count), noise)
        file["index"], file["t0"] = np.arange(count) * len(samples), starts - BEFORE * DT
        file["clipped"], file["voltage"] = np.zeros(count, dtype=int), np.concatenate(traces)
        file.attrs["sampling_period"], file.attrs["noise_rms_V"] = DT, [1e-3]
        file.attrs["noise_count"], file.attrs["noise_correlation"] = (
            [len(samples)],
            [[0.5]],
        )
        (
            file.attrs["noise_baseline_rms_V"],
            file.attrs["pre_window"],
            file.attrs["ideal"],
        ) = [[0.0]], BEFORE * DT, True
        file.attrs["electrodes"], file.attrs["pulse_edge"] = ["top"], ["falling"]
        file.attrs.update({"bits": 0, "lsb_V": np.nan, "offset_V": np.nan})
        file.attrs.update({"channels": 0, "device": "ideal", "range_from": "ideal", "range_beyond": 0})
    (_positioned_slice(folder, nodes, f"current.{position}").parent / "node.json").write_text(
        json.dumps({"inputs": {"upstream": {"deposit": nodes["deposit"], f"field.{position}": "0" * 12}}})
    )
    if len(untriggered) == count:
        return
    tabulate(
        read_waveforms(_positioned_slice(folder, nodes, f"readout.{position}")),
        _positioned_slice(folder, nodes, f"readout.{position}"),
        _positioned_slice(folder, nodes, f"reconstruction.{position}"),
        3, 5, (0.2, 0.5, 0.8), "falling",
    )


# Deliberate changes, each red: the truth of b the earliest deposit of the
# event in any detector; the earliest step of b, of any energy; its first
# step; the noise windows of b in its collection; the
# windows of b counted as S whatever their mark; S at b only inside its
# energy window; the windows of b only those the trigger recorded; every
# window of b selected; the amplitude threshold of b taken as volts; a
# recorded window counted as selected.
def test_each_position_has_its_own_statistics(tmp_path) -> None:
    seed = tmp_path / "seed_1"
    seed.mkdir()
    nodes = _positioned_nodes(seed)
    # the steps (time [s], energy [MeV]) at b: event 0 starts with a step of
    # no energy, the steps of 2 are not in the order of time, 3 has only a
    # step of no energy, a miss; 5 leaves 10 keV, below the window of b: S,
    # without a current
    at_b = {
        0: [(1e-11, 0.0), (2e-11, 0.1)], 1: [(2e-11, 0.1)], 2: [(5e-11, 0.1), (2e-11, 0.1)],
        3: [(1e-11, 0.0)], 5: [(3e-11, 0.01)], 6: [(2e-11, 0.1)],
    }
    write_deposits(
        str(_positioned_slice(seed, nodes, "deposit")),
        Deposits(50, {"b": (0.05, None)}, "any", None, [
            EventDeposits(
                number, ["a"] + ["b"] * len(steps), [0.0] * (1 + len(steps)), [0.0] * (1 + len(steps)), [1.0] * (1 + len(steps)),
                [0.0] + [t for t, _ in steps], [0.1] + [e for _, e in steps], [1000.0] * (1 + len(steps)),
            )
            for number in range(8)
            for steps in [at_b.get(number, [])]
        ]),
    )
    (_positioned_slice(seed, nodes, "deposit").parent / "node.json").write_text(json.dumps(
        {
            "inputs": {
                "components": {
                    "a": {"device": _PAD_DEVICE},
                    "b": {"device": _PAD_DEVICE},
                    "source": {"name": "Sr90", "nuclides": [[38, 90], [39, 90]], "activity": 3.7e7},
                }
            }
        }
    ))
    _position(seed, nodes, "a", 1.0, 8, seed=4)
    # b missed events 3, 4 and 7: the trigger recorded 3 and 4 from a, and
    # the digitizer filled their windows at b with noise; b has no currents
    # of them, nor of 5. The trigger did not record 6 and 7 at b; it
    # recorded 1 (S) and 4 (B) there, below the threshold of b.
    _position(seed, nodes, "b", 1.0, 8, seed=5, noise=(3, 4, 5, 7), untriggered=(6, 7), small=(1, 4))

    # The deposit of event 2 leaves no drifting carriers at b.
    with h5py.File(_positioned_slice(seed, nodes, "current.b"), "a") as file:
        file["sensitive_pairs"][2] = file["charge"][2] = 0.0
    with h5py.File(_positioned_slice(seed, nodes, "digitizer.b"), "a") as file:
        file["noise_only"][2] = True
    write_point([(seed, nodes)], tmp_path / "out")

    result = json.loads((tmp_path / "out" / "result.json").read_text())
    assert result["timing"]["a"] == {"signal": 4, "noise_only": 0}
    assert result["timing"]["b"] == {"signal": 3, "noise_only": 1}
    positions = result["positions"]
    assert "landau" in positions["a"] and "landau" in positions["b"]
    assert positions["b"]["timing"]["windows"] == {
        "S": {"windows": 5, "triggered": 4, "selected": 3, "unselected": 2},
        "B": {"windows": 3, "triggered": 2, "selected": 1, "unselected": 2},
    }
    # the amplitude threshold of 5 mV is the level of b, with no trigger
    # there: a window is selected by a first sample or a crossing above it
    z = 5.0
    crossing = norm.cdf(z) - multivariate_normal.cdf([z, z], cov=[[1, 0.5], [0.5, 1]], abseps=1e-14, releps=1e-12)
    hits = result["timing"]["false_hits"]["b"]
    assert (
        hits["level_V"] == {"0": 5e-3}
        and hits["candidates"] == 3
        and hits["observed"] == 1
    )
    assert hits["expected"] == pytest.approx(
        3 * (1 - norm.cdf(z) * np.exp(-(BEFORE + len(TRIANGLE) - 1) * crossing)),
        rel=1e-3,
    )
    assert (
        positions["b"]["collection"]["events"] == 3
        and positions["b"]["collection"]["left_out"] == 1
    )
    assert positions["b"]["energy_resolution"]["charge"]["events"] == 3
    assert positions["a"]["energy_resolution"]["charge"]["events"] == 8
    with h5py.File(tmp_path / "out" / "events.a.h5") as a, h5py.File(tmp_path / "out" / "events.b.h5") as b:
        assert a["truth"][()].tolist() == [0.0] * 8
        assert b["event"][()].tolist() == [0, 2, 3, 5]
        assert b["noise_only"][()].tolist() == [False, True, True, True]
        np.testing.assert_array_equal(b["truth"][()], [2e-11, 2e-11, np.nan, 3e-11])


# Deliberate changes, each red: a position whose trigger recorded no window
# has no result of the windows, and the point no timing; it has no events
# file.
def test_a_position_that_recorded_no_window_keeps_its_windows_and_the_timing_of_the_point(tmp_path) -> None:
    seed = tmp_path / "seed_1"
    seed.mkdir()
    nodes = _positioned_nodes(seed)
    write_deposits(
        str(_positioned_slice(seed, nodes, "deposit")),
        Deposits(50, {}, "any", None, [
            EventDeposits(number, ["a", "b"], [0.0] * 2, [0.0] * 2, [1.0] * 2, [0.0] * 2, [0.1] * 2, [1000.0] * 2)
            if number < 2 else EventDeposits(number, ["a"], [0.0], [0.0], [1.0], [0.0], [0.1], [1000.0])
            for number in range(4)
        ]),
    )
    (_positioned_slice(seed, nodes, "deposit").parent / "node.json").write_text(json.dumps(
        {
            "inputs": {
                "components": {
                    "a": {"device": _PAD_DEVICE},
                    "b": {"device": _PAD_DEVICE},
                    "source": {"name": "Sr90", "nuclides": [[38, 90], [39, 90]], "activity": 3.7e7},
                }
            }
        }
    ))
    _position(seed, nodes, "a", 1.0, 4, seed=4)
    _position(seed, nodes, "b", 1.0, 4, seed=5, noise=(2, 3), untriggered=range(4))
    write_event_table(
        _positioned_slice(seed, nodes, "reconstruction.b"),
        empty_signal_event_table(threshold=3.0e-3, amplitude_threshold=5.0e-3, fractions=(0.2, 0.5, 0.8), electrodes=["top"], edges=["falling"]),
    )
    with h5py.File(_positioned_slice(seed, nodes, "readout.b"), "a") as file:
        file.attrs["device_circuit"] = json.dumps(
            {
                "junction_capacitance": {"farad": {"top": 5e-13}},
                "between_electrodes": {"farad": [1.25e-13]},
                "coupling_capacitance": {"farad": 5e-12},
            }
        )
        _write_enc_to_file(file, [], [812.5])
    write_point([(seed, nodes)], tmp_path / "out")

    result = json.loads((tmp_path / "out" / "result.json").read_text())
    assert result["positions"]["b"]["equivalent_noise_charge"] == {"top": 812.5}
    assert "equivalent_noise_charge" not in result["positions"]["a"]
    assert result["positions"]["b"]["strip_capacitance_pF"] == {
        "total": {"top": 0.5},
        "nearest_neighbour": 0.125,
        "ac_coupling": 5.0,
    }
    assert "strip_capacitance_pF" not in result["positions"]["a"]
    assert result["positions"]["b"]["timing"]["windows"] == {
        "S": {"windows": 2, "triggered": 0, "selected": 0, "unselected": 2},
        "B": {"windows": 2, "triggered": 0, "selected": 0, "unselected": 2},
    }
    assert result["positions"]["a"]["timing"]["selected"] == 4
    assert result["timing"]["b"] == {"signal": 0, "noise_only": 0}
    assert result["timing"]["false_hits"]["b"]["candidates"] == 2 and result["timing"]["false_hits"]["b"]["observed"] == 0
    with h5py.File(tmp_path / "out" / "events.b.h5") as file:
        assert {name: file[name].dtype.kind for name in file} == {
            "job": "i", "event": "i", "noise_only": "b",
            **{name: "f" for name in ("truth", "ToA", "ToT", "amplitude", "baseline", "noise", "CoG", "CFD20", "CFD50", "CFD80")},
        }
        assert all(file[name].shape == (0,) for name in file)


def _two_scopes(folder):
    """One common event, recorded independently by the two oscilloscopes."""
    nodes = {"deposit": "d"}
    positions = ["ref", "dut"]
    path = _positioned_slice(folder, nodes, "deposit")
    event = EventDeposits(0, positions, [0.0] * 2, [0.0] * 2, [0.0] * 2, [0.0] * 2, [0.1] * 2, [1000.0] * 2)
    write_deposits(str(path), Deposits(50, {}, "any", None, [event]))
    components: dict[str, dict] = {pos: {"device": _PAD_DEVICE} for pos in positions}
    components["source"] = {"name": "Sr90", "nuclides": [[38, 90], [39, 90]]}
    (path.parent / "node.json").write_text(
        json.dumps({"inputs": {"components": components}})
    )
    for seed, pos in enumerate(positions):
        for stage in ("current", "readout", "digitizer", "trigger", "reconstruction"):
            nodes[f"{stage}.{pos}"] = pos
        _position(folder, nodes, pos, 1.0, 1, seed=seed)
        with h5py.File(_positioned_slice(folder, nodes, f"trigger.{pos}"), "w") as file:
            file.attrs.update(
                events_seen=1,
                mode="edge",
                source="CH1",
                slope="falling",
                level_V=-0.002,
            )
            file["event"], file["trigger_time"] = [0], [0.0]
    return folder, nodes


def test_missing_recorded_trigger_cannot_erase_a_coincidence(tmp_path) -> None:
    folder, nodes = _two_scopes(tmp_path / "timeres")
    _positioned_slice(folder, nodes, "trigger.dut").unlink()
    with pytest.raises(FileNotFoundError, match=r"trigger\.dut\.h5"):
        write_point([(folder, nodes)], tmp_path / "out")


def test_trigger_levels_keep_the_job_index_after_an_empty_job(tmp_path) -> None:
    folder, nodes = _two_scopes(tmp_path / "timeres")
    empty = {"deposit": "empty"}
    path = _positioned_slice(folder, empty, "deposit")
    write_deposits(str(path), Deposits(50, {}, "any", None, []))
    record = _positioned_slice(folder, nodes, "deposit").parent / "node.json"
    (path.parent / "node.json").write_text(record.read_text())

    write_point([(folder, empty), (folder, nodes)], tmp_path / "out")

    stages = json.loads((tmp_path / "out" / "result.json").read_text())[
        "trigger_stages"
    ]
    assert stages["trigger"]["level_V"] == {
        "ref": [None, -0.002],
        "dut": [None, -0.002],
    }
    assert stages["coincidence_trigger"]["events"] == stages["triggered"]["events"] == 1
    with h5py.File(tmp_path / "out" / "trigger_stages.h5") as file:
        assert file["triggered"][()].tolist() == [[1, 0]]


def _coincidence_point(folder, level_b=-0.002, source=None, window_s=1e-8):
    """A job of positions a and b triggered by a alone: events 0-3 seen, a
    crossed in 0-2, b in 0 and 2; recorded 0-2. b missed 2 and 3."""
    seed = folder / "seed_1"
    seed.mkdir(parents=True)
    nodes = {**_positioned_nodes(seed), "trigger": "trig_shared"}
    dep_path = _positioned_slice(seed, nodes, "deposit")
    write_deposits(
        str(dep_path),
        Deposits(100, {}, "any", None, [
            EventDeposits(n, ["Device"], [0.0], [0.0], [1.0], [0.0], [0.1], [1000.0]) for n in range(4)
        ], generated_fraction=0.25),
    )
    source = source or {"name": "Sr90", "nuclides": [[38, 90], [39, 90]], "activity": 3.7e7}
    (dep_path.parent / "node.json").write_text(
        json.dumps(
            {
                "inputs": {
                    "components": {
                        "a": {"device": _PAD_DEVICE},
                        "b": {"device": _PAD_DEVICE},
                        "source": source,
                    }
                }
            }
        )
    )
    _position(seed, nodes, "a", 1.0, 4, seed=4)
    _position(seed, nodes, "b", 1.0, 4, seed=5, noise=(2, 3))
    trig_dir = seed / "nodes" / "trigger" / "trig_shared"
    trig_dir.mkdir(parents=True)
    for pos, single, level in (("a", [0, 1, 2], -0.002), ("b", [0, 2], level_b)):
        with h5py.File(trig_dir / f"trigger.{pos}.h5", "w") as file:
            file.attrs.update(events_seen=4, mode="coincidence", require="a", slope="falling", level_V=level, coincidence_window_s=window_s)
            file["event"], file["trigger_time"] = [0, 1, 2], [0.0, 0.0, 0.0]
            file["seen_event"], file["slot_event"], file["coincidence_event"] = [0, 1, 2, 3], single, [0, 2]
    return seed, nodes


def test_single_triggers_use_positive_deposits_per_job(tmp_path):
    jobs = [_coincidence_point(tmp_path / name) for name in ("first", "second")]
    # b triggers on 0 and 2 in each job. Only the first job has a positive
    # deposit at b in event 2, whose digitized trace contains noise alone.
    for index, (seed, chain) in enumerate(jobs):
        with h5py.File(_positioned_slice(seed, chain, "deposit"), "r+") as data:
            data["detector"][:] = [b"a", b"a", b"b" if index == 0 else b"a", b"a"]
            data.attrs["edep_min.b"] = 0.2  # 0.1 MeV falls below the cut but counts as S.
    write_point(jobs, tmp_path / "out")
    result = json.loads((tmp_path / "out" / "result.json").read_text())
    singles = result["trigger_stages"]["single_trigger"]
    assert (singles["b"]["S"], singles["b"]["B"], singles["b"]["events"]) == (1, 3, 4)
    assert (singles["a"]["S"], singles["a"]["B"], singles["a"]["events"]) == (5, 1, 6)


def test_missing_recorded_trigger_in_a_shared_node_is_an_error(tmp_path) -> None:
    job = _coincidence_point(tmp_path)
    folder, nodes = job
    (folder / "nodes" / "trigger" / nodes["trigger"] / "trigger.b.h5").unlink()
    with pytest.raises(FileNotFoundError, match=r"trigger\.b\.h5"):
        write_point([job], tmp_path / "out")


# Deliberate changes: trigger_stages omits generated_events or coincidence_event,
# per_event_hz skips nuclides/fraction, or triggered takes the coincidence of all.
def test_trigger_stages_and_their_rates_from_coincidence_node(tmp_path) -> None:
    write_point([_coincidence_point(tmp_path)], tmp_path / "out")
    res = json.loads((tmp_path / "out" / "result.json").read_text())
    w = 3.7e7 * 2 * 0.25 / 100
    ts = res["trigger_stages"]
    assert ts["before_trigger"]["events"] == 4 and ts["before_trigger"]["rate_hz"] == pytest.approx(w * 4)
    assert ts["single_trigger"]["a"]["events"] == 3 and ts["single_trigger"]["b"]["events"] == 2
    assert ts["coincidence_trigger"]["events"] == 2 and ts["coincidence_trigger"]["rate_hz"] == pytest.approx(w * 2)
    assert ts["triggered"]["events"] == 3 and ts["triggered"]["rate_hz"] == pytest.approx(w * 3)
    assert "landau" in res["positions"]["a"] and "landau" in res["positions"]["b"]
    with h5py.File(tmp_path / "out" / "trigger_stages.h5", "r") as hf:
        assert hf["before_trigger"][:, 1].tolist() == [0, 1, 2, 3]
        assert hf["single_trigger/a"][:, 1].tolist() == [0, 1, 2]
        assert hf["coincidence_trigger"][:, 1].tolist() == [0, 2]
        assert hf["triggered"][()].tolist() == [[0, 0], [0, 1], [0, 2]]


# Deliberate change, red: each analysis of each position decodes the
# deposit.h5 of every job again, twelve times a job for two positions.
def test_a_point_of_two_positions_decodes_each_deposit_file_once(tmp_path, monkeypatch) -> None:
    jobs = [_coincidence_point(tmp_path / "one"), _coincidence_point(tmp_path / "two", level_b=-0.003)]
    deposit_paths = [ana.slice_file(folder, job_nodes, "deposit") for folder, job_nodes in jobs]
    expected_a = energy_spread(event_energies(deposit_paths, position="a"))
    expected_b = energy_spread(event_energies(deposit_paths, position="b"))
    calls: collections.Counter[str] = collections.Counter()

    def counted(path):
        calls[str(path)] += 1
        return read_deposits(path)

    for name, module in list(sys.modules.items()):
        if name.startswith("raser") and getattr(module, "read_deposits", None) is read_deposits:
            monkeypatch.setattr(module, "read_deposits", counted)
    write_point(jobs, tmp_path / "out")

    assert calls == {str(path): 1 for path in deposit_paths}
    positions = json.loads((tmp_path / "out" / "result.json").read_text())["positions"]
    assert positions["a"]["deposited_energy"] == expected_a
    assert positions["b"]["deposited_energy"] == expected_b


# Deliberate change: the level of b the larger of its trigger level and the
# amplitude threshold though the logic is "a" alone.
def test_the_trigger_level_of_a_position_outside_the_logic_changes_no_rate(tmp_path) -> None:
    results = []
    for level in (-0.002, -0.020):
        write_point([_coincidence_point(tmp_path / str(level), level_b=level)], tmp_path / str(level) / "out")
        results.append(json.loads((tmp_path / str(level) / "out" / "result.json").read_text()))
    low, high = results

    assert low["trigger_stages"]["triggered"] == high["trigger_stages"]["triggered"]
    assert low["positions"]["b"]["timing"]["windows"] == high["positions"]["b"]["timing"]["windows"]
    assert low["timing"]["false_hits"]["b"] == high["timing"]["false_hits"]["b"]
    assert low["timing"]["false_hits"]["b"]["level_V"] == {"0": 0.005}
    both = [result["timing"]["event_rates"]["coincidence"]["noise_and_noise_hz"] for result in results]
    assert both[0] == both[1] > 0


# Deliberate change: the branch of a source without an activity removed.
def test_a_source_without_an_activity_tells_why_its_stages_have_no_rate(tmp_path) -> None:
    write_point([_coincidence_point(tmp_path, source={"name": "Sr90", "nuclides": [[38, 90]]})], tmp_path / "out")
    ts = json.loads((tmp_path / "out" / "result.json").read_text())["trigger_stages"]

    assert ts["triggered"] == {"events": 3, "fraction": 0.03}
    assert "activity" in ts["rate_error"]


# Deliberate change: the settings of the first job taken for all.
def test_jobs_triggered_with_other_windows_are_an_error(tmp_path) -> None:
    jobs = [_coincidence_point(tmp_path / str(window), window_s=window) for window in (2e-9, 5e-9)]

    for order in (jobs, jobs[::-1]):
        with pytest.raises(ValueError, match="triggered differently"):
            write_point(order, tmp_path / "out")
        assert not (tmp_path / "out" / "trigger_stages.h5").exists()


# Deliberate change: RESULT_FORM stays 7 (reusing stale form-7 analysis without trigger_stages).
def test_analysis_node_of_form_7_is_invalidated_by_the_form_of_now(tmp_path, monkeypatch) -> None:
    assert ana.RESULT_FORM == 17
    root = tmp_path / "work" / "device" / "timeres"
    job = _coincidence_point(root)
    monkeypatch.setattr(ana, "batches", lambda jobs: "seed 1: 1 job")
    monkeypatch.setattr(ana, "jobs_of_points", lambda folder, generation: [("default", {}, [job], [])])
    monkeypatch.setattr(ana, "complete_points", lambda folder, generation: ["default"])
    with monkeypatch.context() as earlier:
        # the point has positions: its form is POSITIONS_FORM
        earlier.setattr(ana, "POSITIONS_FORM", 7)
        ana.collect(root, _generation(root))
    view = _generation(root, view=True) / "analysis"
    assert nodes.read(view.resolve())["inputs"]["form"] == 7
    old = view.resolve()
    stale = json.loads((old / "result.json").read_text())
    stale.pop("trigger_stages", None)
    (old / "result.json").write_text(json.dumps(stale))

    ana.collect(root, _generation(root))

    fresh = view.resolve()
    assert fresh != old
    assert "trigger_stages" in json.loads((fresh / "result.json").read_text())
    assert (fresh / "trigger_stages.h5").is_file()


# Deliberate change: the positions taken from the nodes of the jobs alone, so
# that a point whose jobs all ended at the deposits has one result, not one per
# position.
def test_a_point_whose_jobs_all_recorded_no_event_keeps_its_positions(tmp_path) -> None:
    build_parser()  # registers the workflows, timeres of the positions ref and dut among them
    root = tmp_path / "timeres"
    root.mkdir()
    (root / "config.json").write_text(json.dumps({"workflow": "timeres", "device": "device"}))
    jobs = []
    for index in range(2):
        nodes = {"deposit": _nodes(root, index)["deposit"]}
        write_deposits(str(_slice(root, index, "deposit")), Deposits(50, {}, "any", None, []))
        jobs.append((root, nodes))

    write_point(jobs, tmp_path / "out")

    result = json.loads((tmp_path / "out" / "result.json").read_text())
    assert sorted(result["positions"]) == ["dut", "ref"]
    for position in ("dut", "ref"):
        assert result["positions"][position]["collection"]["events"] == 0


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
    view = _generation(root, view=True) / "analysis"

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

    view = _generation(root, view=True) / "points" / "voltage_300" / "analysis"
    assert view.resolve() != earlier.resolve()
    assert set(json.loads((view / "result.json").read_text())["timing"]["times"]) == {"ToA", "CoG", "CFD20.1", "CFD50"}
    assert (earlier / "result.json").read_text() == left
    rows = json.loads((_generation(root, view=True) / "analysis" / "points.json").read_text())
    assert [sorted(key for key in row if key.startswith("CFD")) for row in rows] == [["CFD20.1", "CFD50"]] * 2
    assert (_generation(root, view=True) / "analysis" / "plots" / "trend.png").is_file()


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

    view = _generation(root, view=True) / "analysis"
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
    views = {
        name: _generation(root, view=True) / "points" / name / "analysis"
        for name in ("voltage_300", "voltage_100")
    }
    results = {name: json.loads((view / "result.json").read_text()) for name, view in views.items()}
    assert {name: result["timing"]["selected"] for name, result in results.items()} == {"voltage_300": 100, "voltage_100": 100}
    assert results["voltage_100"]["reconstruction"]["amplitude_threshold"] == 2.0
    assert views["voltage_300"].resolve() != views["voltage_100"].resolve()  # a node for each point
    assert (views["voltage_100"] / "plots" / "time_difference.png").is_file()
    assert not (_generation(root, view=True) / "voltage_200").exists()
    assert {name: result["deposited_energy"] for name, result in results.items()} == {
        name: {"events": 100, "mean": pytest.approx(0.1), "std": pytest.approx(0.0, abs=1e-12)} for name in ("voltage_300", "voltage_100")
    }
    assert (place / "plots" / "currents.png").exists()
    assert (place / "plots" / "deposited_energy.png").exists()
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
    analysed = [
        (_generation(root, view=True) / "points" / name / "analysis").resolve().name
        for name in ("voltage_300", "voltage_100")
    ]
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

    linked = {
        name: (view / "points" / name / "analysis").resolve()
        for name in ("voltage_300", "voltage_100")
    }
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
    assert os.readlink(root / ".views" / "current") == generation
    first_ids = [(view / "points" / name / "analysis").resolve().name for name in names]
    first_across = (view / "analysis").resolve().name
    assert [
        len(nodes.read(view / "points" / name / "analysis")["inputs"]["jobs"])
        for name in names
    ] == [1, 1]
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

    assert os.readlink(root / ".views" / "current") == generation
    assert [
        (view / "points" / name / "analysis").resolve().name for name in names
    ] == first_ids
    assert (view / "analysis").resolve().name == first_across
    assert [
        len(nodes.read(root / "points" / name / "analysis")["inputs"]["jobs"])
        for name in names
    ] == [1, 1]
    assert [row[2] for row in nodes.read(root / "analysis")["inputs"]["points"]] == first_ids
    assert workflow.publish_latest(root, generation, analysed=True)

    # Also failing during across writing keeps all single-point links at [1, 1].
    def fail_across(*args, **kwargs):
        raise RuntimeError("injected across writer error")

    monkeypatch.setattr(ana, "write_points", fail_across)
    with pytest.raises(RuntimeError, match="injected across writer error"):
        ana.collect(root, generation)

    assert [
        (view / "points" / name / "analysis").resolve().name for name in names
    ] == first_ids
    assert (view / "analysis").resolve().name == first_across
    assert workflow.publish_latest(root, generation, analysed=True)

    # Once healthy, second collect atomically updates both points and across to [2, 2].
    monkeypatch.undo()
    monkeypatch.setattr(ana, "batches", lambda jobs: f"seed 1: {len(jobs)} jobs")
    monkeypatch.setattr(ana, "complete_points", lambda folder, gen: list(names))
    monkeypatch.setattr(workflow, "complete_points", lambda folder, gen, pieces=None: list(names))
    monkeypatch.setattr(ana, "jobs_of_points", lambda folder, gen: snapshot(2))

    ana.collect(root, generation)

    second_ids = [
        (view / "points" / name / "analysis").resolve().name for name in names
    ]
    assert second_ids != first_ids
    assert [
        len(nodes.read(root / "points" / name / "analysis")["inputs"]["jobs"])
        for name in names
    ] == [2, 2]
    assert [row[2] for row in nodes.read(root / "analysis")["inputs"]["points"]] == second_ids
    published = json.loads((root / "points.json").read_text())
    assert [published[name]["nodes"]["analysis"] for name in names] == second_ids
    assert workflow.publish_latest(root, generation, analysed=True)


@pytest.mark.parametrize("old_form", [3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15, 16])
def test_the_form_of_now_reanalyses_nodes_written_with_earlier_forms(tmp_path, monkeypatch, old_form: int) -> None:
    assert ana.RESULT_FORM == 17
    root = tmp_path / "work" / "device" / "signal"
    _job(root, "seed_1/0", 1.0, 10, seed=4)
    jobs = [_of(root, "seed_1/0")]
    monkeypatch.setattr(ana, "batches", lambda j: "seed 1: 1 job")
    monkeypatch.setattr(ana, "jobs_of_points", lambda folder, generation: [("default", {}, jobs, [])])
    monkeypatch.setattr(ana, "complete_points", lambda folder, generation: ["default"])

    old_inputs = {"slice": "analysis", "form": old_form, "jobs": sorted(sorted(chain.items()) for _, chain in jobs)}
    old_dir = nodes.node_dir(root, "analysis", nodes.node_of(old_inputs))
    part = nodes.start(old_dir, "analysis", old_inputs, {"code": f"form{old_form}"})
    write_point(jobs, part)
    old_result = json.loads((part / "result.json").read_text())
    del old_result["landau"]
    (part / "result.json").write_text(json.dumps(old_result))
    nodes.finish(part, notes={"error": None})

    ana.collect(root, _generation(root))

    view = (_generation(root, view=True) / "analysis").resolve()
    assert view != old_dir.resolve()
    assert nodes.read(view)["inputs"]["form"] == 17
    landau = json.loads((view / "result.json").read_text())["landau"]
    for quantity in ("charge", "area", "amplitude", "ToT"):
        assert "converged" in landau[quantity] and "credible" not in landau[quantity]


def _ref_dut_job(seed):
    """A job of a timeres chain, positions ref and dut, two events that both
    deposit in each: ref 0.1 and 0.3 MeV, dut 0.7 and 0.5 MeV, 0.8 MeV in
    each event when the positions are summed."""
    nodes = _positioned_nodes(seed, ("ref", "dut"))
    deposit_path = _positioned_slice(seed, nodes, "deposit")
    write_deposits(
        str(deposit_path),
        Deposits(50, {}, "any", None, [
            EventDeposits(
                number, ["ref", "dut"], [0.0, 0.0], [0.0, 0.0], [1.0, 1.0], [0.0, 0.0], energies, [1000.0, 1000.0]
            )
            for number, energies in enumerate(([0.1, 0.7], [0.3, 0.5]))
        ]),
    )
    (deposit_path.parent / "node.json").write_text(
        json.dumps({
            "inputs": {
                "components": {
                    "ref": {"device": _PAD_DEVICE},
                    "dut": {"device": _PAD_DEVICE},
                    "source": {"name": "Sr90", "nuclides": [[38, 90], [39, 90]], "activity": 3.7e7},
                }
            }
        })
    )
    _position(seed, nodes, "ref", 1.0, 2, seed=4)
    _position(seed, nodes, "dut", 1.0, 2, seed=5)
    return seed, nodes


def _no_events(seed, nodes, name):
    """The slice `name` of the job recorded no event: its node without a file."""
    folder = seed / "nodes" / name.split(".")[0] / nodes[name]
    (folder / f"{name}.h5").unlink(missing_ok=True)
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "node.json").write_text(json.dumps({"state": "done", "notes": {"events": 0}}))


def _deposited_means(result):
    return {position: part["deposited_energy"]["mean"] for position, part in result["positions"].items()}


# Deliberate change: _point_result calls event_energies without the position, so each position sums all.
def test_each_position_takes_the_deposited_energy_of_its_own_deposits(tmp_path) -> None:
    job = _ref_dut_job(tmp_path / "seed_1")

    write_point([job], tmp_path / "out")

    positions = json.loads((tmp_path / "out" / "result.json").read_text())["positions"]
    spread = float(np.std([0.1, 0.3], ddof=1))
    assert positions["ref"]["deposited_energy"] == {"events": 2, "mean": pytest.approx(0.2), "std": pytest.approx(spread)}
    assert positions["dut"]["deposited_energy"] == {"events": 2, "mean": pytest.approx(0.6), "std": pytest.approx(spread)}

    folder = tmp_path / "out"
    with (folder / "plots" / "pair_events.csv").open(
        newline="", encoding="utf-8"
    ) as file:
        rows = list(csv.DictReader(file))
    assert [(r["event"], r["coincidence"], r["class"]) for r in rows] == [
        ("0", "", "S"),
        ("1", "", "S"),
    ]
    record = {"stage": "analysis", "state": "done", "inputs": {"coincidence_fit": 2}}
    (folder / "node.json").write_text(json.dumps(record))
    redrawn = ana.redraw(folder, tmp_path / "elsewhere")
    for name in (
        "selection.csv",
        "event_rates.csv",
        "timing_resolution.csv",
        "fit_counts.csv",
        "fit_rounds.csv",
        "pair_events.csv",
        "pair_time_difference_dut_ref.png",
    ):
        assert (redrawn / name).read_bytes() == (folder / "plots" / name).read_bytes()


def test_saved_threshold_scan_matches_the_tables_of_normal_analysis(tmp_path, monkeypatch) -> None:
    root = tmp_path / "timeres"
    seed, chain = _ref_dut_job(root / "seed_1")
    points: list[tuple[str, dict[str, float], list, list]] = []
    for name, level in (("low", -0.002), ("high", -0.004)):
        job = {**chain, "trigger": name}
        folder = seed / "nodes" / "trigger" / name
        folder.mkdir(parents=True)
        for slot in ("dut", "ref"):
            with h5py.File(folder / f"trigger.{slot}.h5", "w") as file:
                file.attrs.update(events_seen=2, mode="coincidence", require="all", slope="falling",
                                  level_V=level if slot == "dut" else -0.003, coincidence_window_s=1e-8)
                file["event"], file["trigger_time"] = [0, 1], [0.0, 0.0]
                for column in ("seen_event", "slot_event", "coincidence_event"):
                    file[column] = [0, 1]
        points.append((name, {"trigger.device.level_V.dut": level}, [(seed, job)], []))
    monkeypatch.setattr(ana, "batches", lambda jobs: "seed 1: 1 job")
    monkeypatch.setattr(ana, "jobs_of_points", lambda *args: points)
    monkeypatch.setattr(ana, "complete_points", lambda *args: ["low", "high"])
    ana.collect(root, _generation(root))
    view = _generation(root, view=True)
    for name in ("low", "high"):
        table = view / "points" / name / "analysis" / "plots" / "pair_events.csv"
        with table.open(newline="", encoding="utf-8") as file:
            rows = list(csv.DictReader(file))
        assert [(r["event"], r["coincidence"], r["both_selected"]) for r in rows] == [
            ("0", "1", "1"),
            ("1", "1", "1"),
        ]
    monkeypatch.setattr(
        ana, "pair_timing", lambda *a, **k: pytest.fail("refitted a completed point")
    )
    ana.collect(root, _generation(root))
    across = view / "analysis"
    assert not (across / "plots" / "pair_events.csv").exists()
    redrawn = ana.redraw(across, tmp_path / "redrawn")
    for name in ("selection.csv", "event_rates.csv", "timing_resolution.csv"):
        assert (redrawn / name).read_bytes() == (across / "plots" / name).read_bytes()


# Deliberate change: the form of a point of several positions stays RESULT_FORM, so the node of summed
# energies is reused.
def test_a_point_of_several_positions_is_not_the_node_of_the_summed_energies(tmp_path, monkeypatch) -> None:
    assert ana.POSITIONS_FORM == ana.RESULT_FORM + 1
    root = tmp_path / "work" / "device" / "timeres"
    names = ("voltage_100", "voltage_300")
    jobs = {name: [_ref_dut_job(root / name / "seed_1")] for name in names}
    points: list[tuple[str, dict[str, float], list, list]] = [
        (name, {"voltage": float(name.split("_")[1])}, jobs[name], []) for name in names
    ]
    monkeypatch.setattr(ana, "batches", lambda j: "seed 1: 1 job")
    monkeypatch.setattr(ana, "jobs_of_points", lambda folder, generation: points)
    monkeypatch.setattr(ana, "complete_points", lambda folder, generation: list(names))
    # the node a version of RESULT_FORM wrote for the first point, each position at 0.8 MeV
    old_inputs = {
        "slice": "analysis",
        "form": ana.RESULT_FORM,
        "jobs": sorted(sorted(chain.items()) for _, chain in jobs[names[0]]),
    }
    old_dir = nodes.node_dir(root, "analysis", nodes.node_of(old_inputs))
    part = nodes.start(old_dir, "analysis", old_inputs, {"code": "summed"})
    write_point(jobs[names[0]], part)
    stale = json.loads((part / "result.json").read_text())
    for position in stale["positions"].values():
        position["deposited_energy"] = {"events": 2, "mean": 0.8, "std": 0.0}
    (part / "result.json").write_text(json.dumps(stale))
    nodes.finish(part, notes={"error": None})
    # the values each histogram draws, by the folder and name of its figure
    drawn: dict[tuple[str, str], list[list[float]]] = {}
    pending: list[list[float]] = []
    hist, save = Axes.hist, figures.save

    def drawing(self, x, *args, **kwargs):
        pending.append(np.asarray(x, dtype=float).tolist())
        return hist(self, x, *args, **kwargs)

    def saving(figure, folder, name):
        drawn[(Path(folder).name, name)] = list(pending)
        pending.clear()
        return save(figure, folder, name)

    monkeypatch.setattr(Axes, "hist", drawing)
    monkeypatch.setattr(figures, "save", saving)

    ana.collect(root, _generation(root))

    # each point draws the energies of its own position [keV], not their sum
    assert drawn[("ref", "deposited_energy")] == [pytest.approx([100.0, 300.0])] * 2
    assert drawn[("dut", "deposited_energy")] == [pytest.approx([700.0, 500.0])] * 2
    views = {
        name: (_generation(root, view=True) / "points" / name / "analysis").resolve()
        for name in names
    }
    assert views[names[0]] != old_dir.resolve()
    for view in views.values():
        assert nodes.read(view)["inputs"]["form"] == ana.POSITIONS_FORM
        assert nodes.read(view)["inputs"]["coincidence_fit"] == 2
        assert (view / "plots" / "pair_events.csv").is_file()
        assert nodes.read(view)["inputs"]["single_trigger_counts"] == 1
        assert _deposited_means(json.loads((view / "result.json").read_text())) == {
            "ref": pytest.approx(0.2), "dut": pytest.approx(0.6),
        }
    across = (_generation(root, view=True) / "analysis").resolve()
    assert [point[2] for point in nodes.read(across)["inputs"]["points"]] == [view.name for view in views.values()]
    for position in ("ref", "dut"):
        assert (across / position / "points.json").is_file()
        assert (across / "plots" / position / "deposited_energy.png").is_file()


def test_a_position_whose_currents_are_missing_is_an_error_without_its_reconstruction(tmp_path) -> None:
    seed, nodes_of_job = _ref_dut_job(tmp_path / "seed_1")
    for name in ("current.dut", "readout.dut", "reconstruction.dut"):
        _no_events(seed, nodes_of_job, name)

    with pytest.raises(FileNotFoundError, match=r"recorded 2 events for dut but left no current\.dut file"):
        write_point([(seed, nodes_of_job)], tmp_path / "out")


def test_events_the_trigger_did_not_record_keep_their_efficiency(tmp_path) -> None:
    seed, nodes_of_job = _ref_dut_job(tmp_path / "seed_1")
    _no_events(seed, nodes_of_job, "reconstruction.dut")

    write_point([(seed, nodes_of_job)], tmp_path / "out")

    dut = json.loads((tmp_path / "out" / "result.json").read_text())["positions"]["dut"]
    assert dut["collection"]["events"] == 2
    assert dut["collection"]["mean"] == pytest.approx(0.9)
    assert dut["timing"]["events"] == 0


@pytest.mark.root
def test_points_side_by_side_with_a_nan_fit_error_are_reused(tmp_path, monkeypatch) -> None:
    """A finite timing width whose fit gives no error is written as NaN by the
    default analysis; the node that holds it is the one a later collect uses."""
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
    write_points = ana.write_points

    def without_error(done, results, folder):
        write_points(done, results, folder)
        rows = json.loads((folder / "points.json").read_text())
        rows[1]["CFD50"]["sigma_error"] = float("nan")
        (folder / "points.json").write_text(json.dumps(rows))

    monkeypatch.setattr(ana, "write_points", without_error)
    ana.collect(root, _generation(root))
    place = (_generation(root, view=True) / "analysis").resolve()
    assert "NaN" in (place / "points.json").read_text()

    monkeypatch.setattr(ana, "write_points", write_points)
    # the same points: the node that is there, NaN and all
    ana.collect(root, _generation(root))
    assert (_generation(root, view=True) / "analysis").resolve() == place
    assert "NaN" in (place / "points.json").read_text()


def test_rates_use_the_full_decay_exposure_of_replayed_jobs(tmp_path):
    jobs = []
    for index, probability in enumerate((0.025, 0.05)):
        job = _coincidence_point(tmp_path / str(index))
        path = _positioned_slice(job[0], job[1], "deposit")
        with h5py.File(path, "r+") as data:
            del data.attrs["generated_fraction"]
            data.attrs["emission_probability"] = probability
        jobs.append(job)
    rate, recorded = ana.rate_of_events(jobs)
    assert rate == pytest.approx(3.7e7 * 2 / (100 / 0.025 + 100 / 0.05))
    assert recorded == 8
    write_point([jobs[0]], tmp_path / "out")
    stages = json.loads((tmp_path / "out" / "result.json").read_text())[
        "trigger_stages"
    ]
    assert stages["triggered"]["rate_hz"] == pytest.approx(3 * 3.7e7 * 2 * 0.025 / 100)


@pytest.mark.parametrize("p", [0.0, -0.0, -0.1, np.nan, np.inf, 1.01])
def test_nonempty_exposure_needs_a_valid_probability(p):
    for samples in ([(100, p)], [(100, p), (100, 0.01)]):
        with pytest.raises(ValueError, match="probability"):
            ana._effective_fraction(samples)
    assert ana._effective_fraction([(0, 0.0), (100, 0.01)]) == 0.01


def test_trigger_stages_require_the_generated_count(tmp_path):
    job = _coincidence_point(tmp_path)
    with h5py.File(_positioned_slice(job[0], job[1], "deposit"), "r+") as data:
        del data.attrs["generated_events"]
    with pytest.raises(KeyError, match="generated_events"):
        ana._write_trigger_stages([job], [], tmp_path, [])
