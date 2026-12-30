"""Native source and replay, with a separate interpreter per Geant4 run."""

import importlib.util
import json
import math
import os
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

from raser.core.deposit import emission
from raser.core.deposit.deposits import read_deposits
from raser.core.deposit.emission import (
    GEOMETRY_TOLERANCE_UM,
    Collimator,
    ExitParticle,
    read_emission,
)
from raser.core.deposit.simulate_deposits import DEVICE_ALONE
from raser.core.deposit.source_pose import axis_and_plane, source_of
from raser.core.device.build_device import Detector
from raser.lifecycle import nodes
from raser.stages.emission import deposit_inputs, replay_stream, write_replayed_deposits
from raser.supports.seeding import event_seed, subprocess_seed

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


@pytest.mark.geant4
@pytest.mark.slow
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


@pytest.mark.geant4
@pytest.mark.slow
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
        assert (
            np.asarray(getattr(replayed, name)).tobytes()
            == np.asarray(getattr(target, name)).tobytes()
        )


@pytest.mark.geant4
@pytest.mark.slow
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


@pytest.mark.geant4
@pytest.mark.slow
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


@pytest.mark.geant4
@pytest.mark.slow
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


def _load_module(name: str):
    spec = importlib.util.find_spec(name)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def collimator_unit(monkeypatch):
    electron_def = SimpleNamespace(
        GetPDGEncoding=lambda: 11,
        GetParticleType=lambda: "lepton",
        GetParticleSubType=lambda: "e",
        GetExcitationEnergy=lambda: 0.0,
    )
    fake_g4b = SimpleNamespace(
        include=lambda _: None,
        G4VUserDetectorConstruction=object,
        G4VUserPrimaryGeneratorAction=object,
        G4UserStackingAction=object,
        G4UserSteppingAction=object,
        G4Electron=SimpleNamespace(ElectronDefinition=lambda: electron_def),
        G4EmCalculator=lambda: SimpleNamespace(
            GetCSDARange=lambda energy, particle, material: 0.0
        ),
        cppyy=SimpleNamespace(
            gbl=SimpleNamespace(
                G4Version="test-g4",
                G4FindDataDir=lambda _: "/data/RadioactiveDecay5.6",
            )
        ),
        um=1e-3,
        MeV=1.0,
        s=1e9,
        fKill=-9,
        fUrgent=0,
        fStopAndKill=2,
        fGeomBoundary=1,
    )
    fake_runtime = SimpleNamespace(
        g4b=fake_g4b,
        claim_run=lambda: None,
        hand_to_geant4=lambda _: None,
        reseed_clhep=lambda _: None,
        volumes_to_geant4_on_error=lambda method: method,
    )
    package = "raser.core.deposit.geant4"
    monkeypatch.setitem(sys.modules, f"{package}.g4ppyy_runtime", fake_runtime)
    monkeypatch.setitem(
        sys.modules,
        f"{package}.detector_construction",
        _load_module(f"{package}.detector_construction"),
    )
    monkeypatch.setitem(
        sys.modules,
        f"{package}.nuclide_source",
        _load_module(f"{package}.nuclide_source"),
    )
    return _load_module(f"{package}.collimator"), fake_g4b, electron_def


def test_decay_primary_reseeds_around_each_vertex_by_event_id(
    collimator_unit, monkeypatch
) -> None:
    module, g4b, _ = collimator_unit
    nuclide = sys.modules[module.NuclideGeneratorAction.__module__]
    calls: list[object] = []
    errors: list[Exception] = []
    sample = SimpleNamespace(
        c=Collimator("G4_Cu", 3000.0, 500.0, 8000.0),
        stopped_ids=set(),
        fail=errors.append,
    )
    g4b.G4GeneralParticleSource = lambda: SimpleNamespace(
        GeneratePrimaryVertex=lambda event: calls.append(("vertex", event.GetEventID()))
    )
    monkeypatch.setattr(nuclide, "reseed_clhep", calls.append)
    monkeypatch.setattr(module, "reseed_clhep", calls.append)
    seed, size = 1919443568, 17
    action = module.DecayPrimary(sample, source_of(DEVICE_ALONE), seed, size)

    def prepare():
        calls.append("prepare")
        action.ready = True

    monkeypatch.setattr(action, "_prepare", prepare)
    monkeypatch.setattr(nuclide, "subprocess_seed", lambda *_: pytest.fail("rederived"))
    expected: list[object] = ["prepare"]
    for i in [*reversed(range(size)), 0, 4]:
        ev = event_seed(seed, i)
        primary = subprocess_seed(ev, "geant4_primary")
        transport = subprocess_seed(ev, "geant4_transport")
        assert action.primary_seeds[i] == primary
        assert action.transport_seeds[i] == transport
        sample.stopped_ids.add(5)
        action.GeneratePrimaries(SimpleNamespace(GetEventID=lambda: i))
        expected.extend([primary, ("vertex", i), transport])
        assert not errors and sample.event == i and not sample.stopped_ids
        assert calls == expected

    action.GeneratePrimaries(SimpleNamespace(GetEventID=lambda: -1))
    assert len(errors) == 1 and isinstance(errors[0], ValueError)
    assert calls == expected


def test_direct_nuclide_keeps_offset_and_explicit_event_seed(
    collimator_unit, monkeypatch
) -> None:
    module, g4b, _ = collimator_unit
    nuclide = sys.modules[module.NuclideGeneratorAction.__module__]
    calls: list[int] = []
    monkeypatch.setattr(nuclide, "reseed_clhep", calls.append)
    g4b.G4GeneralParticleSource = lambda: SimpleNamespace(
        GeneratePrimaryVertex=lambda event: calls.append(event.GetEventID())
    )
    action = module.NuclideGeneratorAction(
        [[38, 90]], (0, 0, -1), (0, 0, 0), 0, seed=7, start_event=3
    )
    action.ready = True
    event = SimpleNamespace(id=2)
    event.GetEventID = lambda: event.id
    event.SetEventID = lambda i: setattr(event, "id", i)
    action.GeneratePrimaries(event)
    assert calls == [subprocess_seed(event_seed(7, 5), "geant4_primary"), 5]
    action.event_seed = 11
    action.GeneratePrimaries(event)
    assert calls[2:] == [subprocess_seed(11, "geant4_primary"), 8]


def _vec(x: float, y: float, z: float):
    return SimpleNamespace(x=lambda: x, y=lambda: y, z=lambda: z)


class _TrackStub:
    def __init__(
        self,
        *,
        pdg: int,
        kind: str = "lepton",
        subtype: str = "e",
        excitation: float = 0.0,
        parent: int = 1,
        track_id: int = 2,
        process_subtype: int | None = 210,
        process_name: str = "RadioactiveDecay",
        pos_um: tuple[float, float, float] = (0.0, 0.0, -3000.0),
        direction: tuple[float, float, float] = (0.0, 0.0, 1.0),
        time: float = 5.0,
        energy: float = 0.5,
        um: float = 1e-3,
        definition=None,
    ) -> None:
        self._def = (
            definition
            if definition is not None
            else SimpleNamespace(
                GetPDGEncoding=lambda: pdg,
                GetParticleType=lambda: kind,
                GetParticleSubType=lambda: subtype,
                GetExcitationEnergy=lambda: excitation,
            )
        )
        self._parent = parent
        self._track_id = track_id
        self._process = (
            None
            if process_subtype is None
            else SimpleNamespace(
                GetProcessSubType=lambda: process_subtype,
                GetProcessName=lambda: process_name,
            )
        )
        self._pos = _vec(*(c * um for c in pos_um))
        self._dir = _vec(*direction)
        self.time = time
        self.energy = energy
        self.status: int | None = None

    def GetDefinition(self):
        return self._def

    def GetCreatorProcess(self):
        return self._process

    def GetParentID(self) -> int:
        return self._parent

    def GetTrackID(self) -> int:
        return self._track_id

    def GetPosition(self):
        return self._pos

    def GetMomentumDirection(self):
        return self._dir

    def SetGlobalTime(self, value: float) -> None:
        self.time = value

    def SetKineticEnergy(self, value: float) -> None:
        self.energy = value

    def SetTrackStatus(self, status: int) -> None:
        self.status = status


class _StepStub:
    def __init__(
        self,
        *,
        track: _TrackStub,
        volume,
        pos_um: tuple[float, float, float],
        direction: tuple[float, float, float] = (0.0, 0.0, 1.0),
        energy: float = 0.5,
        time_s: float = 1e-11,
        step_status: int = 4,
        edep: float = 0.01,
        secondaries: int = 0,
        um: float = 1e-3,
        MeV: float = 1.0,
        s: float = 1e9,
    ) -> None:
        self._track = track
        self._edep = edep * MeV
        self._secondaries = secondaries
        self._post = SimpleNamespace(
            GetPhysicalVolume=lambda: volume,
            GetPosition=lambda: _vec(*(c * um for c in pos_um)),
            GetMomentumDirection=lambda: _vec(*direction),
            GetKineticEnergy=lambda: energy * MeV,
            GetGlobalTime=lambda: time_s * s,
            GetStepStatus=lambda: step_status,
        )

    def GetTrack(self):
        return self._track

    def GetPostStepPoint(self):
        return self._post

    def GetSecondaryInCurrentStep(self):
        return SimpleNamespace(size=lambda: self._secondaries)

    def GetTotalEnergyDeposit(self) -> float:
        return self._edep

    def AddTotalEnergyDeposit(self, amount: float) -> None:
        self._edep += amount


@pytest.mark.parametrize("world", ["G4_Galactic", "G4_AIR"])
@pytest.mark.parametrize("pdg", [12, -12, 14, -14, 16, -16])
@pytest.mark.parametrize("process_subtype", [210, 0])
def test_collimator_stacking_kills_neutrinos_in_any_world(
    collimator_unit, world: str, pdg: int, process_subtype: int
) -> None:
    module, g4b, _ = collimator_unit
    bore = Collimator("G4_Cu", 3000.0, 500.0, 8000.0)
    action = module.CollimatorStackingAction(bore, world)
    track = _TrackStub(
        pdg=pdg,
        direction=(0.0, 0.0, 1.0),
        process_subtype=process_subtype,
        um=g4b.um,
    )
    assert action.ClassifyNewTrack(track) == g4b.fKill


def test_collimator_stacking_vacuum_kills_backward_non_nuclei_and_keeps_excited_and_boundary(
    collimator_unit,
) -> None:
    module, g4b, _ = collimator_unit
    bore = Collimator("G4_Cu", 3000.0, 500.0, 8000.0)
    action = module.CollimatorStackingAction(bore, "G4_Galactic")

    # Backward beta, alpha, copper-face (par_radius > radius), and delayed
    # de-excitation gamma at exact z = -L are killed.
    for track in (
        _TrackStub(pdg=11, direction=(0.0, 0.0, -0.1), pos_um=(0.0, 0.0, -3000.0)),
        _TrackStub(
            pdg=1000020040,
            kind="nucleus",
            subtype="static",
            direction=(0.0, 0.0, -0.5),
            pos_um=(0.0, 0.0, -3000.0),
        ),
        _TrackStub(
            pdg=1000020040,
            kind="nucleus",
            subtype="static",
            direction=(0.0, 0.0, -0.2),
            pos_um=(1000.0, 0.0, -3000.0),
        ),
        _TrackStub(
            pdg=22,
            kind="gamma",
            subtype="photon",
            parent=2,
            direction=(0.0, 0.0, -1e-9),
            pos_um=(0.0, 0.0, -3000.0),
            time=31.4,
        ),
    ):
        assert action.ClassifyNewTrack(track) == g4b.fKill

    # Grazing backward tracks born strictly downstream of z = -L (including within
    # GEOMETRY_TOLERANCE_UM = 1e-5 um or 1e-6 um) can hit the bore wall or travel
    # through copper and MUST NOT be killed.
    for pos_um, parent, time in (
        ((0.0, 0.0, -3000.0 + GEOMETRY_TOLERANCE_UM), 2, 31.4),
        ((0.0, 0.0, -3000.0 + 1e-6), 2, 12.0),
        ((1000.0, 0.0, -3000.0 + 1e-6), 2, 12.0),
    ):
        in_strip = _TrackStub(
            pdg=22,
            kind="gamma",
            subtype="photon",
            parent=parent,
            direction=(0.0, 0.0, -1e-9),
            pos_um=pos_um,
            time=time,
        )
        assert action.ClassifyNewTrack(in_strip) == g4b.fUrgent
        assert in_strip.time == time

    # dz == 0.0 at the entrance (both bore and copper face) is NOT killed and resets primary time.
    for pos_um in ((0.0, 0.0, -3000.0), (1000.0, 0.0, -3000.0)):
        grazing = _TrackStub(pdg=11, direction=(1.0, 0.0, 0.0), pos_um=pos_um)
        assert action.ClassifyNewTrack(grazing) == g4b.fUrgent
        assert grazing.time == 0.0

    # Forward primary decay track (both bore and copper face) is kept and time-zeroed.
    for pos_um in ((0.0, 0.0, -3000.0), (1000.0, 0.0, -3000.0)):
        forward = _TrackStub(pdg=11, direction=(0.0, 0.0, 0.5), pos_um=pos_um)
        assert action.ClassifyNewTrack(forward) == g4b.fUrgent
        assert forward.time == 0.0

    # Backward track born strictly downstream of entrance tolerance is NOT killed.
    downstream = _TrackStub(
        pdg=11,
        direction=(0.0, 0.0, -0.5),
        pos_um=(0.0, 0.0, -3000.0 + 2 * GEOMETRY_TOLERANCE_UM),
    )
    assert action.ClassifyNewTrack(downstream) == g4b.fUrgent
    assert downstream.time == 0.0

    # Excited daughter nucleus is NEVER killed even with backward recoil dz < 0.
    excited_primary = _TrackStub(
        pdg=1000400900,
        kind="nucleus",
        subtype="generic",
        excitation=1.76,
        parent=1,
        direction=(0.0, 0.0, -1.0),
        pos_um=(0.0, 0.0, -3000.0),
        time=5.0,
        energy=0.05,
    )
    assert action.ClassifyNewTrack(excited_primary) == g4b.fUrgent
    assert excited_primary.time == 0.0
    assert excited_primary.energy == 0.0

    # Cascade excited daughter keeps its delay and is never killed.
    excited_cascade = _TrackStub(
        pdg=1000400900,
        kind="nucleus",
        subtype="generic",
        excitation=0.5,
        parent=3,
        direction=(0.0, 0.0, -1.0),
        pos_um=(0.0, 0.0, -3000.0),
        time=12.5,
        energy=0.01,
    )
    assert action.ClassifyNewTrack(excited_cascade) == g4b.fUrgent
    assert excited_cascade.time == 12.5

    # Ground-state daughter nucleus is killed.
    ground = _TrackStub(
        pdg=1000390900,
        kind="nucleus",
        subtype="generic",
        excitation=0.0,
        direction=(0.0, 0.0, 1.0),
    )
    assert action.ClassifyNewTrack(ground) == g4b.fKill

    # Primary nuclide (no creator process) and non-decay EM secondaries are untouched.
    primary_ion = _TrackStub(
        pdg=1000380900,
        kind="nucleus",
        subtype="generic",
        parent=0,
        process_subtype=None,
        direction=(0.0, 0.0, -1.0),
        pos_um=(0.0, 0.0, -3000.0),
    )
    assert action.ClassifyNewTrack(primary_ion) == g4b.fUrgent

    em_secondary = _TrackStub(
        pdg=11,
        parent=2,
        process_subtype=2,
        process_name="eIoni",
        direction=(0.0, 0.0, -1.0),
        pos_um=(1000.0, 0.0, -3000.0 + 0.5 * GEOMETRY_TOLERANCE_UM),
    )
    assert action.ClassifyNewTrack(em_secondary) == g4b.fUrgent


def test_collimator_stacking_air_keeps_backward_tracks(collimator_unit) -> None:
    module, g4b, _ = collimator_unit
    bore = Collimator("G4_Cu", 3000.0, 500.0, 8000.0)
    action = module.CollimatorStackingAction(bore, "G4_AIR")

    beta = _TrackStub(
        pdg=11,
        parent=1,
        direction=(0.0, 0.0, -0.8),
        pos_um=(0.0, 0.0, -3000.0),
        time=5.0,
    )
    assert action.ClassifyNewTrack(beta) == g4b.fUrgent
    assert beta.time == 0.0

    delayed_gamma = _TrackStub(
        pdg=22,
        kind="gamma",
        subtype="photon",
        parent=2,
        direction=(0.0, 0.0, -0.5),
        pos_um=(0.0, 0.0, -3000.0),
        time=67.0,
    )
    assert action.ClassifyNewTrack(delayed_gamma) == g4b.fUrgent
    assert delayed_gamma.time == 67.0


def test_score_skips_range_um_when_d_min_is_zero_and_stops_only_deep_electrons(
    collimator_unit,
) -> None:
    module, g4b, electron_def = collimator_unit
    bore = Collimator("G4_Cu", 3000.0, 500.0, 8000.0)
    collimator_pv = object()
    exit_pv = object()
    world_pv = object()
    geometry = SimpleNamespace(
        material=object(),
        half_side=25000.0,
        physical={"collimator": collimator_pv, "exit": exit_pv, "world": world_pv},
    )
    sample = module.Sample(bore, geometry)
    sample.event = 7
    sample.stopped_ids = set()

    range_calls: list[float] = []
    range_value = 50.0

    def fake_range_um(energy: float) -> float:
        range_calls.append(energy)
        return range_value

    sample.range_um = fake_range_um
    scorer = module.Score(sample)

    # Points with d_min == 0.0 (exact boundary or within navigation tolerance) must skip range_um.
    for pos_um in (
        (500.0 - GEOMETRY_TOLERANCE_UM, 0.0, -500.0),
        (1000.0, 0.0, -3000.0 - GEOMETRY_TOLERANCE_UM),
        (1000.0, 0.0, 0.0),
        (4000.0 + GEOMETRY_TOLERANCE_UM, 0.0, -500.0),
    ):
        track = _TrackStub(pdg=11, definition=electron_def)
        step = _StepStub(track=track, volume=collimator_pv, pos_um=pos_um, energy=0.2)
        scorer.score(step)
        assert track.status is None
    assert range_calls == []
    assert sample.info["stopped"] == 0

    # Boundary step, zero-energy step, world step, and photon step in copper also skip range_um.
    for vol, defn, energy, status in (
        (collimator_pv, electron_def, 0.2, g4b.fGeomBoundary),
        (collimator_pv, electron_def, 0.0, 4),
        (world_pv, electron_def, 0.2, 4),
        (
            collimator_pv,
            SimpleNamespace(GetPDGEncoding=lambda: 22),
            0.2,
            4,
        ),
    ):
        track = _TrackStub(pdg=defn.GetPDGEncoding(), definition=defn)
        step = _StepStub(
            track=track,
            volume=vol,
            pos_um=(2000.0, 0.0, -1500.0),
            energy=energy,
            step_status=status,
        )
        scorer.score(step)
    assert range_calls == []

    # Outside navigation tolerance still raises ValueError before calling range_um.
    bad_track = _TrackStub(pdg=11, definition=electron_def)
    bad_step = _StepStub(
        track=bad_track,
        volume=collimator_pv,
        pos_um=(500.0 - 2 * GEOMETRY_TOLERANCE_UM, 0.0, -500.0),
        energy=0.2,
    )
    with pytest.raises(ValueError, match="collimator material"):
        scorer.score(bad_step)
    assert range_calls == []

    # Deep interior point (d_min = 1500 um): reach == d_min does NOT stop; reach < d_min DOES stop.
    range_value = 1500.0
    edge_track = _TrackStub(pdg=11, track_id=4, definition=electron_def)
    scorer.score(
        _StepStub(
            track=edge_track,
            volume=collimator_pv,
            pos_um=(2000.0, 0.0, -1500.0),
            energy=0.8,
        )
    )
    assert len(range_calls) == 1
    assert edge_track.status is None
    assert sample.info["stopped"] == 0

    range_value = 100.0
    stop_track = _TrackStub(pdg=11, track_id=5, definition=electron_def)
    stop_step = _StepStub(
        track=stop_track,
        volume=collimator_pv,
        pos_um=(2000.0, 0.0, -1500.0),
        energy=0.3,
        edep=0.02,
    )
    scorer.score(stop_step)
    assert len(range_calls) == 2
    assert stop_track.status == g4b.fStopAndKill
    assert stop_track.energy == 0.0
    assert sample.stopped_ids == {5}
    assert sample.info["stopped"] == 1
    assert sample.info["local_MeV"] == pytest.approx(0.3)
    assert sample.info["first_stop"]["range_um"] == 100.0

    # Exit volume records forward brem gamma from the stopped electron and kills the track.
    brem_track = _TrackStub(
        pdg=22,
        parent=5,
        track_id=6,
        process_subtype=3,
        process_name="eBrem",
    )
    scorer.score(
        _StepStub(
            track=brem_track,
            volume=exit_pv,
            pos_um=(12.0, -34.0, 0.0),
            direction=(0.0, 0.0, 1.0),
            energy=0.15,
            time_s=2e-11,
        )
    )
    assert brem_track.status == g4b.fStopAndKill
    assert sample.info["brem_exits"] == 1
    assert sample.info["brem_from_stopped"] == 1
    (recorded,) = sample.rows[7]
    assert isinstance(recorded, ExitParticle) and recorded.particle == 22
    assert recorded[1:] == pytest.approx((12.0, -34.0, 0.0, 0.0, 1.0, 0.15, 2e-11))

    # Exit volume kills backward tracks and neutrinos without recording them.
    for track, direction in (
        (_TrackStub(pdg=11, track_id=7, definition=electron_def), (0.0, 0.0, -1.0)),
        (_TrackStub(pdg=-12, track_id=8), (0.0, 0.0, 1.0)),
    ):
        scorer.score(
            _StepStub(
                track=track,
                volume=exit_pv,
                pos_um=(0.0, 0.0, 0.0),
                direction=direction,
            )
        )
        assert track.status == g4b.fStopAndKill
    assert len(sample.rows[7]) == 1

    # Primary decay step increments decays count.
    primary = _TrackStub(pdg=1000380900, parent=0, track_id=1)
    scorer.score(
        _StepStub(
            track=primary, volume=world_pv, pos_um=(0.0, 0.0, -3000.0), secondaries=3
        )
    )
    assert sample.info["decays"] == 1


@pytest.mark.parametrize(
    ("world", "kwargs"),
    [
        pytest.param(
            "G4_Galactic", {"pdg": 11, "direction": (0.0, 0.0, 0.5)}, id="vac-fwd-beta"
        ),
        pytest.param(
            "G4_Galactic", {"pdg": 11, "direction": (1.0, 0.0, 0.0)}, id="vac-dz0-beta"
        ),
        pytest.param(
            "G4_Galactic",
            {
                "pdg": 22,
                "kind": "gamma",
                "subtype": "photon",
                "parent": 2,
                "direction": (0.0, 0.0, 0.2),
                "time": 42.0,
            },
            id="vac-fwd-delayed-gamma",
        ),
        pytest.param(
            "G4_Galactic",
            {
                "pdg": 1000400900,
                "kind": "nucleus",
                "subtype": "generic",
                "excitation": 1.76,
                "direction": (0.0, 0.0, -0.9),
                "energy": 0.05,
            },
            id="vac-back-excited-primary",
        ),
        pytest.param(
            "G4_Galactic",
            {
                "pdg": 1000400900,
                "kind": "nucleus",
                "subtype": "generic",
                "excitation": 0.5,
                "parent": 3,
                "direction": (0.0, 0.0, -0.9),
                "time": 9.5,
                "energy": 0.01,
            },
            id="vac-back-excited-cascade",
        ),
        pytest.param(
            "G4_Galactic",
            {
                "pdg": 1000390900,
                "kind": "nucleus",
                "subtype": "generic",
                "excitation": 0.0,
                "direction": (0.0, 0.0, 1.0),
            },
            id="vac-ground-daughter",
        ),
        pytest.param(
            "G4_Galactic",
            {
                "pdg": 1000380900,
                "kind": "nucleus",
                "subtype": "generic",
                "parent": 0,
                "process_subtype": None,
                "direction": (0.0, 0.0, -1.0),
            },
            id="vac-primary-ion",
        ),
        pytest.param(
            "G4_Galactic",
            {
                "pdg": 11,
                "parent": 2,
                "process_subtype": 2,
                "process_name": "eIoni",
                "direction": (0.0, 0.0, -0.5),
            },
            id="vac-em-secondary",
        ),
        pytest.param(
            "G4_AIR",
            {"pdg": 11, "direction": (0.0, 0.0, -0.8), "time": 5.0},
            id="air-back-beta",
        ),
        pytest.param(
            "G4_AIR",
            {
                "pdg": 22,
                "kind": "gamma",
                "subtype": "photon",
                "parent": 2,
                "direction": (0.0, 0.0, -0.8),
                "time": 67.0,
            },
            id="air-back-delayed-gamma",
        ),
    ],
)
def test_collimator_stacking_matches_decay_stacking_when_early_kill_is_false(
    collimator_unit, world: str, kwargs: dict
) -> None:
    module, _, _ = collimator_unit
    bore = Collimator("G4_Cu", 3000.0, 500.0, 8000.0)
    parent_action = module.DecayStackingAction()
    child_action = module.CollimatorStackingAction(bore, world)

    t_parent = _TrackStub(**kwargs)
    t_child = _TrackStub(**kwargs)
    f_parent = parent_action.ClassifyNewTrack(t_parent)
    f_child = child_action.ClassifyNewTrack(t_child)

    assert (f_child, t_child.time, t_child.energy) == (
        f_parent,
        t_parent.time,
        t_parent.energy,
    )


def test_sample_range_um_uses_cached_handles_and_rejects_invalid_range(
    collimator_unit,
) -> None:
    module, g4b, electron_def = collimator_unit
    bore = Collimator("G4_Cu", 3000.0, 500.0, 8000.0)
    copper_mat = object()
    geometry = SimpleNamespace(
        material=copper_mat,
        half_side=25000.0,
        physical={"collimator": object(), "exit": object(), "world": object()},
    )
    seen: list[tuple[float, object, object]] = []
    returned = [0.25]  # 0.25 mm -> 250 um at g4b.um = 1e-3

    def fake_csda(energy: float, particle, material) -> float:
        seen.append((energy, particle, material))
        return returned[0]

    g4b.G4EmCalculator = lambda: SimpleNamespace(GetCSDARange=fake_csda)
    sample = module.Sample(bore, geometry)
    assert sample.range_um(0.5) == pytest.approx(250.0)
    assert seen == [(0.5, electron_def, copper_mat)]

    for bad in (0.0, -0.1, math.inf, math.nan):
        returned[0] = bad
        with pytest.raises(ValueError, match="invalid electron CSDA range"):
            sample.range_um(0.5)


@pytest.mark.parametrize("world", ["G4_Galactic", "G4_AIR"])
def test_generate_wires_collimator_stacking_action(
    collimator_unit, monkeypatch, world: str
) -> None:
    module, g4b, _ = collimator_unit
    registered_actions: list[object] = []

    class FakeRunManager:
        def SetUserInitialization(self, obj) -> None:
            pass

        def SetUserAction(self, action) -> None:
            registered_actions.append(action)

        def Initialize(self) -> None:
            pass

        def BeamOn(self, size: int) -> None:
            scorer = next(a for a in registered_actions if isinstance(a, module.Score))
            scorer.sample.info["decays"] = size

    class FakeSourceWorld:
        def __init__(self, c, radius, w) -> None:
            self.material = object()
            self.half_side = 25000.0
            self.physical = {
                "world": object(),
                "collimator": object(),
                "exit": object(),
            }

    g4b.G4RunManager = SimpleNamespace(GetRunManager=lambda: FakeRunManager())
    g4b.cppyy.gbl.CLHEP = SimpleNamespace(
        MixMaxRng=lambda: object(),
        HepRandom=SimpleNamespace(setTheEngine=lambda _: None),
    )
    g4b.FTFP_BERT = lambda: SimpleNamespace(RegisterPhysics=lambda _: None)
    g4b.G4RadioactiveDecayPhysics = lambda: object()
    g4b.G4HadronicParameters = SimpleNamespace(
        Instance=lambda: SimpleNamespace(
            SetTimeThresholdForRadioactiveDecay=lambda _: None
        )
    )
    g4b.G4EmParameters = SimpleNamespace(
        Instance=lambda: SimpleNamespace(SetBuildCSDARange=lambda _: None)
    )
    g4b.G4UImanager = SimpleNamespace(
        GetUIpointer=lambda: SimpleNamespace(ApplyCommand=lambda _: None)
    )
    g4b.G4GeneralParticleSource = lambda: object()
    g4b.year = 1.0
    monkeypatch.setattr(module, "SourceWorld", FakeSourceWorld)

    source = {
        "kind": "decay_source",
        "nuclides": [[38, 90], [39, 90]],
        "par_radius": 0,
        "collimator": {
            "material": "G4_Cu",
            "length": 3000,
            "radius": 500,
            "outer_side": 8000,
        },
    }
    block, info = module.generate(source, world, 0, 7, 1)
    assert block.generated == 1 and info["decays"] == 1
    stacking = [
        a for a in registered_actions if isinstance(a, module.CollimatorStackingAction)
    ]
    assert len(stacking) == 1
    assert stacking[0]._kill_backward is (world == "G4_Galactic")
    assert stacking[0]._entrance_z == pytest.approx(-3000.0 * g4b.um)
