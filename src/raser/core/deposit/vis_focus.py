"""Where an off-screen Geant4 view looks and how far it zooms in.

The helpers here read a `Layout` and a world size, and write the Geant4 UI
commands that frame the slots and objects of the setup. They import no
Geant4 bindings, so a test needs no Geant4 installation.
"""

from __future__ import annotations

import math
from collections.abc import Mapping
from typing import Any
from urllib.parse import quote

from .along_beam import Layout
from .along_beam import PlacedObject
from .along_beam import PlacedSlot
from .simulate_deposits import world_half_side

# White background of the off-screen picture.
BACKGROUND_RGB = (1.0, 1.0, 1.0)
# Viewing angles [degree], a clear oblique view of the setup.
VIEWPOINT_THETA_PHI = (70.0, 25.0)
# Facets of a circle: the ends of a tube, the rim of a hole.
LINE_SEGMENTS_PER_CIRCLE = 36
# The part of the picture the apparatus takes.
TARGET_FILL = 0.68
# Bounds of the zoom, loose enough for a 1 mm device seen from 1 m away.
MIN_ZOOM = 1.0
MAX_ZOOM = 20000.0


def object_volume_name(name: str) -> str:
    """The name of the Geant4 logical volume of the object `name`.

    A Geant4 UI command splits its parameters at spaces and reads the name
    `all` as every volume, so the volume name is `name` with every character
    other than a letter, a digit, `_`, `.`, `-` and `~` written as `%XX`
    (UTF-8 bytes), and `all` is written as `%61%6C%6C`. A plain name stays
    as it is; two different names never give the same volume name.
    """
    volume = quote(name, safe="")
    if volume == "all":
        return "".join(f"%{byte:02X}" for byte in name.encode())
    return volume


def object_volume_names(layout: Layout) -> dict[str, str]:
    """The logical-volume name of every object of `layout`, by object name.

    A volume name equal to a slot name or to `world` would make the steps
    in the object count as steps in that slot, or hide the object with the
    world: a ValueError.
    """
    geant4_volumes(layout)
    return {item.name: object_volume_name(item.name) for item in layout.objects}


def geant4_volumes(
    layout: Layout, objects: Mapping[str, Any] | None = None
) -> dict[str, str | None]:
    """Every logical volume Geant4 builds for `layout`, by its name, with the
    slot or object it belongs to.

    The volumes are `world`, each slot, the metal layers of a slot
    (`<slot>:<layer>`), the volume of each object (`object_volume_name`) and,
    for an `objects[name]` of shape "ellipsoids", its inner shells
    (`<object volume>.shell<index>`, built by
    `geant4/detector_construction.py`). A slot and an object, inner shells
    included, belong to themselves; `world` and the metal layers belong to
    none (None). Two volumes of the same name would put the steps of one in
    the other, or let a command select both: a ValueError.
    """
    table = objects or {}
    volumes: dict[str, str | None] = {"world": None}
    labels = {"world": "the world"}

    def add(volume: str, owner: str | None, label: str, kind: str) -> None:
        if volume in volumes:
            raise ValueError(
                f"{label} would be the Geant4 volume {volume!r}, which is "
                f"also {labels[volume]}; rename the {kind}"
            )
        volumes[volume] = owner
        labels[volume] = label

    for slot in layout.slots:
        add(slot.name, slot.name, f"slot {slot.name!r}", "slot")
        for volume, layer in slot.metal_volumes():
            add(volume, None, f"metal layer {layer.name!r} of slot {slot.name!r}", "slot")
    for item in layout.objects:
        volume = object_volume_name(item.name)
        add(volume, item.name, f"object {item.name!r}", "object")
        body = table.get(item.name) or {}
        if body.get("shape") == "ellipsoids":
            for index in range(1, len(body.get("shells") or ())):
                add(
                    f"{volume}.shell{index}",
                    item.name,
                    f"shell {index} of object {item.name!r}",
                    "object",
                )
    return volumes


def _wireframe_names(
    layout: Layout, objects: Mapping[str, Any] | None
) -> list[str]:
    """Every logical volume of the objects of `layout`, inner shells
    included, as `geant4_volumes` names them."""
    names = {item.name for item in layout.objects}
    return [
        volume
        for volume, owner in geant4_volumes(layout, objects).items()
        if owner in names
    ]


def _positive_finite(value: float, name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{name} must be a positive finite number, not {value!r}")
    result = float(value)
    if not math.isfinite(result) or result <= 0:
        raise ValueError(f"{name} must be a positive finite number, not {value!r}")
    return result


def apparatus_bounds(
    layout: Layout | None,
) -> tuple[tuple[float, float, float], tuple[float, float, float]] | None:
    """The axis-aligned bounds [um] of the slots and objects of `layout`.

    Each slot and object spans its offset plus or minus half its side along
    x and y, and its front face to that face plus its thickness along z.
    The source-to-first-slot gap is not an item, so the bounds leave it out.
    None when there is no item to bound.
    """
    if layout is None or (not layout.slots and not layout.objects):
        return None

    mins = [math.inf, math.inf, math.inf]
    maxs = [-math.inf, -math.inf, -math.inf]
    items: list[PlacedObject | PlacedSlot] = [*layout.slots, *layout.objects]
    for item in items:
        extents = (
            (item.offset[0] - item.side[0] / 2.0, item.offset[0] + item.side[0] / 2.0),
            (item.offset[1] - item.side[1] / 2.0, item.offset[1] + item.side[1] / 2.0),
            (item.z, item.z + item.thickness),
        )
        for axis, (lower, upper) in enumerate(extents):
            mins[axis] = min(mins[axis], float(lower))
            maxs[axis] = max(maxs[axis], float(upper))
    return (mins[0], mins[1], mins[2]), (maxs[0], maxs[1], maxs[2])


def scene_radius_um(
    layout: Layout | None,
    world_half_side_um: float | None = None,
) -> float | None:
    """Bounding-sphere radius [um] of the visible Geant4 scene before zooming.

    With the world box invisible, Geant4's scene extent covers the placed
    slots and objects together with the coordinate axes added at the origin
    (0, 0, 0) by `vis.mac` (approximated here as the origin point, which is
    accurate to within a few percent even when the apparatus is near z = 0).
    When `world_half_side_um` is given, it must be positive and finite, and
    the radius is capped at the world sphere `sqrt(3) * world_half_side_um`.
    """
    if world_half_side_um is not None:
        world_half_side_um = _positive_finite(
            world_half_side_um, "world_half_side_um"
        )
    bounds = apparatus_bounds(layout)
    if bounds is None:
        return None
    lower, upper = bounds
    scene_lower = (min(lower[0], 0.0), min(lower[1], 0.0), min(lower[2], 0.0))
    scene_upper = (max(upper[0], 0.0), max(upper[1], 0.0), max(upper[2], 0.0))
    radius = 0.5 * math.hypot(
        scene_upper[0] - scene_lower[0],
        scene_upper[1] - scene_lower[1],
        scene_upper[2] - scene_lower[2],
    )
    if world_half_side_um is not None:
        radius = min(radius, math.sqrt(3.0) * world_half_side_um)
    return radius


def camera_focus(
    layout: Layout | None,
    world_half_side_um: float | None = None,
    *,
    fill: float = TARGET_FILL,
    min_zoom: float = MIN_ZOOM,
    max_zoom: float = MAX_ZOOM,
) -> tuple[tuple[float, float, float], float]:
    """The target point [um] and the zoom that frame the apparatus.

    The target point is the centre of `apparatus_bounds`; the zoom scales
    the radius of the bounding sphere of the apparatus so that it fills
    `fill` of the visible scene sphere (the apparatus together with the
    origin axes, with the world invisible). Clamped to `[min_zoom, max_zoom]`.
    Non-positive or non-finite `world_half_side_um`, `fill`, `min_zoom`, or
    `max_zoom` raise `ValueError`. With no bounds or a zero-radius apparatus,
    the zoom stays at `min_zoom`.
    """
    fill = _positive_finite(fill, "fill")
    min_zoom = _positive_finite(min_zoom, "min_zoom")
    max_zoom = _positive_finite(max_zoom, "max_zoom")
    if min_zoom > max_zoom:
        raise ValueError(f"min_zoom ({min_zoom}) must not exceed max_zoom ({max_zoom})")
    if world_half_side_um is not None:
        world_half_side_um = _positive_finite(
            world_half_side_um, "world_half_side_um"
        )

    bounds = apparatus_bounds(layout)
    if bounds is None:
        return (0.0, 0.0, 0.0), min_zoom
    lower, upper = bounds
    center = (
        (lower[0] + upper[0]) / 2.0,
        (lower[1] + upper[1]) / 2.0,
        (lower[2] + upper[2]) / 2.0,
    )
    radius = 0.5 * math.hypot(
        upper[0] - lower[0], upper[1] - lower[1], upper[2] - lower[2]
    )
    if radius <= 0:
        return center, min_zoom
    extent = scene_radius_um(layout, world_half_side_um)
    if extent is None or extent <= 0:
        return center, min_zoom
    raw_zoom = fill * extent / radius
    zoom = min(max_zoom, max(min_zoom, raw_zoom))
    return center, zoom


def offscreen_focus_commands(
    layout: Layout | None,
    world_half_side_um: float | None = None,
    *,
    gdml: bool = False,
    objects: Mapping[str, Any] | None = None,
) -> list[str]:
    """The Geant4 UI commands of a white, focused off-screen view.

    Run them after the macros that draw the volume. Auxiliary edges stay
    off: on a box with a hole they draw a fan of lines from the hole to the
    corners. For `gdml_import`, only the white background and the circle
    facets are applied; the viewpoint and zoom stay those of the macro run
    before.
    For standard setups, the world box is kept hidden by name, every object
    of `layout` is drawn as a wireframe (its volumes as `geant4_volumes`
    lists them, the shell volumes of an `objects[name]` of shape
    "ellipsoids" included), so that it hides neither the slots inside it nor
    the tracks that cross it, the oblique viewpoint is set, and `targetPoint` /
    `zoomTo` frame the apparatus. The wireframe is set here and not when the
    geometry is built, so that a view with a window keeps the style of its
    own macro.
    """
    background = " ".join(f"{value:g}" for value in BACKGROUND_RGB)
    commands = [
        f"/vis/viewer/set/background {background}",
        f"/vis/viewer/set/lineSegmentsPerCircle {LINE_SEGMENTS_PER_CIRCLE}",
    ]
    if gdml:
        return commands
    commands.insert(1, "/vis/geometry/set/visibility world 0 false")
    if layout is not None:
        commands += [
            f"/vis/geometry/set/forceWireframe {volume} 0 true"
            for volume in _wireframe_names(layout, objects)
        ]
    commands.append(
        "/vis/viewer/set/viewpointThetaPhi "
        f"{VIEWPOINT_THETA_PHI[0]:g} {VIEWPOINT_THETA_PHI[1]:g}"
    )
    bounds = apparatus_bounds(layout)
    if bounds is not None:
        center, zoom = camera_focus(layout, world_half_side_um)
        commands.append(
            f"/vis/viewer/set/targetPoint {center[0]:.6g} {center[1]:.6g} "
            f"{center[2]:.6g} um"
        )
        commands.append(f"/vis/viewer/zoomTo {zoom:.6g}")
    return commands


def world_half_side_for_vis(
    layout: Layout | None, g4_dic: Mapping[str, Any]
) -> float | None:
    """Half the side [um] of the world of a standard setup. None with no
    layout, and under `gdml_import`, whose view keeps the zoom of
    `vis_pcb.mac` and reads no world size."""
    if layout is None or g4_dic.get("geant4_model") == "gdml_import":
        return None
    return float(world_half_side(layout, dict(g4_dic)))
