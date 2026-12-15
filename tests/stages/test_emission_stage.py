"""Source nodes use actual setup snapshots, with no Geant4 transport."""

import json
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from dataclasses import replace
from pathlib import Path
from threading import Barrier
from unittest.mock import Mock

import h5py
import pytest

from raser.cli.raser import main
from raser.core.deposit import emission
from raser.core.deposit.emission import (
    ExitParticle,
    build_emission_block,
)
from raser.core.deposit.source_pose import source_of
from raser.lifecycle import nodes, workflow
from raser.stages.emission import (
    emission_block_seed,
    emission_folder,
    emission_node_inputs,
    emission_source_snapshot,
    load_reusable_emission_block,
    publish_emission_block,
)
from raser.supports.components import read_g4setup
from raser.supports.paths import named_project, project_root_context

WORLD = "G4_Galactic"
PARTICLE = ExitParticle(11, 0, 0, 0, 0, 1, 0.35, 2e-9)


@pytest.fixture
def source():
    # Keep the published fingerprint tied to the explicit manual example.
    page = Path(__file__).resolve().parents[2] / "docs/cn/components/deposit.md"
    example = next(
        section
        for section in page.read_text().split("```json")[1:]
        if '"collimator"' in section.split("```")[0]
    )
    return json.loads(example.split("```")[0])


def test_real_setups_and_overrides(tmp_path, source):
    root = tmp_path / "work"
    with project_root_context(tmp_path, ("raser_bench/signal", "raser_bench/timeres")):
        setups = [
            read_g4setup(name)
            for name in ("device_alone", "time_resolution", "pcb_readout_gdml")
        ]
        for i, setup in enumerate(setups):
            assert setup["world"] == WORLD
            assert source_of(setup) == source
            assert emission_source_snapshot({**source, "par_cone": None}) == source
            with pytest.raises(ValueError, match="par_cone"):
                emission_source_snapshot({**source, "par_cone": 15})
            path = tmp_path / f"source-{i}.json"
            path.write_text(json.dumps({**source, "par_radius": 2500}))
            setup["source"].update(name=str(path), par_radius=0)
            effective = source_of(setup)
            assert effective == source
            assert (
                emission_folder(root, effective, setup["world"], 0, 7)
                == root / "Sr90/emission/4e28b9f7bb24"
            )
    assert len({setup["sha256"] for setup in setups}) == 3
    assert not root.exists()


def test_source_and_stream_fingerprints(tmp_path, source):
    def identity(s, world=WORLD, block=0, seed=7):
        return emission_folder(tmp_path, s, world, block, seed).name

    initial = identity(source)
    assert initial == "4e28b9f7bb24"
    assert identity(source, block=1) == "b64917812168"
    assert identity(source, seed=8) == "ba0687fe162e"
    assert identity(source, world="G4_AIR") == "6686e7a423d1"
    assert identity({**source, "par_radius": 2500}) == "a7b6d1e6aca0"
    assert (
        identity(
            {**source, "at": [0, 0, -60000], "towards": [1, 0, 1], "file": "decay/Sr90"}
        )
        == initial
    )
    for key, value in (
        ("name", "Sr90_example"),
        ("description", ""),
        ("activity", 3.6e7),
        ("nuclides", [[38, 90]]),
    ):
        assert identity({**source, key: value}) != initial
    for key, value in (
        ("material", "G4_Al"),
        ("radius", 400),
        ("length", 2500),
        ("outer_side", 9000),
    ):
        assert (
            identity({**source, "collimator": {**source["collimator"], key: value}})
            != initial
        )
    assert (
        nodes.node_of(emission_node_inputs(source, WORLD, 0, 7, version=1)) != initial
    )
    with pytest.raises(ValueError):
        identity({**source, "name": "../Sr90"})
    snapshot = emission_source_snapshot(source)
    source["collimator"]["length"] = 4000
    assert identity(snapshot) == initial

    s0 = nodes.slice_seed(123, 1, "emission", {})
    assert emission_block_seed(123, 1, 0) == s0
    assert emission_block_seed(123, 1, 2) == nodes.stage_seed(s0, "block/2")
    assert identity(snapshot, seed=emission_block_seed(123, 2, 0)) != identity(
        snapshot, seed=s0
    )


@pytest.fixture
def small(monkeypatch):
    monkeypatch.setattr(emission, "EMISSION_BLOCK_DECAYS", 10)


@pytest.mark.usefixtures("small")
def test_two_downstream_jobs_reuse_without_writes(tmp_path, source):
    root = tmp_path / "work"
    path = tmp_path / "source.json"
    path.write_text(json.dumps(source))
    first = {
        "run": "signal",
        "g4setup": "device_alone",
        "device": "HPK-Si-PiN",
        "slots": ["Device"],
        "edep_min": None,
        "axes": {"field.voltage": 100},
    }
    second = {
        "run": "timeres",
        "g4setup": "time_resolution",
        "device": "HPK-Si-LGAD",
        "slots": ["ref", "dut"],
        "edep_min": 0.01,
        "coincidence_window_ns": 10,
        "axes": {"field.dut.voltage": 200},
    }
    assert nodes.slice_seed(123, 1, "deposit", first["axes"]) != nodes.slice_seed(
        123, 1, "deposit", second["axes"]
    )
    generated = []

    def job(config):
        with project_root_context(tmp_path, ("raser_bench/timeres",)):
            setup = read_g4setup(config["g4setup"])
            setup["source"]["name"] = str(path)
            if config["run"] == "timeres":
                setup["source"].update(at=[0, 0, -100], towards=[1, 0, 10])
            effective = source_of(setup)
        assert [
            step["slot"] for step in setup["along_beam"] if "slot" in step
        ] == config["slots"]
        seed = emission_block_seed(123, 1, 0)
        inputs = emission_node_inputs(effective, setup["world"], 0, seed)
        folder = emission_folder(root, effective, setup["world"], 0, seed)
        block = load_reusable_emission_block(folder, inputs)
        if block is None:
            generated.append(config["run"])
            block = build_emission_block(0, seed, 10, [(4, [PARTICLE])])
            block = publish_emission_block(
                folder,
                inputs,
                block,
                job_meta={**config, "index": 1, "master_seed": 123},
            )
        return folder, inputs, block

    folder, inputs, original = job(first)

    def files():
        return {
            p.name: (p.stat().st_ino, p.stat().st_mtime_ns, nodes.file_digest(p))
            for p in folder.iterdir()
        }

    before = files()
    assert set(before) == {"node.json", "emission.h5"}
    assert "emission_check" not in nodes.read(folder)
    assert nodes.read(folder)["job"]["run"] == "signal"
    reused, _, block = job(second)
    assert reused == folder and generated == ["signal"]
    assert block.event.tolist() == [4] and block.t.tolist() == [2e-9]
    assert publish_emission_block(
        folder, inputs, original, job_meta=second
    ).event.tolist() == [4]
    assert files() == before and not list(folder.parent.glob("*.part"))


@pytest.mark.usefixtures("small")
def test_reuse_rejects_incomplete_mismatched_and_corrupt_blocks(tmp_path, source):
    folder = emission_folder(tmp_path, source, WORLD, 1, 7)
    inputs = emission_node_inputs(source, WORLD, 1, 7)
    block = build_emission_block(1, 7, 10, [(4, [PARTICLE])])
    publish_emission_block(folder, inputs, block, job_meta={})
    assert "emission_check" not in nodes.read(folder)
    original = nodes.read(folder)
    changes: list[dict] = [{"state": "running"}, {"state": "ended"}, {"inputs": {}}]
    for change in changes:
        (folder / "node.json").write_text(json.dumps({**original, **change}))
        with pytest.raises(ValueError):
            load_reusable_emission_block(folder, inputs)
    (folder / "node.json").write_text(
        json.dumps({**original, "fingerprint": original["fingerprint"][:12] + "0" * 52})
    )
    with pytest.raises(RuntimeError, match="fingerprints"):
        load_reusable_emission_block(folder, inputs)
    (folder / "node.json").write_text(json.dumps(original))
    with h5py.File(folder / "emission.h5", "r+") as data:
        data.attrs["seed"] = 8
    with pytest.raises(ValueError, match="seed"):
        load_reusable_emission_block(folder, inputs)
    with h5py.File(folder / "emission.h5", "r+") as data:
        data.attrs["seed"] = 7
        data["count"][0] = 2
    with pytest.raises(ValueError, match="counts"):
        publish_emission_block(folder, inputs, block, job_meta={})


@pytest.mark.usefixtures("small")
def test_publish_retains_notes_and_one_code_version(tmp_path, source):
    source["par_radius"] = 2500
    inputs = emission_node_inputs(source, WORLD, 0, 7)
    folder = emission_folder(tmp_path, source, WORLD, 0, 7)
    block = build_emission_block(0, 7, 10, [])
    job = {"index": 1, "code": "test-version"}
    notes = {"decays": 10, "stopped": 3}
    publish_emission_block(
        folder,
        inputs,
        block,
        job_meta=job,
        notes=notes,
    )
    record = nodes.read(folder)
    assert record["notes"] == notes
    assert record["code"] == job["code"]
    assert record["job"] == {"index": 1, "seed": 7}
    publish_emission_block(folder, inputs, block, job_meta={}, notes={"stopped": 4})
    assert nodes.read(folder) == record


@pytest.mark.usefixtures("small")
def test_failed_write_stays_private_and_unlocks(tmp_path, source):
    inputs = emission_node_inputs(source, WORLD, 0, 7)
    folder = emission_folder(tmp_path, source, WORLD, 0, 7)
    block = build_emission_block(0, 7, 10, [(4, [PARTICLE])])
    invalid = deepcopy(block)
    invalid.dz[0] = -1
    with pytest.raises(ValueError):
        publish_emission_block(folder, inputs, invalid, job_meta={})
    assert not folder.exists() and load_reusable_emission_block(folder, inputs) is None
    assert len(list(folder.parent.glob("*.part"))) == 1
    publish_emission_block(folder, inputs, block, job_meta={})
    assert nodes.read(folder)["state"] == "done" and not list(
        folder.parent.glob("*.part")
    )


@pytest.mark.usefixtures("small")
def test_racing_writers_read_the_winner_without_locks(tmp_path, source, monkeypatch):
    folder = emission_folder(tmp_path, source, WORLD, 0, 7)
    inputs = emission_node_inputs(source, WORLD, 0, 7)
    barrier = Barrier(2, timeout=10)
    finish = nodes.finish

    def simultaneous_finish(part, *, notes):
        assert part.suffix == ".part" and (part / "emission.h5").is_file()
        barrier.wait()
        return finish(part, notes=notes)

    monkeypatch.setattr(nodes, "lock", lambda folder, wait: None)
    monkeypatch.setattr(nodes, "finish", simultaneous_finish)

    def publish(event):
        block = build_emission_block(0, 7, 10, [(event, [PARTICLE])])
        return publish_emission_block(
            folder,
            inputs,
            block,
            job_meta={"writer": event},
        ).event.tolist()

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(publish, [1, 2]))
    assert results == [[nodes.read(folder)["job"]["writer"]]] * 2
    assert not list(folder.parent.glob("*.part"))


def test_planned_inputs_and_independent_slice_version(monkeypatch, source):
    project = named_project("HPK-Si-PiN")
    folder = project / "signal"
    config = folder / "config.json"
    options = json.loads(config.read_text())

    def plan():
        stamp = Mock(wraps=workflow._stamp)
        with monkeypatch.context() as patch:
            patch.setattr(workflow, "_stamp", stamp)
            assert main(["deposit", str(folder), "--seed", "1", "--dry-run"]) == 0
        flow, record = stamp.call_args.args[:2]
        inputs, n = workflow.job_nodes(flow, record, 0)["deposit"]
        return flow, record, inputs, n

    default_flow, default_record, default, default_id = plan()
    assert default["emission_version"] == 2 and "version" not in default
    assert default_record["slices"]["deposit"]["emission_version"] == 2
    bumped = replace(
        default_flow,
        slices=tuple(
            replace(piece, version=7) if piece.name == "deposit" else piece
            for piece in default_flow.slices
        ),
    )
    current, current_id = workflow.job_nodes(bumped, default_record, 0)["deposit"]
    assert current == {**default, "version": 7} and current_id != default_id
    measure = workflow.measured_thing(bumped, current)
    for change in ({"emission_version": 1}, {"version": 8}, {"block_decays": 500}):
        assert measure != workflow.measured_thing(bumped, {**current, **change})
    assert measure == workflow.measured_thing(bumped, {**current, "emission_seed": 3})
    assert workflow.job_nodes(bumped, default_record, 0, recorded_version=True)[
        "deposit"
    ] == (default, default_id)
    options["deposit"]["g4setup"] = {"name": "device_alone", "source": "decay/Am241"}
    config.write_text(json.dumps(options))
    _, _, ordinary, _ = plan()
    assert not ordinary.keys() & {
        "version",
        "emission_version",
        "emission_seed",
        "block_decays",
    }
    (folder / "sample.json").write_text(json.dumps(source))
    options["deposit"]["g4setup"] = {
        "name": "device_alone",
        "source": {"name": "./sample.json"},
    }
    config.write_text(json.dumps(options))
    _, _, full, n = plan()
    assert full["emission_seed"] == nodes.slice_seed(1, 0, "emission", {})
    assert full["emission_version"] == 2 and "block_decays" not in full
    with monkeypatch.context() as patch:
        patch.setattr(emission, "EMISSION_BLOCK_DECAYS", 500)
        flow, record, small, small_node = plan()
        assert small_node != n and small["block_decays"] == 500
        assert small["seed"] == ordinary["seed"]
        assert set(emission_node_inputs(source, WORLD, 0, 7)["settings"]) == {
            "world",
            "block",
            "block_decays",
        }
    assert workflow.job_nodes(flow, record, 0, recorded_version=True)["deposit"] == (
        small,
        small_node,
    )
    assert workflow.job_nodes(flow, record, 0)["deposit"] == (full, n)
    assert (
        not (folder / "nodes").exists() and not (Path.cwd() / source["name"]).exists()
    )
    (folder / "sample.json").write_text(json.dumps({**source, "par_cone": 15}))
    with pytest.raises(ValueError, match="par_cone"):
        plan()


def test_lazy_stream_counts_empty_and_partial_blocks():
    requests = []

    def load(n):
        requests.append(n)
        records = [
            [(0, [PARTICLE, PARTICLE]), (4, [PARTICLE])],
            [],
            [(1, [PARTICLE]), (3, [PARTICLE])],
        ][n]
        return str(n), build_emission_block(n, 7 + n, 10, records)

    replay = emission.Replay(load)
    rows = replay.rows(0)
    assert next(rows).particles == (PARTICLE, PARTICLE)
    assert next(rows).event == 4 and requests == [0]
    assert next(rows).block == 2 and requests == [0, 1, 2]
    assert [b["stop_row"] for b in replay.blocks] == [2, 0, 1]
    assert replay.probability == 4 / 30
    single = emission.Replay(load)
    assert next(single.rows(3)).event == 3
    assert single.blocks == [
        dict(node="2", block=2, seed=9, first_row=1, stop_row=2, emitted=2, decays=10.0)
    ]


def test_block_size_cannot_alias_production(tmp_path, source):
    small = emission_node_inputs(source, WORLD, 0, 7, size=10)
    full = emission_node_inputs(source, WORLD, 0, 7)
    assert nodes.node_of(small) != nodes.node_of(full)
    block = build_emission_block(0, 7, 10, [])
    with pytest.raises(ValueError, match="decay count"):
        publish_emission_block(
            emission_folder(tmp_path, source, WORLD, 0, 7), full, block, job_meta={}
        )


@pytest.mark.parametrize("start", [0, 3])
def test_consecutive_empty_blocks_are_bounded_even_when_skipping(start):
    requested = []
    limit = emission.MAX_CONSECUTIVE_EMPTY_BLOCKS

    def load(number):
        assert number < 2 * limit
        requested.append(number)
        rows = [(3, [PARTICLE])] if number == limit - 1 else []
        return str(number), build_emission_block(number, number + 1, 10, rows)

    rows = emission.Replay(load).rows(start)
    if not start:
        assert next(rows).event == 3
    with pytest.raises(RuntimeError, match="16 consecutive empty"):
        next(rows)
    assert requested == list(range(2 * limit))
