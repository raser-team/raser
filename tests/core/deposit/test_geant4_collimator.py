"""Native source and replay, with a separate interpreter per Geant4 run."""

import json
import os
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import numpy as np
import pytest

from raser.core.deposit import emission
from raser.core.deposit.deposits import read_deposits
from raser.core.deposit.emission import read_emission
from raser.core.deposit.simulate_deposits import DEVICE_ALONE
from raser.core.deposit.source_pose import axis_and_plane, source_of
from raser.core.device.build_device import Detector
from raser.lifecycle import nodes
from raser.stages.emission import deposit_inputs, replay_stream, write_replayed_deposits
from raser.supports.seeding import event_seed

pytestmark = [pytest.mark.geant4, pytest.mark.slow]
ROOT = Path(__file__).resolve().parents[3]


@pytest.fixture
def small_blocks(monkeypatch):
    monkeypatch.setattr(emission, "EMISSION_BLOCK_DECAYS", 500)
    monkeypatch.setenv(
        "PYTHONPATH",
        os.pathsep.join([str(ROOT / "src"), os.environ.get("PYTHONPATH", "")]),
    )


def _source_block(root, source, master, number):
    inputs = deposit_inputs(source, master, 0)
    assert inputs["block_decays"] == 500
    record = {
        "job": {"master_seed": master, "index": 0},
        "inputs": inputs,
        "code": "test",
    }
    stream = replay_stream(root, source, DEVICE_ALONE["world"], record)
    name, block = stream.load(number)
    folder = root / source["name"] / "emission" / name
    assert "emission_check" not in nodes.read(folder)
    assert block.decays == 500.0 and block.generated_fraction == 1.0
    return folder, block


def _transport(root, source, master, count, start=0, *, pose=None):
    inputs = deposit_inputs(source, master, 0)
    assert inputs["block_decays"] == 500
    job = {"master_seed": master, "index": 0}
    folder = root / "nodes/deposit" / nodes.node_of(inputs)
    part = nodes.start(folder, "deposit", inputs, {"job": job, "code": "test"})
    # Place the exit 100 um before the pad so the boundary events are recorded.
    setup = dict(
        DEVICE_ALONE, source=pose or {"at": [0, 0, 16900], "towards": [0, 0, 17000]}
    )
    write_replayed_deposits(
        str(part / "deposit.h5"),
        {"Device": Detector("HPK-Si-PiN")},
        source,
        setup,
        None,
        7,
        {"Device": (None, None)},
        "any",
        None,
        generated=count,
        generated_limit=count,
        start_event=start,
        event_seed=event_seed(7, start) if count == 1 else None,
    )
    nodes.finish(part)
    return read_deposits(str(folder / "deposit.h5")), nodes.read(folder)[
        "emission_blocks"
    ]


def test_native_default_source_cross_block_and_single_event(small_blocks):
    root = Path.cwd()
    source = source_of(DEVICE_ALONE)
    # Each run owns its Geant4 process. The two block seeds are independent.
    with ThreadPoolExecutor(max_workers=2) as pool:
        later = pool.submit(_source_block, root, source, 31, 1)
        folder, first = _source_block(root, source, 31, 0)
        next_folder, _ = later.result()
    notes = nodes.read(folder)["notes"]
    assert notes["decays"] == 500 and notes["stopped"] > 0 and notes["local_MeV"] > 0
    stop = notes["first_stop"]
    assert stop["kinetic_MeV"] == pytest.approx(stop["added_MeV"])
    assert (
        (first.particle == 22).sum()
        >= notes["brem_exits"]
        >= notes["brem_from_stopped"]
        > 0
    )
    assert (first.count > 1).any() and (first.t > 0).all()
    # A vacuum track inside the bore whose backward extension misses the
    # entrance must have emerged from the wall, not the axial point source.
    bore = source["collimator"]
    back = bore["length"] / first.dz
    from_wall = (
        np.hypot(first.x - back * first.dx, first.y - back * first.dy) > bore["radius"]
    )
    assert (
        (first.particle == 11)
        & (np.hypot(first.x, first.y) < bore["radius"])
        & from_wall
    ).any()

    def snapshot():
        return {
            p: (p.stat().st_ino, p.stat().st_mtime_ns, nodes.file_digest(p))
            for node in (folder, next_folder)
            for p in node.iterdir()
        }

    before = snapshot()
    boundary = first.emitted
    with ThreadPoolExecutor(max_workers=2) as pool:
        replay = pool.submit(_transport, root / "single", source, 31, 1, boundary)
        batch, used = _transport(root / "batch", source, 31, boundary + 1)
        single, rows = replay.result()
    assert [b["node"] for b in used] == [folder.name, next_folder.name]
    assert [b["stop_row"] for b in used] == [boundary, 1]
    second = read_emission(folder.parent / used[1]["node"] / "emission.h5")
    assert second.generated_fraction == 1.0 and second.decays == 500.0
    assert batch.generated_events == boundary + 1 and batch.generated_fraction is None
    assert batch.emission_probability == (boundary + second.emitted) / 1000
    assert rows == [used[1]]
    assert single.emission_probability == second.emitted / 500
    assert single.events == [next(e for e in batch.events if e.event == boundary)]
    assert snapshot() == before and not list(root.rglob("*.part"))


def test_oblique_sr90_primary_directions_and_one_decay_replay(small_blocks):
    root = Path.cwd()
    source = source_of(DEVICE_ALONE)
    folder, _ = _source_block(root, source, 31, 0)
    block = read_emission(folder / "emission.h5")
    pose = {"at": [-4, 3, 16900], "towards": [0, 0, 17000]}
    axis, first, second = axis_and_plane(pose["at"], pose["towards"])
    rotation = np.column_stack((first, second, axis))
    world = rotation @ np.stack((block.dx, block.dy, block.dz))
    offsets = np.cumsum([0, *block.count])
    batch, _ = _transport(root / "oblique", source, 31, block.emitted, pose=pose)
    for event in batch.events:
        i = event.event
        assert event.primary_count == block.count[i]
        assert event.primary_track_id == list(range(1, int(block.count[i]) + 1))
        directions = np.stack((event.primary_dx, event.primary_dy, event.primary_dz))
        np.testing.assert_allclose(
            directions, world[:, offsets[i] : offsets[i + 1]], rtol=0, atol=1e-15
        )
    target = next(
        e for e in batch.events if e.primary_count is not None and e.primary_count >= 2
    )
    single, _ = _transport(root / "replayed", source, 31, 1, target.event, pose=pose)
    (replayed,) = single.events
    assert replayed == target
    for name in ("primary_dx", "primary_dy", "primary_dz"):
        assert np.asarray(getattr(replayed, name)).tobytes() == np.asarray(
            getattr(target, name)
        ).tobytes()


def test_native_americium_alpha_and_delayed_products(small_blocks):
    root = Path.cwd()
    source = source_of(
        {
            "source": {
                "name": "decay/Am241",
                "par_cone": None,
                "collimator": source_of(DEVICE_ALONE)["collimator"],
            }
        }
    )
    _, block = _source_block(root, source, 1, 0)
    alpha = 1000020040
    assert alpha in block.particle and 22 in block.particle
    assert (block.t[block.particle == 22] > 1e-9).any()
    deposits, rows = _transport(root / "alpha", source, 1, block.emitted)
    assert rows[0]["stop_row"] == block.emitted
    assert deposits.emission_probability == block.emitted / 500
    assert any(
        e.pdg is not None and alpha in e.pdg and sum(e.e) > 0 for e in deposits.events
    )
    assert any(min(e.t) > 1e-9 for e in deposits.events)


def test_native_replay_retains_both_primaries_and_delay(tmp_path):
    # Controlled input to transport. An oblique frame puts both particles in the pad.
    script = """
import json,sys
from raser.core.deposit.emission import ExitParticle, Replay, build_emission_block
from raser.core.deposit.simulate_deposits import DEVICE_ALONE,write_simulated_deposits
from raser.core.device.build_device import Detector
from raser.supports import process
from raser.supports.seeding import event_seed
def load(i):
    electron=ExitParticle(11,0,0,0,0,1,1,0)
    records=[(0,[electron])] if i==0 else [(1,[electron,electron._replace(t=2e-9)])]
    return str(i),build_emission_block(i,9+i,10,records)
stream=Replay(load)
try:
    write_simulated_deposits("deposit.h5",{"Device":Detector("HPK-Si-PiN")},
        json.loads(sys.argv[1]),dict(DEVICE_ALONE,source={"at":[-100,0,16900],"towards":[0,0,17000]}),
        None,7,{"Device":(None,None)},"any",None,generated=1,generated_limit=1,
        replay=stream,start_event=1,event_seed=event_seed(7,1))
finally:
    process.close()
"""
    subprocess.run(
        [sys.executable, "-c", script, json.dumps(source_of(DEVICE_ALONE))],
        check=True,
        cwd=tmp_path,
        env={
            **os.environ,
            "PYTHONPATH": os.pathsep.join(
                [str(ROOT / "src"), os.environ.get("PYTHONPATH", "")]
            ),
        },
    )
    deposits = read_deposits(str(tmp_path / "deposit.h5"))
    assert (
        deposits.emission_probability == 1 / 10 and deposits.generated_fraction is None
    )
    (record,) = deposits.events
    assert record.event == 1 and min(record.t) < 1e-9 and max(record.t) >= 2e-9
    assert record.track_id is not None and set(record.track_id) >= {1, 2}
    assert record.primary_count == 2 and record.primary_track_id == [1, 2]
    assert record.primary_dx == record.primary_dz == pytest.approx([2**-0.5] * 2)
    assert record.primary_dy == [0, 0]
    assert record.pdg is not None and 11 in record.pdg
    assert sum(record.e) > 0


@pytest.mark.parametrize("case", ["outside", "unknown", "limit", "events"])
def test_native_replay_stops_and_releases_geant4(tmp_path, case):
    script = """
import json,sys
import pytest
from raser.core.deposit.emission import ExitParticle,Replay,build_emission_block
from raser.core.deposit.simulate_deposits import DEVICE_ALONE,simulate_deposits
from raser.core.device.build_device import Detector
from raser.supports import process
from raser.core.deposit.geant4.g4ppyy_runtime import claim_run

mode=sys.argv[1]
source=json.loads(sys.argv[2])
def load(b):
    p=ExitParticle(0 if mode=="unknown" else 11,100000 if mode=="outside" else 0,0,0,0,1,1.,0.)
    return str(b),build_emission_block(b,7+b,10,[] if b==0 else [(2,[p]),(7,[p])])
stream=Replay(load)
def transport():
    return simulate_deposits({"Device":Detector("HPK-Si-PiN")},source,
        dict(DEVICE_ALONE,source={"at":[0,0,16900],"towards":[0,0,17000]}),
        3,7,{"Device":(None,None)},"any",None,
        generated_limit=2 if mode=="limit" else 4,replay=stream)
try:
    if mode=="events":
        deposits=transport()
        assert [e.event for e in deposits.events]==[0,1,2]
        assert deposits.generated_events==3 and deposits.emission_probability==4/30
        assert [b["stop_row"] for b in stream.blocks]==[0,2,1]
    else:
        with pytest.raises(RuntimeError if mode=="limit" else ValueError,
                match={"limit":"2 of the 3","outside":"outside downstream","unknown":"unknown PDG"}[mode]):
            transport()
    with pytest.raises(RuntimeError,match="already run"):
        claim_run()
finally:
    process.close()
"""
    subprocess.run(
        [sys.executable, "-c", script, case, json.dumps(source_of(DEVICE_ALONE))],
        check=True,
        cwd=tmp_path,
        env={
            **os.environ,
            "PYTHONPATH": os.pathsep.join(
                [str(ROOT / "src"), os.environ.get("PYTHONPATH", "")]
            ),
        },
    )
