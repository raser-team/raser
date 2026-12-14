"""The files a finished job left behind."""

import json

from raser.core.deposit.deposits import read_deposits
from raser.core.device.build_device import Detector
from raser.lifecycle.nodes import node_dir


def positions(jobs):
    """The positions of the jobs: the part after the dot of their slices
    current.p, sorted; [] for jobs whose chain has one position.

    jobs : (experiment folder, slice -> node) pairs, as lifecycle hands them out.
    """
    return sorted(
        {
            name.split(".", 1)[1]
            for _, nodes in jobs
            for name in nodes
            if name.startswith("current.")
        }
    )


def slice_name(name, position):
    """The slice `name` of `position` ("current.a"), or `name` itself for a
    chain with one position."""
    return name if position is None else f"{name}.{position}"


def slice_file(experiment, nodes, name):
    """Path of the file of the slice `name` ("deposit", "current",
    "readout") of a job: in the node of the slice.

    experiment, nodes : a job as lifecycle hands it out, the experiment
        folder and the node of each of its slices.
    """
    # a slice after one that ended the job has no node: its file is not there
    return node_dir(experiment, name.split(".")[0], nodes.get(name, "none")) / f"{name}.h5"


def job_file(experiment, nodes, name):
    """Path of the file `name` ("current", "readout") of a job, or None for
    a job that recorded no event: it has a deposits file without events and
    nothing after it."""
    path = slice_file(experiment, nodes, name)
    if path.exists():
        return path
    recorded = len(read_deposits(str(slice_file(experiment, nodes, "deposit"))).events)
    if recorded:
        raise FileNotFoundError(
            f"{path}: the job recorded {recorded} events but left no {name} file"
        )
    return None


def device_of(experiment, nodes, position):
    """The Detector the job of `position` was read out with, from the device
    files its deposit node recorded.

    The `current` node of the position names the field it reads and with it
    the device-table slot: "field.<slot>" is that slot's device file, even
    when only one device remains in the deposit record; the unsuffixed
    "field" of a chain of one device is the deposit node's single device
    file, whether it sits under "device" or under the one reference slot of
    a setup. A deposit node that names no device, or several, for an
    unsuffixed field is an error, so is a suffix that is not one of the
    device files. Raises FileNotFoundError for a job that kept no deposit
    node, as a table built outside the chain."""
    record = slice_file(experiment, nodes, "deposit").parent / "node.json"
    if not record.is_file():
        raise FileNotFoundError(f"{record}: missing deposit node.json")
    body = json.loads(record.read_text(encoding="utf-8"))
    inputs = body.get("inputs") if isinstance(body, dict) else None
    components = inputs.get("components") if isinstance(inputs, dict) else None
    if not isinstance(components, dict):
        raise ValueError(f"{record}: missing inputs.components")
    devices = _device_files(components)
    slot = field_slot(experiment, nodes, position)
    if slot is None:
        if len(devices) != 1:
            raise ValueError(
                f"{record}: the field of {_where(position)} names no device slot, "
                f"and the deposit node has {len(devices)} device files {sorted(devices)}"
            )
        definition = next(iter(devices.values()))
    elif slot not in devices:
        raise ValueError(
            f"{record}: {_where(position)} is read out at the slot {slot!r}, "
            f"which is not one of the device files {sorted(devices)}"
        )
    else:
        definition = devices[slot]
    if not isinstance(definition, dict) or "det_name" not in definition:
        raise ValueError(f"{record}: the device of {_where(position)} has no det_name: {definition!r}")
    return Detector(str(record), definition)


def _device_files(components):
    """The device files of a deposit node's components, by slot: a setup of
    several devices records {"device": {...}} under each slot name, the one
    tested device of a chain is the device file itself under "device"."""
    devices = {}
    for name, block in components.items():
        if not isinstance(block, dict):
            continue
        if isinstance(block.get("device"), dict):
            devices[name] = block["device"]
        elif name == "device" and "det_name" in block:
            devices[name] = block
    return devices


def field_slot(experiment, nodes, position):
    """The device-table slot the field of `position` reads, from the upstream
    of its current node; None for a chain of one device, whose field is
    "field" without a slot suffix."""
    record = slice_file(experiment, nodes, slice_name("current", position)).parent / "node.json"
    if not record.is_file():
        raise ValueError(
            f"{record}: {_where(position)} kept no current node, so the slot of its field is not recorded"
        )
    upstream = json.loads(record.read_text(encoding="utf-8"))["inputs"]["upstream"]
    fields = [name for name in upstream if name == "field" or name.startswith("field.")]
    if len(fields) != 1:
        raise ValueError(f"{record}: {_where(position)} reads {sorted(fields)} for its field, not one")
    field = fields[0]
    return None if field == "field" else field.split(".", 1)[1]


def _where(position):
    """The point the messages name: the position, or the chain of one."""
    return "the point" if position is None else f"the point {position!r}"
