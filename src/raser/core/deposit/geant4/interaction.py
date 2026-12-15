"""
Description:  interaction.py
@Date       : 2025
@Author     : Chenxi Fu (Original: Geant4)
@version    : 1.0
"""

from typing import Any

import numpy as np

from raser.core.deposit.geant4.g4ppyy_runtime import (
    claim_run,
    g4b,
    hand_to_geant4,
    reseed_clhep,
)
from raser.supports.seeding import MAX_INT64, as_positive_seed, current_seed
from raser.supports.paths import component_path

from ..deposits import Deposits, deposits_of_steps, joined
from ..generation import too_few
from ..recording import RecordedSteps, parse_require
from ..along_beam import objects_of
from ..vis_focus import (
    geant4_volumes,
    offscreen_focus_commands,
    world_half_side_for_vis,
)
from .detector_construction import GeneralDetectorConstruction
from .action_initialization import GeneralActionInitialization
from .drivers import register_driver

g4b.include("G4RunManager.hh")
g4b.include("G4RadioactiveDecayPhysics.hh")
g4b.include("G4HadronicParameters.hh")

verbose = 0


class GeneralG4Interaction:
    def __init__(
        self,
        devices,
        layout,
        g4_dic,
        g4_seed,
        MyDetectorConstruction=GeneralDetectorConstruction,
        MyActionInitialization=GeneralActionInitialization,
        picture=None,
        drawn=0,
        seed=None,
        start_event=0,
        event_seed=None,
        observers=None,
        replay=None,
    ):
        """
        Description:
            General Geant4 main process
            Simulate s_num particles through the devices
            Record the energy depositon in the devices
        Parameters:
            devices : dict
                the device of each slot, by the name of the slot
            layout : Layout
                where the slots and objects lie in the Geant4 world
                (raser.core.deposit.along_beam)
            g4_dic : dict
                Geant4 configuration: source, surroundings, total_events,
                windows [MeV], require and coincidence_window_ns, which
                decide the events that are recorded
        """
        if ("collimator" in g4_dic) != (replay is not None):
            raise ValueError("a collimator and its emission replay stream must be supplied together")
        self.replay = replay
        if "par_num" in g4_dic and ("particles" in g4_dic or "nuclides" in g4_dic):
            raise ValueError("par_num cannot be used with particles or nuclides")
        if any("par_num" in one for one in (g4_dic.get("particles") or ())):
            raise ValueError("particle entries in 'particles' cannot specify 'par_num'")
        # picture: the path, without its extension, of a png of the geometry
        # and the first `drawn` recorded events, drawn off screen during the
        # run; None or drawn 0 draws nothing
        self.picture = picture if drawn else None
        self.drawn = int(drawn)
        if (
            isinstance(start_event, (bool, np.bool_))
            or not isinstance(start_event, (int, np.integer))
            or int(start_event) < 0
        ):
            raise ValueError(
                f"start_event must be a non-negative integer, not {start_event!r}"
            )
        self.start_event = int(start_event)
        self.event_seed: int | None = (
            None
            if event_seed is None
            else as_positive_seed(event_seed, max_value=MAX_INT64)
        )
        if self.event_seed is not None and (
            g4_dic.get("recorded_events") is not None or int(g4_dic["total_events"]) != 1
        ):
            raise ValueError(
                "event_seed replays a single generated event: set generated=1 and events=None"
            )
        # seed: the seed of the job, which each event derives its own event_seed
        # from; None takes g4_seed (if positive) or the job seed unless a plain
        # single-event event_seed was given explicitly
        self.seed: int | None
        if seed is not None:
            self.seed = as_positive_seed(seed, max_value=MAX_INT64)
        elif g4_seed:
            self.seed = as_positive_seed(g4_seed, max_value=MAX_INT64)
        elif self.event_seed is not None:
            self.seed = None
        else:
            job_seed = current_seed()
            self.seed = (
                None
                if job_seed is None
                else as_positive_seed(job_seed, max_value=MAX_INT64)
            )
        # observers: the entry points of experiment scripts; a name they watch
        # is a logical volume of the setup, a slot or an object
        self.observers = [] if observers is None else list(observers)
        watched_names = {slot.name for slot in layout.slots}
        watched_names.update(one.name for one in layout.objects)
        for observer in self.observers:
            if not hasattr(observer, "step"):
                continue
            for name in observer.watched:
                if name not in watched_names:
                    raise ValueError(f"watched volume {name!r} is not in setup")
        # the slot or object each Geant4 volume belongs to, by volume name
        self.volume_owners = geant4_volumes(layout, objects_of(g4_dic))

        self.my_g4d: Any = None
        self.devices = devices
        self.layout = layout
        self.g4_dic = g4_dic
        self.geant4_model = g4_dic["geant4_model"]
        self.rand_engine = None
        self.physics_list = None
        self.step_limiter_physics = None
        self.decay_physics = None
        self.action_initialization: Any = None
        self._closed = False

        claim_run()
        try:
            self._set_up(g4_dic, g4_seed, MyDetectorConstruction, MyActionInitialization)
            self.beam_on()
        except BaseException:
            # Geant4 already holds part of a run that failed
            self.close()
            raise

    def _set_up(self, g4_dic, g4_seed, MyDetectorConstruction, MyActionInitialization):
        """Builds the run and gives it to the run manager."""
        devices = self.devices
        layout = self.layout
        if (
            self.geant4_model == "gdml_import"
            and MyDetectorConstruction is GeneralDetectorConstruction
        ):
            from .g4_gdml_import import GDMLDetectorConstruction

            self.my_g4d = GDMLDetectorConstruction(devices, layout, g4_dic, g4_dic["maxstep"])
        else:
            self.my_g4d = MyDetectorConstruction(devices, layout, g4_dic, g4_dic["maxstep"])

        self.g4RunManager = g4b.G4RunManager.GetRunManager() or g4b.G4RunManager()
        self.rand_engine = g4b.cppyy.gbl.CLHEP.MixMaxRng()
        g4b.cppyy.gbl.CLHEP.HepRandom.setTheEngine(self.rand_engine)
        initial_seed = self.event_seed if self.event_seed is not None else self.seed
        if initial_seed is not None:
            reseed_clhep(initial_seed)
        else:
            g4b.cppyy.gbl.CLHEP.HepRandom.setTheSeed(0)
        self.g4RunManager.SetUserInitialization(self.my_g4d)

        # set physics list
        self.physics_list = g4b.FTFP_BERT()
        self.step_limiter_physics = g4b.G4StepLimiterPhysics()
        self.physics_list.RegisterPhysics(self.step_limiter_physics)
        # A source of nuclides: Geant4 decays them, whatever their lifetime.
        self.nuclides = g4_dic.get("nuclides")
        if self.nuclides is not None and self.replay is None:
            self.decay_physics = g4b.G4RadioactiveDecayPhysics()
            self.physics_list.RegisterPhysics(self.decay_physics)
            g4b.G4HadronicParameters.Instance().SetTimeThresholdForRadioactiveDecay(
                1.0e60 * g4b.year
            )
        self.g4RunManager.SetUserInitialization(self.physics_list)

        # the steps of the recorded events, in the coordinates of Geant4
        self.records = RecordedSteps(devices)

        # recorded_events: the run stops when this many events are recorded,
        # and total_events is the most it generates for them; None: the run
        # generates total_events.
        self.recorded_events = g4_dic.get("recorded_events")
        self.total_events = int(g4_dic["total_events"])
        self.windows = g4_dic["windows"]
        self.require = g4_dic["require"]
        self.coincidence_window_ns = g4_dic["coincidence_window_ns"]

        # define action
        self.action_initialization = MyActionInitialization(
            g4_dic["par_in"],
            g4_dic["par_out"],
            g4_dic.get("par_randx", 0),
            g4_dic.get("par_randy", 0),
            g4_dic.get("par_type"),
            g4_dic.get("par_energy"),
            self.records,
            self.windows,
            parse_require(self.require, list(devices)),
            self.coincidence_window_ns,
            self.geant4_model,
            observers=self.observers,
            **({"replay": self.replay} if self.replay is not None else {}),
            owners=self.volume_owners,
            **({"particles": g4_dic["particles"]} if "particles" in g4_dic else {}),
            **({"par_num": g4_dic["par_num"]} if "par_num" in g4_dic else {}),
            **({"seed": self.seed} if self.seed is not None else {}),
            **({"start_event": self.start_event} if self.start_event else {}),
            **({"event_seed": self.event_seed} if self.event_seed is not None else {}),
            **(
                {"recorded_events": self.recorded_events}
                if self.recorded_events is not None
                else {}
            ),
            **(
                {
                    "nuclides": {
                        "nuclides": self.nuclides,
                        "par_in": g4_dic["par_in"],
                        "par_out": g4_dic["par_out"],
                        "radius": g4_dic.get("par_radius", 0),
                        "cone": g4_dic.get("par_cone"),
                    }
                }
                if self.nuclides is not None
                else {}
            ),
        )
        self.g4RunManager.SetUserInitialization(self.action_initialization)

    def beam_on(self):
        UImanager = g4b.G4UImanager.GetUIpointer()
        # reduce verbose from physics list
        UImanager.ApplyCommand("/process/em/verbose %d" % (verbose))
        UImanager.ApplyCommand("/process/had/verbose %d" % (verbose))
        UImanager.ApplyCommand("/run/initialize")
        if self.picture is not None:
            self._open_picture(UImanager)
        self.g4RunManager.BeamOn(self.total_events)
        if self.replay is not None or self.nuclides is None:
            error = self.action_initialization.primary_action.error
            if error is not None:
                raise error
        if self.action_initialization.event_action.error is not None:
            raise self.action_initialization.event_action.error
        if self.picture is not None:
            self._close_picture(UImanager)
        if self.recorded_events is None:
            self.generated_events = self.total_events
            return
        counted = self.action_initialization.event_action
        self.generated_events = counted.ended
        self.recorded = counted.recorded

    def _open_picture(self, ui):
        """Draw the geometry and the recorded events the event action keeps,
        off screen, into the picture."""

        def command(text):
            status = ui.ApplyCommand(text)
            if status != 0:
                raise RuntimeError(f"Geant4 refused the command {text!r} (status {status})")

        register_driver(g4b, "TSG_OFFSCREEN")
        self.action_initialization.event_action.drawn = self.drawn
        command("/vis/open TSG_OFFSCREEN")
        command("/vis/tsg/offscreen/set/format zb_png")
        command(f"/vis/tsg/offscreen/set/file {self.picture}.png")
        command(f"/control/execute {component_path('g4macro', 'vis.mac')}")
        for focus_command in offscreen_focus_commands(
            self.layout,
            world_half_side_for_vis(self.layout, self.g4_dic),
            gdml=self.geant4_model == "gdml_import",
            objects=self.g4_dic.get("objects"),
        ):
            command(focus_command)
        command("/vis/drawOnlyToBeKeptEvents")
        command(f"/vis/scene/endOfEventAction accumulate {self.drawn}")

    def _close_picture(self, ui):
        ui.ApplyCommand("/vis/viewer/flush")
        ui.ApplyCommand("/vis/viewer/rebuild")
        ui.ApplyCommand("/vis/disable")

    def deposits(self):
        """The recorded events as Deposits, each step in the coordinates of
        the device of its slot. Fewer recorded events than asked for is an
        error, raised here and not in the run, so that the caller can still
        close this interaction."""
        if self.recorded_events is not None and self.recorded < self.recorded_events:
            raise too_few(self.recorded_events, self.recorded, self.generated_events)
        records = self.records
        per_detector = []
        for slot in self.devices:
            placed = self.layout.slot(slot)
            per_detector.append(
                deposits_of_steps(
                    slot,
                    records.events,
                    [[placed.to_device(*point) for point in event] for event in records.positions[slot]],
                    records.energies[slot],
                    records.times[slot],
                    [[placed.to_device(*point) for point in event] for event in records.starts[slot]],
                    track_ids=records.track_ids[slot],
                    parent_ids=records.parent_ids[slot],
                    pdgs=records.pdgs[slot],
                )
            )
        events = joined(per_detector)
        for record in events:
            ids, dx, dy, dz = self.action_initialization.event_action.primaries[record.event]
            record.primary_count = len(ids)
            record.primary_track_id = ids
            record.primary_dx, record.primary_dy, record.primary_dz = dx, dy, dz
        return Deposits(
            self.generated_events,
            self.windows,
            self.require,
            self.coincidence_window_ns,
            events,
            primary_schema="tracked",
            generated_fraction=1.0 if self.replay is None else None,
            emission_probability=None if self.replay is None else self.replay.probability,
            dropped_primaries=getattr(
                self.action_initialization.primary_action, "dropped_primaries", 0
            ),
            vetoed_events=self.action_initialization.event_action.vetoed_events,
        )

    def close(self):
        """Gives Geant4 everything this run built, whether or not the run
        got as far as using it: Python deletes none of it, but the parser of
        a GDML file, which nothing in Geant4 deletes."""
        if self._closed:
            return

        detector = self.my_g4d
        if detector is not None:
            hand_to_geant4(
                {k: v for k, v in vars(detector).items() if k != "imported_parser"}
            )
            hand_to_geant4(detector)
        hand_to_geant4(self.step_limiter_physics)
        hand_to_geant4(self.decay_physics)
        hand_to_geant4(self.physics_list)
        for action in getattr(self.action_initialization, "actions", ()):
            hand_to_geant4(vars(action))
            hand_to_geant4(action)
        hand_to_geant4(self.action_initialization)
        hand_to_geant4(self.rand_engine)

        self.my_g4d = None
        self.step_limiter_physics = None
        self.physics_list = None
        self.action_initialization = None
        self.rand_engine = None
        self.g4RunManager = None
        self._closed = True
