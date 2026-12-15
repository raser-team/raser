'''
Description:  primary_generator_action.py
@Date       : 2025
@Author     : Yuhang Tan, Chenxi Fu (Original: Geant4)
@version    : 2.0
'''

import math

from raser.core.deposit.geant4.g4ppyy_runtime import g4b, reseed_clhep
from raser.core.deposit.generation import _UNSET, validate_par_num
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


def beam_choices(par_type, par_energy):
    # par_type and par_energy are one particle, or lists of the same
    # length: every event fires one of them, each with the same chance.
    types = par_type if isinstance(par_type, list) else [par_type]
    energies = par_energy if isinstance(par_energy, list) else [par_energy]
    if len(types) != len(energies):
        raise ValueError(
            f"par_type has {len(types)} particles and par_energy {len(energies)}"
        )
    return types, energies


class GeneralPrimaryGeneratorAction(g4b.G4VUserPrimaryGeneratorAction):
    "My Primary Generator Action"
    def __init__(self,par_in,par_out,par_randx,par_randy,par_type,par_energy,geant4_model,particles=_UNSET,seed=None,start_event=0,event_seed=None,observers=None,par_num=_UNSET):
        if particles is not _UNSET and par_num is not _UNSET:
            raise ValueError("cannot specify both 'particles' and 'par_num'")
        if particles is not _UNSET and particles is not None and any("par_num" in particle for particle in particles):
            raise ValueError("particle entries in 'particles' cannot specify 'par_num'")
        super().__init__()
        self.geant4_model=geant4_model
        self.par_num = validate_par_num(1 if par_num is _UNSET else par_num)
        # seed: the seed of the job; every event draws from
        # event_seed(seed, event.GetEventID()); event_seed replays one event
        # from that plain integer seed directly
        self.seed = None if seed is None else as_positive_seed(seed, max_value=MAX_INT64)
        self.start_event = int(start_event)
        self.event_seed = (
            None
            if event_seed is None
            else as_positive_seed(event_seed, max_value=MAX_INT64)
        )
        # observers: the entry points of experiment scripts; those with a
        # primary method may drop particles before they are launched
        self.observers = [] if observers is None else list(observers)
        self.dropped_primaries = 0
        self.error = None
        # Every event fires all the particles; without `particles` there is the
        # single beam configuration repeated `par_num` times per event. A
        # particle has par_in and par_out [um], par_randx and par_randy [um],
        # par_type and par_energy [MeV].
        if particles is not _UNSET and particles is not None:
            self.shots = [self._shot(particle) for particle in particles]
        else:
            single = self._shot({
                "par_in": par_in, "par_out": par_out,
                "par_randx": par_randx, "par_randy": par_randy,
                "par_type": par_type, "par_energy": par_energy,
            })
            self.shots = [single] * self.par_num

    @staticmethod
    def _shot(particle):
        par_in, par_out = particle["par_in"], particle["par_out"]
        par_type, par_energy = particle["par_type"], particle["par_energy"]
        types, energies = beam_choices(par_type, par_energy)
        particle_table = g4b.G4ParticleTable.GetParticleTable()
        guns = []
        pdgs = []
        for one_type, one_energy in zip(types, energies):
            beam = g4b.G4ParticleGun(1)
            beam.SetParticleEnergy(one_energy*g4b.MeV)
            definition = particle_table.FindParticle(one_type)
            beam.SetParticleDefinition(definition)
            guns.append(beam)
            pdgs.append(int(definition.GetPDGEncoding()))
        return {
            "guns": guns,
            "pdgs": pdgs,
            "energies": energies,
            "position": par_in,
            "direction": [par_out[i] - par_in[i] for i in range(3)],
            "plane": axis_and_plane(par_in, par_out)[1:],
            "randx": particle.get("par_randx", 0),
            "randy": particle.get("par_randy", 0),
        }

    def GeneratePrimaries(self, event):
        if self.start_event and hasattr(event, "SetEventID"):
            event.SetEventID(event.GetEventID() + self.start_event)
        ev_seed = self.event_seed
        if ev_seed is None:
            slice_seed = self.seed if self.seed is not None else current_seed()
            if slice_seed is not None and hasattr(event, "GetEventID"):
                ev_seed = derive_event_seed(slice_seed, event.GetEventID())
        if ev_seed is not None:
            reseed_clhep(subprocess_seed(ev_seed, "geant4_primary"))
            generator = generator_for_seed(subprocess_seed(ev_seed, "source"))
        else:
            generator = stream("source")
        launches = []
        for shot in self.shots:
            rdo_x = generator.Uniform(-shot["randx"],shot["randx"])
            rdo_y = generator.Uniform(-shot["randy"],shot["randy"])
            generator.Uniform(-shot["randx"],shot["randx"])
            generator.Uniform(-shot["randy"],shot["randy"])
            first, second = shot["plane"]
            direction = [
                z + rdo_x * x + rdo_y * y
                for z, x, y in zip(shot["direction"], first, second)
            ]
            index = 0
            if len(shot["guns"]) > 1:
                index = generator.Integer(len(shot["guns"]))
            length = math.sqrt(sum(one * one for one in direction))
            launches.append({
                "gun": shot["guns"][index],
                "position": shot["position"],
                "direction": direction,
                # (pdg, x, y, z, dx, dy, dz, ekin, t): world um, unit
                # direction cosines, MeV, s
                "primary": (
                    shot["pdgs"][index],
                    *shot["position"],
                    *(one / length for one in direction),
                    shot["energies"][index],
                    0.0,
                ),
            })
        try:
            launches = self._observed(event.GetEventID(), launches)
        except ValueError as error:
            # Never propagate a Python exception through Geant4's C++ callback.
            self.error = error.with_traceback(None)
            g4b.G4RunManager.GetRunManager().AbortRun(True)
            return
        # the observers with a launched method see the particles that are
        # sent to Geant4, after every primary method has dropped its own
        for observer in self.observers:
            if hasattr(observer, "launched"):
                observer.launched(
                    event.GetEventID(), [launch["primary"] for launch in launches]
                )
        for launch in launches:
            beam = launch["gun"]
            beam.SetParticleMomentumDirection(g4b.G4ThreeVector(*launch["direction"]))
            beam.SetParticlePosition(g4b.G4ThreeVector(launch["position"][0]*g4b.um,
                                                    launch["position"][1]*g4b.um,
                                                    launch["position"][2]*g4b.um,))
            beam.GeneratePrimaryVertex(event)

    def _observed(self, event, launches):
        """The launches the observers leave. Each observer with a primary
        method receives the particle tuples of the launches left by the one
        before it; it may only drop them, returning None to leave them all."""
        for observer in self.observers:
            if not hasattr(observer, "primary"):
                continue
            given = [launch["primary"] for launch in launches]
            returned = observer.primary(event, given)
            if returned is None:
                continue
            used = [False] * len(launches)
            kept = []
            for item in returned:
                for k, launch in enumerate(launches):
                    if not used[k] and launch["primary"] == item:
                        used[k] = True
                        kept.append(launch)
                        break
                else:
                    raise ValueError(
                        "observer returned a primary that it was not given"
                    )
            self.dropped_primaries += len(launches) - len(kept)
            launches = kept
        return launches
