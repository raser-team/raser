"""Static layout diagram of a deposit experiment, drawn from its configuration.

This module starts no simulation, imports no Geant4 and draws no particle. The
main panel is a 3D view from the viewpoint of the Geant4 event display, at one
scale along x, y and z; beside it are a side view (y-z) at one scale for both
axes, with long empty stretches of z cut out and marked, and a zoom on a slot
too thin to resolve. Slots, objects, the collimator and the source with its
type, position and emission direction are drawn in millimetres.
"""

from __future__ import annotations

import math
import textwrap
from collections.abc import Mapping
from typing import Any, cast

import matplotlib.colors as mcolors
import matplotlib.patches as mpatches
import matplotlib.pyplot as plt
import numpy as np
from matplotlib.lines import Line2D
from mpl_toolkits.mplot3d import Axes3D, proj3d
from mpl_toolkits.mplot3d.art3d import Line3DCollection
from mpl_toolkits.mplot3d.art3d import Poly3DCollection

from .along_beam import SLOT_COLOUR
from .along_beam import Layout
from .along_beam import PlacedObject
from .along_beam import PlacedSlot
from .simulate_deposits import layout_of
from .source_pose import source_points
from .vis_focus import VIEWPOINT_THETA_PHI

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
AXIS_COLOR = "0.45"

# The 3D view frames the source too while the whole scene stays within this
# many times the largest side of the apparatus; a farther source is named at
# the edge of the view instead of shrinking the apparatus.
NEAR_SOURCE_RATIO = 4.0
MAIN_FILL = 0.40  # share of the 3D panel, from its middle, that the scene fills
# The side view cuts empty stretches of z out once it is longer than this many
# times its height, and is padded to stay between these width / height ratios.
CUT_ABOVE_ASPECT = 4.5
SIDE_ASPECT = (1.3, 3.4)
# A slot thinner than this share of the side view gets a zoom panel, which
# spans at most this many of its thicknesses in y.
ZOOM_BELOW = 0.012
ZOOM_THICKNESSES = 60.0

# corner index = 4 * ix + 2 * iy + iz, as `_slot_points` lists them
BOX_FACES = (
    (0, 1, 3, 2),
    (4, 5, 7, 6),
    (0, 1, 5, 4),
    (2, 3, 7, 6),
    (0, 2, 6, 4),
    (1, 3, 7, 5),
)
BOX_EDGES = (
    (0, 1),
    (2, 3),
    (4, 5),
    (6, 7),
    (0, 2),
    (1, 3),
    (4, 6),
    (5, 7),
    (0, 4),
    (1, 5),
    (2, 6),
    (3, 7),
)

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
        "corners": [(float(p[0]), float(p[1]), float(p[2])) for p in corners],
        "first": first,
        "second": second,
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


def _view_angles() -> tuple[float, float]:
    """Matplotlib elevation and azimuth [degree], with y up, of the viewpoint
    the Geant4 event display uses (`vis_focus.VIEWPOINT_THETA_PHI`)."""
    theta, phi = (math.radians(angle) for angle in VIEWPOINT_THETA_PHI)
    eye = (
        math.sin(theta) * math.cos(phi),
        math.sin(theta) * math.sin(phi),
        math.cos(theta),
    )
    return math.degrees(math.asin(eye[1])), math.degrees(math.atan2(eye[0], eye[2]))


def _aligned_box(x0, x1, y0, y1, z0, z1) -> list[tuple[float, float, float]]:
    """Corners of an axis-aligned box, in the order `_slot_points` uses."""
    return [
        (float(x), float(y), float(z))
        for x in (x0, x1)
        for y in (y0, y1)
        for z in (z0, z1)
    ]


def _object_corners(record) -> list[tuple[float, float, float]]:
    """Corners [mm] of the box enclosing one object record."""
    cx, cy = record["center"]
    if record["shape"] == "ellipsoids":
        a, b, c = record["shells_mm"][0]
        zc = (record["z"] + record["z_end"]) / 2.0
        return _aligned_box(cx - a, cx + a, cy - b, cy + b, zc - c, zc + c)
    if record["shape"] == "tube":
        half_x = half_y = record["outer_r"]
    else:
        half_x, half_y = record["side_x"] / 2.0, record["side_y"] / 2.0
    return _aligned_box(
        cx - half_x, cx + half_x, cy - half_y, cy + half_y, record["z"], record["z_end"]
    )


def _clip_line_to_box(origin, direction, lo, hi) -> tuple[float, float] | None:
    """Parameters (t_in, t_out) between which origin + t * direction lies in the
    axis-aligned box [lo, hi], or None when the line misses it."""
    t_in, t_out = -math.inf, math.inf
    for start, step, low, high in zip(origin, direction, lo, hi, strict=True):
        if abs(step) <= 1e-12:
            if start < low or start > high:
                return None
            continue
        first, second = (low - start) / step, (high - start) / step
        if first > second:
            first, second = second, first
        t_in, t_out = max(t_in, first), min(t_out, second)
        if t_in > t_out:
            return None
    if not (math.isfinite(t_in) and math.isfinite(t_out)):
        return None
    return float(t_in), float(t_out)


def _nice_length(limit: float) -> float:
    """Largest of 1, 2, 5 x 10^n that does not exceed `limit`."""
    exponent = math.floor(math.log10(limit))
    for factor in (5.0, 2.0, 1.0):
        if factor * 10.0**exponent <= limit:
            return factor * 10.0**exponent
    return 10.0**exponent


def _ring(centre, first, second, count: int = 73):
    """Points centre + cos(t) * first + sin(t) * second of a closed ellipse."""
    angle = np.linspace(0.0, 2.0 * math.pi, count)
    return (
        np.asarray(centre, dtype=float)
        + np.outer(np.cos(angle), np.asarray(first, dtype=float))
        + np.outer(np.sin(angle), np.asarray(second, dtype=float))
    )


def _add_ring3d(ax, centre, first, second, **style) -> None:
    ring = _ring(centre, first, second)
    ax.plot(ring[:, 0], ring[:, 1], ring[:, 2], **style)


def _add_box3d(ax, corners, *, face, edge, alpha: float, lw: float = 0.9) -> None:
    """A box given by its eight corners: translucent faces and its twelve edges."""
    if alpha > 0.0:
        ax.add_collection3d(
            Poly3DCollection(
                [[corners[index] for index in face_] for face_ in BOX_FACES],
                facecolors=[mcolors.to_rgba(face, alpha)],
                edgecolors="none",
                zorder=1,
            )
        )
    ax.add_collection3d(
        Line3DCollection(
            [[corners[a], corners[b]] for a, b in BOX_EDGES],
            colors=[mcolors.to_rgba(edge)],
            linewidths=lw,
            zorder=3,
        )
    )


def _add_ellipsoid3d(ax, centre, semi_axes, *, color, inner: bool) -> None:
    """One ellipsoid shell as a wireframe; the outer shell also as a faint surface."""
    a, b, c = semi_axes
    cx, cy, cz = centre
    if not inner:
        around = np.linspace(0.0, 2.0 * math.pi, 37)
        polar = np.linspace(0.0, math.pi, 19)
        ax.plot_surface(
            cx + a * np.outer(np.cos(around), np.sin(polar)),
            cy + b * np.outer(np.ones_like(around), np.cos(polar)),
            cz + c * np.outer(np.sin(around), np.sin(polar)),
            color=color,
            alpha=0.16,
            linewidth=0,
            shade=False,
            zorder=1,
        )
    style = (
        {"color": "0.4", "lw": 0.7, "ls": "--", "zorder": 3}
        if inner
        else {"color": "0.15", "lw": 0.9, "ls": "-", "zorder": 3}
    )
    _add_ring3d(ax, centre, (a, 0.0, 0.0), (0.0, 0.0, c), **style)
    meridians = (0.0, 90.0) if inner else (0.0, 45.0, 90.0, 135.0)
    for degree in meridians:
        turn = math.radians(degree)
        _add_ring3d(
            ax,
            centre,
            (a * math.cos(turn), 0.0, c * math.sin(turn)),
            (0.0, b, 0.0),
            **style,
        )
    if not inner:
        for level in (-0.6, 0.6):
            shrink = math.sqrt(1.0 - level * level)
            _add_ring3d(
                ax,
                (cx, cy + level * b, cz),
                (a * shrink, 0.0, 0.0),
                (0.0, 0.0, c * shrink),
                **style,
            )


def _add_tube3d(ax, record) -> None:
    """A tube along z as a wireframe: end circles and eight lines along it."""
    cx, cy = record["center"]
    outer, inner = record["outer_r"], record["inner_r"]
    for z in (record["z"], record["z_end"]):
        _add_ring3d(
            ax,
            (cx, cy, z),
            (outer, 0.0, 0.0),
            (0.0, outer, 0.0),
            color="0.25",
            lw=0.9,
            zorder=3,
        )
        if inner > 0.0:
            _add_ring3d(
                ax,
                (cx, cy, z),
                (inner, 0.0, 0.0),
                (0.0, inner, 0.0),
                color="0.4",
                lw=0.7,
                ls="--",
                zorder=3,
            )
    for turn in np.linspace(0.0, 2.0 * math.pi, 8, endpoint=False):
        x, y = cx + outer * math.cos(turn), cy + outer * math.sin(turn)
        ax.plot(
            [x, x],
            [y, y],
            [record["z"], record["z_end"]],
            color=record["color"],
            lw=0.9,
            zorder=2,
        )


def _source_label(
    source: Mapping | None, laser: Mapping | None, laser_name: str | None
) -> str:
    """Short name of what emits: the particle gun, the decay source or the laser."""
    if laser is not None and not source:
        return "\n".join(_laser_lines(laser, laser_name)[:2])
    lines = _source_lines(source)
    if not lines:
        return "source"
    head = lines[0]
    if head.startswith("beam: "):
        head = "particle gun: " + head[len("beam: ") :]
    return head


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

    for record in slot_records:
        tilt = []
        if record["rotation_x"]:
            tilt.append(f"rx={record['rotation_x']:g}°")
        if record["rotation_y"]:
            tilt.append(f"ry={record['rotation_y']:g}°")
        if record["rotation_z"]:
            tilt.append(f"rz={record['rotation_z']}°")
        if record["facing"] != "upstream":
            tilt.append(record["facing"])
        record["label"] = record["name"] + (f" ({', '.join(tilt)})" if tilt else "")

    # extents [mm] of the apparatus (slots and objects) and of the source
    apparatus = [point for slot in layout.slots for point in _slot_points(slot)]
    for record in object_records:
        apparatus.extend(_object_corners(record))
    apparatus_xyz = np.asarray(apparatus, dtype=float)
    app_lo, app_hi = apparatus_xyz.min(axis=0), apparatus_xyz.max(axis=0)

    has_source = source_geom is not None
    kind = source_geom["kind"] if source_geom is not None else ""
    marker = np.asarray(
        source_geom["marker"] if source_geom is not None else (0.0, 0.0, 0.0),
        dtype=float,
    )
    direction = np.asarray(
        source_geom["direction"] if source_geom is not None else (0.0, 0.0, 1.0),
        dtype=float,
    )
    arrow_from = np.asarray(
        source_geom["arrow_start"] if source_geom is not None else (0.0, 0.0, 0.0),
        dtype=float,
    )
    arrow_to = np.asarray(
        source_geom["arrow_end"] if source_geom is not None else (0.0, 0.0, 0.0),
        dtype=float,
    )
    label = _source_label(source, laser, laser_name)

    # ---- side view (z-y): true coordinates at one scale for z and y. Long
    # empty stretches of z are cut out and marked, so a far source stays at its
    # own z instead of being moved into the picture.
    occupied: list[tuple[float, float]] = []
    y_values: list[float] = []
    for record in object_records:
        corners = _object_corners(record)
        occupied.append((corners[0][2], corners[-1][2]))
        y_values += [corners[0][1], corners[-1][1]]
    for record in slot_records:
        zs = [p[0] for p in record["side_envelope"]]
        occupied.append((min(zs), max(zs)))
        y_values += [record["bottom_y"], record["top_y"]]
    y_apparatus = max(max(y_values) - min(y_values), 1e-6)
    apparatus_front = min(lo for lo, _ in occupied)

    side_arrow: tuple[tuple[float, float], tuple[float, float]] | None = None
    in_plane = math.hypot(float(direction[2]), float(direction[1]))
    if has_source:
        y_values.append(float(marker[1]))
        if kind == "laser":
            tail = arrow_to - 0.2 * y_apparatus * direction
            head = arrow_to
        else:
            length = 0.45 * y_apparatus
            if kind == "collimator":
                length = max(length, float(np.linalg.norm(arrow_to - arrow_from)))
            elif direction[2] > 1e-9:
                room = 0.9 * (apparatus_front - float(arrow_from[2])) / direction[2]
                if 0.0 < room < length:
                    length = room
            tail = arrow_from
            head = arrow_from + length * direction
        if in_plane > 1e-9:
            side_arrow = (
                (float(tail[2]), float(tail[1])),
                (float(head[2]), float(head[1])),
            )
        source_zs = [float(marker[2])]
        if side_arrow is not None:
            source_zs += [side_arrow[0][0], side_arrow[1][0]]
            y_values += [side_arrow[0][1], side_arrow[1][1]]
        if collimator_geom is not None:
            source_zs += [p[0] for p in collimator_geom["side"]]
            y_values += [p[1] for p in collimator_geom["side"]]
        occupied.append(
            (min(source_zs) - 0.15 * y_apparatus, max(source_zs) + 0.15 * y_apparatus)
        )
    y_lo, y_hi = min(y_values), max(y_values)
    y_ref = max(y_hi - y_lo, 1e-6)

    occupied.sort()
    merged: list[list[float]] = []
    for lo, hi in occupied:
        if merged and lo <= merged[-1][1]:
            merged[-1][1] = max(merged[-1][1], hi)
        else:
            merged.append([lo, hi])
    # (true z where a cut begins, where it ends, the width it is drawn with)
    cuts: list[tuple[float, float, float]] = []
    if merged[-1][1] - merged[0][0] > CUT_ABOVE_ASPECT * y_ref:
        for (_, hi), (lo, _) in zip(merged, merged[1:], strict=False):
            if lo - hi > y_ref:
                cuts.append((hi + 0.1 * y_ref, lo - 0.1 * y_ref, 0.3 * y_ref))

    def zmap(z: float) -> float:
        """Where the true z [mm] is drawn in the side view."""
        shift = 0.0
        for lo, hi, shown in cuts:
            if z >= hi:
                shift += hi - lo - shown
            elif z > lo:
                return lo - shift + (z - lo) / (hi - lo) * shown
        return z - shift

    side_axis: list[tuple[float, float]] = []
    if has_source and kind != "laser" and direction[2] > 1e-9:
        stops = {float(arrow_from[2]), merged[-1][1] + 0.3 * y_ref}
        for lo, hi, _ in cuts:
            stops.update((lo, hi))
        side_axis = [
            (
                z,
                float(
                    arrow_from[1] + (z - arrow_from[2]) * direction[1] / direction[2]
                ),
            )
            for z in sorted(stops)
            if z >= arrow_from[2]
        ]

    drawn_z0, drawn_z1 = zmap(merged[0][0]), zmap(merged[-1][1])
    drawn_span = max(drawn_z1 - drawn_z0, 1e-6)
    side_x0, side_x1 = drawn_z0 - 0.06 * drawn_span, drawn_z1 + 0.06 * drawn_span
    side_y0, side_y1 = y_lo - 0.14 * y_ref, y_hi + 0.34 * y_ref
    side_width, side_height = side_x1 - side_x0, side_y1 - side_y0
    if side_width < SIDE_ASPECT[0] * side_height:
        grow = (SIDE_ASPECT[0] * side_height - side_width) / 2.0
        side_x0, side_x1 = side_x0 - grow, side_x1 + grow
    elif side_width > SIDE_ASPECT[1] * side_height:
        grow = (side_width / SIDE_ASPECT[1] - side_height) / 2.0
        side_y0, side_y1 = side_y0 - grow, side_y1 + grow

    # the first slot too thin to be resolved in the side view gets a zoom panel
    zoom_record = None
    for record in slot_records:
        zs = [p[0] for p in record["side_envelope"]]
        if max(zs) - min(zs) < ZOOM_BELOW * (side_x1 - side_x0):
            zoom_record = record
            break

    def draw_side(ax, zf) -> None:
        for record in object_records:
            cy = record["center"][1]
            if record["shape"] == "ellipsoids":
                zc = zf((record["z"] + record["z_end"]) / 2.0)
                for index, (_, b, c) in enumerate(record["shells_mm"]):
                    ax.add_patch(
                        mpatches.Ellipse(
                            (zc, cy),
                            2 * c,
                            2 * b,
                            facecolor=record["color"] if index == 0 else "none",
                            edgecolor="black" if index == 0 else "0.35",
                            alpha=0.38 if index == 0 else 1.0,
                            ls="-" if index == 0 else "--",
                            lw=1.0 if index == 0 else 0.8,
                            zorder=2 + 0.1 * index,
                        )
                    )
                continue
            if record["shape"] == "tube":
                half_y, bore = record["outer_r"], record["inner_r"]
            else:
                half_y, bore = record["side_y"] / 2.0, record.get("hole", 0.0)
            z0, z1 = zf(record["z"]), zf(record["z_end"])
            ax.add_patch(
                mpatches.Rectangle(
                    (z0, cy - half_y),
                    z1 - z0,
                    2 * half_y,
                    facecolor=record["color"],
                    edgecolor="black",
                    alpha=0.45,
                    lw=1.0,
                    zorder=1.5,
                )
            )
            if bore > 0:
                for offset in (-bore, bore):
                    ax.plot(
                        [z0, z1],
                        [cy + offset, cy + offset],
                        color="0.35",
                        lw=0.7,
                        ls="--",
                        zorder=2,
                    )
        for record in slot_records:
            color = record["style"]["color"]
            ax.add_patch(
                _polygon_patch(
                    [(zf(z), y) for z, y in record["side_envelope"]],
                    facecolor=color,
                    edgecolor=color,
                    alpha=0.18,
                    lw=1.0,
                    zorder=2,
                )
            )
            ax.add_patch(
                _polygon_patch(
                    [(zf(z), y) for z, y in record["side_active"]],
                    facecolor=color,
                    edgecolor="black",
                    alpha=0.38,
                    lw=1.1,
                    zorder=3,
                )
            )
        if collimator_geom is not None:
            ax.add_patch(
                _polygon_patch(
                    [(zf(z), y) for z, y in collimator_geom["side"]],
                    facecolor=COLLIMATOR_COLOR,
                    edgecolor="0.3",
                    alpha=0.55,
                    lw=0.9,
                    hatch="//",
                    zorder=1.4,
                )
            )
            for z0, y0, z1, y1 in collimator_geom["bore_side"]:
                ax.plot(
                    [zf(z0), zf(z1)], [y0, y1], color="0.2", lw=0.7, ls="--", zorder=2
                )
        if side_axis:
            ax.plot(
                [zf(z) for z, _ in side_axis],
                [y for _, y in side_axis],
                color=AXIS_COLOR,
                lw=0.8,
                ls="-.",
                zorder=4,
            )
        if has_source:
            ax.plot(
                zf(float(marker[2])),
                float(marker[1]),
                marker="*",
                markersize=13,
                color=SOURCE_COLOR,
                markeredgecolor="white",
                markeredgewidth=0.6,
                ls="none",
                zorder=6,
            )
            if side_arrow is not None:
                (z_tail, y_tail), (z_head, y_head) = side_arrow
                ax.annotate(
                    "",
                    xy=(zf(z_head), y_head),
                    xytext=(zf(z_tail), y_tail),
                    arrowprops={
                        "arrowstyle": "-|>",
                        "color": DIRECTION_COLOR,
                        "lw": 1.7,
                    },
                    zorder=6,
                )

    # ---- 3D view from the Geant4 viewpoint: one scale along x, y and z
    scene = list(apparatus)
    if has_source:
        scene.append((float(marker[0]), float(marker[1]), float(marker[2])))
        if collimator_geom is not None:
            scene.extend(collimator_geom["corners"])
    scene_xyz = np.asarray(scene, dtype=float)
    app_size = float(np.max(app_hi - app_lo))
    scene_size = float(np.max(scene_xyz.max(axis=0) - scene_xyz.min(axis=0)))
    source_in_view = has_source and (
        kind == "laser" or scene_size <= NEAR_SOURCE_RATIO * app_size
    )
    framed = scene_xyz if source_in_view else apparatus_xyz
    centre = (framed.min(axis=0) + framed.max(axis=0)) / 2.0
    half = 0.56 * float(np.max(framed.max(axis=0) - framed.min(axis=0)))
    box_lo, box_hi = centre - half, centre + half

    main_arrow = None  # (tail, head) of the direction arrow [mm]
    main_axis = None  # the nominal beam axis inside the view [mm]
    main_anchor: np.ndarray | None = marker  # what the source label points at
    main_note = label
    if has_source and kind == "laser":
        main_arrow = (arrow_to - 0.44 * half * direction, arrow_to)
        main_anchor = main_arrow[0]
        main_note = (
            f"{label}\nfocus at ({marker[0]:.4g}, {marker[1]:.4g}, {marker[2]:.4g}) mm"
        )
    elif has_source:
        through = _clip_line_to_box(arrow_from, direction, box_lo, box_hi)
        reach = _clip_line_to_box(arrow_from, direction, app_lo, app_hi)
        towards = (
            f"direction ({direction[0]:.3g}, {direction[1]:.3g}, {direction[2]:.3g})"
        )
        if source_in_view:
            length = max(float(np.linalg.norm(arrow_to - arrow_from)), 0.32 * half)
            if reach is not None and 0.0 < 0.92 * reach[0] < length:
                length = 0.92 * reach[0]
            main_arrow = (arrow_from, arrow_from + length * direction)
            if through is not None:
                main_axis = (arrow_from, arrow_from + through[1] * direction)
            main_note = (
                f"{label}\nat ({marker[0]:.4g}, {marker[1]:.4g}, {marker[2]:.4g}) mm, "
                f"{towards}"
            )
        else:
            gap = float(app_lo[2] - marker[2])
            main_note = f"{label}\n{gap:.4g} mm upstream, outside this view\n{towards}"
            main_anchor = None
            if through is not None and through[1] > max(through[0], 0.0):
                t_in = max(through[0], 0.0)
                t_stop = (
                    reach[0]
                    if reach is not None and reach[0] > t_in
                    else t_in + 0.3 * (through[1] - t_in)
                )
                main_arrow = (
                    arrow_from + (t_in + 0.02 * (through[1] - t_in)) * direction,
                    arrow_from + (t_in + 0.85 * (t_stop - t_in)) * direction,
                )
                main_axis = (
                    arrow_from + t_in * direction,
                    arrow_from + through[1] * direction,
                )
                main_anchor = main_arrow[0]
            else:
                main_note += "\nbeam axis misses this view"

    figure = plt.figure(figsize=(16.5, 7.0), layout="constrained")
    gs = figure.add_gridspec(
        2, 3, width_ratios=[1.2, 1.0, 0.56], height_ratios=[1.0, 0.8]
    )
    ax_main = cast(
        Axes3D,
        figure.add_subplot(
            gs[:, 0], projection="3d", computed_zorder=False, label="main"
        ),
    )
    ax_side = figure.add_subplot(
        gs[0, 1] if zoom_record is not None else gs[:, 1], label="side"
    )
    ax_zoom = (
        figure.add_subplot(gs[1, 1], label="zoom") if zoom_record is not None else None
    )
    ax_notes = figure.add_subplot(gs[:, 2], label="notes")
    ax_notes.axis("off")

    elevation, azimuth = _view_angles()
    ax_main.set_proj_type("ortho")
    ax_main.view_init(elev=elevation, azim=azimuth, vertical_axis="y")
    ax_main.set_axis_off()
    ax_main.set_title(
        "3D view from the Geant4 viewpoint "
        f"(θ = {VIEWPOINT_THETA_PHI[0]:g}°, φ = {VIEWPOINT_THETA_PHI[1]:g}°), "
        "true proportions",
        fontsize=10,
    )

    # objects as wireframes, as the Geant4 display draws them
    for record in object_records:
        cx, cy = record["center"]
        if record["shape"] == "ellipsoids":
            zc = (record["z"] + record["z_end"]) / 2.0
            for index, semi_axes in enumerate(record["shells_mm"]):
                _add_ellipsoid3d(
                    ax_main,
                    (cx, cy, zc),
                    semi_axes,
                    color=record["color"],
                    inner=index > 0,
                )
        elif record["shape"] == "tube":
            _add_tube3d(ax_main, record)
        else:
            _add_box3d(
                ax_main,
                _object_corners(record),
                face=record["color"],
                edge="0.25",
                alpha=0.14,
            )
            hole = record.get("hole", 0.0)
            if hole > 0:
                for z in (record["z"], record["z_end"]):
                    _add_ring3d(
                        ax_main,
                        (cx, cy, z),
                        (hole, 0.0, 0.0),
                        (0.0, hole, 0.0),
                        color="0.4",
                        lw=0.7,
                        ls="--",
                        zorder=3,
                    )
    for slot, record in zip(layout.slots, slot_records, strict=True):
        color = record["style"]["color"]
        envelope = _slot_points(slot)
        _add_box3d(ax_main, envelope, face=color, edge=color, alpha=0.16, lw=0.8)
        _add_box3d(
            ax_main,
            _slot_points(slot, active=True),
            face=color,
            edge="black",
            alpha=0.36,
            lw=1.0,
        )
        size = np.ptp(np.asarray(envelope, dtype=float), axis=0)
        if float(np.max(size)) < 0.04 * 2.0 * half:
            # too small to see at true size: a dot marks where the slot is
            middle = np.mean(np.asarray(envelope, dtype=float), axis=0)
            ax_main.plot(
                [middle[0]],
                [middle[1]],
                [middle[2]],
                marker="s",
                markersize=4.5,
                color=color,
                markeredgecolor="black",
                markeredgewidth=0.5,
                ls="none",
                zorder=5,
            )
    if collimator_geom is not None and source_in_view:
        _add_box3d(
            ax_main,
            collimator_geom["corners"],
            face=COLLIMATOR_COLOR,
            edge="0.3",
            alpha=0.4,
        )
        for end in ("entrance", "exit"):
            _add_ring3d(
                ax_main,
                collimator_geom[end],
                collimator_geom["radius"] * collimator_geom["first"],
                collimator_geom["radius"] * collimator_geom["second"],
                color="0.2",
                lw=0.7,
                ls="--",
                zorder=3,
            )
    if main_axis is not None:
        ax_main.plot(
            [main_axis[0][0], main_axis[1][0]],
            [main_axis[0][1], main_axis[1][1]],
            [main_axis[0][2], main_axis[1][2]],
            color=AXIS_COLOR,
            lw=0.8,
            ls="-.",
            zorder=4,
        )
    if has_source and (source_in_view or kind == "laser"):
        ax_main.plot(
            [marker[0]],
            [marker[1]],
            [marker[2]],
            marker="*",
            markersize=15,
            color=SOURCE_COLOR,
            markeredgecolor="white",
            markeredgewidth=0.6,
            ls="none",
            zorder=7,
        )

    ax_main.set_xlim(box_lo[0], box_hi[0])
    ax_main.set_ylim(box_lo[1], box_hi[1])
    ax_main.set_zlim(box_lo[2], box_hi[2])
    ax_main.set_box_aspect((1.0, 1.0, 1.0))

    def on_screen(points):
        """Where 3D points [mm] fall in the 2D coordinates of the 3D panel."""
        matrix = ax_main.get_proj()
        points = np.atleast_2d(np.asarray(points, dtype=float))
        x2, y2, _ = proj3d.proj_transform(
            points[:, 0], points[:, 1], points[:, 2], matrix
        )
        return np.column_stack([np.asarray(x2), np.asarray(y2)])

    # enlarge the picture until what is drawn fills the panel
    shown = [framed]
    if main_arrow is not None:
        shown.append(np.asarray(main_arrow, dtype=float))
    to_panel = ax_main.transData + ax_main.transAxes.inverted()
    in_panel = to_panel.transform(on_screen(np.vstack(shown)))
    middle = to_panel.transform(on_screen(centre))[0]
    reach_panel = float(np.max(np.abs(in_panel - middle)))
    ax_main.set_box_aspect(
        (1.0, 1.0, 1.0), zoom=min(max(MAIN_FILL / max(reach_panel, 1e-9), 0.5), 3.0)
    )
    from_panel = ax_main.transAxes + ax_main.transData.inverted()

    if main_arrow is not None:
        tail_2d, head_2d = on_screen(main_arrow)
        ax_main.annotate(
            "",
            xy=tuple(head_2d),
            xytext=tuple(tail_2d),
            arrowprops={"arrowstyle": "-|>", "color": DIRECTION_COLOR, "lw": 2.0},
            zorder=8,
        )
    if has_source:
        note_style: dict[str, Any] = {
            "ha": "right",
            "va": "top",
            "fontsize": 8.5,
            "bbox": {
                "facecolor": "white",
                "alpha": 0.9,
                "edgecolor": SOURCE_COLOR,
                "pad": 3.0,
            },
            "zorder": 9,
        }
        if main_anchor is None:
            ax_main.text2D(
                0.99, 0.985, main_note, transform=ax_main.transAxes, **note_style
            )
        else:
            ax_main.annotate(
                main_note,
                xy=tuple(on_screen(main_anchor)[0]),
                xytext=(0.99, 0.985),
                textcoords="axes fraction",
                arrowprops={"arrowstyle": "-", "color": "0.4", "lw": 0.6},
                **note_style,
            )

    # names of slots and objects, each above its highest point on screen
    main_labels = []
    for slot, record in zip(layout.slots, slot_records, strict=True):
        corners_2d = on_screen(_slot_points(slot))
        top = corners_2d[int(np.argmax(corners_2d[:, 1]))]
        main_labels.append((float(top[0]), float(top[1]), record["label"]))
    for record in object_records:
        cx, cy = record["center"]
        if record["shape"] == "ellipsoids":
            zc = (record["z"] + record["z_end"]) / 2.0
            top = on_screen((cx, cy + record["shells_mm"][0][1], zc))[0]
        else:
            corners_2d = on_screen(_object_corners(record))
            top = corners_2d[int(np.argmax(corners_2d[:, 1]))]
        main_labels.append((float(top[0]), float(top[1]), record["name"]))
    panel_x = (
        float(from_panel.transform((0.0, 0.0))[0]),
        float(from_panel.transform((1.0, 1.0))[0]),
    )
    for x2, y2, text, lane in _visible_labels(main_labels, panel_x, 430.0):
        ax_main.annotate(
            text,
            xy=(x2, y2),
            xytext=(0, 9 + 11 * lane),
            textcoords="offset points",
            ha="center",
            va="bottom",
            fontsize=7.5,
            bbox={"facecolor": "white", "alpha": 0.75, "edgecolor": "none", "pad": 0.6},
            arrowprops={"arrowstyle": "-", "color": "0.4", "lw": 0.5},
            zorder=9,
        )

    # axes triad; its arrows have one true length, which gives the scale
    triad = _nice_length(0.4 * half)
    origin_2d = np.asarray(from_panel.transform((0.2, 0.17)), dtype=float)
    centre_2d = on_screen(centre)[0]
    for name, step in (
        ("x", (triad, 0, 0)),
        ("y", (0, triad, 0)),
        ("z", (0, 0, triad)),
    ):
        offset = on_screen(centre + np.asarray(step, dtype=float))[0] - centre_2d
        tip = origin_2d + offset
        ax_main.annotate(
            "",
            xy=tuple(tip),
            xytext=tuple(origin_2d),
            arrowprops={"arrowstyle": "-|>", "color": "0.2", "lw": 1.0},
            annotation_clip=False,
            zorder=8,
        )
        ax_main.annotate(
            name,
            xy=tuple(tip + 0.18 * offset),
            ha="center",
            va="center",
            fontsize=8.5,
            color="0.2",
            annotation_clip=False,
        )
    ax_main.text2D(
        0.02,
        0.01,
        f"x, y, z arrows: {triad:g} mm each (z is the beam axis)",
        transform=ax_main.transAxes,
        ha="left",
        va="bottom",
        fontsize=7.5,
        color="0.25",
    )

    # ---- side view drawing
    draw_side(ax_side, zmap)
    ax_side.set_xlim(side_x0, side_x1)
    ax_side.set_ylim(side_y0, side_y1)
    ax_side.set_aspect("equal", adjustable="box")
    ax_side.set_xlabel("z [mm]")
    ax_side.set_ylabel("y [mm]")
    ax_side.set_title(
        "Side view (y–z), equal scale"
        + (", long empty stretches of z cut out" if cuts else ""),
        fontsize=10,
    )
    ax_side.grid(True, color="0.9", lw=0.5, zorder=0)
    for lo, hi, _ in cuts:
        left, right = zmap(lo), zmap(hi)
        ax_side.axvspan(left, right, facecolor="0.9", edgecolor="none", zorder=0.6)
        for edge in (left, right):
            ax_side.axvline(edge, color="0.55", lw=0.8, ls=(0, (4, 3)), zorder=0.7)
        ax_side.text(
            (left + right) / 2.0,
            0.5,
            f"{hi - lo:.4g} mm not drawn",
            transform=ax_side.get_xaxis_transform(),
            rotation=90,
            ha="center",
            va="center",
            fontsize=7.5,
            color="0.3",
            zorder=5,
        )
    if cuts:
        # ticks at the true z of the source and of every slot and object
        marks = [record["z"] for record in (*slot_records, *object_records)]
        if has_source and kind != "laser":
            marks.append(float(marker[2]))
        ticks: list[tuple[float, str]] = []
        for z in sorted(set(marks)):
            drawn = zmap(z)
            if not ticks or drawn - ticks[-1][0] > 0.09 * (side_x1 - side_x0):
                ticks.append((drawn, f"{z:.5g}"))
        ax_side.set_xticks([drawn for drawn, _ in ticks])
        ax_side.set_xticklabels([text for _, text in ticks])

    label_requests = []
    for record in object_records:
        corners = _object_corners(record)
        label_requests.append(
            (
                zmap((corners[0][2] + corners[-1][2]) / 2.0),
                corners[-1][1],
                record["name"],
            )
        )
    for record in slot_records:
        label_requests.append(
            (zmap(record["z_center"]), record["top_y"], record["label"])
        )
    for zc, anchor_y, text, lane in _visible_labels(
        label_requests, (side_x0, side_x1), 330.0
    ):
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
    if has_source:
        if kind == "laser":
            side_note = label.splitlines()[0]
            if side_arrow is None:
                side_note += " (along x, out of this plane)"
            side_anchor = (
                (zmap(float(marker[2])), float(marker[1]))
                if side_arrow is None
                else (zmap(side_arrow[0][0]), side_arrow[0][1])
            )
        else:
            side_note = f"{label}\nz = {marker[2]:.4g} mm"
            side_anchor = (zmap(float(marker[2])), float(marker[1]))
        ax_side.annotate(
            side_note,
            xy=side_anchor,
            xytext=(0.02, 0.97),
            textcoords="axes fraction",
            ha="left",
            va="top",
            fontsize=7.8,
            bbox={
                "facecolor": "white",
                "alpha": 0.9,
                "edgecolor": SOURCE_COLOR,
                "pad": 2.0,
            },
            arrowprops={"arrowstyle": "-", "color": "0.4", "lw": 0.6},
            zorder=8,
        )

    # ---- zoom on the thin slot, again at one scale for z and y
    if ax_zoom is not None and zoom_record is not None:
        zs = [p[0] for p in zoom_record["side_envelope"]]
        thick = max(zs) - min(zs)
        tall = zoom_record["top_y"] - zoom_record["bottom_y"]
        window_y = min(1.3 * tall, ZOOM_THICKNESSES * thick)
        window_z = 1.45 * window_y
        zoom_z = (min(zs) + max(zs)) / 2.0
        zoom_y = (zoom_record["top_y"] + zoom_record["bottom_y"]) / 2.0
        zoom_x0, zoom_x1 = zoom_z - window_z / 2.0, zoom_z + window_z / 2.0
        zoom_y0, zoom_y1 = zoom_y - window_y / 2.0, zoom_y + window_y / 2.0
        draw_side(ax_zoom, float)
        ax_zoom.set_xlim(zoom_x0, zoom_x1)
        ax_zoom.set_ylim(zoom_y0, zoom_y1)
        ax_zoom.set_aspect("equal", adjustable="box")
        ax_zoom.ticklabel_format(useOffset=False)
        ax_zoom.set_xlabel("z [mm]")
        ax_zoom.set_ylabel("y [mm]")
        ax_zoom.set_title(f"Zoom on {zoom_record['name']}, equal scale", fontsize=10)
        ax_zoom.grid(True, color="0.9", lw=0.5, zorder=0)
        dims = device_info[zoom_record["device"]]
        zoom_note = (
            f"{zoom_record['device']}\n"
            f"{dims['l_x'] * MM:g} × {dims['l_y'] * MM:g} × {dims['l_z'] * MM:g} mm "
            "(x × y × z)"
        )
        if window_y < tall:
            zoom_note += f"\n{window_y:.3g} mm of its {tall:.4g} mm height shown"
        ax_zoom.text(
            0.02,
            0.97,
            zoom_note,
            transform=ax_zoom.transAxes,
            ha="left",
            va="top",
            fontsize=7.8,
            bbox={"facecolor": "white", "alpha": 0.9, "edgecolor": "0.6", "pad": 2.0},
            zorder=8,
        )
        # where the zoom lies in the side view
        box_x0, box_x1 = zmap(zoom_x0), zmap(zoom_x1)
        ax_side.add_patch(
            mpatches.Rectangle(
                (box_x0, zoom_y0),
                box_x1 - box_x0,
                zoom_y1 - zoom_y0,
                fill=False,
                edgecolor="0.3",
                lw=0.8,
                ls=":",
                zorder=7,
            )
        )
        for corner_x, panel_x_ in ((box_x0, 0.0), (box_x1, 1.0)):
            figure.add_artist(
                mpatches.ConnectionPatch(
                    xyA=(corner_x, zoom_y0),
                    coordsA=ax_side.transData,
                    xyB=(panel_x_, 1.0),
                    coordsB=ax_zoom.transAxes,
                    color="0.55",
                    lw=0.6,
                    ls=":",
                )
            )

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
        source_label = "laser focus" if source_geom["kind"] == "laser" else "source"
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
    if side_axis or main_axis is not None:
        handles.append(
            Line2D(
                [0],
                [0],
                color=AXIS_COLOR,
                lw=0.8,
                ls="-.",
                label="nominal beam axis (no particle is simulated)",
            )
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
