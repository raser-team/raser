"""Field asset file naming helpers."""

from __future__ import annotations

import math
import os
import re
from contextlib import contextmanager
from pathlib import Path


def voltage_label(voltage):
    value = float(voltage)
    if math.isfinite(value) and value.is_integer():
        return str(int(value))
    return format(value, ".12g")


def bias_file_name(voltage, suffix):
    """<V>V<suffix> of a file saved at the bias `voltage` [V], in float
    format; a bias of zero, -0.0 included, is always 0.0V. The state
    (.devsim, .dd), the single-point capacitance (.cv.json) and the
    undepleted bulk (.undepleted.json) of a bias are named only here, by
    their writers and their readers alike."""
    value = float(voltage)
    return f"{value if value else 0.0}V{suffix}"


def field_pickle_name(prefix, voltage):
    return f"{prefix}_{voltage_label(voltage)}V.pkl"


def field_pickle_path(directory, prefix, voltage):
    return Path(directory) / field_pickle_name(prefix, voltage)


@contextmanager
def written_whole(path, mode="w"):
    """Open `path` to be written, as <name>.part beside it: the file takes
    its name when the block ends. A block that raises leaves no <name>.part,
    and what `path` held before, a file or none, stays as it was."""
    path = Path(path)
    part = path.with_name(path.name + ".part")
    try:
        with open(part, mode, encoding=None if "b" in mode else "utf-8") as stream:
            yield stream
        os.replace(part, path)
    except BaseException:
        part.unlink(missing_ok=True)
        raise


def weighting_contacts(device_dict):
    """The mesh contacts the weighting potential is solved for, each of which
    stores Capacitance_<V>V.json beside it.

    A device with a resistive layer has one: the contact of the layer, a plane
    electrode to the carriers. Any other device has its readout contacts. Of
    the layer only the key contact is read: its sheet resistance is not what
    a field is solved from.
    """
    layer = device_dict.get("resistive_layer")
    if layer is None:
        return [contact["name"] for contact in device_dict["read_out_contact"]]
    contact = layer.get("contact")
    if not contact:
        raise ValueError(
            f"The device {device_dict.get('det_name')} has a resistive layer but not the key "
            "resistive_layer.contact, the name of the mesh contact the layer lies on"
        )
    return [contact]


def resolve_field_pickle(directory, prefix, voltage):
    path = Path(directory)
    exact_path = field_pickle_path(path, prefix, voltage)
    if exact_path.exists():
        return exact_path

    try:
        target_voltage = float(voltage)
    except (TypeError, ValueError):
        return exact_path

    pattern = re.compile(rf"^{re.escape(prefix)}_(-?\d+(?:\.\d+)?)V\.pkl$")
    for candidate in path.iterdir():
        match = pattern.match(candidate.name)
        if match and math.isclose(
            float(match.group(1)),
            target_voltage,
            rel_tol=0.0,
            abs_tol=1e-9,
        ):
            return candidate
    return exact_path
