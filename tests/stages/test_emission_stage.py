"""Source nodes use actual setup snapshots, with no Geant4 transport."""

import json
import os
import shutil
import subprocess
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
from raser.core.deposit.deposits import Deposits, EventDeposits, write_deposits
from raser.core.deposit.emission import (
    ExitParticle,
    build_emission_block,
    write_emission,
)
from raser.core.deposit.source_pose import source_of
from raser.lifecycle import nodes, slices, workflow
from raser.stages import emission as emission_stage
from raser.stages.emission import (
    emission_block_seed,
    emission_cache_root,
    emission_folder,
    emission_node_inputs,
    emission_source_snapshot,
    load_reusable_emission_block,
    publish_emission_block,
    replay_stream,
    write_replayed_deposits,
)
from raser.supports import paths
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
                == root / "Sr90/emission/077cb2b9844c"
            )
    assert len({setup["sha256"] for setup in setups}) == 3
    assert not root.exists()


def test_source_and_stream_fingerprints(tmp_path, source):
    def identity(s, world=WORLD, block=0, seed=7):
        return emission_folder(tmp_path, s, world, block, seed).name

    initial = identity(source)
    assert initial == "077cb2b9844c"
    assert identity(source, block=1) == "4fa95e2814fc"
    assert identity(source, seed=8) == "bb78837d50ac"
    assert identity(source, world="G4_AIR") == "133e165baff7"
    assert identity({**source, "par_radius": 2500}) == "e37141155441"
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
    assert (
        nodes.node_of(emission_node_inputs(source, WORLD, 0, 7, version=2))
        == "4e28b9f7bb24"
        != initial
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
    assert default["emission_version"] == 3 and "version" not in default
    assert default_record["slices"]["deposit"]["emission_version"] == 3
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
    for change in (
        {"emission_version": 1},
        {"emission_version": 2},
        {"version": 8},
        {"block_decays": 500},
    ):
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
    assert full["emission_version"] == 3 and "block_decays" not in full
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
    assert limit == 80

    def load(number):
        assert number < 2 * limit
        requested.append(number)
        rows = [(3, [PARTICLE])] if number == limit - 1 else []
        return str(number), build_emission_block(number, number + 1, 10, rows)

    rows = emission.Replay(load).rows(start)
    if not start:
        assert next(rows).event == 3
    with pytest.raises(RuntimeError, match=f"{limit} consecutive empty"):
        next(rows)
    assert requested == list(range(2 * limit))


def test_default_emission_block_decays():
    assert emission.DEFAULT_EMISSION_BLOCK_DECAYS == 200_000
    assert emission.EMISSION_BLOCK_DECAYS == 200_000
    assert emission_stage.DEFAULT_DECAYS == 200_000
    assert emission_stage.VERSION == 3


@pytest.fixture
def parallel(monkeypatch, small):
    monkeypatch.delenv("RASER_LOCAL_WORKERS", raising=False)
    monkeypatch.setattr(emission_stage.process, "available_cpus", lambda **kw: 4)
    monkeypatch.setattr(emission_stage.process, "available_memory_bytes", lambda: None)


def _two_rows(inputs):
    number = inputs["settings"]["block"]
    records = [(i, [PARTICLE]) for i in (0, 1)]
    return build_emission_block(number, inputs["seed"], 10, records), {}


@pytest.mark.usefixtures("parallel")
def test_parallel_transport_keeps_only_consumed_prefix(tmp_path, source, monkeypatch):
    # One hit in block zero predicts three more blocks. Only two are needed.
    inputs = {
        **emission_stage.deposit_inputs(source, 1, 0),
        "settings": {"deposit.events_per_job": 4, "deposit.generated_limit": 50},
    }
    calls = []
    together = Barrier(3, timeout=5)

    def produce(inputs, *, workers):
        number = inputs["settings"]["block"]
        calls.append((number, workers))
        if workers > 1:
            together.wait()
        return _two_rows(inputs)

    def transport(path, devices, source, setup, *, replay, observers):
        events = []
        for i, row in enumerate(replay.rows(0)):
            for observer in observers:
                observer.recorded(i, i > 0)
            if i:
                p = row.particles[0]
                events.append(
                    EventDeposits(
                        i,
                        ["Device"],
                        [p.x],
                        [p.y],
                        [float(row.block)],
                        [p.t],
                        [p.ekin],
                        [1.0],
                    )
                )
            if len(events) == 4:
                break
        write_deposits(
            path,
            Deposits(
                5,
                {"Device": (None, None)},
                "any",
                None,
                events,
                generated_fraction=None,
                emission_probability=replay.probability,
            ),
        )

    monkeypatch.setattr(emission_stage, "_produce", produce)
    monkeypatch.setattr(emission_stage, "write_simulated_deposits", transport)

    def run(name, cache):
        folder = tmp_path / name
        folder.mkdir()
        record = {"inputs": inputs, "job": {}, "code": "test"}
        nodes._write_json(folder / "node.json", record)
        path = folder / "deposit.h5"
        emission_stage._transport(
            path, tmp_path / cache, tmp_path, {}, source, {"world": WORLD}, [], {}
        )
        return path.read_bytes(), nodes.read(folder)["emission_blocks"]

    with monkeypatch.context() as patch:
        patch.setattr(emission_stage.process, "available_cpus", lambda **kw: 1)
        serial = run("one", "serial")
    assert calls == [(0, 1), (1, 1), (2, 1)]
    calls.clear()
    assert run("many", "shared") == serial
    assert sorted(calls) == [(0, 1), (1, 3), (2, 3), (3, 3)]
    assert [(b["block"], b["stop_row"]) for b in serial[1]] == [(0, 2), (1, 2), (2, 1)]
    assert len(list((tmp_path / "shared").glob("Sr90/emission/*/emission.h5"))) == 4
    calls.clear()
    monkeypatch.setattr(
        emission_stage, "ThreadPoolExecutor", Mock(side_effect=AssertionError)
    )
    assert run("warm", "shared") == serial
    assert calls == []


@pytest.mark.usefixtures("parallel")
@pytest.mark.parametrize(("goal", "workers"), [(2, 0), (3, 1), (6, 2)])
def test_generated_target_starts_no_unneeded_children(
    tmp_path, source, monkeypatch, goal, workers
):
    calls = []

    def produce(inputs, *, workers):
        calls.append((inputs["settings"]["block"], workers))
        return _two_rows(inputs)

    monkeypatch.setattr(emission_stage, "_produce", produce)
    inputs = emission_stage.deposit_inputs(source, 1, 0)
    inputs["settings"] = {"deposit.generated_per_job": goal}
    record = {"inputs": inputs, "job": {}, "code": "test"}
    rows = replay_stream(tmp_path, source, WORLD, record).rows(0)
    for i in range(goal):
        assert next(rows).block == i // 2
    assert sorted(calls) == [(0, 1)] + [(n + 1, workers) for n in range(workers)]


@pytest.mark.usefixtures("parallel")
def test_failed_prefetch_propagates_and_releases_locks(tmp_path, source, monkeypatch):
    together = Barrier(2, timeout=5)

    def produce(inputs, *, workers):
        if workers == 2:
            together.wait()
        if inputs["settings"]["block"] == 2:
            raise subprocess.CalledProcessError(7, "collimator")
        return _two_rows(inputs)

    monkeypatch.setattr(emission_stage, "_produce", produce)
    inputs = emission_stage.deposit_inputs(source, 1, 0)
    inputs["settings"] = {"deposit.events_per_job": 100, "deposit.generated_limit": 6}
    counter = emission_stage._RecordCount()
    record = {"inputs": inputs, "job": {}, "code": "test"}
    stream = replay_stream(tmp_path, source, WORLD, record, counter=counter)
    rows = stream.rows(0)
    for i in range(2):
        assert next(rows).block == 0
        counter.recorded(i, True)
    with pytest.raises(subprocess.CalledProcessError) as failed:
        next(rows)
    assert failed.value.returncode == 7
    assert [b["block"] for b in stream.blocks] == [0]
    assert len(list(tmp_path.glob("Sr90/emission/*/emission.h5"))) == 2
    failed_dir = emission_folder(
        tmp_path, source, WORLD, 2, emission_block_seed(1, 0, 2)
    )
    assert not failed_dir.exists()
    held = nodes.lock(failed_dir)
    if held:
        held.close()


def test_emission_cache_root_env_fallback_and_template_guard(tmp_path, monkeypatch):
    caller = tmp_path / "caller"
    nested = caller / "nested" / "exp"
    nested.mkdir(parents=True)
    monkeypatch.chdir(nested)
    monkeypatch.setenv("RASER_CALL_PATH", str(caller))

    # Unset or whitespace-only falls back to calling_folder().
    assert emission_cache_root() == caller.resolve()
    for blank in ("", "   ", "\t\n "):
        monkeypatch.setenv("RASER_EMISSION_CACHE", blank)
        assert emission_cache_root() == caller.resolve()

    # Without RASER_CALL_PATH, falls back to current working directory.
    monkeypatch.delenv("RASER_CALL_PATH", raising=False)
    monkeypatch.delenv("RASER_EMISSION_CACHE", raising=False)
    assert emission_cache_root() == nested.resolve()

    # Absolute path (even with surrounding whitespace) resolves directly.
    monkeypatch.setenv("RASER_CALL_PATH", str(caller))
    abs_cache = tmp_path / "shared" / "cache"
    monkeypatch.setenv("RASER_EMISSION_CACHE", f"  {abs_cache}  ")
    assert emission_cache_root() == abs_cache.resolve()

    # Relative path resolves against calling_folder(), not nested cwd.
    monkeypatch.setenv("RASER_EMISSION_CACHE", "../rel_cache")
    assert emission_cache_root() == (tmp_path / "rel_cache").resolve()

    # Home tilde expansion follows supports/paths.py conventions.
    fake_home = tmp_path / "home"
    fake_home.mkdir()
    monkeypatch.setenv("HOME", str(fake_home))
    monkeypatch.setenv("RASER_EMISSION_CACHE", "~/em_cache")
    assert emission_cache_root() == (fake_home / "em_cache").resolve()

    # Built-in templates directory is refused in all forms (direct, relative, symlink, fallback).
    templates_copy = shutil.copytree(paths.TEMPLATES, tmp_path / "pkg" / "templates")
    monkeypatch.setattr(paths, "TEMPLATES", templates_copy)
    for bad in (
        str(templates_copy),
        str(templates_copy / "HPK-Si-PiN"),
        os.path.relpath(templates_copy / "HPK-Si-PiN", caller),
    ):
        monkeypatch.setenv("RASER_EMISSION_CACHE", bad)
        with pytest.raises(SystemExit, match="built-in templates"):
            emission_cache_root()

    link = tmp_path / "template_link"
    link.symlink_to(templates_copy / "HPK-Si-PiN")
    monkeypatch.setenv("RASER_EMISSION_CACHE", str(link))
    with pytest.raises(SystemExit, match="built-in templates"):
        emission_cache_root()

    # Fallback branch (unset RASER_EMISSION_CACHE) also refuses built-in templates.
    monkeypatch.delenv("RASER_EMISSION_CACHE", raising=False)
    monkeypatch.setenv("RASER_CALL_PATH", str(templates_copy / "HPK-Si-PiN"))
    with pytest.raises(SystemExit, match="built-in templates"):
        emission_cache_root()


@pytest.mark.parametrize("path_mode", ["absolute", "relative"])
def test_cross_directory_emission_cache_reuse_and_fingerprint_invariance(
    tmp_path, monkeypatch, source, path_mode
):
    cache = tmp_path / "shared_cache"
    dir_a = tmp_path / "work_a"
    dir_b = tmp_path / "sub" / "work_b"
    dir_a.mkdir(parents=True)
    dir_b.mkdir(parents=True)

    # First verify planning fingerprints are invariant to RASER_EMISSION_CACHE.
    def plan_in(work_dir, cache_env):
        monkeypatch.chdir(work_dir)
        monkeypatch.setenv("RASER_CALL_PATH", str(work_dir))
        if cache_env is None:
            monkeypatch.delenv("RASER_EMISSION_CACHE", raising=False)
        else:
            monkeypatch.setenv("RASER_EMISSION_CACHE", cache_env)
        project = named_project("HPK-Si-PiN")
        exp = project / "signal"
        stamp = Mock(wraps=workflow._stamp)
        with monkeypatch.context() as patch:
            patch.setattr(workflow, "_stamp", stamp)
            assert main(["deposit", str(exp), "--seed", "1", "--dry-run"]) == 0
        flow, record = stamp.call_args.args[:2]
        dep_inputs, dep_node = workflow.job_nodes(flow, record, 0)["deposit"]
        return exp, dep_inputs, dep_node

    env_a = str(cache) if path_mode == "absolute" else os.path.relpath(cache, dir_a)
    env_b = str(cache) if path_mode == "absolute" else os.path.relpath(cache, dir_b)
    exp_a, inputs_a, node_a = plan_in(dir_a, env_a)
    _, inputs_unset, node_unset = plan_in(dir_a, None)
    exp_b, inputs_b, node_b = plan_in(dir_b, env_b)
    assert node_a == node_unset == node_b
    assert inputs_a == inputs_unset == inputs_b
    assert str(cache) not in json.dumps(inputs_a)
    assert "RASER_EMISSION_CACHE" not in json.dumps(inputs_a)

    # Now exercise write_replayed_deposits -> _transport -> replay_stream across dir_a & dir_b.
    monkeypatch.setattr(emission, "EMISSION_BLOCK_DECAYS", 10)
    produced = []
    replayed_rows = []

    def fake_produce(inputs, *, workers):
        assert workers == 1
        produced.append(inputs["settings"]["block"])
        block = build_emission_block(
            inputs["settings"]["block"], inputs["seed"], 10, [(4, [PARTICLE])]
        )
        return block, {"decays": 10}

    def fake_write_simulated_deposits(
        path, devices, src, setup, *args, replay, **kwargs
    ):
        row = next(replay.rows(0))
        replayed_rows.append(row)
        with h5py.File(path, "w") as out:
            out.attrs["recorded_events"] = 1
        return 1

    def in_process_subprocess(cmd, *, input, text, check):
        assert cmd[-2:] == ["-m", "raser.stages.emission"]
        emission_stage._transport(**json.loads(input))
        return subprocess.CompletedProcess(cmd, 0)

    monkeypatch.setattr(emission_stage, "_produce", fake_produce)
    monkeypatch.setattr(
        emission_stage, "write_simulated_deposits", fake_write_simulated_deposits
    )
    monkeypatch.setattr(emission_stage.subprocess, "run", in_process_subprocess)

    class _DummyDetector:
        device_dict = {"det_name": "HPK-Si-PiN"}

    monkeypatch.setattr(emission_stage, "Detector", lambda name, d: _DummyDetector())

    def run_deposit(work_dir, exp_dir, cache_env):
        monkeypatch.setenv("RASER_CALL_PATH", str(work_dir))
        monkeypatch.setenv("RASER_EMISSION_CACHE", cache_env)
        monkeypatch.chdir(exp_dir)
        dep_inputs = {
            **emission_stage.deposit_inputs(source, 1, 0),
            "slice": "deposit",
        }
        dep_folder = exp_dir / "nodes" / "deposit" / nodes.node_of(dep_inputs)
        part = nodes.start(
            dep_folder,
            "deposit",
            dep_inputs,
            {"job": {"index": 0, "master_seed": 1}, "code": "test"},
        )
        recorded = write_replayed_deposits(
            part / "deposit.h5",
            {"Device": _DummyDetector()},
            source,
            {"world": WORLD},
        )
        assert recorded == 1
        nodes.finish(part)
        return nodes.read(dep_folder)

    rec_a = run_deposit(dir_a, exp_a, env_a)
    assert produced == [0]
    assert not (dir_a / "Sr90").exists()
    assert not (exp_a / "Sr90").exists()
    em_node_id = rec_a["emission_blocks"][0]["node"]
    em_folder = cache.resolve() / "Sr90" / "emission" / em_node_id
    assert (em_folder / "emission.h5").is_file()
    assert (em_folder / "node.json").is_file()
    em_record = nodes.read(em_folder)
    assert str(cache) not in json.dumps(em_record["inputs"])
    assert "RASER_EMISSION_CACHE" not in json.dumps(em_record["inputs"])

    def snapshot():
        return {
            p.name: (p.stat().st_ino, p.stat().st_mtime_ns, nodes.file_digest(p))
            for p in em_folder.iterdir()
        }

    before = snapshot()
    rec_b = run_deposit(dir_b, exp_b, env_b)
    assert produced == [0]
    assert snapshot() == before
    assert not list(em_folder.parent.glob("*.part"))
    assert not (dir_b / "Sr90").exists()
    assert rec_b["emission_blocks"] == rec_a["emission_blocks"]
    assert replayed_rows[0] == replayed_rows[1]


def test_v3_and_v2_coexist_and_legacy_run_json_is_distinguished(
    tmp_path, monkeypatch, source
):
    cache = tmp_path / "cache"
    v2_inputs = emission_node_inputs(source, WORLD, 0, 7, version=2)
    v3_inputs = emission_node_inputs(source, WORLD, 0, 7)
    v2_id = nodes.node_of(v2_inputs)
    v3_id = nodes.node_of(v3_inputs)
    assert v2_id == "4e28b9f7bb24"
    assert v3_id == "077cb2b9844c"
    assert v2_id != v3_id
    assert "block_decays" not in v2_inputs["settings"]
    assert "block_decays" not in v3_inputs["settings"]

    # Place a valid legacy v2 (1,000,000 decays) block in the shared cache.
    v2_folder = cache / "Sr90" / "emission" / v2_id
    v2_folder.mkdir(parents=True)
    v2_block = build_emission_block(0, 7, 1_000_000, [(4, [PARTICLE])])
    write_emission(v2_folder / "emission.h5", v2_block)
    (v2_folder / "node.json").write_text(
        json.dumps(
            {
                "stage": "emission",
                "node": v2_id,
                "fingerprint": nodes.fingerprint(v2_inputs),
                "inputs": v2_inputs,
                "state": "done",
                "code": "legacy",
                "job": {"index": 0, "seed": 7},
            }
        )
    )
    v2_before = {
        p.name: (p.stat().st_ino, p.stat().st_mtime_ns, nodes.file_digest(p))
        for p in v2_folder.iterdir()
    }

    # Publish and load a v3 (200,000 decays) block in the same cache directory.
    v3_folder = emission_folder(cache, source, WORLD, 0, 7)
    assert v3_folder == cache / "Sr90" / "emission" / v3_id
    v3_block = build_emission_block(0, 7, 200_000, [(2, [PARTICLE])])
    published = publish_emission_block(
        v3_folder, v3_inputs, v3_block, job_meta={"index": 0}
    )
    assert published.generated == 200_000 and published.event.tolist() == [2]
    loaded = load_reusable_emission_block(v3_folder, v3_inputs)
    assert loaded is not None and loaded.generated == 200_000
    assert {
        p.name: (p.stat().st_ino, p.stat().st_mtime_ns, nodes.file_digest(p))
        for p in v2_folder.iterdir()
    } == v2_before

    # Verify legacy run.json (emission_version=2) is recognized by job_nodes & measured_thing.
    project = named_project("HPK-Si-PiN")
    exp = project / "signal"
    stamp = Mock(wraps=workflow._stamp)
    with monkeypatch.context() as patch:
        patch.setattr(workflow, "_stamp", stamp)
        assert main(["deposit", str(exp), "--seed", "1", "--dry-run"]) == 0
    flow, v3_record = stamp.call_args.args[:2]
    v3_dep_inputs, v3_dep_id = workflow.job_nodes(flow, v3_record, 0)["deposit"]
    assert v3_dep_inputs["emission_version"] == 3

    v2_record = deepcopy(v3_record)
    v2_record["slices"]["deposit"]["emission_version"] = 2
    v2_dep_inputs, v2_dep_id = workflow.job_nodes(
        flow, v2_record, 0, recorded_version=True
    )["deposit"]
    assert v2_dep_inputs["emission_version"] == 2
    assert "block_decays" not in v2_dep_inputs
    assert v2_dep_id != v3_dep_id
    assert workflow.job_nodes(flow, v2_record, 0)["deposit"] == (
        v3_dep_inputs,
        v3_dep_id,
    )
    assert workflow.measured_thing(flow, v2_dep_inputs) != workflow.measured_thing(
        flow, v3_dep_inputs
    )
    deposit_index = next(i for i, s in enumerate(flow.slices) if s.name == "deposit")
    assert deposit_index in slices.to_run_again(flow.slices, v2_record, v3_record)
    with pytest.raises(ValueError, match="unexpected emission version"):
        replay_stream(
            cache,
            source,
            WORLD,
            {"inputs": v2_dep_inputs, "job": {}, "code": "legacy"},
        )
