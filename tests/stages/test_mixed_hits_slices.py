"""The hits of the reconstruction, position by position: "deposit", "charge"
or "signal", and the slices each of them runs."""

from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

from raser.core.current.currents import EventCurrents
from raser.core.current.currents import append_currents
from raser.core.readout.waveforms import EventWaveforms
from raser.core.readout.waveforms import Waveforms
from raser.core.reconstruction.event_table import EventTable
from raser.core.reconstruction.event_table import read_event_table
from raser.core.reconstruction.event_table import write_event_table
from raser.lifecycle.experiment import REFERENCE
from raser.lifecycle.experiment import Slot
from raser.lifecycle import workflow as lifecycle
from raser.stages import chain
from raser.stages import reconstruction
from raser.stages.analysis.timing import point_tables

DEVICES = {"A": ("devA", ["a1", "a2"]), "B": ("devB", ["b1"])}
MIXED = {"a1": "signal", "a2": "charge", "b1": "deposit"}
THRESHOLDS = {"reconstruction.charge_threshold_fC": 0.5, "reconstruction.seed_charge_threshold_fC": 2.0}
FC = 1e-15  # C


def _of(pieces) -> dict:
    return {piece.name: piece for piece in pieces}


# Deliberate mistake that turns this red: the current of a "charge" position
# left out, or the readout of one put in.
def test_each_position_runs_the_slices_of_its_own_hits() -> None:
    pieces = _of(chain.expand(DEVICES, hits=MIXED))

    assert list(pieces) == [
        "deposit",
        "field.A",
        "current.a1", "readout.a1", "digitizer.a1", "trigger.a1", "reconstruction.a1",
        "current.a2", "reconstruction.a2",
        "reconstruction.b1",
    ]  # fmt: skip
    assert pieces["reconstruction.a1"].needs == ("trigger.a1", "digitizer.a1")
    assert pieces["reconstruction.a2"].needs == ("current.a2",)
    assert pieces["current.a2"].needs == ("deposit", "field.A")
    assert pieces["reconstruction.b1"].needs == ("deposit",)
    # B takes all its hits from the deposits: it solves no field
    assert "field.B" not in pieces
    assert {piece.run.keywords["hits"] for name, piece in pieces.items() if name.startswith("reconstruction.")} == {
        "signal",
        "charge",
        "deposit",
    }


# Deliberate mistake that turns this red: every reconstruction reading the
# keys of all three hits.
def test_a_position_reads_the_settings_of_its_own_hits_only() -> None:
    pieces = _of(chain.expand(DEVICES, hits=MIXED))

    signal, charge, deposit = (set(pieces[f"reconstruction.{at}"].keys) for at in ("a1", "a2", "b1"))
    assert {"reconstruction.threshold", "reconstruction.fractions"} <= signal
    assert not set(chain.CHARGE_KEYS) & signal
    assert set(chain.CHARGE_KEYS) <= charge and "reconstruction.threshold" not in charge
    assert deposit == {"reconstruction.hits", "reconstruction.b1.hits"}


def test_an_experiment_that_declares_no_hits_runs_the_whole_chain_as_always() -> None:
    pieces = chain.expand(DEVICES)
    assert [piece.name for piece in pieces if piece.name.startswith("field.")] == ["field.A", "field.B"]
    for piece in pieces:
        if piece.name.startswith("reconstruction."):
            assert "reconstruction.hits" not in piece.keys
            assert getattr(piece.run, "keywords", {}).get("hits") is None
    assert [piece.name for piece in chain.expand()] == [piece.name for piece in chain.SLICES]


# Deliberate mistake that turns this red: a position's null taken as "signal"
# rather than the hits of the experiment.
def test_a_null_position_hits_takes_the_experiments() -> None:
    reslice = chain._by_hits(DEVICES)
    pieces = _of(
        reslice({"reconstruction.hits": "deposit", "reconstruction.a1.hits": None, "reconstruction.a2.hits": "charge", **THRESHOLDS})
    )
    assert pieces["reconstruction.a1"].needs == ("deposit",)
    assert pieces["reconstruction.a2"].needs == ("current.a2",)
    assert pieces["reconstruction.b1"].needs == ("deposit",)


@pytest.mark.parametrize(
    "options, match",
    [
        ({"reconstruction.hits": "pixels"}, "reconstruction.hits = 'pixels'"),
        ({"reconstruction.hits": None}, "reconstruction.hits = None"),
        ({"reconstruction.hits": "signal", "reconstruction.b1.hits": "waveform"}, "reconstruction.b1.hits = 'waveform'"),
        ({"reconstruction.hits": "charge"}, "config.json has no reconstruction.charge_threshold_fC"),
        (
            {"reconstruction.hits": "charge", **THRESHOLDS, "reconstruction.charge_threshold_fC": 0.0},
            "charge_threshold_fC = 0.0: above zero",
        ),
        (
            {"reconstruction.hits": "deposit", "reconstruction.a2.hits": "charge", **THRESHOLDS,
             "reconstruction.seed_charge_threshold_fC": 0.4},
            "seed_charge_threshold_fC = 0.4: not below",
        ),
        (
            {"reconstruction.hits": "charge", **THRESHOLDS, "reconstruction.charge_threshold_fC": True},
            "a finite number of fC",
        ),
    ],
)
def test_hits_and_charge_thresholds_out_of_place_are_refused(options, match) -> None:
    with pytest.raises(ValueError, match=match):
        chain._by_hits(DEVICES)(options)


def test_thresholds_of_no_charge_position_are_not_checked() -> None:
    pieces = chain._by_hits(DEVICES)({"reconstruction.hits": "deposit"})
    assert [piece.name for piece in pieces] == ["deposit", "reconstruction.a1", "reconstruction.a2", "reconstruction.b1"]


class Tracker(chain.Chain):
    name = "mixed_tracker"
    devices = {"dut": Slot(positions=("front", "rear")), "ref": Slot(REFERENCE, "refpix")}
    own_keys = ("reconstruction.hits",)
    analysis = None


class Plain(chain.Chain):
    name = "plain_tracker"


class Single(chain.Chain):
    name = "single_tracker"
    own_keys = ("reconstruction.hits",)
    analysis = None


# Deliberate mistake that turns this red: build adds hits_keys_of to the keys
# and not to the nullable.
def test_an_experiment_that_declares_hits_holds_the_settings_of_each_position() -> None:
    workflow = Tracker.workflow()
    own = ("reconstruction.front.hits", "reconstruction.rear.hits", "reconstruction.ref.hits")
    assert set(own) | set(chain.CHARGE_KEYS) <= set(workflow.keys)
    assert set(own) | set(chain.CHARGE_KEYS) <= set(workflow.nullable)

    single = Single.workflow()
    assert set(chain.CHARGE_KEYS) <= set(single.keys)
    assert not any(key.endswith(".hits") and key != "reconstruction.hits" for key in single.keys)
    assert not set(chain.CHARGE_KEYS) & set(Plain.workflow().keys)


def _nodes(flow) -> dict:
    """slice -> node of job 0 of a run of `flow` that read nothing scanned."""
    reads: dict[str, dict[str, dict]] = {piece.name: {"options": {}, "files": {}, "axes": {}} for piece in flow.slices}
    return {name: node for name, (_, node) in lifecycle.job_nodes(flow, {"seed": 1, "slices": reads}, 0).items()}


# Deliberate mistake that turns this red: the signal reconstruction of an
# experiment that declares hits built with version 0, as before it held 2D clusters.
def test_a_declared_signal_reconstruction_is_not_taken_from_a_node_written_before_its_2d_clusters() -> None:
    flow = lifecycle.of_run(Single.workflow(), {"reconstruction.hits": "signal"})
    before = replace(flow, slices=tuple(replace(piece, version=0) for piece in flow.slices))
    now, then = _nodes(flow), _nodes(before)

    assert now["reconstruction"] != then["reconstruction"]
    assert {name: node for name, node in now.items() if name != "reconstruction"} == {
        name: node for name, node in then.items() if name != "reconstruction"
    }
    # An experiment that declares no hits writes the tables it always wrote.
    plain = Plain.workflow()
    assert all(piece.version == 0 for piece in plain.slices)


def _pixel_device(name: str) -> dict:
    return {
        "det_name": name,
        "det_model": "pixel",
        "electrodes": "pixel",
        "x_ele_num": 4,
        "y_ele_num": 4,
        "p_x": 25.0,
        "p_y": 50.0,
        "l_x": 100.0,
        "l_y": 200.0,
        "l_z": 50.0,
        "default_dimension": 2,
        "bias": {"voltage": 100.0},
    }


# Deliberate mistake that turns this red: the thresholds passed on in fC
# rather than C.
def test_charge_hits_of_a_position_are_the_pixels_its_current_collected(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    (tmp_path / "Pixel").mkdir()
    (tmp_path / "Pixel" / "device.json").write_text(json.dumps(_pixel_device("Pixel")))
    electrodes = [f"e{k}" for k in range(16)]
    charge = np.zeros(16)
    charge[5], charge[6] = -3.0 * FC, -1.0 * FC
    append_currents(tmp_path / "current.rear.h5", electrodes, 1e-10, EventCurrents(7, 0.0, np.zeros((16, 1)), charge, 1.0))
    kwargs = {
        "det_name": "Pixel",
        "_files": {"device": _pixel_device("Pixel")},
        "_node_paths": {"current.rear": str(tmp_path), "reconstruction.rear": str(tmp_path)},
        "charge_threshold_fC": 0.5,
        "seed_charge_threshold_fC": 2.0,
    }

    assert reconstruction.run(kwargs, "rear", slot="dut", hits="charge") is None
    table = read_event_table(tmp_path / "reconstruction.rear.h5")
    assert table.hits == "charge"
    assert table.columns["event"].tolist() == [7]
    assert table.columns["cluster_pixels"].tolist() == [2]
    assert table.columns["cluster_x"][0] == pytest.approx(37.5, rel=1e-12, abs=0)
    assert table.columns["cluster_y"][0] == pytest.approx(100.0, rel=1e-12, abs=0)
    assert table.charge_threshold == pytest.approx(0.5 * FC, rel=1e-12, abs=0)

    # a position whose deposits left no current
    kwargs["_node_paths"] = {"current.front": str(tmp_path), "reconstruction.front": str(tmp_path)}
    assert reconstruction.run(kwargs, "front", slot="dut", hits="charge") == {"events": 0}
    assert not (tmp_path / "reconstruction.front.h5").exists()


PIXELS_2X2 = SimpleNamespace(
    det_name="Pixel",
    device_dict={},
    is_strip=False,
    is_pixel=True,
    electrodes="pixel",
    x_ele_num=2,
    y_ele_num=2,
    p_x=25.0,
    p_y=50.0,
    l_x=50.0,
    l_y=100.0,
)
PULSE = np.array([0.0, 0, 2, 4, 6, 8, 10, 8, 6, 4, 2, 0, 0]) * 1e-3  # V, 10 mV at its peak


# Deliberate mistake that turns this red: `pixels` dropped when the stage
# tabulates the waveforms of a pixel device whose hits are "signal".
@pytest.mark.parametrize("pixels", [True, False])
def test_signal_hits_of_a_pixel_device_are_clusters_on_its_array(tmp_path: Path, pixels: bool) -> None:
    names = ["p0", "p1", "p2", "p3"]
    corner = np.zeros((4, len(PULSE)))
    corner[0] = corner[3] = PULSE  # pixels (0, 0) and (1, 1) touch at a corner
    events = [
        EventWaveforms(1, 3e-9, corner, names),
        EventWaveforms(2, 3e-9, np.zeros((4, len(PULSE))), names),
    ]
    waveforms = Waveforms(names, 1e-9, events, ["rising"] * 4, 2e-9)

    table = reconstruction.tabulate(
        waveforms, "digitizer.h5", tmp_path / "reconstruction.h5", 3.0, 5.0, (0.5,), None,
        device=PIXELS_2X2, pixels=pixels,
    )

    if not pixels:
        assert "cluster_x" not in table.columns
        return
    assert table.columns["clusters"].tolist() == [1, 0]
    assert table.columns["selected"].tolist() == [True, False]
    assert table.columns["cluster_pixels"].tolist() == [2, 0]
    assert table.columns["cluster_seed"].tolist() == [0, -1]
    # centres (12.5, 25) and (37.5, 75)
    assert table.columns["cluster_x"][0] == pytest.approx(25.0, rel=1e-12, abs=0)
    assert table.columns["cluster_y"][0] == pytest.approx(50.0, rel=1e-12, abs=0)
    assert read_event_table(tmp_path / "reconstruction.h5").hits == "signal"


PIXELS_3X1 = SimpleNamespace(**{**vars(PIXELS_2X2), "x_ele_num": 3, "y_ele_num": 1, "l_x": 75.0, "l_y": 50.0})


def test_signal_pixels_apart_are_two_clusters_with_no_one_position(tmp_path: Path) -> None:
    names = ["p0", "p1", "p2"]
    apart = np.zeros((3, len(PULSE)))
    apart[0] = apart[2] = PULSE  # pixel 1 between them stays quiet
    waveforms = Waveforms(names, 1e-9, [EventWaveforms(1, 3e-9, apart, names)], ["rising"] * 3, 2e-9)

    reconstruction.tabulate(
        waveforms, "digitizer.h5", tmp_path / "reconstruction.h5", 3.0, 5.0, (0.5,), None,
        device=PIXELS_3X1, pixels=True,
    )

    table = read_event_table(tmp_path / "reconstruction.h5")
    assert table.columns["clusters"].tolist() == [2]
    # an event of two clusters has no one cluster to place
    assert table.columns["cluster_pixels"].tolist() == [0]
    assert table.columns["cluster_seed"].tolist() == [-1]
    assert np.isnan(table.columns["cluster_x"][0])
    assert table.columns["selected"].tolist() == [True]


def test_a_signal_pixel_table_without_events_keeps_its_cluster_columns(tmp_path: Path) -> None:
    names = ["p0", "p1", "p2"]
    waveforms = Waveforms(names, 1e-9, [], ["rising"] * 3, 2e-9)

    reconstruction.tabulate(
        waveforms, "digitizer.h5", tmp_path / "reconstruction.h5", 3.0, 5.0, (0.5,), None,
        device=PIXELS_3X1, pixels=True,
    )

    table = read_event_table(tmp_path / "reconstruction.h5")
    columns = ("clusters", "cluster_x", "cluster_y", "cluster_pixels", "cluster_seed", "selected")
    assert {name: len(table.columns[name]) for name in columns} == dict.fromkeys(columns, 0)
    assert table.hits == "signal"


# Deliberate mistake that turns this red: the check of hits back after the
# check of the edges, which a table of deposits has none of.
@pytest.mark.parametrize("hits", ["deposit", "charge"])
def test_the_timing_of_a_point_refuses_hits_that_are_not_waveforms(tmp_path: Path, hits: str) -> None:
    place = tmp_path / "nodes" / "reconstruction" / "n1" / "reconstruction.p.h5"
    place.parent.mkdir(parents=True)
    columns = {"event": np.array([1]), "selected": np.array([True]), "charge": np.zeros((1, 2))}
    write_event_table(place, EventTable(["p0", "p1"], 0.0, 0.0, (), [], columns, hits=hits))

    with pytest.raises(ValueError, match=f"job 0 in .*: hits = '{hits}'; waveform timing requires hits = 'signal'"):
        point_tables([(tmp_path, {"reconstruction.p": "n1"})], "p")


# Deliberate mistake that turns this red: the deposits of a position taken
# by the label of its slot, as before.
def test_deposit_hits_of_two_positions_of_one_slot_are_the_steps_of_each(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from raser.core.deposit.deposits import Deposits
    from raser.core.deposit.deposits import EventDeposits
    from raser.core.deposit.deposits import write_deposits

    monkeypatch.chdir(tmp_path)
    (tmp_path / "Pixel").mkdir()
    (tmp_path / "Pixel" / "device.json").write_text(json.dumps(_pixel_device("Pixel")))
    steps = EventDeposits(1, ["front", "rear"], [10.0, 80.0], [30.0, 170.0], [5.0, 5.0], [0.0, 0.0], [0.05, 0.05], pairs=[100.0, 100.0])
    write_deposits(str(tmp_path / "deposit.h5"), Deposits(1, {}, "any", None, [steps]))
    kwargs = {
        "det_name": "Pixel",
        "_files": {"device": _pixel_device("Pixel")},
        "_node_paths": {"deposit": str(tmp_path), "reconstruction.front": str(tmp_path), "reconstruction.rear": str(tmp_path)},
    }

    centres = {}
    for position in ("front", "rear"):
        assert reconstruction.run(kwargs, position, slot="dut", hits="deposit") is None
        table = read_event_table(tmp_path / f"reconstruction.{position}.h5")
        assert table.columns["clusters"].tolist() == [1]
        centres[position] = (float(table.columns["cluster_x"][0]), float(table.columns["cluster_y"][0]))
    # pixel (0, 0) and pixel (3, 3) of the 25 x 50 um pitch
    assert centres == {"front": (12.5, 25.0), "rear": (87.5, 175.0)}
