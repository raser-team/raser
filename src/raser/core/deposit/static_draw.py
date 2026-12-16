"""Static layout diagram of a deposit experiment, drawn from its configuration.

This module starts no simulation and imports no Geant4. It draws the
longitudinal side view (y-z) and the transverse view (x-y) of the slots,
objects, collimator, and source position and emission direction, with axes in
millimetres.
"""

from __future__ import annotations

import math
import textwrap
from collections.abc import Mapping

import matplotlib.patches as mpatches
import matplotlib.pyplot as plt
import numpy as np
from matplotlib.lines import Line2D

from .along_beam import SLOT_COLOUR
from .along_beam import Layout
from .along_beam import PlacedObject
from .along_beam import PlacedSlot
from .simulate_deposits import layout_of
from .source_pose import source_points

MM = 1e-3  # um -> mm

SLOT_PALETTE = (
    "#0072b2",
    "#009e73",
    "#d55e00",
    "#cc79a7",
    "#e69f00",
    "#56b4e9",
    "#7f3c8d",
    "#2ca02c",
)
SUPPORT_COLOR = "#b9c2ca"
ELLIPSOID_COLOR = "#86a8c8"
COLLIMATOR_COLOR = "#d8b384"
SOURCE_COLOR = "#c0392b"
DIRECTION_COLOR = "#d35400"

ELEMENT_SYMBOLS = (
    "H He Li Be B C N O F Ne Na Mg Al Si P S Cl Ar K Ca Sc Ti V Cr Mn Fe Co Ni "
    "Cu Zn Ga Ge As Se Br Kr Rb Sr Y Zr Nb Mo Tc Ru Rh Pd Ag Cd In Sn Sb Te I Xe "
    "Cs Ba La Ce Pr Nd Pm Sm Eu Gd Tb Dy Ho Er Tm Yb Lu Hf Ta W Re Os Ir Pt Au Hg "
    "Tl Pb Bi Po At Rn Fr Ra Ac Th Pa U Np Pu Am Cm Bk Cf Es Fm Md No Lr Rf Db Sg "
    "Bh Hs Mt Ds Rg Cn Nh Fl Mc Lv Ts Og"
).split()


def _nuclide_name(za) -> str:
    try:
        z, a = int(za[0]), int(za[1])
    except (TypeError, ValueError, IndexError):
        return str(za)
    if 1 <= z <= len(ELEMENT_SYMBOLS):
        return f"{ELEMENT_SYMBOLS[z - 1]}-{a}"
    return f"Z={z}, A={a}"


def _list_join(values) -> list:
    if isinstance(values, (list, tuple)):
        return list(values)
    return [values]


def _number(value) -> str:
    try:
        return f"{float(value):g}"
    except (TypeError, ValueError):
        return str(value)


def _custom_unit(source: Mapping, *keys: str) -> str | None:
    units = source.get("units")
    if isinstance(units, Mapping):
        for key in keys:
            raw = units.get(key)
            if isinstance(raw, str) and raw.strip():
                return raw.strip()
    for key in keys:
        raw = source.get(key)
        if isinstance(raw, str) and raw.strip():
            return raw.strip()
    return None


def _source_lines(source: Mapping | None, setup: Mapping | None = None) -> list[str]:
    if not source:
        return []
    lines: list[str] = []
    kind = source.get("kind")
    name = source.get("name")
    if kind == "beam":
        particles = source.get("particles")
        types = source.get("par_type")
        energies = source.get("par_energy")
        effective_types = set()
        effective_energies: list[float] = []
        sources = [source, *(_list_join(particles) if particles else [])]
        for one in sources:
            if not isinstance(one, Mapping):
                continue
            for item in _list_join(one.get("par_type", types)):
                if item is not None:
                    effective_types.add(str(item))
            for item in _list_join(one.get("par_energy", energies)):
                try:
                    effective_energies.append(float(item))
                except (TypeError, ValueError):
                    pass
        type_text = "/".join(sorted(effective_types)) or "particle"
        if effective_energies:
            low, high = min(effective_energies), max(effective_energies)
            if low == high:
                energy_text = f"{low:g} MeV"
            elif len(effective_energies) > 2:
                energy_text = (
                    f"{low:.3g}–{high:.3g} MeV ({len(effective_energies)} values)"
                )
            else:
                energy_text = f"{low:.3g}–{high:.3g} MeV"
        else:
            energy_text = "energy from component"
        head = f"beam: {type_text} {energy_text}"
        if isinstance(particles, (list, tuple)) and particles:
            head += f", {len(particles)} per event"
        lines.append(head)
        spread_x = source.get("par_randx")
        spread_y = source.get("par_randy")
        if spread_x or spread_y:
            parts = []
            if spread_x:
                parts.append(f"±{float(spread_x) * MM:g} mm in x")
            if spread_y:
                parts.append(f"±{float(spread_y) * MM:g} mm in y")
            lines.append("aim half-width: " + ", ".join(parts))
    elif kind == "decay_source":
        nuclides = source.get("nuclides")
        if nuclides:
            names = " + ".join(_nuclide_name(za) for za in nuclides)
            text = f"decay source: {names}"
        else:
            text = "decay source"
        if name:
            text += f" ({name})"
        lines.append(text)
        if source.get("par_cone") is not None:
            lines.append(f"emission cone: {_number(source['par_cone'])} deg half-angle")
        if source.get("par_radius"):
            lines.append(f"source disc radius: {float(source['par_radius']) * MM:g} mm")
        if source.get("activity"):
            lines.append(f"activity: {_number(source['activity'])} Bq per nuclide")
    elif kind == "toy_mip":
        lines.append(f"toy MIP source: {name or 'toy_mip'}")
        if source.get("direction_sigma_mrad") is not None:
            sigma = source["direction_sigma_mrad"]
            if isinstance(sigma, Mapping):
                lines.append(
                    "direction sigma: "
                    f"x={_number(sigma.get('x', 0))} mrad, y={_number(sigma.get('y', 0))} mrad"
                )
    else:
        describe = name or "custom source"
        energy_unit = _custom_unit(source, "energy_unit", "par_energy_unit", "energy")
        position_unit = _custom_unit(
            source, "position_unit", "par_in_unit", "position", "length"
        )
        unit_suffix = f" {energy_unit}" if energy_unit else ""
        bits = []
        if source.get("par_type"):
            types = [str(v) for v in _list_join(source["par_type"])]
            bits.append("/".join(dict.fromkeys(types)))
        custom_energies: list[float] = []
        if source.get("par_energy") is not None:
            for value in _list_join(source["par_energy"]):
                try:
                    custom_energies.append(float(value))
                except (TypeError, ValueError):
                    pass
            if custom_energies:
                low, high = min(custom_energies), max(custom_energies)
                if low == high:
                    bits.append(f"{low:g}{unit_suffix}")
                else:
                    bits.append(f"{low:.3g}–{high:.3g}{unit_suffix}")
        if source.get("NumofGun"):
            bits.append(f"{source['NumofGun']} particles per event")
        lines.append(f"source: {describe}" + (f" ({', '.join(bits)})" if bits else ""))
        pipe = source.get("pipe")
        if isinstance(pipe, Mapping):
            lines.append(
                f"beam pipe: {pipe.get('material', 'material')}, "
                f"R {_number(pipe.get('Rmin', 0))}–{_number(pipe.get('Rmax', 0))} mm, "
                f"length {_number(pipe.get('Pipe_Z', 0))} mm"
            )
            if source.get("pads_from_z_mm") is not None:
                lines.append(f"pads from z = {_number(source['pads_from_z_mm'])} mm")
        positions = source.get("par_in")
        directions = source.get("par_direct")
        if isinstance(positions, (list, tuple)) or isinstance(
            directions, (list, tuple)
        ):
            count = max(
                len(positions) if isinstance(positions, (list, tuple)) else 0,
                len(directions) if isinstance(directions, (list, tuple)) else 0,
            )
            pos_suffix = f" {position_unit}" if position_unit else ""
            if count > 0 and setup is None:
                lines.append("source trajectory omitted (no g4setup coordinate map)")
            limit = min(count, 6)
            for idx in range(limit):
                parts = []
                if idx < len(custom_energies):
                    parts.append(f"{_number(custom_energies[idx])}{unit_suffix}")
                if isinstance(positions, (list, tuple)) and idx < len(positions):
                    pos = positions[idx]
                    if isinstance(pos, (list, tuple)) and len(pos) == 3:
                        parts.append(
                            f"at ({_number(pos[0])}, {_number(pos[1])}, {_number(pos[2])}){pos_suffix}"
                        )
                if isinstance(directions, (list, tuple)) and idx < len(directions):
                    vec = directions[idx]
                    if isinstance(vec, (list, tuple)) and len(vec) == 3:
                        parts.append(
                            f"dir ({_number(vec[0])}, {_number(vec[1])}, {_number(vec[2])})"
                        )
                if parts:
                    lines.extend(
                        textwrap.wrap(
                            f"  particle {idx + 1}: " + ", ".join(parts),
                            width=44,
                            subsequent_indent="    ",
                        )
                    )
            if count > limit:
                lines.append(f"  ... ({count} particles total)")

    collimator = source.get("collimator")
    if isinstance(collimator, Mapping):
        length = _number(float(collimator.get("length", 0)) * MM)
        radius = _number(float(collimator.get("radius", 0)) * MM)
        outer = _number(float(collimator.get("outer_side", 0)) * MM)
        lines.append(
            f"collimator: {collimator.get('material', 'material')}, "
            f"length {length} mm, bore radius {radius} mm, outer side {outer} mm"
        )

    if setup is not None:
        block = setup.get("source", {})
        if isinstance(block, Mapping) and "at" in block and "towards" in block:
            at = [float(v) * MM for v in block["at"]]
            towards = [float(v) * MM for v in block["towards"]]
            lines.append(
                "source placement: at "
                f"({at[0]:g}, {at[1]:g}, {at[2]:g}) mm towards "
                f"({towards[0]:g}, {towards[1]:g}, {towards[2]:g}) mm"
            )
    return lines


def _laser_lines(laser: Mapping | None, name: str | None = None) -> list[str]:
    if not laser:
        return []
    label = name or laser.get("name") or "laser"
    lines = [f"laser: {label}"]
    bits = []
    if laser.get("wavelength") is not None:
        bits.append(f"{_number(laser['wavelength'])} nm")
    if laser.get("direction"):
        bits.append(f"{laser['direction']} entry")
    if laser.get("spacial_FWHM") is not None:
        bits.append(f"spot FWHM {_number(laser['spacial_FWHM'])} um")
    if laser.get("pulse_energy") is not None:
        bits.append(f"pulse energy {_number(laser['pulse_energy'])} J")
    if bits:
        lines.append(", ".join(bits))
    if all(key in laser for key in ("fx_rel", "fy_rel", "fz_rel")):
        lines.append(
            "focus (relative): "
            f"x={_number(laser['fx_rel'])}, y={_number(laser['fy_rel'])}, "
            f"z={_number(laser['fz_rel'])}"
        )
    return lines


def _laser_config(laser: Mapping | None, options: Mapping | None) -> dict:
    merged = dict(laser or {})
    if options:
        for key, value in options.items():
            if key.startswith("deposit.laser.") and value is not None:
                merged[key.split(".", 2)[2]] = value
    return merged


def _hull(points):
    unique = sorted({(round(float(x), 9), round(float(y), 9)) for x, y in points})
    if len(unique) <= 2:
        return unique

    def cross(origin, a, b):
        return (a[0] - origin[0]) * (b[1] - origin[1]) - (a[1] - origin[1]) * (
            b[0] - origin[0]
        )

    lower: list[tuple[float, float]] = []
    for point in unique:
        while len(lower) >= 2 and cross(lower[-2], lower[-1], point) <= 0:
            lower.pop()
        lower.append(point)
    upper: list[tuple[float, float]] = []
    for point in reversed(unique):
        while len(upper) >= 2 and cross(upper[-2], upper[-1], point) <= 0:
            upper.pop()
        upper.append(point)
    return lower[:-1] + upper[:-1]


def _polygon_patch(points, **style):
    return mpatches.Polygon(points, closed=True, **style)


def _slot_points(
    slot: PlacedSlot, active: bool = False
) -> list[tuple[float, float, float]]:
    if active:
        z0, z1 = 0.0, float(slot.l_z)
    else:
        front = sum(float(layer.size[2]) for layer in slot.front_layers)
        back = sum(float(layer.size[2]) for layer in slot.back_layers)
        z0, z1 = -front, float(slot.l_z) + back
    points = []
    for x in (0.0, float(slot.l_x)):
        for y in (0.0, float(slot.l_y)):
            for z in (z0, z1):
                wx, wy, wz = slot.to_world(x, y, z)
                points.append((float(wx) * MM, float(wy) * MM, float(wz) * MM))
    return points


def _project(points, view: str):
    if view == "side":
        return [(z, y) for _, y, z in points]
    return [(x, y) for x, y, _ in points]


def _clip_ray_to_box(
    origin_z: float,
    origin_y: float,
    dir_z: float,
    dir_y: float,
    t_min: float,
    z0: float,
    z1: float,
    y0: float,
    y1: float,
) -> tuple[tuple[float, float], tuple[float, float], float, float] | None:
    """Clip the 2D ray (z, y)(t) = (origin_z, origin_y) + t * (dir_z, dir_y) for
    t >= t_min to the axis-aligned box [z0, z1] x [y0, y1].

    Returns ((z_enter, y_enter), (z_exit, y_exit), t_enter, t_exit), or None when
    the ray misses the box.
    """
    t_enter = float(t_min)
    t_exit = math.inf
    for p, q in (
        (-dir_z, origin_z - z0),
        (dir_z, z1 - origin_z),
        (-dir_y, origin_y - y0),
        (dir_y, y1 - origin_y),
    ):
        if abs(p) <= 1e-15:
            if q < 0.0:
                return None
            continue
        ratio = q / p
        if p < 0.0:
            if ratio > t_enter:
                t_enter = ratio
        elif ratio < t_exit:
            t_exit = ratio
        if t_enter > t_exit:
            return None
    if not math.isfinite(t_exit):
        return None
    return (
        (origin_z + t_enter * dir_z, origin_y + t_enter * dir_y),
        (origin_z + t_exit * dir_z, origin_y + t_exit * dir_y),
        t_enter,
        t_exit,
    )


def _source_geometry(
    source: Mapping | None,
    setup: Mapping | None,
    devices: Mapping,
    layout: Layout,
    laser: Mapping | None = None,
):
    """Projected source marker, arrow and collimator geometry [mm]."""
    if laser is not None and not source:
        device = next(iter(devices.values()))
        lx, ly, lz = (
            float(device.l_x) * MM,
            float(device.l_y) * MM,
            float(device.l_z) * MM,
        )
        fx = (float(laser.get("fx_rel", 0.5)) - 0.5) * lx
        fy = (float(laser.get("fy_rel", 0.5)) - 0.5) * ly
        fz = float(laser.get("fz_rel", 0.0)) * lz
        laser_direction = str(laser.get("direction", "top"))
        if laser_direction == "bottom":
            start = (fx, fy, lz + 0.25 * lz)
            end = (fx, fy, lz)
            direction = (0.0, 0.0, -1.0)
        elif laser_direction == "edge":
            start = (-0.5 * lx - 0.25 * lx, fy, fz)
            end = (-0.5 * lx, fy, fz)
            direction = (1.0, 0.0, 0.0)
        else:
            start = (fx, fy, -0.25 * lz)
            end = (fx, fy, 0.0)
            direction = (0.0, 0.0, 1.0)
        return {
            "kind": "laser",
            "marker": (fx, fy, fz),
            "arrow_start": start,
            "arrow_end": end,
            "collimator": None,
            "direction": direction,
            "laser_direction": laser_direction,
        }

    if not source or setup is None:
        return None
    points = source_points(setup)
    at = tuple(v * MM for v in points[0]) if points else (0.0, 0.0, 0.0)
    if points:
        towards = tuple(v * MM for v in points[1])
        dx, dy, dz = (towards[i] - at[i] for i in range(3))
        norm = math.sqrt(dx * dx + dy * dy + dz * dz) or 1.0
        direction = (dx / norm, dy / norm, dz / norm)
    else:
        direction = (0.0, 0.0, 1.0)

    collimator = source.get("collimator") if isinstance(source, Mapping) else None
    marker = at
    arrow_start = at
    radius = 0.0
    outer = 0.0
    length = 0.0
    if isinstance(collimator, Mapping):
        length = float(collimator["length"]) * MM
        radius = float(collimator["radius"]) * MM
        outer = float(collimator["outer_side"]) * MM
        marker = tuple(at[i] - length * direction[i] for i in range(3))
        arrow_start = marker
        arrow_end = tuple(
            at[i] + 0.15 * max(length, 1.0) * direction[i] for i in range(3)
        )
    else:
        items: list[PlacedObject | PlacedSlot] = [*layout.slots, *layout.objects]
        if items:
            front = min(float(item.z) * MM for item in items)
            distance = (front - at[2]) / direction[2] if direction[2] > 1e-9 else 0.0
            span = max(float(item.z + item.thickness) * MM for item in items) - front
            arrow_len = (
                distance
                if 0 < distance < 0.35 * max(span, 1e-6)
                else max(0.12 * span, 1e-3)
            )
        else:
            arrow_len = 1.0
        arrow_start = at
        arrow_end = tuple(at[i] + arrow_len * direction[i] for i in range(3))
    return {
        "kind": "collimator" if isinstance(collimator, Mapping) else "source",
        "at": at,
        "direction": direction,
        "marker": marker,
        "arrow_start": arrow_start,
        "arrow_end": arrow_end,
        "collimator": collimator,
        "length": length,
        "radius": radius,
        "outer": outer,
    }


def _collimator_polygons(source_geom):
    if source_geom is None or not isinstance(source_geom.get("collimator"), Mapping):
        return None
    at = source_geom["at"]
    direction = np.asarray(source_geom["direction"], dtype=float)
    length = source_geom["length"]
    outer = source_geom["outer"]
    radius = source_geom["radius"]
    # transverse axes perpendicular to the beam direction
    helper = (
        np.array([1.0, 0.0, 0.0])
        if abs(direction[0]) < 0.9
        else np.array([0.0, 1.0, 0.0])
    )
    first = helper - direction * float(np.dot(helper, direction))
    first /= np.linalg.norm(first)
    second = np.cross(direction, first)
    exit_center = np.asarray(at, dtype=float)
    entrance = exit_center - length * direction
    half = outer / 2.0
    corners = []
    for u in (-half, half):
        for v in (-half, half):
            corners.append(entrance + u * first + v * second)
            corners.append(exit_center + u * first + v * second)
    side_points = _hull([(float(p[2]), float(p[1])) for p in corners])
    top_points = _hull([(float(p[0]), float(p[1])) for p in corners])
    bore_vector = second if abs(float(second[1])) >= abs(float(first[1])) else first
    bore_side = []
    for u in (-radius, radius):
        start = entrance + u * bore_vector
        end = exit_center + u * bore_vector
        bore_side.append(
            (float(start[2]), float(start[1]), float(end[2]), float(end[1]))
        )
    return {
        "side": side_points,
        "top": top_points,
        "bore_side": bore_side,
        "bore_center": (float(exit_center[0]), float(exit_center[1])),
        "radius": radius,
        "entrance": tuple(float(v) for v in entrance),
        "exit": tuple(float(v) for v in exit_center),
    }


def _visible_labels(requests, z_range, panel_width_pt=610.0, fontsize=7.5):
    """Assign vertical lanes to side-view labels so neighbouring texts do not collide."""
    placed: list[tuple[float, float, str, int]] = []
    lane_end: list[float] = []  # right edge fraction of the label in axis z units
    for z_center, anchor_y, text in sorted(requests, key=lambda item: item[0]):
        width_fraction = len(text) * fontsize * 0.60 / panel_width_pt
        left = (
            (z_center - z_range[0]) / (z_range[1] - z_range[0])
            if z_range[1] > z_range[0]
            else 0.0
        )
        lane = 0
        while lane < len(lane_end) and left < lane_end[lane] + 0.008:
            lane += 1
        if lane == len(lane_end):
            lane_end.append(0.0)
        lane_end[lane] = left + width_fraction
        placed.append((z_center, anchor_y, text, lane))
    return placed


def _group_slot_footprints(layout: Layout, devices: Mapping, slot_style):
    groups: list[dict] = []
    for slot in layout.slots:
        device = devices.get(slot.name)
        device_name = getattr(device, "det_name", slot.name)
        top_points = _hull(_project(_slot_points(slot), "top"))
        key = (
            device_name,
            round(min(p[0] for p in top_points), 3),
            round(max(p[0] for p in top_points), 3),
            round(min(p[1] for p in top_points), 3),
            round(max(p[1] for p in top_points), 3),
        )
        found = None
        for group in groups:
            if group["key"] == key:
                found = group
                break
        if found is None:
            found = {
                "key": key,
                "points": top_points,
                "names": [],
                "device": device_name,
                "style": slot_style[device_name],
            }
            groups.append(found)
        found["names"].append(slot.name)
    for group in groups:
        names = group["names"]
        if len(names) > 1:
            group["label"] = f"{', '.join(names)}: {group['device']}"
        else:
            group["label"] = f"{names[0]}: {group['device']}"
        xs = [p[0] for p in group["points"]]
        ys = [p[1] for p in group["points"]]
        group["center"] = ((min(xs) + max(xs)) / 2.0, (min(ys) + max(ys)) / 2.0)
        group["top_y"] = max(ys)
    return groups


def draw_layout(
    devices: Mapping,
    source: Mapping | None,
    setup: Mapping | None,
    output: str,
    *,
    laser: Mapping | None = None,
    laser_name: str | None = None,
    laser_options: Mapping | None = None,
):
    """Draw the static layout of one experiment into ``<output>.png``.

    devices : slot name -> Detector, as the experiment places them.
    source : the resolved source snapshot, or None for a custom/laser deposit.
    setup : the g4setup snapshot, or None for a custom/laser deposit.
    output : path without the ``.png`` extension.
    laser : the laser component snapshot for a laser deposit.
    """
    laser = _laser_config(laser, laser_options) if laser else None
    layout: Layout
    if setup is not None:
        layout = layout_of(devices, dict(setup))
    else:
        if len(devices) != 1:
            raise ValueError("a static layout without a g4setup needs one device")
        name, device = next(iter(devices.items()))
        slot = PlacedSlot(
            name,
            0.0,
            (0.0, 0.0),
            "upstream",
            0,
            SLOT_COLOUR,
            float(device.l_x),
            float(device.l_y),
            float(device.l_z),
        )
        layout = Layout((), (slot,), float(device.l_z))

    objects_table = (setup or {}).get("objects") or {}

    # unique device styles
    device_order: list[str] = []
    device_info: dict[str, dict] = {}
    slot_style: dict[str, dict] = {}
    for slot in layout.slots:
        device = devices.get(slot.name)
        device_name = getattr(device, "det_name", slot.name)
        if device_name not in device_info:
            color = SLOT_PALETTE[len(device_order) % len(SLOT_PALETTE)]
            device_order.append(device_name)
            device_info[device_name] = {
                "color": color,
                "l_x": float(getattr(device, "l_x", slot.l_x)),
                "l_y": float(getattr(device, "l_y", slot.l_y)),
                "l_z": float(getattr(device, "l_z", slot.l_z)),
            }
        slot_style[device_name] = {
            "color": device_info[device_name]["color"],
            "device": device_name,
        }

    source_geom = _source_geometry(source, setup, devices, layout, laser=laser)
    collimator_geom = _collimator_polygons(source_geom)

    # projected geometry records
    object_records = []
    for obj in layout.objects:
        body = objects_table.get(obj.name, {}) or {}
        shape = body.get("shape", "box")
        raw_color = body.get("colour")
        object_color: tuple[float, float, float] | str
        if isinstance(raw_color, (list, tuple)) and len(raw_color) == 3:
            object_color = (
                float(raw_color[0]),
                float(raw_color[1]),
                float(raw_color[2]),
            )
        else:
            object_color = ELLIPSOID_COLOR if shape == "ellipsoids" else SUPPORT_COLOR
        center = (float(obj.offset[0]) * MM, float(obj.offset[1]) * MM)
        z_mm = float(obj.z) * MM
        thickness_mm = float(obj.thickness) * MM
        side_x = float(obj.side[0]) * MM
        side_y = float(obj.side[1]) * MM
        record = {
            "name": obj.name,
            "shape": shape,
            "body": body,
            "color": object_color,
            "center": center,
            "z": z_mm,
            "z_end": z_mm + thickness_mm,
            "thickness": thickness_mm,
            "side_x": side_x,
            "side_y": side_y,
        }
        if shape == "ellipsoids":
            shells = body.get("shells") or []
            outer = (
                shells[0]["semi_axes"]
                if shells
                else (side_x / 2.0 / MM, side_y / 2.0 / MM, thickness_mm / 2.0 / MM)
            )
            record["shells_mm"] = [
                (
                    float(shell["semi_axes"][0]) * MM,
                    float(shell["semi_axes"][1]) * MM,
                    float(shell["semi_axes"][2]) * MM,
                )
                for shell in shells
            ]
            if not record["shells_mm"]:
                record["shells_mm"] = [(outer[0] * MM, outer[1] * MM, outer[2] * MM)]
            record["side"] = None
            record["top"] = None
        elif shape == "tube":
            outer_r = float(body.get("outer_radius", side_y / 2.0 / MM)) * MM
            inner_r = float(body.get("inner_radius", 0.0)) * MM
            record["outer_r"] = outer_r
            record["inner_r"] = inner_r
            record["side"] = [
                (z_mm, center[1] - outer_r),
                (record["z_end"], center[1] - outer_r),
                (record["z_end"], center[1] + outer_r),
                (z_mm, center[1] + outer_r),
            ]
            record["top"] = None
        else:
            x0, x1 = center[0] - side_x / 2.0, center[0] + side_x / 2.0
            y0, y1 = center[1] - side_y / 2.0, center[1] + side_y / 2.0
            record["side"] = [
                (z_mm, y0),
                (record["z_end"], y0),
                (record["z_end"], y1),
                (z_mm, y1),
            ]
            record["top"] = [(x0, y0), (x1, y0), (x1, y1), (x0, y1)]
            record["hole"] = float(body.get("hole", 0.0)) * MM
        object_records.append(record)

    slot_records = []
    for slot in layout.slots:
        device = devices.get(slot.name)
        device_name = getattr(device, "det_name", slot.name)
        envelope = _slot_points(slot)
        active = _slot_points(slot, active=True)
        side_envelope = _hull(_project(envelope, "side"))
        side_active = _hull(_project(active, "side"))
        top_points = _hull(_project(envelope, "top"))
        ys = [p[1] for p in side_envelope]
        zs = [p[0] for p in side_envelope]
        slot_records.append(
            {
                "name": slot.name,
                "device": device_name,
                "style": slot_style[device_name],
                "side_envelope": side_envelope,
                "side_active": side_active,
                "top": top_points,
                "z_center": (min(zs) + max(zs)) / 2.0,
                "top_y": max(ys),
                "bottom_y": min(ys),
                "z": float(slot.z) * MM,
                "thickness": float(slot.thickness) * MM,
                "rotation_x": float(slot.rotation_x),
                "rotation_y": float(slot.rotation_y),
                "rotation_z": int(slot.rotation_z),
                "facing": slot.facing,
            }
        )

    # side-view limits and whether the source gap needs a broken/cropped view
    intervals = []
    for record in object_records:
        intervals.append((record["z"], record["z_end"]))
    for record in slot_records:
        intervals.append(
            (
                min(p[0] for p in record["side_envelope"]),
                max(p[0] for p in record["side_envelope"]),
            )
        )
    if intervals:
        item_z0 = min(lo for lo, _ in intervals)
        item_z1 = max(hi for _, hi in intervals)
    else:
        item_z0 = item_z1 = 0.0
    item_span = max(item_z1 - item_z0, 1e-6)

    source_upstream = False
    if source_geom is not None:
        if collimator_geom is not None:
            ent = collimator_geom["entrance"]
            source_upstream = ent[2] < item_z0
            gap = item_z0 - ent[2] if source_upstream else 0.0
        else:
            at = source_geom["marker"]
            source_upstream = at[2] < item_z0
            gap = item_z0 - at[2] if source_upstream else 0.0
    else:
        gap = 0.0

    cropped = bool(
        source_geom is not None and source_upstream and gap > 2.5 * item_span
    )
    side_polygons = []
    for record in object_records:
        if record["shape"] == "ellipsoids":
            zc = (record["z"] + record["z_end"]) / 2.0
            side_polygons.append(
                (zc - record["thickness"] / 2.0, zc + record["thickness"] / 2.0)
            )
        else:
            side_polygons.append((record["z"], record["z_end"]))
    for record in slot_records:
        side_polygons.append(
            (
                min(p[0] for p in record["side_envelope"]),
                max(p[0] for p in record["side_envelope"]),
            )
        )
    if collimator_geom is not None and not cropped:
        side_polygons.append(
            (
                min(p[0] for p in collimator_geom["side"]),
                max(p[0] for p in collimator_geom["side"]),
            )
        )
    if source_geom is not None and not cropped:
        for key in ("marker", "arrow_start", "arrow_end"):
            side_polygons.append((source_geom[key][2], source_geom[key][2]))
    if not side_polygons:
        side_polygons.append((0.0, 1.0))
    side_z0 = min(lo for lo, _ in side_polygons)
    side_z1 = max(hi for _, hi in side_polygons)
    side_span = max(side_z1 - side_z0, 1e-3)
    if cropped:
        side_z0 = item_z0 - 0.12 * item_span
        side_z1 = item_z1 + 0.12 * item_span
        side_span = side_z1 - side_z0
    else:
        side_z0 -= 0.08 * side_span
        side_z1 += 0.08 * side_span
        side_span = side_z1 - side_z0

    # transverse bounds
    top_xs = []
    top_ys = []
    for record in object_records:
        if record["shape"] == "ellipsoids":
            a, b, _ = record["shells_mm"][0]
            top_xs += [record["center"][0] - a, record["center"][0] + a]
            top_ys += [record["center"][1] - b, record["center"][1] + b]
        elif record["shape"] == "tube":
            top_xs += [
                record["center"][0] - record["outer_r"],
                record["center"][0] + record["outer_r"],
            ]
            top_ys += [
                record["center"][1] - record["outer_r"],
                record["center"][1] + record["outer_r"],
            ]
        else:
            xs = [p[0] for p in record["top"]]
            ys = [p[1] for p in record["top"]]
            top_xs += [min(xs), max(xs)]
            top_ys += [min(ys), max(ys)]
    for record in slot_records:
        xs = [p[0] for p in record["top"]]
        ys = [p[1] for p in record["top"]]
        top_xs += [min(xs), max(xs)]
        top_ys += [min(ys), max(ys)]
    if collimator_geom is not None and not cropped:
        xs = [p[0] for p in collimator_geom["top"]]
        ys = [p[1] for p in collimator_geom["top"]]
        top_xs += [min(xs), max(xs)]
        top_ys += [min(ys), max(ys)]
    if source_geom is not None and not cropped:
        top_xs.append(source_geom["marker"][0])
        top_ys.append(source_geom["marker"][1])
    if not top_xs:
        top_xs = [-1.0, 1.0]
        top_ys = [-1.0, 1.0]
    tx0, tx1 = min(top_xs), max(top_xs)
    ty0, ty1 = min(top_ys), max(top_ys)
    tx_span = max(tx1 - tx0, 1e-3)
    ty_span = max(ty1 - ty0, 1e-3)
    top_x0, top_x1 = tx0 - 0.10 * tx_span, tx1 + 0.10 * tx_span
    top_y0, top_y1 = ty0 - 0.14 * ty_span, ty1 + 0.18 * ty_span

    # side bounds y
    side_ys = []
    for record in object_records:
        if record["shape"] == "ellipsoids":
            b = record["shells_mm"][0][1]
            side_ys += [record["center"][1] - b, record["center"][1] + b]
        elif record["shape"] == "tube":
            side_ys += [
                record["center"][1] - record["outer_r"],
                record["center"][1] + record["outer_r"],
            ]
        else:
            ys = [p[1] for p in record["side"]]
            side_ys += [min(ys), max(ys)]
    for record in slot_records:
        ys = [p[1] for p in record["side_envelope"]]
        side_ys += [min(ys), max(ys)]
    if collimator_geom is not None and not cropped:
        ys = [p[1] for p in collimator_geom["side"]]
        side_ys += [min(ys), max(ys)]
    if source_geom is not None and not cropped:
        side_ys.append(source_geom["marker"][1])
    if not side_ys:
        side_ys = [-1.0, 1.0]
    sy0, sy1 = min(side_ys), max(side_ys)
    sy_span = max(sy1 - sy0, 1e-3)
    side_y0 = sy0 - 0.16 * sy_span
    side_y1 = sy1 + 0.38 * sy_span

    clipped_side = None
    if cropped and source_geom is not None:
        at_mm = source_geom["at"]
        dir_mm = source_geom["direction"]
        t_min = -float(source_geom["length"]) if collimator_geom is not None else 0.0
        clipped_side = _clip_ray_to_box(
            float(at_mm[2]),
            float(at_mm[1]),
            float(dir_mm[2]),
            float(dir_mm[1]),
            t_min,
            side_z0,
            side_z1,
            side_y0,
            side_y1,
        )

    figure = plt.figure(figsize=(15.8, 6.0), layout="constrained")
    gs = figure.add_gridspec(1, 3, width_ratios=[1.7, 1.0, 0.62])
    ax_side = figure.add_subplot(gs[0, 0])
    ax_top = figure.add_subplot(gs[0, 1])
    ax_notes = figure.add_subplot(gs[0, 2])
    ax_notes.axis("off")

    # side view drawing
    for record in object_records:
        if record["shape"] == "ellipsoids":
            shells = record["shells_mm"]
            a, b, c = shells[0]
            zc = (record["z"] + record["z_end"]) / 2.0
            edge = "black"
            patch = mpatches.Ellipse(
                (zc, record["center"][1]),
                2 * c,
                2 * b,
                facecolor=record["color"],
                edgecolor=edge,
                alpha=0.38,
                lw=1.0,
                zorder=2,
            )
            ax_side.add_patch(patch)
            for index, (ai, bi, ci) in enumerate(shells[1:], start=1):
                ax_side.add_patch(
                    mpatches.Ellipse(
                        (zc, record["center"][1]),
                        2 * ci,
                        2 * bi,
                        fill=False,
                        edgecolor="0.35",
                        ls="--",
                        lw=0.8,
                        zorder=2.2,
                    )
                )
            ax_side.text(
                zc,
                record["center"][1],
                record["name"],
                ha="center",
                va="center",
                fontsize=8,
                bbox={
                    "facecolor": "white",
                    "alpha": 0.65,
                    "edgecolor": "none",
                    "pad": 1.0,
                },
                zorder=5,
            )
        elif record["shape"] == "tube":
            x = record["z"]
            y0 = record["center"][1] - record["outer_r"]
            height = 2 * record["outer_r"]
            ax_side.add_patch(
                mpatches.Rectangle(
                    (x, y0),
                    record["thickness"],
                    height,
                    facecolor=record["color"],
                    edgecolor="black",
                    alpha=0.42,
                    lw=1.0,
                    zorder=1.5,
                )
            )
            for offset in (-record["inner_r"], record["inner_r"]):
                if record["inner_r"] > 0 and record["z_end"] > record["z"]:
                    ax_side.plot(
                        [record["z"], record["z_end"]],
                        [record["center"][1] + offset, record["center"][1] + offset],
                        color="0.35",
                        lw=0.7,
                        ls="--",
                        zorder=2,
                    )
        else:
            xs = [p[0] for p in record["side"]]
            ys = [p[1] for p in record["side"]]
            ax_side.add_patch(
                mpatches.Rectangle(
                    (min(xs), min(ys)),
                    max(xs) - min(xs),
                    max(ys) - min(ys),
                    facecolor=record["color"],
                    edgecolor="black",
                    alpha=0.45,
                    lw=1.0,
                    zorder=1.5,
                )
            )
            hole = record.get("hole", 0.0)
            if hole > 0:
                for offset in (-hole, hole):
                    ax_side.plot(
                        [record["z"], record["z_end"]],
                        [record["center"][1] + offset, record["center"][1] + offset],
                        color="0.35",
                        lw=0.7,
                        ls="--",
                        zorder=2,
                    )

    for record in slot_records:
        color = record["style"]["color"]
        ax_side.add_patch(
            _polygon_patch(
                record["side_envelope"],
                facecolor=color,
                edgecolor=color,
                alpha=0.18,
                lw=1.0,
                zorder=2,
            )
        )
        ax_side.add_patch(
            _polygon_patch(
                record["side_active"],
                facecolor=color,
                edgecolor="black",
                alpha=0.38,
                lw=1.1,
                zorder=3,
            )
        )

    if collimator_geom is not None and not cropped:
        ax_side.add_patch(
            _polygon_patch(
                collimator_geom["side"],
                facecolor=COLLIMATOR_COLOR,
                edgecolor="0.3",
                alpha=0.55,
                lw=0.9,
                hatch="//",
                zorder=1.4,
            )
        )
        for x0, y0, x1, y1 in collimator_geom["bore_side"]:
            ax_side.plot([x0, x1], [y0, y1], color="0.2", lw=0.7, ls="--", zorder=2)

    if source_geom is not None:
        if not cropped:
            xs, ys, zs = source_geom["marker"]
            if source_geom["kind"] == "laser":
                ax_side.plot(
                    zs,
                    ys,
                    marker="*",
                    markersize=13,
                    color=SOURCE_COLOR,
                    markeredgecolor="white",
                    markeredgewidth=0.6,
                    ls="none",
                    zorder=6,
                )
            else:
                ax_side.plot(
                    zs,
                    ys,
                    marker="*",
                    markersize=13,
                    color=SOURCE_COLOR,
                    markeredgecolor="white",
                    markeredgewidth=0.6,
                    ls="none",
                    zorder=6,
                )
            start = source_geom["arrow_start"]
            end = source_geom["arrow_end"]
            ax_side.annotate(
                "",
                xy=(end[2], end[1]),
                xytext=(start[2], start[1]),
                arrowprops={"arrowstyle": "-|>", "color": DIRECTION_COLOR, "lw": 1.7},
                zorder=6,
            )
        elif clipped_side is not None:
            (z_in, y_in), (z_out, y_out), t_enter, t_exit = clipped_side
            at_mm = source_geom["at"]
            dir_mm = source_geom["direction"]
            t_span = t_exit - t_enter
            if t_span > 1e-12:
                t_start = t_enter + 0.03 * t_span
                t_end = t_enter + 0.13 * t_span
            else:
                t_start = t_enter
                t_end = t_enter
            z_start = float(at_mm[2]) + t_start * float(dir_mm[2])
            y_start = float(at_mm[1]) + t_start * float(dir_mm[1])
            z_end = float(at_mm[2]) + t_end * float(dir_mm[2])
            y_end = float(at_mm[1]) + t_end * float(dir_mm[1])
            ax_side.plot(
                [z_in, z_out],
                [y_in, y_out],
                color=DIRECTION_COLOR,
                lw=1.0,
                ls=":",
                alpha=0.75,
                zorder=5.5,
            )
            ax_side.plot(
                z_start,
                y_start,
                marker="*",
                markersize=13,
                color=SOURCE_COLOR,
                markeredgecolor="white",
                markeredgewidth=0.6,
                ls="none",
                zorder=6,
            )
            ax_side.annotate(
                "",
                xy=(z_end, y_end),
                xytext=(z_start, y_start),
                arrowprops={"arrowstyle": "-|>", "color": DIRECTION_COLOR, "lw": 1.7},
                zorder=6,
            )

    ax_side.set_xlim(side_z0, side_z1)
    ax_side.set_ylim(side_y0, side_y1)
    ax_side.set_xlabel("z [mm]")
    ax_side.set_ylabel("y [mm]")
    ax_side.set_title("Side view (y–z)", fontsize=10)
    ax_side.grid(True, color="0.9", lw=0.5, zorder=0)
    side_ratio = (side_z1 - side_z0) / max(side_y1 - side_y0, 1e-9)
    if 0.35 <= side_ratio <= 2.5:
        ax_side.set_aspect("equal", adjustable="box")

    # side-view labels of objects and slots
    label_requests = []
    for record in object_records:
        if record["shape"] != "ellipsoids":
            label_requests.append(
                (
                    (record["z"] + record["z_end"]) / 2.0,
                    max(p[1] for p in record["side"]),
                    record["name"],
                )
            )
    for record in slot_records:
        text = record["name"]
        tilt = []
        if record["rotation_x"]:
            tilt.append(f"rx={record['rotation_x']:g}°")
        if record["rotation_y"]:
            tilt.append(f"ry={record['rotation_y']:g}°")
        if record["rotation_z"]:
            tilt.append(f"rz={record['rotation_z']}°")
        if record["facing"] != "upstream":
            tilt.append(record["facing"])
        if tilt:
            text += " (" + ", ".join(tilt) + ")"
        label_requests.append((record["z_center"], record["top_y"], text))
    for zc, anchor_y, text, lane in _visible_labels(label_requests, (side_z0, side_z1)):
        ax_side.annotate(
            text,
            xy=(zc, anchor_y),
            xytext=(0, 4 + 11 * lane),
            textcoords="offset points",
            ha="center",
            va="bottom",
            fontsize=7.5,
            bbox={"facecolor": "white", "alpha": 0.75, "edgecolor": "none", "pad": 0.6},
            arrowprops={"arrowstyle": "-", "color": "0.4", "lw": 0.5},
            zorder=7,
        )

    if cropped:
        distance_mm = gap
        prefix = "source + collimator" if collimator_geom is not None else "source"
        if clipped_side is None:
            entry_note = "(beam misses visible window)"
        else:
            (z_in, y_in), _, _, _ = clipped_side
            if abs(z_in - side_z0) <= 1e-6 * max(side_span, 1e-6):
                entry_note = "(beam enters from the left)"
            elif abs(z_in - side_z1) <= 1e-6 * max(side_span, 1e-6):
                entry_note = "(beam enters from the right)"
            elif y_in >= side_y1 - 1e-6 * max(sy_span, 1e-6):
                entry_note = "(beam enters from above)"
            else:
                entry_note = "(beam enters from below)"
        label = f"{prefix} {distance_mm:.4g} mm upstream\n{entry_note}"
        ax_side.text(
            0.01,
            0.97,
            label,
            transform=ax_side.transAxes,
            ha="left",
            va="top",
            fontsize=8,
            bbox={"facecolor": "white", "alpha": 0.85, "edgecolor": "0.6", "pad": 2.0},
            zorder=8,
        )

    # transverse view drawing
    for record in object_records:
        if record["shape"] == "ellipsoids":
            shells = record["shells_mm"]
            a, b, _ = shells[0]
            ax_top.add_patch(
                mpatches.Ellipse(
                    record["center"],
                    2 * a,
                    2 * b,
                    facecolor=record["color"],
                    edgecolor="black",
                    alpha=0.38,
                    lw=1.0,
                    zorder=2,
                )
            )
            for ai, bi, _ in shells[1:]:
                ax_top.add_patch(
                    mpatches.Ellipse(
                        record["center"],
                        2 * ai,
                        2 * bi,
                        fill=False,
                        edgecolor="0.35",
                        ls="--",
                        lw=0.8,
                        zorder=2.2,
                    )
                )
            ax_top.text(
                record["center"][0],
                record["center"][1],
                record["name"],
                ha="center",
                va="center",
                fontsize=8,
                bbox={
                    "facecolor": "white",
                    "alpha": 0.65,
                    "edgecolor": "none",
                    "pad": 1.0,
                },
                zorder=5,
            )
        elif record["shape"] == "tube":
            ax_top.add_patch(
                mpatches.Circle(
                    record["center"],
                    record["outer_r"],
                    facecolor=record["color"],
                    edgecolor="black",
                    alpha=0.42,
                    lw=1.0,
                    zorder=1.5,
                )
            )
            if record["inner_r"] > 0:
                ax_top.add_patch(
                    mpatches.Circle(
                        record["center"],
                        record["inner_r"],
                        fill=False,
                        edgecolor="0.35",
                        ls="--",
                        lw=0.8,
                        zorder=2,
                    )
                )
        else:
            xs = [p[0] for p in record["top"]]
            ys = [p[1] for p in record["top"]]
            ax_top.add_patch(
                mpatches.Rectangle(
                    (min(xs), min(ys)),
                    max(xs) - min(xs),
                    max(ys) - min(ys),
                    facecolor=record["color"],
                    edgecolor="black",
                    alpha=0.45,
                    lw=1.0,
                    zorder=1.5,
                )
            )
            hole = record.get("hole", 0.0)
            if hole > 0:
                ax_top.add_patch(
                    mpatches.Circle(
                        record["center"],
                        hole,
                        fill=False,
                        edgecolor="0.35",
                        ls="--",
                        lw=0.8,
                        zorder=2,
                    )
                )

    slot_groups = _group_slot_footprints(layout, devices, slot_style)
    for group in slot_groups:
        color = group["style"]["color"]
        ax_top.add_patch(
            _polygon_patch(
                group["points"],
                facecolor=color,
                edgecolor=color,
                alpha=0.20,
                lw=1.2,
                zorder=3,
            )
        )
    # draw edges on top to keep overlapped footprints visible
    top_label_lanes: list[tuple[float, float]] = []
    for group in slot_groups:
        color = group["style"]["color"]
        ax_top.add_patch(
            _polygon_patch(
                group["points"],
                fill=False,
                edgecolor="black",
                lw=1.0,
                zorder=3.1,
            )
        )
        x, y = group["center"]
        lane = 0
        while lane < len(top_label_lanes) and top_label_lanes[lane]:
            if abs(x - top_label_lanes[lane][0]) < 0.18 * (top_x1 - top_x0) and abs(
                group["top_y"] - top_label_lanes[lane][1]
            ) < 0.14 * (top_y1 - top_y0):
                lane += 1
            else:
                break
        if lane == len(top_label_lanes):
            top_label_lanes.append((x, group["top_y"]))
        else:
            top_label_lanes[lane] = (x, group["top_y"])
        ax_top.annotate(
            group["label"],
            xy=(x, group["top_y"]),
            xytext=(0, 5 + 11 * lane),
            textcoords="offset points",
            ha="center",
            va="bottom",
            fontsize=7.5,
            bbox={"facecolor": "white", "alpha": 0.8, "edgecolor": "none", "pad": 1.0},
            arrowprops={"arrowstyle": "-", "color": "0.4", "lw": 0.5},
            zorder=7,
        )

    if collimator_geom is not None:
        ax_top.add_patch(
            _polygon_patch(
                collimator_geom["top"],
                facecolor=COLLIMATOR_COLOR,
                edgecolor="0.3",
                alpha=0.45,
                lw=0.8,
                hatch="//",
                zorder=1.3,
            )
        )
        ax_top.add_patch(
            mpatches.Circle(
                collimator_geom["bore_center"],
                collimator_geom["radius"],
                fill=False,
                edgecolor="0.25",
                ls="--",
                lw=0.8,
                zorder=2.1,
            )
        )

    if source_geom is not None and not cropped:
        marker = source_geom["marker"]
        start = source_geom["arrow_start"]
        end = source_geom["arrow_end"]
        ax_top.plot(
            marker[0],
            marker[1],
            marker="*",
            markersize=12,
            color=SOURCE_COLOR,
            markeredgecolor="white",
            markeredgewidth=0.6,
            ls="none",
            zorder=6,
        )
        lateral = abs(end[0] - start[0]) + abs(end[1] - start[1])
        if lateral > 1e-6 * max(top_x1 - top_x0, top_y1 - top_y0, 1e-6):
            ax_top.annotate(
                "",
                xy=(end[0], end[1]),
                xytext=(start[0], start[1]),
                arrowprops={"arrowstyle": "-|>", "color": DIRECTION_COLOR, "lw": 1.7},
                zorder=6,
            )
            if source_geom["kind"] == "laser":
                ax_top.annotate(
                    "laser focus",
                    xy=(marker[0], marker[1]),
                    xytext=(6, -10),
                    textcoords="offset points",
                    fontsize=7.5,
                    bbox={
                        "facecolor": "white",
                        "alpha": 0.8,
                        "edgecolor": "none",
                        "pad": 0.5,
                    },
                    arrowprops={"arrowstyle": "-", "color": "0.4", "lw": 0.5},
                    zorder=7,
                )
        else:
            out_plane = "+z" if source_geom["direction"][2] >= 0 else "−z"
            if source_geom["kind"] == "laser":
                ax_top.annotate(
                    f"laser focus (along {out_plane})",
                    xy=(marker[0], marker[1]),
                    xytext=(6, -10),
                    textcoords="offset points",
                    fontsize=7.5,
                    bbox={
                        "facecolor": "white",
                        "alpha": 0.8,
                        "edgecolor": "none",
                        "pad": 0.5,
                    },
                    arrowprops={"arrowstyle": "-", "color": "0.4", "lw": 0.5},
                    zorder=7,
                )
            else:
                ax_top.annotate(
                    f"beam along {out_plane} (out of plane)",
                    xy=(marker[0], marker[1]),
                    xytext=(6, -10),
                    textcoords="offset points",
                    fontsize=7.5,
                    bbox={
                        "facecolor": "white",
                        "alpha": 0.8,
                        "edgecolor": "none",
                        "pad": 0.5,
                    },
                    arrowprops={"arrowstyle": "-", "color": "0.4", "lw": 0.5},
                    zorder=7,
                )

    if source_geom is not None and cropped:
        ax_top.text(
            0.02,
            0.98,
            f"source {gap:.4g} mm upstream",
            transform=ax_top.transAxes,
            ha="left",
            va="top",
            fontsize=7.5,
            bbox={"facecolor": "white", "alpha": 0.85, "edgecolor": "0.6", "pad": 1.5},
            zorder=7,
        )

    ax_top.set_xlim(top_x0, top_x1)
    ax_top.set_ylim(top_y0, top_y1)
    ax_top.set_xlabel("x [mm]")
    ax_top.set_ylabel("y [mm]")
    ax_top.set_title("Transverse view (x–y)", fontsize=10)
    ax_top.grid(True, color="0.9", lw=0.5, zorder=0)
    top_ratio = (top_x1 - top_x0) / max(top_y1 - top_y0, 1e-9)
    if top_ratio <= 5.0:
        ax_top.set_aspect("equal", adjustable="box")

    # notes column
    notes: list[str] = []
    if setup is not None:
        setup_name = setup.get("name") or setup.get("file") or "g4setup"
        notes.append(f"setup: {setup_name}")
        model = setup.get("geant4_model")
        if model:
            notes.append(f"model: {model}")
        if setup.get("world"):
            notes.append(f"world: {setup['world']}")
        if setup.get("maxstep") is not None:
            notes.append(f"maxstep: {_number(setup['maxstep'])} um")
        if model == "gdml_import":
            gdml = setup.get("gdml") or {}
            notes.append(f"GDML: {gdml.get('file', '?')}")
            notes.append("  (geometry defined in GDML; envelope shown)")
            if gdml.get("top_volume"):
                notes.append(f"  top volume: {gdml['top_volume']}")
            if gdml.get("sha256"):
                notes.append(f"  sha256: {str(gdml['sha256'])[:12]}…")
        if setup.get("description"):
            notes.extend(textwrap.wrap(str(setup["description"]), width=42))
    else:
        if source_geom is not None:
            notes.append("custom deposit (no g4setup): device + source schematic")
        else:
            notes.append("custom deposit (no g4setup): device + source notes")
    notes.extend(_source_lines(source, setup))
    notes.extend(_laser_lines(laser, laser_name))
    if layout.slots:
        notes.append("")
        notes.append("slots:")
        for record in slot_records:
            dims = device_info[record["device"]]
            notes.append(
                f"  {record['name']}: z={record['z']:.4g} mm, "
                f"{record['device']} "
                f"({dims['l_x'] * MM:g}×{dims['l_y'] * MM:g}×{dims['l_z'] * MM:g} mm)"
            )
    if layout.objects:
        notes.append("")
        notes.append("objects:")
        for record in object_records:
            if record["shape"] == "ellipsoids":
                a, b, c = record["shells_mm"][0]
                notes.append(
                    f"  {record['name']}: ellipsoids "
                    f"({2 * a:g}×{2 * b:g}×{2 * c:g} mm), "
                    f"{len(record['shells_mm'])} shells"
                )
            else:
                notes.append(
                    f"  {record['name']}: {record['shape']} "
                    f"({record['side_x']:g}×{record['side_y']:g}×{record['thickness']:g} mm) "
                    f"z={record['z']:.4g} mm"
                )
    ax_notes.text(
        0.0, 1.0, "\n".join(notes), ha="left", va="top", fontsize=7.6, linespacing=1.25
    )

    # shared legend
    handles: list[object] = []
    for device_name in device_order:
        info = device_info[device_name]
        handles.append(
            mpatches.Patch(
                facecolor=info["color"],
                edgecolor="black",
                alpha=0.4,
                label=f"slots: {device_name} ({info['l_x'] * MM:g}×{info['l_y'] * MM:g}×{info['l_z'] * MM:g} mm)",
            )
        )
    if layout.objects:
        has_ellipsoid = any(
            record["shape"] == "ellipsoids" for record in object_records
        )
        if has_ellipsoid:
            handles.append(
                mpatches.Patch(
                    facecolor=ELLIPSOID_COLOR,
                    edgecolor="black",
                    alpha=0.4,
                    label="ellipsoid object / phantom",
                )
            )
        if any(record["shape"] != "ellipsoids" for record in object_records):
            handles.append(
                mpatches.Patch(
                    facecolor=SUPPORT_COLOR,
                    edgecolor="black",
                    alpha=0.5,
                    label="object (support / plate)",
                )
            )
    if collimator_geom is not None:
        handles.append(
            mpatches.Patch(
                facecolor=COLLIMATOR_COLOR,
                edgecolor="0.3",
                hatch="//",
                alpha=0.55,
                label="collimator",
            )
        )
    if source_geom is not None:
        source_label = "laser" if source_geom["kind"] == "laser" else "source"
        handles.append(
            Line2D(
                [0],
                [0],
                marker="*",
                markersize=12,
                color=SOURCE_COLOR,
                markeredgecolor="white",
                linestyle="none",
                label=source_label,
            )
        )
        direction_label = (
            "laser beam" if source_geom["kind"] == "laser" else "emission direction"
        )
        handles.append(
            Line2D([0], [0], color=DIRECTION_COLOR, lw=1.7, label=direction_label)
        )
    if handles:
        figure.legend(
            handles=handles,
            loc="outside lower center",
            ncol=min(len(handles), 5),
            fontsize=8,
            frameon=False,
            handlelength=1.8,
            columnspacing=1.4,
        )

    output_path = str(output) + ".png"
    figure.savefig(output_path, dpi=150, bbox_inches="tight", facecolor="white")
    plt.close(figure)
    return output_path
