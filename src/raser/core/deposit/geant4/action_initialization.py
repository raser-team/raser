'''
Description:  action_initialization.py
@Date       : 2025
@Author     : Yuhang Tan, Chenxi Fu (Original: Geant4)
@version    : 2.0
'''

from raser.core.deposit.geant4.g4ppyy_runtime import g4b
from raser.core.deposit.generation import _UNSET, validate_par_num
from raser.core.deposit.source_pose import axis_and_plane

from .event_action import GeneralEventAction
from .nuclide_source import DecayStackingAction, NuclideGeneratorAction
from .primary_generator_action import GeneralPrimaryGeneratorAction, beam_choices
from .run_action import GeneralRunAction
from .stepping_action import GeneralSteppingAction

g4b.include("G4VUserActionInitialization.hh")

class GeneralActionInitialization(g4b.G4VUserActionInitialization):
    def __init__(self, par_in, par_out, par_randx, par_randy, par_type, par_energy,
                 records, windows, tree, coincidence_window_ns, geant4_model, particles=_UNSET, nuclides=_UNSET, recorded_events=None, seed=None, start_event=0, event_seed=None, observers=None, owners=None, par_num=_UNSET):
        if particles is not _UNSET and par_num is not _UNSET:
            raise ValueError("cannot specify both 'particles' and 'par_num'")
        if nuclides is not _UNSET and par_num is not _UNSET:
            raise ValueError("par_num cannot be used with nuclides")
        if particles is not _UNSET and particles is not None and any("par_num" in one for one in particles):
            raise ValueError("particle entries in 'particles' cannot specify 'par_num'")
        super().__init__()
        self.particles = None if particles is _UNSET else particles
        nuclides = None if nuclides is _UNSET else nuclides
        self.par_num = validate_par_num(1 if par_num is _UNSET else par_num)
        # seed: the seed of the job, which each event derives its own event_seed
        # from; event_seed replays one event from that plain integer seed
        self.seed = seed
        self.start_event = int(start_event)
        self.event_seed = event_seed
        # observers: the entry points of experiment scripts, called by the
        # primary generator, the stepping action and the event action
        self.observers = [] if observers is None else list(observers)
        if nuclides is not None and any(
            hasattr(one, "primary") or hasattr(one, "launched") for one in self.observers
        ):
            raise ValueError(
                "observers with a primary or launched method need a source without nuclides"
            )
        # A Python exception escaping the C++ Build callback can abort the
        # process before the caller can release the geometry and its node.
        if nuclides is None:
            if self.particles is None:
                beam_choices(par_type, par_energy)
            else:
                for particle in self.particles:
                    beam_choices(particle["par_type"], particle["par_energy"])
        # owners: the slot or object each Geant4 volume belongs to, by name
        self.owners = owners
        self.primary_action = None
        # nuclides: what NuclideGeneratorAction takes, for a source of nuclides
        self.nuclides = nuclides
        # recorded_events: the run stops when this many events are recorded
        self.recorded_events = recorded_events
        self.event_action = None
        self.par_in = par_in
        self.par_out = par_out
        self.par_type = par_type
        self.par_energy = par_energy
        self.par_randx = par_randx
        self.par_randy = par_randy

        # records: the RecordedSteps of the run; the recorded events are those
        # the slots hit with windows, tree [logic expression] and window in time [ns]
        self.records = records
        self.windows = windows
        self.tree = tree
        self.coincidence_window_ns = coincidence_window_ns

        self.geant4_model=geant4_model
        self.actions = []

    def Build(self):
        stacking_action = None
        if self.nuclides is not None:
            primary_action = NuclideGeneratorAction(
                **self.nuclides,
                seed=self.seed,
                start_event=self.start_event,
                event_seed=self.event_seed,
            )
            axis, first, second = axis_and_plane(
                self.nuclides["par_in"], self.nuclides["par_out"]
            )
            stacking_action = DecayStackingAction(
                axis,
                first,
                second,
                self.nuclides["cone"],
            )
            self.actions.append(stacking_action)
            self.SetUserAction(stacking_action)
        else:
            primary_action = GeneralPrimaryGeneratorAction(self.par_in,
                                                        self.par_out,
                                                        self.par_randx, 
                                                        self.par_randy,
                                                        self.par_type,
                                                        self.par_energy,
                                                        self.geant4_model,
                                                        seed=self.seed,
                                                        start_event=self.start_event,
                                                        event_seed=self.event_seed,
                                                        observers=self.observers,
                                                        **({"particles": self.particles} if self.particles is not None else {"par_num": self.par_num}),)
        self.primary_action = primary_action
        self.actions.append(primary_action)
        self.SetUserAction(primary_action)
        # global myRA_action
        myRA_action = GeneralRunAction()
        self.actions.append(myRA_action)
        self.SetUserAction(myRA_action)
        myEA = GeneralEventAction(myRA_action, self.records, self.windows, self.tree,
                                  self.coincidence_window_ns, self.recorded_events,
                                  seed=self.seed, event_seed=self.event_seed,
                                  stacking_action=stacking_action,
                                  observers=self.observers,)
        self.actions.append(myEA)
        self.event_action = myEA
        self.SetUserAction(myEA)
        stepping_action = GeneralSteppingAction(myEA, self.observers, self.owners)
        self.actions.append(stepping_action)
        self.SetUserAction(stepping_action)
