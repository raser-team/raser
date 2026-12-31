"""The deposits slice of a signal job.

It takes what it needs out of the run.json of the seed folder
(kwargs["_files"], the folders, the job) and calls the entry of the module
that owns the stage. Nothing is written onto the device.
"""

import os
import shutil
from dataclasses import replace

from raser.core.device import build_device as bdv
from raser.core.deposit.gdml import read_gdml
from raser.core.deposit.generation import asked
from raser.core.deposit.simulate_deposits import write_simulated_deposits
from raser.core.deposit.static_draw import draw_layout
from raser.lifecycle import nodes
from raser.lifecycle import workflow as workflows
from raser.lifecycle.slices import Ended
from raser.stages import chain
from raser.stages.emission import write_replayed_deposits
from raser.stages.files import output
from raser.stages.files import plots
from raser.supports.components import component_directory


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


def _preview_components(workflow, config, device):
    """Read the configuration, device and source snapshots for the static layout."""
    piece = next((s for s in workflow.slices if s.name == "deposit"), None)
    if piece is None:
        raise SystemExit(f"raser deposit --draw: {workflow.name} has no deposit slice")
    kinds = set(piece.kinds)
    if "deposit.g4setup" in kinds:
        component_map = {"g4setup": "deposit.g4setup"}
    elif "source" in kinds:
        component_map = {"source": "deposit.source"}
    elif "deposit.laser" in kinds:
        component_map = {"laser": "deposit.laser"}
    else:
        raise SystemExit(
            f"raser deposit --draw: {workflow.name} has no layout components to draw"
        )
    component_keys = tuple(workflow.components.get(kind, key) for kind, key in component_map.items())

    def relevant(key):
        return (
            key in workflow.in_file
            or key in component_keys
            or any(key.startswith(prefix + ".") for prefix in component_keys)
            or key.startswith("field.device.")
        )

    for key in config.get("scan", {}):
        if relevant(key):
            raise SystemExit(f"raser deposit --draw requires a single value for {key}, not a scan")
    if isinstance(device, list):
        raise SystemExit("raser deposit --draw requires a single device, not a scan")
    options = {key: val for key, val in config["set"].items() if relevant(key)}
    preview = replace(workflow, components=component_map, slices=(piece,))
    args = {"det_name": device, "_device_of_config": True}
    _, files = workflows._point(preview, args, options)

    if "g4setup" in component_map:
        positions = chain._slot_to_device(workflow.devices) or None
        placed = detectors({**args, "_files": files}, slot_to_device=positions)
        return {
            "devices": placed,
            "source": files["source"],
            "setup": files["g4setup"],
            "laser": None,
        }

    if "laser" in component_map:
        raw_laser = dict(files["laser"])
        laser_name = options.get("deposit.laser")
        if isinstance(laser_name, list):
            raise SystemExit("raser deposit --draw requires a single value for deposit.laser, not a scan")
        for key, value in options.items():
            if key.startswith("deposit.laser.") and value is not None:
                raw_laser[key.split(".", 2)[2]] = value
        if laser_name is not None:
            raw_laser["name"] = laser_name
        if "device" in files:
            det_dict = files["device"]
            det_name = args.get("det_name") or det_dict.get("det_name")
        else:
            ((slot, entry),) = list(workflow.devices.items())
            raw = entry[0]
            if isinstance(files.get(slot), dict) and "device" in files[slot]:
                det_dict = files[slot]["device"]
            else:
                det_dict = files["device"]
            det_name = raw or det_dict.get("det_name")
        placed = {"Device": bdv.Detector(det_name, det_dict)}
        return {
            "devices": placed,
            "source": None,
            "setup": None,
            "laser": raw_laser,
        }

    # Custom source without a g4setup: draw the device and source summary.
    if "device" in files:
        det_dict = files["device"]
        det_name = args.get("det_name") or det_dict.get("det_name")
    else:
        if len(workflow.devices) != 1:
            raise SystemExit("raser deposit --draw: custom deposits need one device to draw")
        slot, entry = next(iter(workflow.devices.items()))
        if isinstance(files.get(slot), dict) and "device" in files[slot]:
            det_dict = files[slot]["device"]
        else:
            raise SystemExit(f"raser deposit --draw: no device snapshot for {workflow.name}")
        det_name = entry[0] or det_dict.get("det_name")
    placed = {"Device": bdv.Detector(det_name, det_dict)}
    source_snapshot = dict(files["source"])
    source_name = options.get("deposit.source")
    if isinstance(source_name, str) and "name" not in source_snapshot:
        source_snapshot["name"] = source_name
    return {
        "devices": placed,
        "source": source_snapshot,
        "setup": None,
        "laser": None,
    }


def draw(folder, workflow, device, kwargs):
    """Draw the static layout of the experiment from its configuration alone."""
    config = workflows.read_config(workflow, folder)
    if not config:
        raise SystemExit(f"raser deposit --draw: no config.json in {folder}")
    with component_directory(folder):
        workflow = workflows.of_run(workflow, config.get("set", {}))
        preview = _preview_components(workflow, config, device)
        setup = preview["setup"]
        laser = preview["laser"]

        def render(output):
            if setup is not None and setup.get("geant4_model") == "gdml_import":
                read_gdml(setup["gdml"])
            if workflow.layout is not None:
                workflow.layout(preview["devices"], preview["source"], output)
                return
            draw_layout(
                preview["devices"],
                preview["source"],
                setup,
                output,
                laser=laser,
            )

        components = {
            "devices": {
                slot: detector.device_dict
                for slot, detector in preview["devices"].items()
            },
            "g4setup": setup,
            "source": preview["source"],
        }
        if laser is not None:
            components["laser"] = laser
        inputs = {
            "slice": "deposit_vis",
            "version": 3,
            "components": components,
        }
        if workflow.layout is not None:
            inputs["layout"] = f"{workflow.name}/1"
        node = nodes.node_dir(folder, "deposit_vis", nodes.node_of(inputs))
        _draw_node(node, inputs, render)
        plots = nodes.publish_plots(node, folder / "deposit_vis")
        print(plots / "g4_geometry.png")
    return 0


def _draw_node(node, inputs, render):
    """Publish a verified PNG, rechecking the winner after waiting for the lock."""

    def complete(record):
        image = node / "plots" / "g4_geometry.png"
        return record and record["state"] == "done" and image.is_file() and image.stat().st_size > 0

    if complete(nodes.found(node, inputs)):
        return
    held = nodes.lock(node, wait=True)
    try:
        record = nodes.found(node, inputs)
        if complete(record):
            return
        noted = {"code": workflows._commit()}
        part = nodes.start(node, "deposit_vis", inputs, noted=noted, held=held)
        try:
            image = part / "plots" / "g4_geometry.png"
            image.parent.mkdir()
            render(str(image.with_suffix("")))
            if not image.is_file() or not image.stat().st_size:
                raise RuntimeError(f"the static layout produced no nonempty picture at {image}")
            # finish keeps an existing node. Retire a damaged one only after
            # its replacement has rendered successfully under the same lock.
            if record is not None:
                if held is None:
                    raise RuntimeError(f"cannot replace damaged node {node} without a lock")
                shutil.rmtree(node)
            nodes.finish(part)
        except BaseException:
            if part.exists():
                shutil.rmtree(part)
            raise
    finally:
        if held is not None:
            held.close()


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
    picture, drawn = _picture(kwargs)
    writer = write_replayed_deposits if "collimator" in files["source"] else write_simulated_deposits
    recorded = writer(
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
