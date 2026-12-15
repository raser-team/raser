"""Look at the Geant4 geometry of a job, with the tracks of a few events."""

from __future__ import annotations

import os

from raser.supports.paths import component_path

from .geant4.drivers import register_driver
from .simulate_deposits import g4_configuration
from .simulate_deposits import layout_of
from .vis_focus import offscreen_focus_commands
from .vis_focus import world_half_side_for_vis

# Drivers that write a file and open no window.
_DRIVERS_WITHOUT_SESSION = {
    "DAWNFILE",
    "HEPREPFILE",
    "K3DJUPYTER",
    "MPLJUPYTER",
    "TSG",
    "TSG_FILE",
    "TSG_OFFSCREEN",
    "VRML2FILE",
}
_TSG_DRIVERS = {"TSG", "TSG_FILE", "TSG_OFFSCREEN"}

def view_geometry(
    devices,
    source: dict,
    g4setup: dict | None,
    events: int,
    g4_seed: int,
    driver: str,
    output: str | None = None,
) -> None:
    """Draw the devices of the slots (name -> device), the objects of the
    g4setup and `events` events.

    driver is a Geant4 visualization driver (OGL, TSG_OFFSCREEN, ...); one
    that Geant4 cannot open is an error. A driver with a window opens a
    session and returns when it is closed. output is the path of the
    picture without its extension, for the TSG and OGL drivers only; None
    writes no picture. The macros
    g4macro/init_vis.mac and vis.mac are found among the
    components. No deposits are returned.
    """
    tsg = driver.upper() in _TSG_DRIVERS
    if tsg and output:
        # g4ppyy registers the offscreen PNG system under this name alone.
        driver = "TSG_OFFSCREEN"
    if output and not tsg and not driver.upper().startswith("OGL"):
        raise ValueError(
            f"the driver {driver!r} writes no picture to a given path; "
            "use a TSG or an OGL driver, or no output"
        )
    layout = layout_of(devices, g4setup)
    windows = {slot: (None, None) for slot in devices}
    configuration = g4_configuration(
        source, g4setup, layout, None, windows, "any", None, generated=events,
        generated_limit=events,
    )
    # Preview native decays at the exit pose without generating an emission block.
    configuration.pop("collimator", None)
    # g4ppyy creates the Geant4 managers when imported.
    from raser.core.deposit.geant4.g4ppyy_runtime import g4b

    from .geant4.interaction import GeneralG4Interaction

    def command(text: str) -> None:
        status = g4b.G4UImanager.GetUIpointer().ApplyCommand(text)
        if status != 0:
            raise RuntimeError(f"Geant4 refused the command {text!r} (status {status})")

    class ViewedG4Interaction(GeneralG4Interaction):
        def _set_up(self, *arguments):
            # The session of a driver with a window must exist before the run
            # manager, in the current working directory.
            self.session = None
            if driver.upper() not in _DRIVERS_WITHOUT_SESSION:
                self.session = g4b.G4UIExecutive(1, [os.getcwd()])
            super()._set_up(*arguments)

        def beam_on(self):
            vis_manager = g4b.cppyy.gbl.G4VVisManager.GetConcreteInstance()
            if not vis_manager:
                vis_manager = g4b.G4VisExecutive()
                vis_manager.Initialize()
            self.visManager = vis_manager
            register_driver(g4b, driver)
            command(f"/vis/open {driver}")
            # the off-screen driver writes a picture at every refresh: name it
            # before the macros draw anything
            if output and tsg:
                command("/vis/tsg/offscreen/set/format zb_png")
                command(f'/vis/tsg/offscreen/set/file "{output}.png"')
            command(f"/control/execute {component_path('g4macro', 'init_vis.mac')}")
            command(f"/control/execute {component_path('g4macro', 'vis.mac')}")
            if tsg:
                for focus_command in offscreen_focus_commands(
                    self.layout,
                    world_half_side_for_vis(self.layout, self.g4_dic),
                    gdml=self.geant4_model == "gdml_import",
                    objects=self.g4_dic.get("objects"),
                ):
                    command(focus_command)
            if output and not tsg:
                command("/vis/viewer/set/background 1 1 1")
                command("/vis/ogl/set/printMode vectored")
                command("/vis/ogl/set/printSize 2000 2000")
                command(f"/vis/ogl/set/printFilename {output}")

            # view_geometry asks for generated events: the run generates them all
            self.g4RunManager.BeamOn(self.total_events)
            self.generated_events = self.total_events

            command("/vis/viewer/flush")
            if output and tsg:
                command("/vis/viewer/rebuild")
            elif output:
                command("/vis/ogl/export")

    my_g4 = ViewedG4Interaction(devices, layout, configuration, g4_seed)
    try:
        if my_g4.session is not None:
            my_g4.session.SessionStart()
    finally:
        # the vis manager of the process goes when the process ends
        my_g4.visManager = None
        my_g4.close()
