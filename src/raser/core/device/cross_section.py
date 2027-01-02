"""One pitch of a strip device, cut across the strips.

`cross_section` of the device json says in um and cm^-3 what lies where: the
bulk, the implants and the layers on the front. The doping, the mesh of the
field, the front of the weighting field and the volumes of Geant4 all follow
from it, so none of them is written by hand.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any

import numpy as np

from ..model.material import LAYER_MATERIALS

# Mesh steps [um]: the finest one at an edge, the widest one, and the growth
# from one step to the next.
ACROSS_STEP_UM = (0.5, 2.0)
DEPTH_STEP_UM = (0.1, 6.0)
STEP_GROWTH = 1.35
# The least number of steps through a layer on the front.
STEPS_IN_A_LAYER = 6
# The mesh of the field keeps a slot this deep above and below the silicon,
# where devsim places the electrodes.
ELECTRODE_SLOT_UM = 2.0
# A node on the edge of an implant belongs to it.
ON_THE_EDGE_UM = 1e-5

IMPLANT_KEYS = ("name", "side", "type", "concentration_cm3", "width_um", "centre_um", "depth_um", "electrode")
LAYER_KEYS = ("name", "material", "thickness_um", "width_um", "centre_um", "electrode")
CROSS_SECTION_KEYS: dict[str, Any] = {
    "bulk": dict.fromkeys(("type", "concentration_cm3")),
    "implants": [dict.fromkeys(IMPLANT_KEYS)],
    "front_layers": [dict.fromkeys(LAYER_KEYS)],
}


@dataclass(frozen=True)
class FrontLayer:
    """A layer on the front, `bottom` to `top` um above the silicon. A layer
    with `spans`, its intervals [um] across the pitch, is made of `material`
    there and of `fill` beside them; without, it covers the face."""

    name: str
    material: str
    bottom: float
    top: float
    fill: str
    width: float | None
    centre: float
    spans: tuple[tuple[float, float], ...]
    electrode: str | None

    def material_at(self, across):
        """The material at each of the positions `across` [um] in the pitch."""
        inside = np.zeros(np.shape(across), dtype=bool)
        for low, high in self.spans:
            inside |= (low < across) & (across < high)
        return np.where(inside, self.material, self.fill)


def _number(entry, key, where, *, positive=True):
    value = entry.get(key)
    if type(value) not in (int, float) or not math.isfinite(value) or (positive and value <= 0):
        raise ValueError(f"{where}: {key} must be a finite{' positive' if positive else ''} number, not {value!r}")
    return float(value)


def _spans(entry, pitch, where):
    """The intervals [um] of one pitch, which begins half a pitch before the
    middle of the strip, that an entry with `width_um` covers; one over the
    end of the pitch goes on at its beginning."""
    if "width_um" not in entry:
        if "centre_um" in entry:
            raise ValueError(f"{where}: centre_um needs width_um")
        return ((0.0, pitch),)
    width = _number(entry, "width_um", where)
    if width >= pitch:
        raise ValueError(f"{where}: width_um = {width:g} must be below the pitch of {pitch:g} um; leave it out to cover the face")
    centre = _number(entry, "centre_um", where, positive=False) if "centre_um" in entry else 0.0
    low = (pitch / 2 + centre - width / 2) % pitch
    # A left edge at zero may round just below it before the modulo.
    if pitch - low <= 1e-9:
        low = 0.0
    high = low + width
    if high <= pitch + 1e-9:
        return ((low, min(high, pitch)),)
    return ((0.0, high - pitch), (low, pitch))


def _entries(section, key, keys, where):
    entries = section.get(key, [])
    if not isinstance(entries, list) or any(not isinstance(entry, dict) for entry in entries):
        raise ValueError(f"{where}.{key} must be a list of objects")
    names = [entry.get("name") for entry in entries]
    if any(not isinstance(name, str) or not name.strip() for name in names) or len(set(names)) != len(names):
        raise ValueError(f"{where}.{key}: every entry needs a name of its own")
    for entry in entries:
        if "electrode" in entry and (not isinstance(entry["electrode"], str) or not entry["electrode"].strip()):
            raise ValueError(f"{where}.{key} {entry['name']!r}: electrode needs a nonempty name")
    return [(f"{where}.{key} {entry['name']!r}", entry) for entry in entries]


def _depth(device) -> float:
    """The depth [um] the field is solved over."""
    central = ((device.get("layout") or {}).get("sections") or {}).get("central") or {}
    return float(central.get("depth_um", device["l_z"]))


def front_layers(device) -> tuple[FrontLayer, ...]:
    """The layers on the front of `device`, from the silicon outwards. Beside
    a patterned layer lies the material of the next layer that covers the
    face, or air."""
    section = device.get("cross_section") or {}
    pitch, where = float(device["p_x"]), f"{device.get('det_name')}: cross_section"
    entries = _entries(section, "front_layers", LAYER_KEYS, where)
    layers: list[FrontLayer] = []
    height = 0.0
    for index, (label, entry) in enumerate(entries):
        material = entry.get("material")
        if material not in LAYER_MATERIALS:
            raise ValueError(f"{label}: material {material!r} is not one of {', '.join(LAYER_MATERIALS)}")
        electrode = entry.get("electrode")
        if (LAYER_MATERIALS[material].permittivity is None) != (electrode is not None):
            raise ValueError(f"{label}: a metal names the electrode it belongs to, and nothing else does")
        if electrode is not None and "width_um" not in entry:
            raise ValueError(f"{label}: a metal without width_um joins every strip")
        fill = next((e["material"] for _, e in entries[index + 1:] if "width_um" not in e), "air")
        thickness = _number(entry, "thickness_um", label)
        layers.append(FrontLayer(
            entry["name"], material, height, height + thickness, fill,
            entry.get("width_um"), entry.get("centre_um", 0.0), _spans(entry, pitch, label), electrode,
        ))
        height += thickness
    return tuple(layers)


def coupled_electrodes(device) -> set[str]:
    """The electrodes read out from metal that lies on a dielectric: none of
    their metals touches the silicon."""
    metals = [(layer.electrode, layer.bottom) for layer in front_layers(device) if layer.electrode is not None]
    return {electrode for electrode, _ in metals} - {electrode for electrode, bottom in metals if bottom == 0}


def _implants(device):
    """(entry, type, low depth, high depth, spans) of every implant [um]."""
    section = device["cross_section"]
    pitch, depth, where = float(device["p_x"]), _depth(device), f"{device.get('det_name')}: cross_section"
    found = []
    for label, entry in _entries(section, "implants", IMPLANT_KEYS, where):
        side = entry.get("side", "front")
        if side not in ("front", "back") or entry.get("type") not in ("n", "p"):
            raise ValueError(f"{label}: side is front or back, type is n or p")
        _number(entry, "concentration_cm3", label)
        reach = _number(entry, "depth_um", label)
        if reach >= depth:
            raise ValueError(f"{label}: depth_um = {reach:g} must be below the {depth:g} um of the silicon")
        low, high = (0.0, reach) if side == "front" else (depth - reach, depth)
        found.append((entry, side, low, high, _spans(entry, pitch, label)))
    return found


def _doping(device):
    """Donors and Acceptors as devsim reads them: x is the depth and y the
    position across, in cm."""
    bulk = device["cross_section"].get("bulk") or {}
    where = f"{device.get('det_name')}: cross_section.bulk"
    if bulk.get("type") not in ("n", "p"):
        raise ValueError(f"{where}: type is n or p")
    terms: dict[str, list[str]] = {"n": [], "p": []}
    terms[bulk["type"]].append(f"{_number(bulk, 'concentration_cm3', where):.10g}")
    pitch = float(device["p_x"])
    for entry, side, low, high, spans in _implants(device):
        slab = (f"step({high + ON_THE_EDGE_UM:.10g}e-4-x)" if side == "front"
                else f"step(x-{low - ON_THE_EDGE_UM:.10g}e-4)")
        across = "+".join(
            "*".join(
                ([f"step(y-{a - ON_THE_EDGE_UM:.10g}e-4)"] if a > 0 else [])
                + ([f"step({b + ON_THE_EDGE_UM:.10g}e-4-y)"] if b < pitch else [])
            ) or "1"
            for a, b in spans
        )
        terms[entry["type"]].append(f"{entry['concentration_cm3']:.10g}*{slab}*({across})")
    return {"Acceptors": "+".join(terms["p"]) or "0", "Donors": "+".join(terms["n"]) or "0"}


def graded(marks, finest, widest):
    """Positions through every one of `marks`, `finest` apart at each of them
    and growing by STEP_GROWTH up to `widest` between them."""
    marks = sorted(set(marks))
    positions = [marks[0]]
    for low, high in zip(marks, marks[1:]):
        half = (high - low) / 2
        steps: list[float] = []
        while sum(steps) < half:
            steps.append(min(finest * STEP_GROWTH ** len(steps), widest))
        offsets = np.cumsum(steps) * half / sum(steps)
        positions += [low + o for o in offsets[:-1]] + [(low + high) / 2]
        positions += [high - o for o in offsets[-2::-1]] + [high]
    return positions


def _across(device):
    """The positions [um] of the mesh lines across one pitch, and whether
    they and what they bound are the same on both sides of the strip."""
    pitch = float(device["p_x"])
    edges = {0.0, pitch / 2, pitch}
    for *_, spans in _implants(device):
        edges |= {edge for span in spans for edge in span}
    for layer in front_layers(device):
        edges |= {edge for span in layer.spans for edge in span}
    marks = sorted(edges)
    marks = [mark for i, mark in enumerate(marks) if i == 0 or mark - marks[i - 1] > 1e-6]
    if not np.allclose(np.add(marks, marks[::-1]), pitch, rtol=0, atol=1e-6):
        return graded(marks, *ACROSS_STEP_UM), False
    left = graded([mark for mark in marks if mark <= pitch / 2 + 1e-6], *ACROSS_STEP_UM)
    left[-1] = pitch / 2
    return left + [pitch - position for position in left[-2::-1]], True


def front_heights(device) -> list[float]:
    """The heights [um] above the silicon of the nodes of the weighting field:
    through the layers, then air as deep as the silicon or four pitches."""
    layers = front_layers(device)
    if not layers:
        return []
    heights = [0.0]
    for layer in layers:
        heights += np.linspace(layer.bottom, layer.top, STEPS_IN_A_LAYER + 1)[1:].tolist()
    air = max(_depth(device), 4 * float(device["p_x"]))
    first = heights[-1] - heights[-2]
    upwards = graded([0.0, 2 * air], first, DEPTH_STEP_UM[1] * 2)
    return heights + [heights[-1] + step for step in upwards if 0 < step <= air]


def _mesh(device):
    name, depth, pitch = device["det_name"], _depth(device), float(device["p_x"])
    lines = []

    def add(direction, positions):
        steps = [b - a for a, b in zip(positions, positions[1:])]
        # a spacing a little wider than the step: devsim adds no node between
        for position, before, after in zip(positions, [steps[0], *steps], [*steps, steps[-1]]):
            lines.append({"dir": direction, "pos": position * 1e-4,
                          "ns": before * 1.01e-4, "ps": after * 1.01e-4})

    implants = _implants(device)
    marks = {0.0, depth} | {edge for _, _, low, high, _ in implants for edge in (low, high)}
    slot = ELECTRODE_SLOT_UM
    add("x", [-slot, *graded(marks, *DEPTH_STEP_UM), depth + slot])
    across, symmetric = _across(device)
    add("y", across)
    contacts = []
    for entry, side, _, _, spans in implants:
        if "electrode" not in entry:
            continue
        if len(spans) != 1:
            raise ValueError(f"{name}: cross_section.implants {entry['name']!r}: an electrode lies within one pitch")
        at = 0.0 if side == "front" else depth * 1e-4
        window = {} if spans[0] == (0.0, pitch) else {"yl": spans[0][0] * 1e-4, "yh": spans[0][1] * 1e-4}
        contacts.append({"name": entry["electrode"], "material": "metal", "region": name,
                         "xl": at, "xh": at, **window, "bloat": 1e-10})
    if len({contact["name"] for contact in contacts}) != len(contacts):
        raise ValueError(f"{name}: cross_section: two implants name one electrode")
    named = {layer.electrode for layer in front_layers(device) if layer.electrode is not None}
    if stray := named - {contact["name"] for contact in contacts if contact["xl"] == 0}:
        raise ValueError(f"{name}: cross_section: no implant is of the electrode {', '.join(sorted(stray))} of a front layer")
    return {
        **({"symmetric_triangles": True} if symmetric else {}),
        "mesh_line": lines,
        "region": [
            {"material": "Silicon", "region": name},
            {"material": "air", "region": "air1", "xl": -slot * 1e-4, "xh": 0},
            {"material": "air", "region": "air2", "xl": depth * 1e-4, "xh": (depth + slot) * 1e-4},
        ],
        "contact": contacts,
    }


def complete(device: dict) -> dict:
    """`device` with the doping and the mesh its cross_section gives. One that
    also writes them by hand must agree with it: a recorded device does."""
    if "cross_section" not in device:
        return device
    where = f"{device.get('det_name')}: cross_section"
    if not isinstance(device["cross_section"], dict) or not device["cross_section"].get("implants"):
        raise ValueError(f"{where} must be an object with a nonempty implants list")
    if device.get("electrodes") != "strip" or device.get("material") != "Si":
        raise ValueError(f"{where} describes a silicon strip device")
    if (device.get("metal_layers") or {}).get("front"):
        raise ValueError(f"{where}.front_layers and metal_layers.front both describe the front")
    doping, mesh = _doping(device), _mesh(device)
    contacts = device.get("read_out_contact", [])
    coupled = coupled_electrodes(device)
    if coupled and "resistive_layer" in device:
        raise ValueError(f"{where}: a coupled strip row cannot have a resistive_layer")
    if coupled and (
        len(contacts) != 1 or coupled != {contacts[0]["name"]}
        or device.get("read_ele_num", 0) < 2
    ):
        raise ValueError(
            f"{where}: metal on a dielectric reads out the one electrode a row of strips repeats, not {', '.join(sorted(coupled))}"
        )
    for name, given, made in (("doping", device.get("doping"), doping),
                              ("mesh.2D_mesh", (device.get("mesh") or {}).get("2D_mesh"), mesh)):
        if given and given != made:
            raise ValueError(f"{where} gives {name}: leave {name} out of the device json")
    return {**device, "doping": doping, "mesh": {**(device.get("mesh") or {}), "2D_mesh": mesh}}
