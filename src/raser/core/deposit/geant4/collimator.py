"""One Geant4 run in the source frame, independent of any downstream setup."""

import json
import math
import sys
from pathlib import Path

import numpy as np

from raser.core.deposit.emission import (
    NEUTRINO_PDGS,
    ExitParticle,
    build_emission_block,
    min_exit_distance,
    parse_collimator,
    write_emission,
)
from raser.core.deposit.simulate_deposits import WORLD_HALF_SIDE
from raser.supports import process
from raser.supports.seeding import _event_seeds, _subprocess_seeds

from .detector_construction import GeneralDetectorConstruction
from .g4ppyy_runtime import (
    claim_run,
    g4b,
    hand_to_geant4,
    reseed_clhep,
    volumes_to_geant4_on_error,
)
from .nuclide_source import (
    PRIMARY,
    RADIOACTIVE_DECAY,
    DecayStackingAction,
    NuclideGeneratorAction,
)

# Pre-include concrete particle and process headers so cppyy resolves RTTI
# on GetDefinition()/GetCreatorProcess() without repeated Cling lookups.
for header in (
    "G4EnvironmentUtils",
    "G4UserSteppingAction",
    "G4EmCalculator",
    "G4EmParameters",
    "G4Electron",
    "G4Positron",
    "G4Gamma",
    "G4AntiNeutrinoE",
    "G4NeutrinoE",
    "G4Alpha",
    "G4Ions",
    "G4RadioactiveDecayPhysics",
    "G4RadioactiveDecay",
    "G4eBremsstrahlung",
    "G4PhotoElectricEffect",
    "G4ComptonScattering",
    "G4eIonisation",
    "G4GammaConversion",
    "G4eplusAnnihilation",
    "G4HadronicParameters",
    "G4Version",
):
    g4b.include(header + ".hh")


class SourceWorld(g4b.G4VUserDetectorConstruction):
    create_world = GeneralDetectorConstruction.create_world
    create_box = GeneralDetectorConstruction.create_box
    place = GeneralDetectorConstruction.place

    @volumes_to_geant4_on_error
    def __init__(self, c, radius, world):
        super().__init__()
        self.nist = g4b.G4NistManager.Instance()
        names = set(map(str, self.nist.GetNistMaterialNames()))
        for name in (world, c.material):
            if name not in names:
                raise ValueError(f"unknown NIST material {name!r}")
        self.material = self.nist.FindOrBuildMaterial(c.material)
        self.solid, self.logical, self.physical, self.visuals = {}, {}, {}, []
        self.checkOverlaps = False
        h = self.half_side = max(
            WORLD_HALF_SIDE, 2 * c.length, c.outer_side, 2 * radius
        )
        self.create_world(world, h)
        self.create_box(
            "collimator",
            self.material,
            [c.outer_side, c.outer_side, c.length],
            [0, 0, -c.length / 2],
            [1, 0, 0],
            hole=c.radius,
        )
        # A real geometry boundary at z=0, also outside the square and in the bore.
        self.create_box(
            "exit",
            self.nist.FindOrBuildMaterial(world),
            [2 * h, 2 * h, h],
            [0, 0, h / 2],
            [0, 0, 1],
        )

    def Construct(self):
        return self.physical["world"]


class Sample:
    def __init__(self, c, geometry):
        self.c = c
        self.material = geometry.material
        self.exit_pv = geometry.physical["exit"]
        self.collimator_pv = geometry.physical["collimator"]
        self.calculator = g4b.G4EmCalculator()
        self.electron_def = g4b.G4Electron.ElectronDefinition()
        self._csda_range = self.calculator.GetCSDARange
        self._um = g4b.um
        self._MeV = g4b.MeV
        self.info = dict(
            geant4=str(g4b.cppyy.gbl.G4Version),
            data=Path(g4b.cppyy.gbl.G4FindDataDir("G4RADIOACTIVEDATA")).name,
            world_half_side_um=geometry.half_side,
            stopped=0,
            local_MeV=0.0,
            brem_exits=0,
            brem_from_stopped=0,
            decays=0,
        )
        self.rows = {}
        self.errors = []
        self.stopped_ids = set()

    def range_um(self, energy):
        result = self._csda_range(energy, self.electron_def, self.material) / self._um
        if not 0 < result < math.inf:
            raise ValueError(
                f"invalid electron CSDA range {result} um at {energy / self._MeV} MeV"
            )
        return result

    def fail(self, error):
        self.errors.append(error.with_traceback(None))
        g4b.G4RunManager.GetRunManager().AbortRun(True)


class DecayPrimary(NuclideGeneratorAction):
    """Use the same isotropic nuclide source as direct emission, at the entrance."""

    def __init__(self, sample, source, seed, size):
        super().__init__(
            source["nuclides"],
            (0, 0, -sample.c.length),
            (0, 0, 0),
            source.get("par_radius", 0),
        )
        seeds = _event_seeds(seed, np.arange(size))
        self.primary_seeds = _subprocess_seeds(seeds, "geant4_primary")
        self.transport_seeds = _subprocess_seeds(seeds, "geant4_transport")
        self.sample = sample

    def _primary_seed(self, event):
        return int(self.primary_seeds[self.sample.event])

    def GeneratePrimaries(self, event):
        try:
            eid = event.GetEventID()
            if eid < 0:
                raise ValueError(f"negative decay event ID {eid}")
            self.sample.event = eid
            self.sample.stopped_ids.clear()
            super().GeneratePrimaries(event)
            reseed_clhep(int(self.transport_seeds[eid]))
        except Exception as error:
            self.sample.fail(error)


class CollimatorStackingAction(DecayStackingAction):
    """Kill neutrinos and, in vacuum, backward non-nucleus decay tracks at z <= -L.

    The vacuum backward kill relies on three invariants of SourceWorld:
    1) world material is strictly "G4_Galactic",
    2) no magnetic field is configured, and
    3) no solid exists upstream of the entrance plane z < -L.
    """

    def __init__(self, collimator, world):
        super().__init__()
        self._kill_backward = world == "G4_Galactic"
        self._entrance_z = -collimator.length * g4b.um
        self._kill = g4b.fKill

    def ClassifyNewTrack(self, track):
        particle = track.GetDefinition()
        if particle.GetPDGEncoding() in NEUTRINO_PDGS:
            return self._kill
        fate = super().ClassifyNewTrack(track)
        if (
            fate != self._kill
            and self._kill_backward
            and track.GetMomentumDirection().z() < 0.0
            and track.GetPosition().z() <= self._entrance_z
        ):
            process = track.GetCreatorProcess()
            if (
                process
                and process.GetProcessSubType() == RADIOACTIVE_DECAY
                and not (
                    particle.GetParticleType() == "nucleus"
                    and particle.GetParticleSubType() == "generic"
                )
            ):
                return self._kill
        return fate


class Score(g4b.G4UserSteppingAction):
    def __init__(self, sample):
        super().__init__()
        self.sample = sample
        self._exit_pv = sample.exit_pv
        self._collimator_pv = sample.collimator_pv
        self._electron_def = sample.electron_def
        self._c = sample.c
        self._um = g4b.um
        self._MeV = g4b.MeV
        self._s = g4b.s
        self._stop_and_kill = g4b.fStopAndKill
        self._geom_boundary = g4b.fGeomBoundary

    def UserSteppingAction(self, step):
        try:
            self.score(step)
        except Exception as error:
            self.sample.fail(error)

    def score(self, step):
        s = self.sample
        track = step.GetTrack()
        if track.GetTrackID() == PRIMARY:
            if step.GetSecondaryInCurrentStep().size():
                s.info["decays"] += 1
            return
        post = step.GetPostStepPoint()
        volume = post.GetPhysicalVolume()
        if not volume:
            return
        if volume == self._collimator_pv:
            if (
                track.GetDefinition() == self._electron_def
                and post.GetStepStatus() != self._geom_boundary
            ):
                energy = post.GetKineticEnergy()
                if energy > 0.0:
                    pos = post.GetPosition()
                    um = self._um
                    point = (pos.x() / um, pos.y() / um, pos.z() / um)
                    d_min = min_exit_distance(point, self._c)
                    if d_min > 0.0:
                        reach = s.range_um(energy)
                        if reach < d_min:
                            before = step.GetTotalEnergyDeposit()
                            step.AddTotalEnergyDeposit(energy)
                            track.SetKineticEnergy(0.0)
                            track.SetTrackStatus(self._stop_and_kill)
                            added = (step.GetTotalEnergyDeposit() - before) / self._MeV
                            if not s.info["stopped"]:
                                s.info["first_stop"] = dict(
                                    point_um=point,
                                    range_um=reach,
                                    kinetic_MeV=energy / self._MeV,
                                    added_MeV=added,
                                )
                            s.stopped_ids.add(track.GetTrackID())
                            s.info["stopped"] += 1
                            s.info["local_MeV"] += added
        elif volume == self._exit_pv:
            d = post.GetMomentumDirection()
            if d.z() > 0.0:
                pdg = int(track.GetDefinition().GetPDGEncoding())
                if pdg not in NEUTRINO_PDGS:
                    pos = post.GetPosition()
                    um = self._um
                    particle = ExitParticle(
                        pdg,
                        pos.x() / um,
                        pos.y() / um,
                        d.x(),
                        d.y(),
                        d.z(),
                        post.GetKineticEnergy() / self._MeV,
                        post.GetGlobalTime() / self._s,
                    )
                    s.rows.setdefault(s.event, []).append(particle)
                    if (
                        pdg == 22
                        and str(track.GetCreatorProcess().GetProcessName()) == "eBrem"
                    ):
                        s.info["brem_exits"] += 1
                        if track.GetParentID() in s.stopped_ids:
                            s.info["brem_from_stopped"] += 1
            track.SetTrackStatus(self._stop_and_kill)


def generate(source, world, block, seed, size):
    """Return validated exit data and measurements from a single source run."""
    c = parse_collimator(source)
    claim_run()
    manager = g4b.G4RunManager.GetRunManager()
    engine = g4b.cppyy.gbl.CLHEP.MixMaxRng()
    g4b.cppyy.gbl.CLHEP.HepRandom.setTheEngine(engine)
    hand_to_geant4(engine)
    reseed_clhep(seed)
    physics = g4b.FTFP_BERT()
    decay = g4b.G4RadioactiveDecayPhysics()
    physics.RegisterPhysics(decay)
    hand_to_geant4(decay)
    g4b.G4HadronicParameters.Instance().SetTimeThresholdForRadioactiveDecay(
        1e60 * g4b.year
    )
    g4b.G4EmParameters.Instance().SetBuildCSDARange(True)
    manager.SetUserInitialization(physics)
    hand_to_geant4(physics)
    geometry = SourceWorld(c, source.get("par_radius", 0), world)
    manager.SetUserInitialization(geometry)
    hand_to_geant4(vars(geometry))
    hand_to_geant4(geometry)
    sample = Sample(c, geometry)
    actions = [
        DecayPrimary(sample, source, seed, size),
        CollimatorStackingAction(c, world),
        Score(sample),
    ]
    for action in actions:
        manager.SetUserAction(action)
        hand_to_geant4(action)
    ui = g4b.G4UImanager.GetUIpointer()
    ui.ApplyCommand("/process/em/verbose 0")
    ui.ApplyCommand("/process/had/verbose 0")
    manager.Initialize()
    manager.BeamOn(size)
    if sample.errors:
        raise sample.errors.pop(0)
    if sample.info["decays"] != size:
        raise RuntimeError(
            f"expected {size} primary decays, got {sample.info['decays']}"
        )
    return build_emission_block(block, seed, size, sample.rows.items()), sample.info


def main():
    request = json.load(sys.stdin)
    path = Path(request.pop("path"))
    block, info = generate(**request)
    write_emission(path, block)
    path.with_suffix(".json").write_text(json.dumps(info, allow_nan=False))


if __name__ == "__main__":
    try:
        main()
    except Exception as error:
        # Drop references to the run's Geant4 proxies before destroying the managers.
        raise error.with_traceback(None)
    finally:
        process.close()
