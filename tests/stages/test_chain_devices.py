from __future__ import annotations

import json
import math
import re
import shutil
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from raser.core.device.build_device import Detector
from raser.core.device.build_device import device_json
from raser.core.field.assets import field_pickle_path
from raser.core.field.assets import weighting_contacts
from raser.core.field.reading import Reading
from raser.core.reconstruction.event_table import read_event_table
from raser.lifecycle import jobs
from raser.lifecycle import nodes
from raser.lifecycle import slices
from raser.lifecycle import status
from raser.lifecycle import workflow
from raser.lifecycle.experiment import ONE
from raser.lifecycle.experiment import REFERENCE
from raser.lifecycle.experiment import Slot
from raser.lifecycle.slices import Shared
from raser.lifecycle.slices import Slice
from raser.lifecycle.workflow import Workflow
from raser.lifecycle.workflow import execute
from raser.lifecycle.workflow import written_config
from raser.stages import chain
from raser.stages import field
from raser.stages import stage_commands
from raser.supports.paths import project_root_context
from raser_bench.tct import WORKFLOW as TCT
from raser_bench.timeres import WORKFLOW as TIMERES

DEVICES = {"A": ("devA", ["a1", "a2"]), "B": ("devB", ["b1", "b2"])}
EXAMPLES = Path(__file__).resolve().parents[2] / "src" / "raser" / "templates"


@pytest.fixture
def two(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    """Two devices, A and B, in two positions each; the slices only note that they ran."""
    return _two(tmp_path, monkeypatch)


def _two(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, **expand: Any
) -> dict[str, Any]:
    """The experiment of the fixture `two`, its chain expanded with `expand`;
    "seen" holds the options each slice ran with."""
    monkeypatch.setenv("RASER_PROJECT_PATH", str(tmp_path / "devA"))
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(workflow, "_commit", lambda: "abc")
    monkeypatch.setattr(workflow, "device_json", lambda name: {"det_name": name, "bias": {"voltage": 100.0}})
    monkeypatch.setattr("raser.supports.seeding.seed_generators", lambda seed: None)
    monkeypatch.setattr(
        workflow,
        "_own_process",
        lambda flow, kwargs, words: workflow._run_job(
            flow, {**kwargs, "job_dir": words[-1], "generation": words[words.index("--generation") + 1]}
        ),
    )
    ran: list[str] = []
    seen: dict[str, dict] = {}
    node = tmp_path / "fields" / "field" / "nodes" / "aaaaaaaaaaaa"
    node.mkdir(parents=True)
    ready = Shared(ready=lambda options, files: node, start=lambda kwargs, options, files: None)

    def record(options: dict, name: str) -> None:
        ran.append(name)
        seen[name] = dict(options)

    pieces = tuple(
        replace(
            piece,
            run=lambda options, name=piece.name: record(options, name),
            shared=ready if piece.shared else None,
        )
        for piece in chain.expand(DEVICES, **expand)
    )
    toy = Workflow(
        name="toy",
        keys=chain.keys_of(DEVICES),
        nullable=chain.keys_of(DEVICES),  # the slices only record: no setting of it is read
        in_file=chain.in_file_of(DEVICES),
        slices=pieces,
        devices=DEVICES,
    )
    config = {"workflow": "toy", "device": "devA", "set": dict.fromkeys(toy.keys), "scan": {}}
    root = tmp_path / "devA" / "toy"
    root.mkdir(parents=True)
    (root / "config.json").write_text(json.dumps(config))
    return {"workflow": toy, "ran": ran, "seen": seen, "root": root, "config": config}


def _kwargs(**given: Any) -> dict[str, Any]:
    kwargs: dict[str, Any] = {"det_name": "devA", "jobs": None, "batch": False, "mem": 1, "seed": 1}
    kwargs.update(dry_run=False, _entry_command_prefix=("toy",))
    return {**kwargs, **given}


def test_the_slices_of_two_devices_in_two_positions_each() -> None:
    names = [piece.name for piece in chain.expand(DEVICES)]
    assert names == [
        "deposit",
        "field.A", "current.a1", "readout.a1", "current.a2", "readout.a2",
        "field.B", "current.b1", "readout.b1", "current.b2", "readout.b2",
        "digitizer.a1", "trigger.a1", "reconstruction.a1", "digitizer.a2", "trigger.a2", "reconstruction.a2",
        "digitizer.b1", "trigger.b1", "reconstruction.b1", "digitizer.b2", "trigger.b2", "reconstruction.b2",
    ]
    needs = {piece.name: piece.needs for piece in chain.expand(DEVICES)}
    assert needs["current.b2"] == ("deposit", "field.B") and needs["readout.b2"] == ("current.b2", "field.B")
    # the events a position missed are noise in the windows of the others
    assert needs["digitizer.a1"] == ("readout.a1", "readout.a2", "readout.b1", "readout.b2")


# Deliberate changes: the slices of together left in the order of the
# positions; a digitizer needing its own readout only, a trigger its own
# digitizer only; the seeds of the slices not handed to the slices.
def test_the_positions_of_a_device_run_together_stage_by_stage(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pieces = chain.expand(DEVICES, together=True)
    names = [piece.name for piece in pieces]
    stages = [name.split(".")[0] for name in names]
    order = (
        "deposit",
        "field",
        "current",
        "readout",
        "digitizer",
        "trigger",
        "reconstruction",
    )
    assert stages == sorted(stages, key=order.index)
    needs = {piece.name: piece.needs for piece in pieces}
    assert needs["digitizer.b1"] == ("readout.a1", "readout.a2", "readout.b1", "readout.b2")
    assert needs["trigger.a2"] == ("digitizer.a1", "digitizer.a2")
    assert needs["reconstruction.a2"] == ("trigger.a2", "digitizer.a2")

    toy = _two(tmp_path, monkeypatch, together=True)
    execute(toy["workflow"], _kwargs())
    seen = toy["seen"]
    # what digitizer.a1 reads of the seeds of the others is the seed each ran with
    assert (
        seen["digitizer.a1"]["_slice_seeds"]["digitizer.a2"]
        == seen["digitizer.a2"]["seed"]
    )
    assert seen["digitizer.a2"]["seed"] != seen["digitizer.a1"]["seed"]


def test_another_bias_of_one_device_runs_its_field_and_positions_alone_again(two: dict[str, Any]) -> None:
    execute(two["workflow"], _kwargs())
    two["ran"].clear()

    config = json.loads((two["root"] / "config.json").read_text())
    config["set"]["field.A.voltage"] = 200.0
    (two["root"] / "config.json").write_text(json.dumps(config))
    execute(two["workflow"], _kwargs())

    assert two["ran"] == [
        "field.A", "current.a1", "readout.a1", "current.a2", "readout.a2",
        "digitizer.a1", "trigger.a1", "reconstruction.a1", "digitizer.a2", "trigger.a2", "reconstruction.a2",
        "digitizer.b1", "trigger.b1", "reconstruction.b1", "digitizer.b2", "trigger.b2", "reconstruction.b2",
    ]
    record = json.loads((two["root"] / "runs" / "default" / "seed_1" / "run.json").read_text())
    assert record["files"]["A"]["device"]["bias"]["voltage"] == 200.0
    assert record["files"]["B"]["device"]["bias"]["voltage"] == 100.0


def test_a_scanned_bias_of_one_device_shares_deposits_and_branches_its_own_slices(two: dict[str, Any]) -> None:
    config = json.loads((two["root"] / "config.json").read_text())
    config["scan"] = {"field.A.voltage": [200, 300]}
    (two["root"] / "config.json").write_text(json.dumps(config))

    execute(two["workflow"], _kwargs())

    assert two["ran"].count("deposit") == 1
    assert two["ran"].count("field.B") == 1
    assert two["ran"].count("field.A") == 2
    seeds_a1 = []
    for point in ("A.voltage_200", "A.voltage_300"):
        record = json.loads((two["root"] / "runs" / point / "seed_1" / "run.json").read_text())
        held_in = record["held_in"]
        assert held_in["deposit"] == "" and held_in["field.B"] == ""
        assert held_in["field.A"] == point and held_in["current.a1"] == point
        seeds_a1.append(record["job_seeds"]["0"]["current.a1"])
    assert len(set(seeds_a1)) == 2


def test_a_scan_of_both_devices_shows_every_combination_of_their_values(two: dict[str, Any]) -> None:
    config = json.loads((two["root"] / "config.json").read_text())
    config["scan"] = {"field.A.voltage": [200, 300], "field.B.voltage": [100, 150]}
    (two["root"] / "config.json").write_text(json.dumps(config))

    execute(two["workflow"], _kwargs())

    latest = two["root"] / "points"
    table = json.loads((two["root"] / "points.json").read_text())
    values = sorted((row["values"]["field.A.voltage"], row["values"]["field.B.voltage"]) for row in table.values())
    assert values == [(200, 100), (200, 150), (300, 100), (300, 150)]
    for name in table:
        assert (latest / name / "reconstruction.b2" / "node.json").is_file()
    # the points that share the bias of B share the currents of B, whatever the bias of A
    b1 = {name: (latest / name / "current.b1").resolve() for name in table}
    by_b: dict[float, set[Path]] = {}
    for name, row in table.items():
        by_b.setdefault(row["values"]["field.B.voltage"], set()).add(b1[name])
    assert sorted(len(nodes_of_b) for nodes_of_b in by_b.values()) == [1, 1]
    assert len(set(b1.values())) == 2


def test_raser_status_lists_the_slices_of_every_position(two: dict[str, Any]) -> None:
    execute(two["workflow"], _kwargs())
    folder = two["root"] / "runs" / "default" / "seed_1"

    states = status.folder_states(two["workflow"], folder, json.loads((folder / "run.json").read_text()))

    assert set(states) == {piece.name for piece in two["workflow"].slices}
    assert all(by_state["done"] == [0] for by_state in states.values())


def test_the_field_of_each_device_is_stamped_as_that_device_sees_it(monkeypatch: pytest.MonkeyPatch) -> None:
    from raser.stages import field

    monkeypatch.setattr(field, "stamp", lambda options, files: f"{files['device']['det_name']} at {options.get('voltage')}")
    pieces = {piece.name: piece for piece in chain.expand(DEVICES)}
    files = {"A": {"device": {"det_name": "devA"}}, "B": {"device": {"det_name": "devB"}}}
    options = {"A.voltage": 100.0, "B.voltage": 200.0}

    assert pieces["field.A"].shared.stamp(options, files) == "devA at 100.0"
    assert pieces["field.B"].shared.stamp(options, files) == "devB at 200.0"


# Deliberate mistake that turns this red: `chain._slot_bounds` returning `()`
# so `chain.keys_of` and `chain.expand` omit `deposit.<pos>.edep_min/max`.
def test_the_energy_bound_of_a_slot_is_a_setting_of_the_deposits_of_several_devices() -> None:
    assert "deposit.a1.edep_min" in chain.keys_of(DEVICES) and "deposit.b2.edep_max" in chain.keys_of(DEVICES)
    assert "deposit.a1.edep_min" in chain.expand(DEVICES)[0].keys
    assert not any(key.startswith("deposit.a1.") for key in chain.keys_of({"A": ("devA", ["a1"])}))
    assert not any(key.startswith("deposit.A.") for key in chain.keys_of({"A": ("devA", ["a1"])}))


# Deliberate mistake that turns this red: `chain._slot_bounds` accepting an
# unconfigured slot such as `"deposit.C.edep_min"` instead of rejecting it.
def test_a_slot_the_experiment_does_not_have_is_told_with_its_key(two: dict[str, Any]) -> None:
    config = json.loads((two["root"] / "config.json").read_text())
    config["set"]["deposit.C.edep_min"] = 0.03
    (two["root"] / "config.json").write_text(json.dumps(config))
    with pytest.raises(ValueError, match=r"deposit\.C\.edep_min"):
        execute(two["workflow"], _kwargs())


def _deposit_node(two: dict[str, Any], **given: Any) -> str:
    """The node of the deposits of a fresh run with the settings `given`."""
    shutil.rmtree(two["root"], ignore_errors=True)
    two["root"].mkdir(parents=True)
    config = json.loads(json.dumps(two["config"]))
    config["set"].update(given)
    (two["root"] / "config.json").write_text(json.dumps(config))
    execute(two["workflow"], _kwargs())
    record = json.loads((two["root"] / "runs" / "default" / "seed_1" / "run.json").read_text())
    return str(workflow.job_nodes(two["workflow"], record, 0)["deposit"][1])


# Deliberate mistake that turns this red: moving `deposit.require`,
# `deposit.coincidence_window_ns`, and `_slot_bounds` off the `deposit` slice
# onto a downstream slice so changing them reuses the same deposit node.
def test_the_logic_and_the_bound_of_a_slot_make_new_deposits(two: dict[str, Any]) -> None:
    nodes = [
        _deposit_node(two),
        _deposit_node(two, **{"deposit.require": "a1"}),
        _deposit_node(two, **{"deposit.coincidence_window_ns": 2.5}),
        _deposit_node(two, **{"deposit.b1.edep_min": 0.03}),
    ]
    assert len(set(nodes)) == 4


def _own_analysis(root, generation) -> None:
    """An analysis of nothing: the run is shown once its jobs are done."""
    workflow.publish_latest(root, generation, analysed=False)


class _Analysed(chain.Chain):
    name = "analysed"
    analysis = staticmethod(_own_analysis)


class _Plain(chain.Chain):
    name = "plain"


class Track(chain.Chain):
    """Two pixel slots, the reference a component of the test, the device of
    the command under test; the hits may come from the deposits."""

    name = "pixeltrack"
    devices = {"dut": Slot(), "ref": Slot(REFERENCE, "refpix")}
    own_keys = ("reconstruction.hits", "analysis.plots")
    analysis = staticmethod(_own_analysis)


def _track_config(workflow_, device: str, **settings: Any) -> dict:
    """config.json of a chain in sections, every setting of it, with `settings`."""
    held = {
        "workflow": workflow_.name,
        "device": device,
        "set": {**dict.fromkeys(workflow_.keys), **settings},
        "scan": {},
    }
    return written_config(workflow_, held)


def _pixel_device(name: str, x_ele_num: int, y_ele_num: int, p_x: float, p_y: float) -> dict:
    return {
        "det_name": name,
        "det_model": "pixel",
        "electrodes": "pixel",
        "x_ele_num": x_ele_num,
        "y_ele_num": y_ele_num,
        "p_x": p_x,
        "p_y": p_y,
        "l_x": x_ele_num * p_x,
        "l_y": y_ele_num * p_y,
        "l_z": 50.0,
        "default_dimension": 2,
        "bias": {"voltage": 100.0},
    }


# Deliberate mistake that turns this red: build passes `analyse` again.
def test_a_chain_experiment_takes_its_own_analysis() -> None:
    assert _Analysed.workflow().analysis is _own_analysis
    assert _Plain.workflow().analysis is chain.analyse


# Deliberate mistake that turns this red: the own_keys check in read_config deleted.
def test_the_own_keys_of_a_chain_experiment_are_settings_its_config_must_hold(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, write_config
) -> None:
    monkeypatch.chdir(tmp_path)
    workflow_ = Track.workflow()
    assert "reconstruction.hits" in workflow_.keys and "analysis.plots" in workflow_.keys
    config = _track_config(workflow_, "Pixel")
    del config["reconstruction"]["hits"]
    write_config(tmp_path / "pixeltrack", config)

    with pytest.raises(ValueError, match="reconstruction.hits"):
        execute(workflow_, _kwargs(det_name="Pixel"))

    config = _track_config(workflow_, "Pixel")  # reconstruction.hits is there
    del config["analysis"]["plots"]
    write_config(tmp_path / "pixeltrack", config)

    with pytest.raises(ValueError, match="analysis.plots"):
        execute(workflow_, _kwargs(det_name="Pixel"))


# Deliberate mistake that turns this red: a component file skipped when its section has no slice of the same name.
def test_a_tct_run_reads_its_laser(tmp_path: Path, write_config) -> None:
    folder = tmp_path / "HPK-Si-PiN" / "tct"
    example = workflow.read_config(TCT, EXAMPLES / "NJU-PiN" / "tct")
    write_config(folder, written_config(TCT, {**example, "device": "HPK-Si-PiN"}))
    settings = workflow.read_config(TCT, folder)["set"]
    kwargs = {"det_name": "HPK-Si-PiN"}

    _, files = workflow._point(TCT, kwargs, settings)
    assert set(files) == {"device", "laser", "afe", "digitizer"}

    _, changed_files = workflow._point(TCT, kwargs, {**settings, "deposit.laser.pulse_energy": 2.46e-12})
    assert changed_files["laser"]["pulse_energy"] == 2.46e-12
    assert files["device"] == changed_files["device"]

    def nodes_of(options):
        """The fingerprint of each node of the run with `options`."""
        reads = {
            piece.name: {**workflow._read_by(TCT, kwargs, options, k), "axes": {}}
            for k, piece in enumerate(TCT.slices)
        }
        record = {"point": "", "slices": reads, "options": options, "seed": 1}
        return {name: node for name, (_, node) in workflow.job_nodes(TCT, record, 0).items()}

    made = nodes_of(settings)
    changed = nodes_of({**settings, "deposit.laser.pulse_energy": 2.46e-12})

    assert changed["deposit"] != made["deposit"]
    assert changed["current"] != made["current"]  # its node reads the deposit one
    assert changed["readout"] != made["readout"]


# Deliberate mistake that turns this red: the trigger of one position left in, or the reconstruction still needing trigger.
def test_hits_from_the_deposits_run_only_the_deposit_and_the_reconstruction(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, write_config
) -> None:
    monkeypatch.chdir(tmp_path)
    workflow_ = Track.workflow()

    written = workflow_.reslice({"reconstruction.hits": "deposit"})
    assert [piece.name for piece in written] == ["deposit", "reconstruction.dut", "reconstruction.ref"]
    assert [piece.needs for piece in written[1:]] == [("deposit",), ("deposit",)]

    signal = workflow_.reslice({"reconstruction.hits": "signal"})
    expected = chain.expand(workflow_.devices)
    assert [(piece.name, piece.needs) for piece in signal] == [(piece.name, piece.needs) for piece in expected]

    with pytest.raises(ValueError, match="reconstruction.hits"):
        workflow_.reslice({"reconstruction.hits": "pixels"})

    write_config(
        tmp_path / "pixeltrack",
        _track_config(workflow_, "Pixel", **{"reconstruction.hits": "signal"}),
    )
    with pytest.raises(ValueError, match="reconstruction.hits is not scanned"):
        execute(
            workflow_,
            _kwargs(det_name="Pixel", overlay={"scan": {"reconstruction.hits": ["signal", "deposit"]}}),
            register=False,
        )
    assert not (tmp_path / "pixeltrack" / "nodes").exists()
    assert not (tmp_path / "pixeltrack" / "runs" / "default" / "seed_1").exists()


TRACK_SETTINGS = {
    "field.mode": "full",
    "deposit.g4setup": "device_alone",
    "deposit.require": "any",
    "deposit.events_per_job": 2,
    "deposit.generated_limit": 10000000,
    "deposit.fano": True,
    "deposit.plots": 0,
    "current.plots": 0,
    "readout.amplifier": "Termination50",
    "readout.small_signal": False,
    "readout.amplifier_temperature_K": 300.15,
    "readout.pre_window_ns": 15.0,
    "readout.max_post_window_ns": 1000.0,
    "digitizer.device": "MXR608A",
    "digitizer.sampling_rate_GSps": 16,
    "digitizer.full_scale_V": 0.04,
    "digitizer.offset_V": -0.01,
    "digitizer.plots": 0,
    "trigger.device": None,
    "reconstruction.threshold": 10.0,
    "reconstruction.amplitude_threshold": 10.0,
    "reconstruction.fractions": [0.1, 0.2, 0.3, 0.4, 0.5, 0.6, 0.7, 0.8, 0.9],
    "reconstruction.hits": "deposit",
}


@pytest.fixture
def straight_track(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, write_config
) -> dict[str, Any]:
    """The chain run with the hits from the deposits: a straight track that
    crosses one pixel of each of the two slots. No field is solved, the
    deposits are written by this test."""
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(workflow, "_commit", lambda: "abc")
    monkeypatch.setattr("raser.supports.seeding.seed_generators", lambda seed: None)
    dut = _pixel_device("Pixel", 10, 8, 20.0, 30.0)
    ref = _pixel_device("refpix", 10, 20, 40.0, 10.0)
    for name, held in (("Pixel", dut), ("refpix", ref)):
        (tmp_path / name).mkdir()
        (tmp_path / name / "device.json").write_text(json.dumps(held))

    x, y, z = 137.3, 111.1, 10.0

    def deposits(kwargs, slots=None, slot_to_device=None) -> None:
        from raser.core.deposit.deposits import Deposits
        from raser.core.deposit.deposits import EventDeposits
        from raser.core.deposit.deposits import write_deposits
        from raser.stages.files import output

        events = [
            EventDeposits(
                number,
                ["dut", "ref"],
                [x, x],
                [y, y],
                [z, z],
                [0.0, 0.0],
                [0.05, 0.05],
                pairs=[100.0, 100.0],
            )
            for number in (0, 1)
        ]
        write_deposits(output(kwargs, "deposit"), Deposits(2, {}, "any", None, events))

    monkeypatch.setattr(chain, "_deposits", deposits)
    workflow_ = Track.workflow()
    # jobs_of_points and status find the workflow by the name in config.json.
    monkeypatch.setitem(workflow.WORKFLOWS, workflow_.name, workflow_)
    write_config(tmp_path / workflow_.name, _track_config(workflow_, "Pixel", **TRACK_SETTINGS))
    execute(workflow_, _kwargs(det_name="Pixel"))
    root = tmp_path / workflow_.name
    return {
        "workflow": workflow_,
        "root": root,
        "record": json.loads((root / "runs" / "default" / "seed_1" / "run.json").read_text()),
        "track": (x, y),
        "centres": {"dut": (20.0, 30.0), "ref": (40.0, 10.0)},
    }


def _deposit_node_in_points(root: Path) -> str:
    """The node of the deposits of the only point of the run in `root`, as
    points.json lists it."""
    ((row,)) = json.loads((root / "points.json").read_text()).values()
    return row["nodes"]["deposit"][0]


# Deliberate mistake that turns this red: x and y swapped when the pixel is found.
def test_hits_from_the_deposits_are_the_pixels_a_straight_track_crosses(
    straight_track: dict[str, Any],
) -> None:
    workflow_ = straight_track["workflow"]
    root, record = straight_track["root"], straight_track["record"]
    x, y = straight_track["track"]
    pieces = replace(workflow_, slices=workflow_.reslice(record["options"]))
    planned = workflow.job_nodes(pieces, record, 0)
    hit_slots = {0: 0, 1: 0}
    for slot, (p_x, p_y) in straight_track["centres"].items():
        node = root / "nodes" / "reconstruction" / planned[f"reconstruction.{slot}"][1]
        table = read_event_table(node / f"reconstruction.{slot}.h5")
        for event in (0, 1):
            hit_slots[event] += int(table.columns["clusters"][event] > 0)
            assert int(table.columns["clusters"][event]) == 1
            assert abs(float(table.columns["cluster_x"][event]) - (math.floor(x / p_x) + 0.5) * p_x) < 1e-9
            assert abs(float(table.columns["cluster_y"][event]) - (math.floor(y / p_y) + 0.5) * p_y) < 1e-9
    assert hit_slots == {0: 2, 1: 2}  # both slots, one cluster each

    for stage in ("field", "current", "readout", "digitizer", "trigger"):
        assert not (root / "nodes" / stage).exists()
    assert not (root.parent / "Pixel" / "field").exists()
    assert not (root.parent / "refpix" / "field").exists()


class TwoPositions(chain.Chain):
    """One pixel slot at two positions named otherwise than the slot; the hits
    may come from the deposits."""

    name = "two_positions"
    devices = {ONE: Slot(positions=("p1", "p2"))}
    own_keys = ("reconstruction.hits", "analysis.plots")
    analysis = staticmethod(_own_analysis)


# Deliberate mistake that turns this red: the slot of a deposit-mode reconstruction taken as its position name.
def test_hits_from_the_deposits_of_a_slot_at_two_positions(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, write_config
) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(workflow, "_commit", lambda: "abc")
    monkeypatch.setattr("raser.supports.seeding.seed_generators", lambda seed: None)
    (tmp_path / "Pixel").mkdir()
    (tmp_path / "Pixel" / "device.json").write_text(json.dumps(_pixel_device("Pixel", 10, 8, 20.0, 30.0)))

    x, y, z = 137.3, 111.1, 10.0

    def deposits(kwargs, slots=None, slot_to_device=None) -> None:
        from raser.core.deposit.deposits import Deposits
        from raser.core.deposit.deposits import EventDeposits
        from raser.core.deposit.deposits import write_deposits
        from raser.stages.files import output

        assert slot_to_device == {"p1": ONE, "p2": ONE}
        events = [
            EventDeposits(
                number,
                ["p1", "p2"],
                [x, x],
                [y, y],
                [z, z],
                [0.0, 0.0],
                [0.05, 0.05],
                pairs=[100.0, 100.0],
            )
            for number in (0, 1)
        ]
        write_deposits(output(kwargs, "deposit"), Deposits(2, {}, "any", None, events))

    monkeypatch.setattr(chain, "_deposits", deposits)
    workflow_ = TwoPositions.workflow()
    monkeypatch.setitem(workflow.WORKFLOWS, workflow_.name, workflow_)
    write_config(tmp_path / workflow_.name, _track_config(workflow_, "Pixel", **TRACK_SETTINGS))
    execute(workflow_, _kwargs(det_name="Pixel"))

    root = tmp_path / workflow_.name
    record = json.loads((root / "runs" / "default" / "seed_1" / "run.json").read_text())
    planned = workflow.job_nodes(replace(workflow_, slices=workflow_.reslice(record["options"])), record, 0)
    p_x, p_y = 20.0, 30.0
    for position in ("p1", "p2"):
        node = root / "nodes" / "reconstruction" / planned[f"reconstruction.{position}"][1]
        table = read_event_table(node / f"reconstruction.{position}.h5")
        for event in (0, 1):
            assert int(table.columns["clusters"][event]) == 1
            assert abs(float(table.columns["cluster_x"][event]) - (math.floor(x / p_x) + 0.5) * p_x) < 1e-9
            assert abs(float(table.columns["cluster_y"][event]) - (math.floor(y / p_y) + 0.5) * p_y) < 1e-9


# Deliberate mistake that turns this red: owners ignores sections (the old rule: an unnamed key goes to the root slices).
def test_a_setting_of_a_stage_this_run_does_not_run_is_in_no_node() -> None:
    workflow_ = Track.workflow()
    from_deposits = workflow_.reslice({"reconstruction.hits": "deposit"})
    for key in ("field.voltage", "readout.amplifier", "digitizer.device", "analysis.plots"):
        assert slices.owners(from_deposits, key, workflow_.sections) == set()

    from_signal = workflow_.reslice({"reconstruction.hits": "signal"})
    assert slices.owners(from_signal, "analysis.plots", workflow_.sections) == set()
    assert slices.owners(from_signal, "reconstruction.hits", workflow_.sections) == {
        index for index, piece in enumerate(from_signal) if piece.name.startswith("reconstruction.")
    }


# Deliberate mistake that turns this red: a key of an unknown section, or an unknown key of a known section, let through as read by no slice.
def test_a_misspelled_setting_is_still_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, write_config
) -> None:
    monkeypatch.chdir(tmp_path)
    workflow_ = Track.workflow()

    config = _track_config(workflow_, "Pixel", **TRACK_SETTINGS)
    config["analysis"]["plot"] = 1
    write_config(tmp_path / workflow_.name, config)
    with pytest.raises(ValueError, match=r"analysis\.plot"):
        workflow.read_config(workflow_, tmp_path / workflow_.name)

    config = _track_config(workflow_, "Pixel", **TRACK_SETTINGS)
    config["readuot"] = {"amplifier": "standard"}
    write_config(tmp_path / workflow_.name, config)
    with pytest.raises(ValueError, match="readuot"):
        workflow.read_config(workflow_, tmp_path / workflow_.name)

    write_config(tmp_path / workflow_.name, _track_config(workflow_, "Pixel", **TRACK_SETTINGS))
    with pytest.raises(ValueError, match="no such setting"):
        execute(workflow_, _kwargs(det_name="Pixel", overlay={"set": {"analysis.plot": 1}}), register=False)


# Deliberate mistake that turns this red: a key of the analysis section no slice names read by the root slices.
def test_an_analysis_setting_changed_reuses_the_deposits_already_made(
    straight_track: dict[str, Any], write_config
) -> None:
    """This workflow has an analysis and no analysis slice: a setting of the
    analysis is in no node, so every slice keeps its node."""
    workflow_, root = straight_track["workflow"], straight_track["root"]
    assert not any(piece.name == "analysis" for piece in workflow_.slices)
    deposits_folder = root / "nodes" / "deposit"
    ((before,)) = json.loads((root / "points.json").read_text()).values()
    made = sorted(path.name for path in deposits_folder.iterdir())

    write_config(root, _track_config(workflow_, "Pixel", **{**TRACK_SETTINGS, "analysis.plots": 1}))
    execute(workflow_, _kwargs(det_name="Pixel"))

    ((after,)) = json.loads((root / "points.json").read_text()).values()
    assert set(after["nodes"]) == {"deposit", "reconstruction.dut", "reconstruction.ref"}
    assert after["nodes"] == before["nodes"]
    assert sorted(path.name for path in deposits_folder.iterdir()) == made


# Deliberate mistake that turns this red: reconstruction.hits entering the deposit fingerprint.
def test_switching_the_hits_keeps_the_same_deposit_node(straight_track: dict[str, Any]) -> None:
    workflow_, record = straight_track["workflow"], straight_track["record"]
    deposit_node = workflow.job_nodes(workflow.of_run(workflow_, record["options"]), record, 0)["deposit"][1]

    options = {**record["options"], "reconstruction.hits": "signal"}
    signal_run = workflow.of_run(workflow_, options)
    # The node of the deposits of the run the same config makes with the hits
    # of the signal: its inputs are the reads the command would write into
    # run.json for each slice, taken by workflow._read_by, and job_nodes names
    # the node from them. Nothing runs, no field is solved and no waveform is
    # digitized.
    reads = {
        piece.name: {**workflow._read_by(signal_run, _kwargs(det_name="Pixel"), options, index, set()), "axes": {}}
        for index, piece in enumerate(signal_run.slices)
    }
    signal_node = workflow.job_nodes(signal_run, {**record, "slices": reads}, 0)["deposit"][1]

    assert signal_node == deposit_node


def _signal_workflow() -> Workflow:
    """A stand-in chain where `reconstruction.hits` chooses its slices: the
    deposits, a current and a reconstruction when the hits come from the
    signal, the deposits and the reconstruction alone when they do not. The
    slices only note that they ran."""
    deposit = Slice("deposit", lambda options: None)
    current = Slice("current", lambda options: None, needs=("deposit",))
    reconstruction = Slice(
        "reconstruction", lambda options: None, keys=("reconstruction.hits",), needs=("current",)
    )

    def reslice(options):
        if options.get("reconstruction.hits") == "signal":
            return deposit, current, reconstruction
        return deposit, replace(reconstruction, needs=("deposit",))

    return Workflow(
        name="hits",
        slices=(deposit, current, reconstruction),
        keys=("reconstruction.hits",),
        reslice=reslice,
        device=False,
    )


# Deliberate mistake that turns this red: status reading the slices of the class (all eight stages) instead of of_run.
def test_status_reads_a_run_with_the_slices_its_hits_chose(
    straight_track: dict[str, Any], tmp_path: Path, monkeypatch: pytest.MonkeyPatch, write_config
) -> None:
    workflow_, root = straight_track["workflow"], straight_track["root"]
    lines = status._lines(workflow_, root, {"det_name": "Pixel"})
    assert not any("out of date" in line for line in lines)
    assert [line.split()[0] for line in lines[1:]] == ["deposit", "reconstruction.dut", "reconstruction.ref"]
    assert all(re.fullmatch(r"  \S+ +1/1 done  node [0-9a-f]+", line) for line in lines[1:]), lines

    ((point, values, jobs, others),) = workflow.jobs_of_points(root)
    assert (point, values, others) == ("default", {}, [])
    assert [sorted(mine) for _, mine in jobs] == [["deposit", "reconstruction.dut", "reconstruction.ref"]]

    # The signal case runs no field either: its slices are stand-ins.
    signal = _signal_workflow()
    monkeypatch.setitem(workflow.WORKFLOWS, signal.name, signal)
    write_config(
        tmp_path / signal.name,
        {"workflow": signal.name, "set": {"reconstruction.hits": "signal"}, "scan": {}},
    )
    execute(signal, _kwargs())

    root = tmp_path / signal.name
    lines = status._lines(signal, root, {"det_name": None})
    assert not any("out of date" in line for line in lines)
    assert [line.split()[0] for line in lines[1:]] == ["deposit", "current", "reconstruction"]
    assert all(re.fullmatch(r"  \S+ +1/1 done  node [0-9a-f]+", line) for line in lines[1:]), lines

    ((point, values, jobs, others),) = workflow.jobs_of_points(root)
    assert (point, values, others) == ("default", {}, [])
    assert [sorted(mine) for _, mine in jobs] == [["current", "deposit", "reconstruction"]]


def _stand_in(piece: Slice, node: Path, ran: list[str]) -> Slice:
    """The slice `piece` with its computing replaced: a stand-in that writes
    the file of the slice into its node, notes that it ran, and leaves a
    shared slice reading the field node `node`."""
    def run(options):
        folder = options.get("_node_paths", {}).get(piece.name)
        if folder is not None:
            Path(folder, f"{piece.name}.h5").write_bytes(b"")
        ran.append(piece.name)
        return {"field": str(node)} if piece.shared is not None else {}

    shared = piece.shared
    if shared is not None:
        shared = Shared(
            ready=lambda options, files: node,
            start=lambda kwargs, options, files: None,
            stamp=lambda options, files: "stand-in",
        )
    return replace(piece, run=run, shared=shared)


@pytest.fixture
def deposit_run(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, write_config) -> dict[str, Any]:
    """The chain of Track with every slice's computing replaced by a stand-in;
    the devices, the field node, run.json and the marks are real. Its first
    run is made with the hits from the deposits, seed 1."""
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(workflow, "_commit", lambda: "abc")
    monkeypatch.setattr("raser.supports.seeding.seed_generators", lambda seed: None)
    for name, held in (
        ("Pixel", _pixel_device("Pixel", 10, 8, 20.0, 30.0)),
        ("refpix", _pixel_device("refpix", 10, 20, 40.0, 10.0)),
    ):
        (tmp_path / name).mkdir()
        (tmp_path / name / "device.json").write_text(json.dumps(held))
    node = tmp_path / "fields" / "field" / "nodes" / "aaaaaaaaaaaa"
    node.mkdir(parents=True)
    ran: list[str] = []
    real = Track.workflow()
    reslice = real.reslice

    def stand_in_reslice(options):
        return tuple(_stand_in(piece, node, ran) for piece in reslice(options))

    workflow_ = replace(
        real,
        slices=tuple(_stand_in(piece, node, ran) for piece in real.slices),
        reslice=stand_in_reslice,
    )
    monkeypatch.setitem(workflow.WORKFLOWS, workflow_.name, workflow_)
    write_config(tmp_path / workflow_.name, _track_config(workflow_, "Pixel", **TRACK_SETTINGS))
    execute(workflow_, _kwargs(det_name="Pixel", seed=1))
    return {"workflow": workflow_, "root": tmp_path / workflow_.name, "ran": ran}


def _run_of(root: Path, chain_: dict) -> str:
    """The seed folder a job of `jobs_of_points` was run in, from the first
    node of its chain."""
    name, node = sorted(chain_.items())[0]
    record = json.loads((root / "nodes" / workflow.stage_of(name) / node / "node.json").read_text())
    return record["job"]["run"]


def test_two_runs_with_other_hits_are_read_each_with_its_slices(
    deposit_run: dict[str, Any], write_config
) -> None:
    workflow_, root = deposit_run["workflow"], deposit_run["root"]
    deposit = ["deposit", "reconstruction.dut", "reconstruction.ref"]

    ((point, values, jobs, others),) = workflow.jobs_of_points(root)
    assert (point, values, others) == ("default", {}, [])
    assert {_run_of(root, mine): sorted(mine) for _, mine in jobs} == {"seed_1": deposit}
    first = [mine for _, mine in jobs]

    write_config(root, _track_config(workflow_, "Pixel", **{**TRACK_SETTINGS, "reconstruction.hits": "signal"}))
    execute(workflow_, _kwargs(det_name="Pixel", seed=2))
    signal = sorted(
        piece.name for piece in workflow_.reslice({"reconstruction.hits": "signal"}) if not piece.shared
    )

    ((point, values, jobs, others),) = workflow.jobs_of_points(root)
    assert (point, values, others) == ("default", {}, [(1, {"reconstruction.hits": "deposit"})])
    assert {_run_of(root, mine): sorted(mine) for _, mine in jobs} == {"seed_2": signal}

    lines = status._lines(workflow_, root, {"det_name": "Pixel"})
    blocks: dict[str, list[str]] = {}
    folder = None
    for line in lines:
        if line.startswith(str(root)):
            folder = "seed_1" if line.startswith(str(root / "runs" / "default" / "seed_1")) else "seed_2" if line.startswith(str(root / "runs" / "default" / "seed_2")) else None
        if folder is not None:
            blocks.setdefault(folder, []).append(line)
    assert any("out of date" in line and "other options" in line for line in blocks["seed_1"])
    assert not any("out of date" in line for line in blocks["seed_2"])
    slices_1 = [line for line in blocks["seed_1"] if len(line.split()) > 1 and "/" in line.split()[1]]
    assert slices_1
    for line in slices_1:
        done, _, total = line.split()[1].partition("/")
        assert done == total
        assert "not started" not in line and "waiting" not in line

    # Seed 1 asked for again with the hits from the deposits: its nodes are
    # reused, and config.json and points.json are those of this command.
    write_config(root, _track_config(workflow_, "Pixel", **{**TRACK_SETTINGS, "reconstruction.hits": "deposit"}))
    execute(workflow_, _kwargs(det_name="Pixel", seed=1))

    ((point, values, jobs, others),) = workflow.jobs_of_points(root)
    assert (point, values, others) == ("default", {}, [(1, {"reconstruction.hits": "signal"})])
    assert [mine for _, mine in jobs] == first


def test_a_stage_command_takes_the_hits_only_from_config_json(
    deposit_run: dict[str, Any], monkeypatch: pytest.MonkeyPatch, write_config
) -> None:
    workflow_, root = deposit_run["workflow"], deposit_run["root"]
    seen: list[tuple[Any, dict]] = []
    monkeypatch.setattr(stage_commands, "execute", lambda flow, options: seen.append((flow, options)))

    base_kwargs = {
        "target": str(root),
        "set": ["reconstruction.hits=signal"],  # stray kwarg must be ignored
        "batch": False,
        "mem": 1,
        "seed": 1,
        "jobs": None,
        "dry_run": False,
        "_components_of": {"pixeltrack": ()},
        "_entry_command_prefix": ("pixeltrack",),
    }
    with pytest.raises(SystemExit, match="has no digitizer slice"):
        stage_commands.run("digitizer", base_kwargs)
    assert seen == []

    write_config(root, _track_config(workflow_, "Pixel", **{**TRACK_SETTINGS, "reconstruction.hits": "signal"}))
    before = (root / "config.json").read_bytes()
    stage_commands.run("digitizer", {**base_kwargs, "set": ["reconstruction.hits=deposit"]})

    ((flow, options),) = seen
    assert options["until"] == "digitizer"
    assert "digitizer.dut" in [piece.name for piece in flow.slices]
    assert "field.dut" in [piece.name for piece in flow.slices]
    assert (root / "config.json").read_bytes() == before


# Deliberate mistake that turns this red: put back `workflow.device and` in the condition.
def test_reference_slots_read_their_own_devices_when_the_command_names_none(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    devices = {"A": ("devA", ["a1"]), "B": ("devB", ["b1"])}
    bias = {"devA": 100.0, "devB": 100.0}
    monkeypatch.setattr(
        workflow, "device_json", lambda name: {"det_name": name, "bias": {"voltage": bias[name]}}
    )
    toy = Workflow(name="toy", device=False, devices=devices, slices=chain.expand(devices))
    kwargs = {key: value for key, value in _kwargs().items() if key != "det_name"}

    _, files = workflow._point(toy, kwargs, {})

    assert set(files) == {"A", "B"}
    assert files["A"]["device"]["det_name"] == "devA"
    assert files["B"]["device"]["det_name"] == "devB"

    def fingerprints(point_files: dict) -> dict[str, str]:
        """The node of each slot's slices, named by the device file it reads:
        its own, with nothing of the other slot."""
        return {
            slot: nodes.node_of({"slice": f"field.{slot}", "components": point_files[slot]})
            for slot in devices
        }

    before = fingerprints(files)
    bias["devB"] = 200.0
    _, changed = workflow._point(toy, kwargs, {})
    after = fingerprints(changed)

    assert after["B"] != before["B"]
    assert after["A"] == before["A"]


# Deliberate mistake that turns this red: `elif workflow.device:` in `_point` becomes `else:`.
def test_the_files_of_a_workflow_without_devices_are_empty(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    flow = Workflow(
        name="device_free",
        device=False,
        keys=("events_per_job", "mode"),
    )

    _, files = workflow._point(flow, {}, {"events_per_job": 1000, "mode": "full"})

    assert files == {}


# Deliberate mistake that turns this red: remove the guard (a KeyError on det_name comes instead).
def test_a_tested_slot_of_a_command_with_no_device_is_told() -> None:
    devices = {"A": (None, ["a1"]), "B": ("devB", ["b1"])}
    toy = Workflow(name="toy", device=False, devices=devices, slices=chain.expand(devices))

    with pytest.raises(ValueError, match="the slot A takes the device of the command") as error:
        workflow._point(toy, {}, {})

    assert "and this command names none" in str(error.value)


# Deliberate mistake that turns this red: `device_json(kwargs.get("det_name"))` for reference slots.
def test_reference_slots_with_hits_from_the_deposits_run_without_a_device(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    devices = {"A": ("devA", ["a1"]), "B": ("devB", ["b1"])}
    called: list[Any] = []

    def device_json(name):
        called.append(name)
        return {"det_name": name, "bias": {"voltage": 100.0}}

    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(workflow, "_commit", lambda: "abc")
    monkeypatch.setattr(workflow, "device_json", device_json)
    toy = Workflow(
        name="toy",
        device=False,
        keys=chain.keys_of(devices),
        nullable=chain.keys_of(devices),
        in_file=chain.in_file_of(devices),
        slices=chain.expand(devices, hits="deposit"),
        devices=devices,
    )
    assert not any(piece.shared for piece in toy.slices)  # no field slice, nothing shared
    (tmp_path / "config.json").write_text(
        json.dumps({"workflow": toy.name, "set": dict.fromkeys(toy.keys), "scan": {}})
    )

    execute(toy, _kwargs(dry_run=True))

    assert set(called) == {"devA", "devB"}
    assert None not in called


# Deliberate mistake that turns this red: in `_of`, det_name = kwargs.get("det_name") whatever `name` is.
def test_reference_slots_with_a_field_see_each_its_own_device(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    devices = {"A": ("devA", ["a1"]), "B": ("devB", ["b1"])}
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(workflow, "_commit", lambda: "abc")
    monkeypatch.setattr(
        workflow, "device_json", lambda name: {"det_name": name, "bias": {"voltage": 100.0}}
    )
    ready_calls: list[tuple[str, str]] = []
    node = tmp_path / "fields" / "field" / "nodes" / "aaaaaaaaaaaa"

    def ready(options, files):
        ready_calls.append((options["det_name"], files["device"]["det_name"]))
        return node

    monkeypatch.setattr(chain.field, "ready", ready)
    monkeypatch.setattr(chain.field, "start", lambda kwargs, options, files: None)
    monkeypatch.setattr(chain.field, "stamp", lambda options, files: None)

    toy = Workflow(
        name="toy",
        device=False,
        keys=chain.keys_of(devices),
        nullable=chain.keys_of(devices),
        in_file=chain.in_file_of(devices),
        slices=tuple(replace(piece, run=lambda options: None) for piece in chain.expand(devices)),
        devices=devices,
    )
    (tmp_path / "config.json").write_text(
        json.dumps({"workflow": toy.name, "set": dict.fromkeys(toy.keys), "scan": {}})
    )

    workflow.make_shared(toy, _kwargs(dry_run=True), tmp_path)
    execute(toy, _kwargs(dry_run=True))

    assert set(ready_calls) == {("devA", "devA"), ("devB", "devB")}
    assert all(first == second and first is not None for first, second in ready_calls)


def test_make_shared_selects_points_only_from_config_json(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    devices = {"A": ("devA", ["a1"]), "B": ("devB", ["b1"])}
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(workflow, "_commit", lambda: "abc")
    monkeypatch.setattr(
        workflow, "device_json", lambda name: {"det_name": name, "bias": {"voltage": 100.0}}
    )
    started: list[tuple[str, float]] = []
    monkeypatch.setattr(chain.field, "ready", lambda options, files: None)
    monkeypatch.setattr(
        chain.field,
        "start",
        lambda kwargs, options, files: started.append(
            (files["device"]["det_name"], float(files["device"]["bias"]["voltage"]))
        ),
    )
    monkeypatch.setattr(chain.field, "stamp", lambda options, files: None)
    monkeypatch.setattr(chain.field, "refused", lambda options, files: None)

    toy = Workflow(
        name="toy",
        device=False,
        keys=chain.keys_of(devices),
        nullable=chain.keys_of(devices),
        in_file=chain.in_file_of(devices),
        slices=tuple(replace(piece, run=lambda options: None) for piece in chain.expand(devices)),
        devices=devices,
    )
    config_path = tmp_path / "config.json"
    config_path.write_text(
        json.dumps(
            {
                "workflow": toy.name,
                "set": dict.fromkeys(toy.keys),
                "scan": {"field.A.voltage": [200, 300]},
            }
        )
    )
    before = config_path.read_bytes()

    workflow.make_shared(
        toy,
        _kwargs(dry_run=True, scan=["field.A.voltage=400"], set=["field.B.voltage=500"]),
        tmp_path,
    )
    dry_out = "\n".join(
        line.removeprefix(f"{tmp_path}: ") for line in capsys.readouterr().out.splitlines()
    )
    assert "200" in dry_out and "300" in dry_out
    assert "400" not in dry_out and "500" not in dry_out
    assert started == []

    workflow.make_shared(
        toy,
        _kwargs(batch=True, dry_run=False, scan=["field.A.voltage=400"], set=["field.B.voltage=500"]),
        tmp_path,
    )

    assert sorted(started) == [("devA", 200.0), ("devA", 300.0), ("devB", 100.0)]
    assert config_path.read_bytes() == before


# Deliberate mistake that turns this red: _field_project taken again from project_of(device_file["det_name"]).
def test_the_field_of_each_slot_is_in_the_project_its_table_names(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import os


    work = tmp_path / "work"
    (work / "b-PiN" / "timeres").mkdir(parents=True)
    (work / "b-PiN" / "timeres" / "config.json").write_text(json.dumps({"device": "HPK-Si-PiN"}))
    monkeypatch.chdir(work)
    monkeypatch.delenv("RASER_CALL_PATH", raising=False)
    monkeypatch.setenv("RASER_PROJECT_PATH", str(work / "b-PiN"))
    # The component a project copied from a template has: no device.json of its own.
    monkeypatch.setattr(
        workflow,
        "device_json",
        lambda name: {"det_name": "HPK-Si-PiN" if name == "b-PiN" else name, "bias": {"voltage": 100.0}},
    )
    table = {"ref": ("refdev", ["ref"]), "dut": (None, ["dut"])}
    files = {
        "dut": {"device": workflow.device_json("b-PiN")},
        "ref": {"device": workflow.device_json("refdev")},
    }
    kwargs = {"det_name": "b-PiN", "_files": files}

    tested = chain._of(kwargs, "dut", None)
    assert tested["det_name"] == "b-PiN"
    assert Path(tested["_field_project"]) == work / "b-PiN"

    reference = chain._of(kwargs, "ref", "refdev")
    assert reference["det_name"] == "refdev"
    assert Path(reference["_field_project"]) == work / "refdev"

    # Each field is solved in that project.
    started: list[Path] = []

    def start(given, options, given_files):
        started.append(Path(os.environ["RASER_PROJECT_PATH"]))

    monkeypatch.setattr(chain.field, "start", start)
    pieces = {piece.name: piece for piece in chain.expand(table)}
    pieces["field.dut"].shared.start(kwargs, {}, files)
    pieces["field.ref"].shared.start(kwargs, {}, files)
    assert started == [work / "b-PiN", work / "refdev"]


# Deliberate mistake that turns this red: expand gives field.SHARED to an application too.
def test_the_field_of_an_application_with_one_device_is_looked_for_in_the_project_of_its_device(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from raser.supports import paths
    from raser.stages import field

    work = tmp_path / "work"
    work.mkdir()
    monkeypatch.chdir(work)
    monkeypatch.delenv("RASER_CALL_PATH", raising=False)
    monkeypatch.setenv("RASER_PROJECT_PATH", str(work / "bmos"))

    seen: list[Path] = []

    def ready(options, files):
        seen.append(paths.project_root())
        return None

    monkeypatch.setattr(field.SHARED, "ready", ready)

    monkeypatch.setattr(field.SHARED, "snapshot_of", None)
    files = {"device": {"det_name": "NJU-PiN"}}
    shared = {piece.name: piece for piece in chain.expand(None, application=True)}["field"].shared
    shared.ready({}, files)
    assert seen == [work / "NJU-PiN"]

    seen.clear()
    shared = {piece.name: piece for piece in chain.expand(None)}["field"].shared
    shared.ready({}, files)
    assert seen == [work / "bmos"]


@pytest.fixture
def waiting_on_field(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    """Two devices whose fields are not ready and are made by another
    command: the one this command would make is run elsewhere."""
    monkeypatch.setenv("RASER_PROJECT_PATH", str(tmp_path / "devA"))
    monkeypatch.delenv("RASER_SUBMIT_QUEUE", raising=False)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(workflow, "_commit", lambda: "abc")
    monkeypatch.setattr(workflow, "device_json", lambda name: {"det_name": name, "bias": {"voltage": 100.0}})
    monkeypatch.setattr("raser.supports.seeding.seed_generators", lambda seed: None)
    monkeypatch.setattr(
        workflow,
        "_own_process",
        lambda flow, kwargs, words: workflow._run_job(
            flow, {**kwargs, "job_dir": words[-1], "generation": words[words.index("--generation") + 1]}
        ),
    )

    def never_ready(options, files):
        return None

    def running(kwargs, options, files):
        raise workflow.Running("the field is run by another process now")

    def use(start) -> Workflow:
        """The toy whose fields are made by `start`."""
        shared = Shared(ready=never_ready, start=start)
        pieces = tuple(
            replace(piece, run=lambda options: None, shared=shared if piece.shared else None)
            for piece in chain.expand(DEVICES)
        )
        return Workflow(
            name="toy",
            keys=chain.keys_of(DEVICES),
            nullable=chain.keys_of(DEVICES),  # the slices only record: no setting of it is read
            in_file=chain.in_file_of(DEVICES),
            slices=pieces,
            devices=DEVICES,
        )

    config = {"workflow": "toy", "device": "devA", "set": dict.fromkeys(chain.keys_of(DEVICES)), "scan": {}}
    root = tmp_path / "devA" / "toy"
    root.mkdir(parents=True)
    (root / "config.json").write_text(json.dumps(config))
    return {"workflow": use(running), "use": use, "root": root, "config": config}


# Deliberate mistake that turns this red: the point appended to `failed` with -b as well.
def test_a_point_waiting_for_its_field_on_the_cluster_is_no_failure(
    waiting_on_field: dict[str, Any], monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    started: list[Any] = []
    field_starts: list[dict[str, Any]] = []
    monkeypatch.setattr(jobs, "run_indexed_jobs", lambda *args, **options: started.append(args))
    monkeypatch.setattr(workflow, "_own_process", lambda *args: started.append(args))

    argv = ["-b", "toy", "--seed", "1"]
    execute(
        waiting_on_field["use"](lambda kwargs, options, files: field_starts.append(kwargs)),
        _kwargs(batch=True, _argv=argv),
    )

    printed = capsys.readouterr().out
    assert "they start again by themselves" in printed
    record = json.loads((waiting_on_field["root"] / "runs" / "default" / "seed_1" / "run.json").read_text())
    # Independent point has no dependent points in this run, so its own record
    # omits `command`; the shared fields carry `_waiting` to restart it when done.
    assert "command" not in record
    assert record["jobs"] == 1 and record.get("generation")
    assert len(field_starts) == 2
    for call in field_starts:
        waiting = call["_waiting"]
        assert waiting["command"] == argv
        assert waiting["seed_folder"] == "seed_1"
        assert waiting["generation"] == record["generation"]
    assert started == []

    with pytest.raises(SystemExit) as stopped:
        execute(waiting_on_field["workflow"], _kwargs(batch=False))
    assert "points failed" in str(stopped.value)


# Deliberate mistake that turns this red: _run_points ignores `elsewhere`.
def test_a_point_whose_field_another_command_makes_is_a_failure_on_the_cluster_too(
    waiting_on_field: dict[str, Any], capsys: pytest.CaptureFixture[str]
) -> None:
    with pytest.raises(SystemExit) as stopped:
        execute(waiting_on_field["workflow"], _kwargs(batch=True))
    assert "points failed" in str(stopped.value)

    printed = capsys.readouterr().out
    assert "run the command again when it is done" in printed
    assert "by themselves" not in printed


# Deliberate mistake that turns this red: the workflow of every chain names
# the components of all the stages, the digitizer of a chain without one too.
def test_an_application_whose_slots_only_record_deposits_runs_with_no_digitizer(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    class Calorimeters(chain.Chain):
        name = "calorimeters_only"
        application = True
        devices = {"front": Slot(REFERENCE, "cal_a", direct_edep=True), "back": Slot(REFERENCE, "cal_b", direct_edep=True)}

    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(workflow, "_commit", lambda: "abc")
    read: list[str] = []

    def device_json(name: str) -> dict[str, Any]:
        read.append(name)
        return {"det_name": name, "direct_edep": True}

    monkeypatch.setattr(workflow, "device_json", device_json)
    workflow_ = Calorimeters.workflow()
    settings = {key: value for key, value in TRACK_SETTINGS.items() if key in workflow_.keys}
    held = {"workflow": workflow_.name, "set": {**dict.fromkeys(workflow_.keys), **settings}, "scan": {}}
    (tmp_path / "config.json").write_text(json.dumps(written_config(workflow_, held)))

    execute(workflow_, _kwargs(det_name=None, _application=True, dry_run=True))

    assert workflow_.components == {"g4setup": "deposit.g4setup"}
    assert {"cal_a", "cal_b"} <= set(read)
    assert "deposit" in capsys.readouterr().out


def test_an_experiment_that_declares_hits_and_keeps_the_analysis_of_the_chain_is_refused() -> None:
    class Waveforms(chain.Chain):
        name = "hits_kept_analysis"
        own_keys = ("reconstruction.hits",)

    class Nothing(chain.Chain):
        name = "hits_no_analysis"
        own_keys = ("reconstruction.hits",)
        analysis = None

    with pytest.raises(ValueError, match="hits_kept_analysis: it declares reconstruction.hits and keeps the analysis of the chain"):
        Waveforms.workflow()
    assert Nothing.workflow().analysis is None
    assert Track.workflow().analysis is not chain.analyse


def test_a_position_in_two_slots_is_refused() -> None:
    class Twice(chain.Chain):
        name = "twice"
        devices = {"A": Slot(positions=("same",)), "B": Slot(REFERENCE, "devB", positions=("same",))}

    with pytest.raises(ValueError, match="twice: the position same is in the slots A and B"):
        Twice.workflow()


# Deliberate mistake that turns this red: expand keeps the stage's own current, or its keys, beside an experiment's.
def test_an_experiment_gives_its_deposit_and_current_slices_their_keys() -> None:
    def laser_deposits(kwargs):
        return None

    def laser_currents(kwargs, device=None, position=None, name=None):
        return None

    own = chain.expand()
    laser = chain.expand(
        deposit=laser_deposits,
        deposit_keys=("deposit.laser",),
        deposit_kinds=("deposit.laser",),
        deposit_counts=(),
        currents=laser_currents,
        current_keys=(),
        current_counts=(),
    )

    assert [piece.name for piece in laser] == [piece.name for piece in own]
    (deposit, _, current, *rest), (own_deposit, _, own_current, *own_rest) = laser, own
    assert (deposit.run, deposit.keys, deposit.kinds, deposit.counts) == (
        laser_deposits, ("deposit.laser",), ("deposit.laser",), ()
    )
    assert (current.run, current.keys, current.counts, current.needs) == (laser_currents, (), (), ("deposit", "field"))
    assert rest == own_rest
    # the stage's own slices are those of the chain as it always was
    assert (own_deposit.keys, own_deposit.kinds) == (chain.DEPOSIT_KEYS, ("deposit.g4setup",))
    assert (own_current.keys, own_current.counts) == (("current.plots", "current.record_steps"), ("current.plots",))

    # a current of each position runs the experiment's, told its position
    places = chain.expand({None: (None, ["left", "right"])}, currents=laser_currents)
    runs = {piece.name: piece.run for piece in places if piece.name.startswith("current.")}
    assert sorted(runs) == ["current.left", "current.right"]
    assert all(run.func is laser_currents for run in runs.values())
    assert runs["current.left"].keywords["position"] == "left"

    # a falsy custom callable is kept rather than replaced by the stage's own
    class FalsyCallable:
        def __bool__(self) -> bool:
            return False

        def __call__(self, *args: Any, **kwargs: Any) -> None:
            return None

    callback = FalsyCallable()
    custom = chain.expand(currents=callback, current_keys=(), current_counts=())
    assert next(piece for piece in custom if piece.name == "current").run is callback


def test_bench_tested_slot_shared_field_ready_and_start_use_the_same_project_root(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """In a custom bench project (proj/telescope), a tested slot's shared field
    must check ready() and run start() in the same project_root()."""
    from raser.cli import raser as cli_raser
    from raser.stages import field
    from raser.supports.paths import project_root

    repo = Path(__file__).resolve().parents[2]
    home = (tmp_path / "proj").resolve()
    folder = home / "telescope"
    folder.mkdir(parents=True)
    cfg = json.loads((repo / "src/raser/templates/telescope/TAICHU3/config.json").read_text(encoding="utf-8"))
    cfg["reconstruction"].update(
        {"dut1.hits": "charge", "charge_threshold_fC": 0.5, "seed_charge_threshold_fC": 2.0}
    )
    (folder / "config.json").write_text(json.dumps(cfg), encoding="utf-8")

    monkeypatch.delenv("RASER_PROJECT_PATH", raising=False)
    monkeypatch.delenv("RASER_COMPONENT_PATH", raising=False)
    monkeypatch.chdir(folder)
    monkeypatch.setattr(workflow, "_commit", lambda: "abc")

    seen: list[tuple[str, Path]] = []
    made: set[Path] = set()

    def ready(options: Any, files: Any) -> Path | None:
        here = project_root().resolve()
        seen.append(("ready", here))
        return here / "ready" if here in made else None

    def start(kwargs: Any, options: Any, files: Any) -> None:
        here = project_root().resolve()
        seen.append(("start", here))
        made.add(here)

    def refused(options: Any, files: Any) -> None:
        seen.append(("refused", project_root().resolve()))

    monkeypatch.setattr(field, "ready", ready)
    monkeypatch.setattr(field, "start", start)
    monkeypatch.setattr(field, "refused", refused)
    monkeypatch.setattr(field, "stamp", lambda options, files: "stub")

    assert cli_raser.main(["field", str(folder)]) == 0
    assert seen == [("ready", home), ("refused", home), ("start", home), ("refused", home), ("ready", home)]


def test_slotted_tested_device_of_an_application_looks_for_its_field_in_its_device_project(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from raser.stages import field
    from raser.supports import paths

    work = tmp_path / "work"
    work.mkdir()
    monkeypatch.chdir(work)
    monkeypatch.delenv("RASER_CALL_PATH", raising=False)
    monkeypatch.setenv("RASER_PROJECT_PATH", str(work / "custom_app"))

    seen: list[Path] = []

    def ready(options: Any, files: Any) -> Path | None:
        seen.append(paths.project_root())
        return None

    monkeypatch.setattr(field, "ready", ready)

    files = {"Device": {"device": {"det_name": "NJU-PiN"}}, "Ref": {"device": {"det_name": "HPK-Si-PiN"}}}
    shared = {
        piece.name: piece
        for piece in chain.expand({"Device": (None, ["pad_a"]), "Ref": ("HPK-Si-PiN", ["ref"])}, application=True)
    }["field.Device"].shared
    assert shared is not None
    shared.ready({}, files)
    assert seen == [work / "NJU-PiN"]


def test_mixed_application_slots_use_the_same_project_to_solve_stamp_and_show_their_fields(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    # Use the timeres configuration with its tested and reference slots in an app.
    # The selected tested device file comes from a project with a different name.
    work = tmp_path / "work"
    app = work / "application"
    app.mkdir(parents=True)
    alias = work / "tested-alias"
    alias.mkdir()
    (alias / "device.json").write_text(json.dumps(device_json("HPK-Si-PiN")))
    config = json.loads((EXAMPLES / "HPK-Si-PiN" / "timeres" / "config.json").read_text())
    config["device"] = alias.name
    config["field"].update({"dut.voltage": 155.0, "ref.voltage": 210.0})
    (app / "config.json").write_text(json.dumps(config))

    monkeypatch.chdir(app)
    monkeypatch.setenv("RASER_CALL_PATH", str(work))
    monkeypatch.setattr(workflow, "_commit", lambda: "abc")
    monkeypatch.setattr("raser.supports.seeding.seed_generators", lambda seed: None)
    pieces = tuple(
        piece if piece.shared else replace(piece, run=lambda options: None)
        for piece in chain.expand(TIMERES.devices, application=True)
    )
    flow = replace(TIMERES, application=True, slices=pieces, analysis=None, reslice=None)

    def read_of(options):
        device = options["_files"]["device"]
        reading = Reading(Detector(device["det_name"], device))
        _ = (
            reading.mobility_model,
            reading.bandgap_narrowing,
            reading.srh_lifetime,
            reading.device_dict.get("field"),
        )
        return {"read": reading.read}

    def write_solved_field(options):
        device = options["_files"]["device"]
        bias = float(device["bias"]["voltage"])
        place = Path(options["_run_path"])
        for electrode in weighting_contacts(device):
            folder = place / "weightingfield" / electrode
            folder.mkdir(parents=True)
            field_pickle_path(folder, "Potential", bias).touch()
            field_pickle_path(folder, "Capacitance", bias).with_suffix(".json").write_text("{}")
        record = nodes.read(place)
        (place / "node.json").write_text(json.dumps({**record, "solved": {"potential": [bias], "weighting": [bias]}}))

    start = workflow._start

    def start_here(flow, options, folder, left, alone):
        if flow is field.WORKFLOW:
            options = {**options, "jobs": None}
        start(flow, options, folder, left, alone)

    monkeypatch.setattr(field, "_read_of", read_of)
    monkeypatch.setattr(field, "_parts", write_solved_field)
    monkeypatch.setattr(workflow, "_start", start_here)

    kwargs = _kwargs(det_name=alias.name, _entry_command_prefix=("timeres",))
    with project_root_context(app, ("raser_bench/timeres", "raser_bench/signal")):
        workflow.make_shared(flow, {**kwargs, "dry_run": True}, app)
        dry_run = capsys.readouterr().out
        assert "field.dut to be made" in dry_run and "field.ref to be made" in dry_run
        execute(flow, kwargs)

        record = json.loads((app / "runs" / "default" / "seed_1" / "run.json").read_text())
        latest = app
        for slot, device, bias in (("dut", "HPK-Si-PiN", 155), ("ref", "HPK-Si-LGAD", 210)):
            piece = f"field.{slot}"
            field_root = work / device / "field"
            node = (latest / piece).resolve(strict=True)
            assert node.parent == field_root / "nodes"
            assert nodes.read(node)["inputs"]["settings"]["voltage"] == bias
            assert record["slices"][piece]["shared"][piece] == node.name
            view = field_root / "points" / f"voltage_{bias}"
            assert view.resolve(strict=True) == node
            view.unlink()
        assert not (alias / "field").exists()

        workflow.make_shared(flow, {**kwargs, "dry_run": True}, app)
        dry_run = capsys.readouterr().out
        assert "field.dut ready" in dry_run and "field.ref ready" in dry_run
        workflow.make_shared(flow, kwargs, app)
        for slot, device, bias in (("dut", "HPK-Si-PiN", 155), ("ref", "HPK-Si-LGAD", 210)):
            view = work / device / "field" / "points" / f"voltage_{bias}"
            assert view.resolve(strict=True) == (latest / f"field.{slot}").resolve(strict=True)


# Deliberate changes: reslice keeps per-position trigger.<pos> slices,
# open_blocks fails on per-slot trigger.device.level_V, or reconstruction.ref
# depends on reconstruction.dut.amplitude_threshold.
def test_timeres_runs_coincidence_device_and_per_slot_amplitude_threshold(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cfg = json.loads((EXAMPLES / "HPK-Si-PiN" / "timeres-ref" / "config.json").read_text())
    cfg["trigger"]["device"].update(level_V={"ref": -0.002, "dut": -0.005}, coincidence_window_ns=5.0)
    cfg["reconstruction"]["dut.amplitude_threshold"] = 12.5
    exp = tmp_path / "timeres"
    exp.mkdir()
    (exp / "config.json").write_text(json.dumps(cfg))
    monkeypatch.setenv("RASER_PROJECT_PATH", str(tmp_path))
    monkeypatch.setattr(workflow, "device_json", lambda name: {"det_name": name, "bias": {"voltage": 200.0}})
    opts = workflow.read_config(TIMERES, exp)["set"]
    flow = workflow.of_run(TIMERES, opts)
    names = [piece.name for piece in flow.slices]
    assert "trigger" in names and "trigger.ref" not in names and "trigger.dut" not in names
    versions = {piece.name: piece.version for piece in flow.slices}
    assert versions["current.ref"] == versions["current.dut"] == 3
    assert versions["readout.ref"] == versions["readout.dut"] == 9
    assert versions["digitizer.ref"] == versions["digitizer.dut"] == 7
    assert versions["trigger"] == 2
    needs = {piece.name: piece.needs for piece in flow.slices}
    # Either slot may need the other one's readout window for every event.
    assert needs["digitizer.ref"] == needs["digitizer.dut"] == ("readout.ref", "readout.dut")
    assert needs["trigger"] == ("digitizer.ref", "digitizer.dut")
    assert needs["reconstruction.ref"] == ("trigger", "digitizer.ref")
    assert needs["reconstruction.dut"] == ("trigger", "digitizer.dut")
    with project_root_context(tmp_path, ("raser_bench/timeres", "raser_bench/signal")):
        _, files = workflow._point(flow, {"det_name": "HPK-Si-PiN"}, dict(opts))
    assert files["trigger"]["level_V"] == {"ref": -0.002, "dut": -0.005}
    assert files["trigger"]["require"] == "ref"
    ref_i = names.index("reconstruction.ref")
    dut_i = names.index("reconstruction.dut")
    from raser.lifecycle import slices as slice_ops

    assert not slice_ops.reads(flow.slices, "reconstruction.dut.amplitude_threshold", ref_i)
    assert slice_ops.reads(flow.slices, "reconstruction.dut.amplitude_threshold", dut_i)


@pytest.mark.parametrize("template", ("timeres", "timeres-coincidence", "timeres-ref"))
def test_timeres_templates_enable_small_signal(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, template: str
) -> None:
    cfg = json.loads((EXAMPLES / "HPK-Si-PiN" / template / "config.json").read_text())
    exp = tmp_path / template
    exp.mkdir()
    (exp / "config.json").write_text(json.dumps(cfg))
    monkeypatch.setenv("RASER_PROJECT_PATH", str(tmp_path))
    opts = workflow.read_config(TIMERES, exp)["set"]
    assert opts["readout.small_signal"] is True


@pytest.mark.parametrize("old_version", [5, 6])
def test_digitizer_v7_invalidates_old_node_and_preserves_upstream_reuse(
    tmp_path: Path,
    old_version: int,
) -> None:
    from raser.lifecycle import nodes
    from raser_bench.signal import WORKFLOW as SIGNAL

    record = {
        "seed": 1,
        "slices": {
            piece.name: {
                "options": {
                    "digitizer.full_scale_V": None,
                    "digitizer.offset_V": None,
                }
                if piece.name == "digitizer"
                else {},
                "files": {},
                "shared": {"field": "field_node_a"} if piece.name == "current" else {},
                "axes": {},
                "version": old_version if piece.name == "digitizer" else piece.version,
            }
            for piece in SIGNAL.slices
            if not piece.shared
        },
    }
    jn_old = workflow.job_nodes(SIGNAL, record, 0, recorded_version=True)
    for stage in ("deposit", "current", "readout", "digitizer"):
        inputs, node_id = jn_old[stage]
        folder = nodes.node_dir(tmp_path, stage, node_id)
        part = nodes.start(
            folder, stage, inputs, {"code": f"v{old_version}-hist", "job": {"index": 0}}
        )
        nodes.finish(part)

    jn_new = workflow.job_nodes(SIGNAL, record, 0, recorded_version=False)
    for stage in ("deposit", "current", "readout"):
        assert jn_new[stage][1] == jn_old[stage][1]
        assert (
            nodes.found(
                nodes.node_dir(tmp_path, stage, jn_new[stage][1]), jn_new[stage][0]
            )
            is not None
        )

    dig_old_inputs, dig_old_id = jn_old["digitizer"]
    dig_new_inputs, dig_new_id = jn_new["digitizer"]
    assert dig_new_inputs["version"] == 7
    assert dig_new_id != dig_old_id
    assert (
        nodes.found(nodes.node_dir(tmp_path, "digitizer", dig_new_id), dig_new_inputs)
        is None
    )
    assert workflow.measured_thing(SIGNAL, dig_new_inputs) != workflow.measured_thing(
        SIGNAL, dig_old_inputs
    )


@pytest.mark.parametrize("old_version", [4, 5, 6, 7, 8])
def test_readout_v9_invalidates_old_node_preserves_upstream_and_cascades_downstream(
    tmp_path: Path,
    old_version: int,
) -> None:
    from raser.lifecycle import nodes
    from raser_bench.signal import WORKFLOW as SIGNAL

    record = {
        "seed": 1,
        "slices": {
            piece.name: {
                "options": {},
                "files": {},
                "shared": {"field": "field_node_a"}
                if piece.name in ("current", "readout")
                else {},
                "axes": {},
                "version": old_version if piece.name == "readout" else piece.version,
            }
            for piece in SIGNAL.slices
            if not piece.shared
        },
    }
    jn_old = workflow.job_nodes(SIGNAL, record, 0, recorded_version=True)
    for stage in (
        "deposit",
        "current",
        "readout",
        "digitizer",
        "trigger",
        "reconstruction",
    ):
        inputs, node_id = jn_old[stage]
        folder = nodes.node_dir(tmp_path, stage, node_id)
        part = nodes.start(
            folder, stage, inputs, {"code": f"v{old_version}-hist", "job": {"index": 0}}
        )
        nodes.finish(part)

    jn_new = workflow.job_nodes(SIGNAL, record, 0, recorded_version=False)
    for stage in ("deposit", "current"):
        assert jn_new[stage][1] == jn_old[stage][1]
        assert (
            nodes.found(
                nodes.node_dir(tmp_path, stage, jn_new[stage][1]), jn_new[stage][0]
            )
            is not None
        )

    rdo_old_in, rdo_old_id = jn_old["readout"]
    rdo_new_in, rdo_new_id = jn_new["readout"]
    assert rdo_new_in["version"] == 9
    assert jn_new["trigger"][0]["version"] == 2
    assert rdo_new_id != rdo_old_id
    assert (
        nodes.found(nodes.node_dir(tmp_path, "readout", rdo_new_id), rdo_new_in) is None
    )
    assert workflow.measured_thing(SIGNAL, rdo_new_in) != workflow.measured_thing(
        SIGNAL, rdo_old_in
    )

    for stage in ("digitizer", "trigger", "reconstruction"):
        assert jn_new[stage][1] != jn_old[stage][1]
        assert (
            nodes.found(
                nodes.node_dir(tmp_path, stage, jn_new[stage][1]), jn_new[stage][0]
            )
            is None
        )
