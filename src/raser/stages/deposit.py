"""The deposits slice of a signal job.

It takes what it needs out of the run.json of the seed folder
(kwargs["_files"], the folders, the job) and calls the entry of the module
that owns the stage. Nothing is written onto the device.
"""

import os

from raser.core.device import build_device as bdv
from raser.core.deposit.gdml import read_gdml
from raser.core.deposit.generation import asked
from raser.core.deposit.simulate_deposits import write_simulated_deposits
from raser.core.deposit.view_geometry import view_geometry
from raser.lifecycle.slices import Ended
from raser.stages.files import output
from raser.stages.files import plots


def detectors(kwargs, slots=None, slot_to_device=None):
    """The detectors of the slots of the setup, in the order of the slots; for
    a single device, {"Device": detector}.

    When `slot_to_device` is given (mapping each g4setup position name to its
    device-table key in `kwargs["_files"]`), each position is built from its
    device JSON (falling back to top-level `files["device"]` for a single
    tested device placed at several positions)."""
    files = kwargs["_files"]
    if slot_to_device is not None:
        placed = {}
        for position, device in slot_to_device.items():
            if (
                device is not None
                and device in files
                and isinstance(files[device], dict)
                and "device" in files[device]
            ):
                dev_dict = files[device]["device"]
                det_name = dev_dict["det_name"]
            else:
                dev_dict = files["device"]
                det_name = kwargs.get("det_name") or dev_dict["det_name"]
            placed[position] = bdv.Detector(det_name, dev_dict)
        return placed
    if slots is None:
        return {"Device": bdv.Detector(kwargs["det_name"], files["device"])}
    return {slot: bdv.Detector(files[slot]["device"]["det_name"], files[slot]["device"]) for slot in slots}


def deposits(kwargs, slots=None, slot_to_device=None):
    """The source in the g4setup, or the device alone: deposit_<job>.h5.

    The job records events_per_job events, the source generating until there
    are that many (at most generated_limit), or what is recorded of
    generated_per_job generated events; one of the two is set. A job that
    recorded no event ends here."""
    files = kwargs["_files"]
    setup = files.get("g4setup")
    if setup is not None and setup.get("geant4_model") == "gdml_import":
        read_gdml(setup.get("gdml", {}))
    if kwargs.get("require") is None:
        raise ValueError(
            "config.json has no deposit.require: it is the logic over the slots that records "
            'an event ("any", "all", or slot names joined by AND, OR); a folder made before '
            "the setting existed is made anew, or the setting is written into its deposit section"
        )
    placed = (
        detectors(kwargs, slots, slot_to_device=slot_to_device)
        if slot_to_device is not None
        else detectors(kwargs, slots)
    )
    events, generated = kwargs.get("events_per_job"), kwargs.get("generated_per_job")
    if (events is None) == (generated is None):
        raise ValueError(
            f"events_per_job ({events}) and generated_per_job ({generated}): a job "
            "records a number of events or generates one, so exactly one of them is set"
        )
    fano = kwargs["fano"]
    if not isinstance(fano, bool):
        raise ValueError(f"deposit.fano is {fano!r}: true or false")
    raw_limit = kwargs["generated_limit"]
    asked(events, generated, raw_limit)
    limit = int(raw_limit)
    if kwargs.get("g4_vis"):
        # A window to turn the Geant4 geometry and the tracks in: the job ends
        # when it is closed. An off-screen driver writes the picture instead.
        driver = kwargs["g4_vis_driver"]
        picture = None
        if driver.upper() in ("TSG", "TSG_FILE", "TSG_OFFSCREEN"):
            picture = os.path.join(kwargs["_run_path"], "g4_geometry")
        view_geometry(
            placed,
            files["source"],
            setup,
            int(events if generated is None else generated),
            kwargs["seed"],
            driver,
            picture,
        )
        raise SystemExit
    picture, drawn = _picture(kwargs)
    recorded = write_simulated_deposits(
        output(kwargs, "deposit"),
        placed,
        files["source"],
        setup,
        None if events is None else int(events),
        kwargs["seed"],
        _windows(kwargs, placed),
        kwargs["require"],
        kwargs.get("coincidence_window_ns"),
        fano,
        None if generated is None else int(generated),
        generated_limit=limit,
        picture=picture,
        drawn=drawn,
    )
    if not recorded:
        # the file keeps the number of generated events; nothing is left to drift
        raise Ended


def _windows(kwargs, placed):
    """The energy window (edep_min, edep_max) of each slot: deposit.edep_min and
    deposit.edep_max, each side replaced by the slot's own deposit.<slot>.edep_min
    or deposit.<slot>.edep_max where that key is present (an explicit None clears
    that bound)."""
    bounds = ("edep_min", "edep_max")
    return {
        slot: tuple(
            kwargs[f"{slot}.{bound}"] if f"{slot}.{bound}" in kwargs else kwargs.get(bound)
            for bound in bounds
        )
        for slot in placed
    }


def _picture(kwargs):
    """The picture of the Geant4 geometry and the first `plots` recorded
    events of this job, plots/g4_geometry.png in the node of the
    deposits, and the number of events drawn; none for plots 0."""
    drawn = int(kwargs["plots"])
    if not drawn:
        return None, 0
    folder = plots(kwargs, "deposit")
    os.makedirs(folder, exist_ok=True)
    return os.path.join(folder, "g4_geometry"), drawn
