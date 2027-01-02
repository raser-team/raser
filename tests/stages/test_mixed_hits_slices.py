"""The hits of the reconstruction, position by position: "deposit", "charge"
or "signal", and the slices each of them runs."""

from __future__ import annotations

import json
import shutil
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

from raser.core.current.currents import EventCurrents
from raser.core.current.currents import append_currents
from raser.core.readout.waveforms import EventWaveforms
from raser.core.readout.waveforms import Waveforms
from raser.core.reconstruction import event_table
from raser.core.reconstruction.event_table import EventTable
from raser.core.reconstruction.event_table import read_event_table
from raser.core.reconstruction.event_table import write_event_table
from raser.lifecycle.experiment import REFERENCE
from raser.lifecycle.experiment import Slot
from raser.lifecycle.slices import Shared
from raser.lifecycle import workflow as lifecycle
from raser.stages import chain
from raser.stages import reconstruction
from raser.stages.analysis import point_tables
from raser.stages.files import output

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
        "current.a1", "readout.a1", "current.a2",
        "digitizer.a1", "trigger.a1", "reconstruction.a1", "reconstruction.a2",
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
    before = replace(
        flow,
        slices=tuple(
            replace(piece, version=0) if piece.name == "reconstruction" else piece
            for piece in flow.slices
        ),
    )
    now, then = _nodes(flow), _nodes(before)

    assert now["reconstruction"] != then["reconstruction"]
    assert {name: node for name, node in now.items() if name != "reconstruction"} == {
        name: node for name, node in then.items() if name != "reconstruction"
    }
    # Plain signal reconstruction is version 2 (resistive-layer physical-neighbor
    # clustering and geometric centroids), invalidating older v0/v1 nodes while
    # reusing trigger and every upstream stage.
    plain = Plain.workflow()
    assert all(piece.version == 2 for piece in plain.slices if piece.name == "reconstruction")
    assert {piece.name: piece.version for piece in plain.slices if piece.version} == {
        "current": 3,
        "readout": 9,
        "digitizer": 7,
        "trigger": 2,
        "reconstruction": 2,
    }
    for prior in (0, 1):
        plain_before = replace(
            plain,
            slices=tuple(
                replace(piece, version=prior) if piece.name == "reconstruction" else piece
                for piece in plain.slices
            ),
        )
        plain_now, plain_then = _nodes(plain), _nodes(plain_before)
        assert plain_now["reconstruction"] != plain_then["reconstruction"]
        assert {name: node for name, node in plain_now.items() if name != "reconstruction"} == {
            name: node for name, node in plain_then.items() if name != "reconstruction"
        }


@pytest.mark.parametrize("stage", ["digitizer", "trigger"])
def test_a_plain_digitizer_or_trigger_is_not_taken_from_a_node_of_the_former_format(stage) -> None:
    flow = Plain.workflow()
    before = replace(
        flow,
        slices=tuple(replace(piece, version=0) if piece.name == stage else piece for piece in flow.slices),
    )
    now, then = _nodes(flow), _nodes(before)

    downstream = {"digitizer": ("digitizer", "trigger", "reconstruction"), "trigger": ("trigger", "reconstruction")}[stage]
    for name in downstream:
        assert now[name] != then[name], name
    # The readout and every stage above it are taken again.
    assert {name: node for name, node in now.items() if name not in downstream} == {
        name: node for name, node in then.items() if name not in downstream
    }


# Deliberate mistake that turns this red: the deposit reconstruction of an
# experiment that declares hits back at version 0, as before it counted the
# clusters within the saved slot energy window.
def test_a_declared_deposit_reconstruction_is_not_taken_from_a_node_written_before_its_energy_windows() -> None:
    flow = lifecycle.of_run(Single.workflow(), {"reconstruction.hits": "deposit"})
    before = replace(
        flow,
        slices=tuple(
            replace(piece, version=0) if piece.name == "reconstruction" else piece
            for piece in flow.slices
        ),
    )
    now, then = _nodes(flow), _nodes(before)

    assert now["reconstruction"] != then["reconstruction"]
    assert {name: node for name, node in now.items() if name != "reconstruction"} == {
        name: node for name, node in then.items() if name != "reconstruction"
    }
    # Position by position: the "deposit" table changed, the "charge" one did not.
    versions = {name: piece.version for name, piece in _of(chain.expand(DEVICES, hits=MIXED)).items()}
    assert (versions["reconstruction.b1"], versions["reconstruction.a2"]) == (1, 0)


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


# Deliberate mistake that turns this red: the version of the slice left out
# of what run.json records it reads, so the run takes the old marks.
def test_a_run_written_before_the_2d_clusters_runs_its_signal_reconstruction_again(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """One 4 x 4 pixel device, hits from the waveforms: a run with the
    reconstruction at version 0, then the same config and seed at version 1.
    Stand-ins write the deposits, the currents and the waveforms."""
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(lifecycle, "_commit", lambda: "abc")
    from raser.supports import seeding

    monkeypatch.setattr(seeding, "seed_generators", lambda seed: None)
    (tmp_path / "Pixel").mkdir()
    (tmp_path / "Pixel" / "device.json").write_text(json.dumps(_pixel_device("Pixel")))
    ran: list[str] = []

    def deposits(kwargs, slots=None) -> None:
        from raser.core.deposit.deposits import Deposits, EventDeposits, write_deposits

        ran.append("deposit")
        event = EventDeposits(0, ["Pixel"], [30.0], [80.0], [25.0], [1e-9], [0.05], pairs=[20000.0])
        write_deposits(output(kwargs, "deposit"), Deposits(1, {}, "any", None, [event]))

    def currents(kwargs, device=None, position=None, name=None) -> None:
        ran.append("current")
        charge = np.zeros(16)
        charge[[5, 9]] = -20000 * 1.602176634e-19 * np.array([0.8, 0.2])  # pixel (1, 1) and its +x neighbour
        append_currents(
            output(kwargs, "current"), [f"p{k}" for k in range(16)], 1e-10,
            EventCurrents(0, 1e-9, np.zeros((16, 1)), charge, 20000.0),
        )

    def carry(name, source):
        def run(kwargs, device=None, position=None, slice_name=None) -> None:
            ran.append(name)
            shutil.copy(output(kwargs, source), output(kwargs, name))
        return run

    def triggered(kwargs, device=None, position=None, name=None) -> None:
        ran.append("trigger")
        Path(output(kwargs, "trigger")).write_bytes(b"")

    def recorded_waveforms(digitizer_path, trigger_path, amplitudes=(), slot=None, edge=None) -> tuple[Waveforms, bool]:
        from raser.core.current.currents import read_currents

        held = read_currents(digitizer_path)
        triangle = np.array([0, 0, 1, 2, 3, 4, 5, 4, 3, 2, 1, 0, 0], dtype=float) / 5
        events = [
            EventWaveforms(r.event, 1e-9, np.outer(-r.charge / FC * 1e-3, triangle), list(held.electrodes))
            for r in held.events
        ]
        return Waveforms(list(held.electrodes), 1e-10, events, ["rising"] * 16, 2e-10), True

    monkeypatch.setattr(chain, "_deposits", deposits)
    monkeypatch.setattr(chain, "_currents", currents)
    monkeypatch.setattr(chain, "_waveforms", carry("readout", "current"))
    monkeypatch.setattr(chain, "_digitized", carry("digitizer", "readout"))
    monkeypatch.setattr(chain, "_triggered", triggered)
    monkeypatch.setattr(event_table, "recorded_waveforms", recorded_waveforms)
    tabulated = event_table.tabulate

    def tabulate(*args, **kw):
        ran.append("reconstruction")
        return tabulated(*args, **kw)

    monkeypatch.setattr(event_table, "tabulate", tabulate)
    field = tmp_path / "fields" / "field" / "nodes" / "standin"
    field.mkdir(parents=True)

    def held(piece, versions):
        if piece.shared is not None:
            return replace(
                piece,
                run=lambda options: {"field": str(field)},
                shared=Shared(ready=lambda o, f: field, start=lambda k, o, f: None, stamp=lambda o, f: "stand-in"),
            )
        return replace(piece, version=versions[piece.name]) if piece.name in versions else piece

    real = Single.workflow()

    def at(version, **extra):
        versions = {"reconstruction": version, **extra}
        flow = replace(
            real,
            slices=tuple(held(piece, versions) for piece in real.slices),
            reslice=lambda options: tuple(held(piece, versions) for piece in real.reslice(options)),
        )
        monkeypatch.setitem(lifecycle.WORKFLOWS, flow.name, flow)
        return flow

    settings = {
        **dict.fromkeys(real.keys),
        "field.mode": "full", "deposit.g4setup": "device_alone", "deposit.require": "any",
        "deposit.events_per_job": 1, "deposit.generated_limit": 1000, "deposit.fano": True, "deposit.plots": 0,
        "current.plots": 0, "readout.amplifier": "Termination50", "readout.pre_window_ns": 15.0,
        "readout.small_signal": False,
        "readout.amplifier_temperature_K": 300.15,
        "readout.max_post_window_ns": 1000.0, "digitizer.device": "MXR608A", "digitizer.sampling_rate_GSps": 16,
        "digitizer.full_scale_V": 0.04, "digitizer.offset_V": -0.01, "digitizer.plots": 0, "trigger.device": None,
        "reconstruction.threshold": 0.3, "reconstruction.amplitude_threshold": 1.0,
        "reconstruction.fractions": [0.5], "reconstruction.hits": "signal",
    }
    folder = tmp_path / real.name
    folder.mkdir()
    config = lifecycle.written_config(real, {"workflow": real.name, "device": "Pixel", "set": settings, "scan": {}})
    (folder / "config.json").write_text(json.dumps(config))
    kwargs = {"det_name": "Pixel", "jobs": None, "batch": False, "mem": 1, "seed": 1, "dry_run": False,
              "_entry_command_prefix": (real.name,)}

    before = at(0)
    lifecycle.execute(before, dict(kwargs))
    assert ran == ["deposit", "current", "readout", "digitizer", "trigger", "reconstruction"]
    first = json.loads((folder / "runs" / "default" / "seed_1" / "run.json").read_text())
    old = {
        name: node
        for name, (_, node) in lifecycle.job_nodes(replace(before, slices=before.reslice(first["options"])), first, 0).items()
    }
    ran.clear()

    now = at(1)
    lifecycle.execute(now, dict(kwargs))
    assert ran == ["reconstruction"]
    record = json.loads((folder / "runs" / "default" / "seed_1" / "run.json").read_text())
    planned = lifecycle.job_nodes(replace(now, slices=now.reslice(record["options"])), record, 0)
    assert {name: node for name, (_, node) in planned.items() if name != "reconstruction"} == {
        name: node for name, node in old.items() if name != "reconstruction"
    }
    assert planned["reconstruction"][1] != old["reconstruction"]
    table = read_event_table(folder / "nodes" / "reconstruction" / planned["reconstruction"][1] / "reconstruction.h5")
    assert {"clusters", "cluster_x", "cluster_y", "cluster_pixels", "cluster_seed"} <= set(table.columns)
    assert table.columns["clusters"].tolist() == [1]
    assert lifecycle.complete_points(folder) == ["default"]

    # Raising only an upstream slice version must rerun downstream slices too.
    ran.clear()
    prev = {name: node for name, (_, node) in planned.items()}
    bumped = at(1, trigger=_of(real.slices)["trigger"].version + 1)
    lifecycle.execute(bumped, dict(kwargs))
    assert ran == ["trigger", "reconstruction"]
    record2 = json.loads((folder / "runs" / "default" / "seed_1" / "run.json").read_text())
    planned2 = lifecycle.job_nodes(replace(bumped, slices=bumped.reslice(record2["options"])), record2, 0)
    assert {name: node for name, (_, node) in planned2.items() if name not in {"trigger", "reconstruction"}} == {
        name: node for name, node in prev.items() if name not in {"trigger", "reconstruction"}
    }
    assert planned2["trigger"][1] != prev["trigger"]
    assert planned2["reconstruction"][1] != prev["reconstruction"]
    assert lifecycle.complete_points(folder) == ["default"]

    # A stale done mark recording an older node ID must be invalidated on rerun.
    ran.clear()
    shutil.rmtree(folder / "nodes" / "reconstruction" / planned2["reconstruction"][1])
    (folder / "runs" / "default" / "seed_1" / "batch" / "reconstruction_0.done").write_text(
        json.dumps({"node": prev["reconstruction"]})
    )
    lifecycle.execute(bumped, dict(kwargs))
    assert ran == ["reconstruction"]
    assert (folder / "nodes" / "reconstruction" / planned2["reconstruction"][1] / "node.json").is_file()
    assert lifecycle.complete_points(folder) == ["default"]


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

    table = event_table.tabulate(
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

    event_table.tabulate(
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

    event_table.tabulate(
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


def test_deposit_hits_of_aliased_single_position_and_empty_sibling_do_not_miss_or_leak(
    tmp_path: Path,
) -> None:
    from raser.supports.components import load_component
    from raser.core.deposit.deposits import Deposits
    from raser.core.deposit.deposits import EventDeposits
    from raser.core.deposit.deposits import write_deposits
    from raser.lifecycle.experiment import REFERENCE
    from raser.lifecycle.experiment import Slot
    from raser.stages import deposit

    class SingleAlias(chain.Chain):
        name = "single_alias"
        application = True
        own_keys = ("reconstruction.hits",)
        analysis = None
        devices = {"ref": Slot(REFERENCE, "pCT_tracker", positions=("front",))}

    class PairWithSlotName(SingleAlias):
        name = "pair_with_slot_name"
        devices = {"ref": Slot(REFERENCE, "pCT_tracker", positions=("ref", "rear"))}

    def run_slice(wf, labelled: str, target: str, folder: Path) -> list[int]:
        slices = wf.reslice({"reconstruction.hits": "deposit"})
        files = {"ref": {"device": load_component("device", "pCT_tracker")[1]}}
        kw: dict[str, object] = {"_files": files, "det_name": None}
        placed = deposit.detectors(kw, slot_to_device=slices[0].run.keywords["slot_to_device"])
        folder.mkdir(parents=True, exist_ok=True)
        write_deposits(
            folder / "deposit.h5",
            Deposits(
                1,
                dict.fromkeys(placed, (None, None)),
                "any",
                None,
                [EventDeposits(0, [labelled], [137.3], [111.1], [10.0], [0.0], [0.05], [100.0])],
            ),
        )
        kw["_node_paths"] = dict.fromkeys(("deposit", target), str(folder))
        next(piece for piece in slices if piece.name == target).run(kw)
        return read_event_table(str(folder / f"{target}.h5")).columns["clusters"].tolist()

    assert run_slice(SingleAlias.workflow(), "front", "reconstruction", tmp_path / "alias") == [1]
    assert run_slice(PairWithSlotName.workflow(), "ref", "reconstruction.rear", tmp_path / "pair") == []

    # Single tested device with an aliased position name uses ONE ("Device") in deposit and downstream.
    tested_slices = chain.expand({"Device": (None, ["front"])}, hits="deposit")
    tested_dir = tmp_path / "tested_alias"
    tested_dir.mkdir(parents=True, exist_ok=True)
    comp = load_component("device", "pCT_tracker")[1]
    tested_kw = {"_files": {"device": comp}, "det_name": "pCT_tracker", "_node_paths": dict.fromkeys(("deposit", "reconstruction"), str(tested_dir))}
    placed_tested = deposit.detectors(tested_kw, **getattr(tested_slices[0].run, "keywords", {}))
    assert list(placed_tested) == ["Device"]
    write_deposits(
        tested_dir / "deposit.h5",
        Deposits(1, dict.fromkeys(placed_tested, (None, None)), "any", None, [EventDeposits(0, ["Device"], [137.3], [111.1], [10.0], [0.0], [0.05], [100.0])]),
    )
    next(piece for piece in tested_slices if piece.name == "reconstruction").run(tested_kw)
    assert read_event_table(str(tested_dir / "reconstruction.h5")).columns["clusters"].tolist() == [1]
