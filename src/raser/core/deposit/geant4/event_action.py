'''
Description:  event_action.py
@Date       : 2025
@Author     : Yuhang Tan, Chenxi Fu (Original: Geant4)
@version    : 2.0
'''

import math

from raser.core.deposit.geant4.g4ppyy_runtime import g4b, reseed_clhep
from raser.supports.seeding import (
    MAX_INT64,
    as_positive_seed,
    current_seed,
    event_seed as derive_event_seed,
    subprocess_seed,
)

from ..recording import event_recorded

g4b.include("G4UserEventAction.hh")
g4b.include("G4RunManager.hh")


def _primaries(event):
    """Read launch directions and assigned IDs while the event still owns its vertices."""
    ids, dx, dy, dz = [], [], [], []
    vertex = event.GetPrimaryVertex()
    while vertex:
        particle = vertex.GetPrimary()
        while particle:
            ids.append(int(particle.GetTrackID()))
            if particle.GetKineticEnergy() == 0:
                # GPS supplies a nominal axis even for a nuclide at rest.
                x = y = z = math.nan
            else:
                direction = particle.GetMomentumDirection()
                x, y, z = direction.getX(), direction.getY(), direction.getZ()
            dx.append(x)
            dy.append(y)
            dz.append(z)
            particle = particle.GetNext()
        vertex = vertex.GetNext()
    return ids, dx, dy, dz


class GeneralEventAction(g4b.G4UserEventAction):
    "My Event Action"
    def __init__(self, runAction, records, windows, tree, coincidence_window_ns, recorded_events=None, seed=None, event_seed=None, stacking_action=None, observers=None):
        super().__init__()
        # the run stops when this many events are recorded; None: it does not
        self.recorded_events = recorded_events
        self.seed = None if seed is None else as_positive_seed(seed, max_value=MAX_INT64)
        self.event_seed = (
            None
            if event_seed is None
            else as_positive_seed(event_seed, max_value=MAX_INT64)
        )
        self.stacking_action = stacking_action
        self.recorded = 0
        self.ended = 0
        # observers: the entry points of experiment scripts; those with an
        # event method may veto the event
        self.observers = [] if observers is None else list(observers)
        self.vetoed_events = 0
        self.primaries: dict[int, tuple] = {}
        self.error = None
        # the Geant4 event number the steps of the event belong to
        self.event_number = 0
        # the first this many recorded events are kept for the picture of the run
        self.drawn = 0
        self.fRunAction = runAction
        # records: the RecordedSteps the recorded events are put into
        self.records = records
        self.slots = records.slots
        # whether an event is recorded: the energy windows [MeV] of the
        # slots, the parsed logic expression over them and its window in time [ns]
        self.windows = windows
        self.tree = tree
        self.coincidence_window_ns = coincidence_window_ns

    def BeginOfEventAction(self, event):
        self.event_number = event.GetEventID()
        self.p_step: dict[str, list] = {slot: [] for slot in self.slots}
        self.start_step: dict[str, list] = {slot: [] for slot in self.slots}
        self.energy_step: dict[str, list] = {slot: [] for slot in self.slots}
        self.time_step: dict[str, list] = {slot: [] for slot in self.slots}
        self.track_id_step: dict[str, list[int]] = {slot: [] for slot in self.slots}
        self.parent_id_step: dict[str, list[int]] = {slot: [] for slot in self.slots}
        self.pdg_step: dict[str, list[int]] = {slot: [] for slot in self.slots}
        ev_seed = self.event_seed
        if ev_seed is None:
            slice_seed = self.seed if self.seed is not None else current_seed()
            if slice_seed is not None and hasattr(event, "GetEventID"):
                ev_seed = derive_event_seed(slice_seed, event.GetEventID())
        if ev_seed is not None:
            reseed_clhep(subprocess_seed(ev_seed, "geant4_transport"))
        if self.stacking_action is not None:
            self.stacking_action.set_event_seed(ev_seed)

    def EndOfEventAction(self, event):
        eventID = event.GetEventID()
        self.ended += 1
        energies, first_times = self.slot_totals()
        in_condition = self.in_condition(energies, first_times)
        vetoed = False
        for observer in self.observers:
            if not hasattr(observer, "event"):
                continue
            if observer.event(eventID, energies, first_times) is False:
                vetoed = True
        # a veto counts for an event that would otherwise be recorded
        if vetoed and in_condition:
            self.vetoed_events += 1
        kept = in_condition and not vetoed
        if kept:
            try:
                self.primaries[eventID] = _primaries(event)
            except Exception as error:
                # Re-raise after BeamOn, never through a C++ callback.
                self.error = error.with_traceback(None)
                g4b.G4RunManager.GetRunManager().AbortRun(True)
                return
            self.save_geant4_events(eventID)
            self.recorded += 1
            if self.recorded <= self.drawn:
                g4b.G4EventManager.GetEventManager().KeepTheCurrentEvent()
            if self.recorded == self.recorded_events:
                g4b.G4RunManager.GetRunManager().AbortRun(True)
        # an observer cannot know at step time whether its event will be
        # recorded: it keeps data per event, and is told here to drop the
        # events that were not recorded
        for observer in self.observers:
            if hasattr(observer, "recorded"):
                observer.recorded(eventID, kept)

    def slot_totals(self):
        """The energy [MeV] a slot got and the time [s] of its earliest step
        that deposited energy, by slot."""
        energies, first_times = {}, {}
        for slot in self.slots:
            energies[slot] = sum(self.energy_step[slot])
            deposited = [
                time for time, energy in zip(self.time_step[slot], self.energy_step[slot])
                if energy > 0
            ]
            if deposited:
                first_times[slot] = min(deposited)
        return energies, first_times

    def in_condition(self, energies, first_times):
        """Whether the event is recorded: the energy [MeV] a slot got lies in
        its window, and the slots hit satisfy the logic expression in the
        window in time. An event that left nothing in the slots is not
        kept: a source that seldom hits the device would otherwise hold a
        record of every miss until the end of the run."""
        return event_recorded(
            self.tree, self.slots, self.windows, energies, first_times,
            self.coincidence_window_ns,
        )

    def RecordDevice(self, slot, edep, point_in, point_out, time, track_id, parent_id, pdg):
        # the energy of a step is put at its middle [um]: its ends lie on the
        # surfaces of the device, where rounding can leave them outside it
        self.p_step[slot].append([(point_in.getX()+point_out.getX())*500,
                                  (point_in.getY()+point_out.getY())*500,
                                  (point_in.getZ()+point_out.getZ())*500])
        self.start_step[slot].append([point_in.getX()*1000, point_in.getY()*1000, point_in.getZ()*1000])
        self.energy_step[slot].append(edep)
        self.time_step[slot].append(time/g4b.s)
        self.track_id_step[slot].append(int(track_id))
        self.parent_id_step[slot].append(int(parent_id))
        self.pdg_step[slot].append(int(pdg))

    def save_geant4_events(self, eventID):
        # every slot keeps its steps in a recorded event, also one that was not hit
        self.records.events.append(eventID)
        for slot in self.slots:
            self.records.positions[slot].append(self.p_step[slot])
            self.records.starts[slot].append(self.start_step[slot])
            self.records.energies[slot].append(self.energy_step[slot])
            self.records.times[slot].append(self.time_step[slot])
            self.records.track_ids[slot].append(self.track_id_step[slot])
            self.records.parent_ids[slot].append(self.parent_id_step[slot])
            self.records.pdgs[slot].append(self.pdg_step[slot])
