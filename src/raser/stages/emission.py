"""Content-addressed source blocks shared by deposit jobs."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from collections.abc import Mapping
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

import h5py

import raser
from raser.core.deposit import emission
from raser.core.deposit.emission import (
    EmissionBlock,
    Replay,
    parse_collimator,
    read_emission,
    write_emission,
)
from raser.core.deposit.simulate_deposits import DEVICE_ALONE, write_simulated_deposits
from raser.core.deposit.source_pose import SOURCE_PLACEMENT_KEYS
from raser.core.device.build_device import Detector
from raser.lifecycle import nodes
from raser.supports import process
from raser.supports.components import component_directory, config_path
from raser.supports.paths import calling_folder, refuse_in_templates
from raser.supports.seeding import MAX_INT64, as_positive_seed

VERSION = 3
DEFAULT_DECAYS = emission.DEFAULT_EMISSION_BLOCK_DECAYS


def emission_cache_root() -> Path:
    """Shared root for emission blocks: RASER_EMISSION_CACHE, else calling_folder()."""
    given = os.environ.get("RASER_EMISSION_CACHE", "").strip()
    target = (
        calling_folder() / Path(given).expanduser()
        if given
        else calling_folder().absolute()
    )
    return refuse_in_templates(target)


def _size_setting(size):
    if type(size) is not int or not 1 <= size <= 2**31 - 1:
        raise ValueError("invalid number of decays per emission block")
    return {} if size == DEFAULT_DECAYS else {"block_decays": size}


def deposit_inputs(source, master, index, saved=None):
    if saved is not None:
        if not saved.get("emission_version"):
            return {}
        extra = {
            k: saved[k] for k in ("emission_version", "block_decays") if k in saved
        }
    else:
        emission_source_snapshot(source)
        extra = {
            "emission_version": VERSION,
            **_size_setting(emission.EMISSION_BLOCK_DECAYS),
        }
    if index is not None:
        extra["emission_seed"] = emission_block_seed(master, index, 0)
    return extra


def emission_source_snapshot(source: dict) -> dict:
    """Take the effective source after component overrides, without placement."""
    parse_collimator(source)
    name = source.get("name", "unnamed")
    if not isinstance(name, str) or not name.strip():
        raise ValueError("expected a nonempty source name")
    nodes.check_name(name)
    return deepcopy(
        {
            key: value
            for key, value in source.items()
            if key not in ("file", "path", "par_cone", *SOURCE_PLACEMENT_KEYS)
        }
    )


def _index(value: int) -> int:
    if type(value) is not int or not 0 <= value <= MAX_INT64:
        raise ValueError("expected a nonnegative job or block index")
    return value


def emission_block_seed(master_seed: int, job: int, block: int) -> int:
    """Downstream axes never enter the source stream. Block zero uses s0 itself."""
    s0 = nodes.slice_seed(as_positive_seed(master_seed), _index(job), "emission", {})
    return nodes.stage_seed(s0, f"block/{block}") if _index(block) else s0


def emission_node_inputs(
    source: dict,
    world: str,
    block: int,
    seed: int,
    version: int = VERSION,
    *,
    size: int | None = None,
) -> dict:
    if not isinstance(world, str) or not world.strip():
        raise ValueError("missing world material")
    return {
        "slice": "emission",
        "version": version,
        "settings": {
            "world": world,
            "block": _index(block),
            **_size_setting(emission.EMISSION_BLOCK_DECAYS if size is None else size),
        },
        "components": {"source": emission_source_snapshot(source)},
        "upstream": {},
        "seed": as_positive_seed(seed, max_value=MAX_INT64),
    }


def emission_folder(
    work_root: Path, source: dict, world: str, block: int, seed: int
) -> Path:
    return _folder(work_root, emission_node_inputs(source, world, block, seed))


def _folder(work_root, inputs):
    source = inputs["components"]["source"]
    return (
        Path(work_root)
        / source.get("name", "unnamed")
        / "emission"
        / nodes.node_of(inputs)
    )


def _check_identity(inputs: dict, block: EmissionBlock) -> None:
    if block.generated != inputs["settings"].get("block_decays", DEFAULT_DECAYS):
        raise ValueError("emission.h5 decay count disagrees with node inputs")
    if block.block != inputs["settings"]["block"] or block.seed != inputs["seed"]:
        raise ValueError("emission.h5 block or seed disagrees with node inputs")


def load_reusable_emission_block(folder: Path, inputs: dict) -> EmissionBlock | None:
    """Only absence is a cache miss. Never replace an incomplete or damaged node."""
    if folder.name != nodes.node_of(inputs):
        raise ValueError(f"{folder}: unexpected emission node name")
    if not folder.exists():
        return None
    record = nodes.found(folder, inputs)
    if record is None:
        raise ValueError(f"{folder}: missing node.json")
    if (
        record.get("state") != "done"
        or record.get("stage") != "emission"
        or record.get("node") != folder.name
        or nodes.fingerprint(record.get("inputs")) != record["fingerprint"]
    ):
        raise ValueError(f"{folder}: incomplete or inconsistent emission node")
    block = read_emission(folder / "emission.h5")
    _check_identity(inputs, block)
    return block


def _produce(inputs):
    settings = inputs["settings"]
    size = settings.get("block_decays", DEFAULT_DECAYS)

    with TemporaryDirectory() as temp:
        path = Path(temp) / "emission.h5"
        request = dict(
            path=str(path),
            source=inputs["components"]["source"],
            world=settings["world"],
            block=settings["block"],
            seed=inputs["seed"],
            size=size,
        )
        subprocess.run(
            [sys.executable, "-m", "raser.core.deposit.geant4.collimator"],
            input=json.dumps(request),
            text=True,
            check=True,
        )
        return read_emission(path), json.loads(path.with_suffix(".json").read_text())


def publish_emission_block(
    folder: Path,
    inputs: dict,
    block: EmissionBlock | None = None,
    *,
    job_meta: dict,
    notes: Mapping[str, Any] | None = None,
) -> EmissionBlock:
    """Publish a complete .part directory or return the validated winner."""
    if block is not None:
        _check_identity(inputs, block)
    cached = load_reusable_emission_block(folder, inputs)
    if cached is not None:
        return cached
    held = nodes.lock(folder, wait=True)
    try:
        cached = load_reusable_emission_block(folder, inputs)
        if cached is not None:
            return cached
        if block is None:
            block, notes = _produce(inputs)
            _check_identity(inputs, block)
        job = {**job_meta, "seed": block.seed}
        noted = {"code": job.pop("code", raser.__version__), "job": job}
        part = nodes.start(folder, "emission", inputs, noted, held)
        write_emission(part / "emission.h5", block)
        nodes.finish(part, notes=dict(notes) if notes is not None else None)
        # On filesystems without locks finish may have kept another writer's block.
        result = load_reusable_emission_block(folder, inputs)
        if result is None:
            raise RuntimeError(f"{folder}: published emission node disappeared")
        return result
    finally:
        if held is not None:
            held.close()


def replay_stream(root, source, world, record):
    inputs = record["inputs"]
    if inputs["emission_version"] != VERSION:
        raise ValueError("unexpected emission version")
    s0 = inputs["emission_seed"]
    size = inputs.get("block_decays", DEFAULT_DECAYS)

    def load(number):
        seed = nodes.stage_seed(s0, f"block/{number}") if number else s0
        identity = emission_node_inputs(source, world, number, seed, size=size)
        folder = _folder(root, identity)
        refuse_in_templates(folder)
        job = {**record["job"], "code": record["code"]}
        return folder.name, publish_emission_block(folder, identity, job_meta=job)

    return Replay(load)


def write_replayed_deposits(path, devices, source, setup, *args, **kwargs):
    """Run downstream transport in its own interpreter, even for in-process jobs."""
    request = dict(
        path=str(path),
        root=str(emission_cache_root()),
        experiment=str(config_path(".").absolute()),
        devices={name: d.device_dict for name, d in devices.items()},
        source=source,
        setup=setup,
        args=args,
        kwargs=kwargs,
    )
    subprocess.run(
        [sys.executable, "-m", "raser.stages.emission"],
        input=json.dumps(request),
        text=True,
        check=True,
    )
    with h5py.File(path, "r") as file:
        return int(file.attrs["recorded_events"])


def _transport(path, root, experiment, devices, source, setup, args, kwargs):
    folder = Path(path).parent
    record = nodes.read(folder)
    world = (DEVICE_ALONE if setup is None else setup)["world"]
    replay = replay_stream(root, source, world, record)
    with component_directory(Path(experiment)):
        placed = {slot: Detector(dev["det_name"], dev) for slot, dev in devices.items()}
        write_simulated_deposits(
            path, placed, source, setup, *args, replay=replay, **kwargs
        )
    record["emission_blocks"] = replay.blocks
    nodes._write_json(folder / "node.json", record)


if __name__ == "__main__":
    try:
        _transport(**json.load(sys.stdin))
    finally:
        process.close()
