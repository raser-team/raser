"""A source of nuclides at rest: Geant4 decays them."""

import math

from raser.core.deposit.geant4.g4ppyy_runtime import g4b, reseed_clhep
from raser.core.deposit.source_pose import axis_and_plane
from raser.supports.seeding import (
    MAX_INT64,
    as_positive_seed,
    current_seed,
    event_seed as derive_event_seed,
    generator_for_seed,
    stream,
    subprocess_seed,
)

g4b.include("G4VUserPrimaryGeneratorAction.hh")
g4b.include("G4UserStackingAction.hh")
g4b.include("G4GeneralParticleSource.hh")
g4b.include("G4IonTable.hh")

RADIOACTIVE_DECAY = 210  # G4ProcessSubType of G4RadioactiveDecay
PRIMARY = 1  # the track ID of the nuclide the source made: one per event


class NuclideGeneratorAction(g4b.G4VUserPrimaryGeneratorAction):
    """Every event is one nuclide at rest, each of `nuclides` ([Z, A]) with
    the same chance, uniformly on the disk of `radius` [um] around par_in
    [um] across the axis from par_in to par_out. `cone` is of the
    DecayStackingAction."""

    def __init__(self, nuclides, par_in, par_out, radius, cone=None, seed=None, start_event=0, event_seed=None):
        super().__init__()
        self.nuclides = nuclides
        self.par_in = par_in
        self.radius = radius
        self.seed = None if seed is None else as_positive_seed(seed, max_value=MAX_INT64)
        self.start_event = int(start_event)
        self.event_seed = (
            None
            if event_seed is None
            else as_positive_seed(event_seed, max_value=MAX_INT64)
        )
        _, self.first, self.second = axis_and_plane(par_in, par_out)
        self.source = g4b.G4GeneralParticleSource()
        self.ready = False

    def _prepare(self):
        # the ions exist only once the physics is initialised
        ions = g4b.G4IonTable.GetIonTable()
        for k, (z, a) in enumerate(self.nuclides):
            if k:
                self.source.AddaSource(1.0)
            one = self.source.GetCurrentSource()
            one.SetParticleDefinition(ions.GetIon(int(z), int(a), 0.0))
            one.SetParticleCharge(0.0)
            one.GetEneDist().SetEnergyDisType("Mono")
            one.GetEneDist().SetMonoEnergy(0.0)
            position = one.GetPosDist()
            position.SetCentreCoords(g4b.G4ThreeVector(*[c * g4b.um for c in self.par_in]))
            if self.radius > 0:
                position.SetPosDisType("Plane")
                position.SetPosDisShape("Circle")
                position.SetRadius(self.radius * g4b.um)
                position.SetPosRot1(g4b.G4ThreeVector(*self.first))
                position.SetPosRot2(g4b.G4ThreeVector(*self.second))
            else:
                position.SetPosDisType("Point")
        self.ready = True

    def GeneratePrimaries(self, event):
        if self.start_event and hasattr(event, "SetEventID"):
            event.SetEventID(event.GetEventID() + self.start_event)
        if not self.ready:
            self._prepare()
        primary_seed = self._primary_seed(event)
        if primary_seed is not None:
            reseed_clhep(primary_seed)
        self.source.GeneratePrimaryVertex(event)

    def _primary_seed(self, event):
        ev_seed = self.event_seed
        if ev_seed is None:
            slice_seed = self.seed if self.seed is not None else current_seed()
            if slice_seed is not None and hasattr(event, "GetEventID"):
                ev_seed = derive_event_seed(slice_seed, event.GetEventID())
        return None if ev_seed is None else subprocess_seed(ev_seed, "geant4_primary")


class DecayStackingAction(g4b.G4UserStackingAction):
    """An event is one decay of the nuclide the source made, with the
    de-excitation of the nucleus it leaves, not the chain after it.

    The nucleus left, an ion of Geant4's ion table of the subtype "generic",
    is not followed when it is in its ground state. Left in an excited
    level, it is stopped where it is and Geant4 lets it de-excite; what that
    emits starts the half-life of the level later (59.5 keV of Np-237: about
    67 ns). An alpha is of the type "nucleus" too, but of the subtype
    "static", and is followed.

    Time 0 is the decay of the nuclide the source made: what that decay
    emits starts at 0, and what comes later keeps its delay from it.

    With `cone` [degree], what the decay of the nuclide the source made
    emits goes isotropically within the cone around `axis`: a fraction
    (1 - cos cone) / 2 of all directions. What a de-excitation emits keeps
    the direction Geant4 gives it. Geant4's own
    /process/had/rdm/decayHalfAngle does this only around z."""

    def __init__(self, axis=None, first=None, second=None, cone=None):
        super().__init__()
        self.axis, self.first, self.second = axis, first, second
        self.cos_cone = None if cone is None else math.cos(math.radians(cone))
        self._cone_generator = None

    def set_event_seed(self, ev_seed):
        if ev_seed is None:
            self._cone_generator = None
        else:
            self._cone_generator = generator_for_seed(
                subprocess_seed(as_positive_seed(ev_seed, max_value=MAX_INT64), "decay_cone")
            )

    def ClassifyNewTrack(self, track):
        process = track.GetCreatorProcess()
        if not process or process.GetProcessSubType() != RADIOACTIVE_DECAY:
            return g4b.fUrgent
        particle = track.GetDefinition()
        nucleus = particle.GetParticleType() == "nucleus" and particle.GetParticleSubType() == "generic"
        if nucleus and particle.GetExcitationEnergy() == 0:
            return g4b.fKill
        if track.GetParentID() != PRIMARY:
            # a de-excitation: its time counts from the decay of the primary
            return g4b.fUrgent
        track.SetGlobalTime(0.0)
        if nucleus:
            track.SetKineticEnergy(0.0)
            return g4b.fUrgent
        if self.cos_cone is not None:
            cone_generator = getattr(self, "_cone_generator", None)
            generator = stream("source") if cone_generator is None else cone_generator
            cos_theta = 1 - generator.Uniform(0, 1) * (1 - self.cos_cone)
            sin_theta = math.sqrt(max(0.0, 1 - cos_theta * cos_theta))
            turn = 2 * math.pi * generator.Uniform(0, 1)
            track.SetMomentumDirection(g4b.G4ThreeVector(*[
                cos_theta * self.axis[i]
                + sin_theta * (math.cos(turn) * self.first[i] + math.sin(turn) * self.second[i])
                for i in range(3)
            ]))
        return g4b.fUrgent
