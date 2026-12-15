"""Where the items of a g4setup lie along the beam, in the coordinates of the
Geant4 world.

The key "along_beam" of a g4setup is a column that starts at "source". The
column starts at the world origin and extends along world +z. Every
item takes its length along z: a gap its width, an object its thickness, a slot
the thickness of its device, a list of items side by side the thickest of
them; the front face of an item is at the sum of the lengths before it. Reading
this imports no Geant4.
"""

from __future__ import annotations

import math
from collections.abc import Mapping
from dataclasses import dataclass
from functools import cached_property
from numbers import Real
from typing import Literal
from urllib.parse import quote

import numpy as np

from raser.core.device.build_device import MetalLayer

from .deposits import EventDeposits, primary_direction

# (cos, sin) of the rotations about z that a slot may have [degree].
ROTATIONS = {0: (1, 0), 90: (0, 1), 180: (-1, 0), 270: (0, -1)}
FACINGS = ("upstream", "downstream")
# Colour of a slot that gives none.
SLOT_COLOUR = (1.0, 0.1, 0.8)

_SLOT_KEYS = {"slot", "facing", "offset", "rotation_x", "rotation_y", "rotation_z", "colour"}
# A tilt about x or y is below this in magnitude [degree].
MAX_TILT = 90.0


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


def ellipsoid_shell_volume_name(volume: str, index: int) -> str:
    """The name of the Geant4 logical volume of inner shell `index` (>= 1)
    of an ellipsoid object whose outer volume is `volume`."""
    return f"{volume}.shell{index}"


def _turn(angle: float) -> tuple[float, float]:
    """(cos, sin) of `angle` [degree]; exact for 0."""
    if angle == 0:
        return (1.0, 0.0)
    radians = math.radians(angle)
    return (math.cos(radians), math.sin(radians))


def pose(rotation_x: float, rotation_y: float, rotation_z: int, facing: str):
    """The active rotation of a device, as rows of a 3x3 matrix:
    Rz(rotation_z) Ry(rotation_y) Rx(rotation_x) F, where F turns the device
    about y by 180 degrees if it faces downstream. A vector of the device,
    from the centre of the slot, times this is the vector in the world."""
    cz, sz = ROTATIONS[rotation_z]
    cy, sy = _turn(rotation_y)
    cx, sx = _turn(rotation_x)
    rz = ((cz, -sz, 0.0), (sz, cz, 0.0), (0.0, 0.0, 1.0))
    ry = ((cy, 0.0, sy), (0.0, 1.0, 0.0), (-sy, 0.0, cy))
    rx = ((1.0, 0.0, 0.0), (0.0, cx, -sx), (0.0, sx, cx))
    f = 1.0 if facing == "upstream" else -1.0
    matrix = ((f, 0.0, 0.0), (0.0, 1.0, 0.0), (0.0, 0.0, f))
    for left in (rx, ry, rz):
        matrix = _product(left, matrix)
    return matrix


def _product(a, b):
    return tuple(
        tuple(sum(a[i][k] * b[k][j] for k in range(3)) for j in range(3)) for i in range(3)
    )


def _extent(matrix, sizes) -> tuple[float, float, float]:
    """Full width [um] along x, y and z of the world of a box of `sizes`
    turned by `matrix`."""
    return tuple(sum(abs(matrix[i][j]) * sizes[j] for j in range(3)) for i in range(3))
_OBJECT_KEYS = {"object", "offset"}
_COMPOSITION_KEYS = ("elements", "mass_fractions", "nist")
_MATERIAL_KEYS = {"density", "I_eV", *_COMPOSITION_KEYS}
_MASS_FRACTION_SUM_TOL = 1e-12
BUILTIN_DEVICE_MATERIALS = frozenset(("Diamond", "SiC"))


@dataclass(frozen=True)
class PlacedObject:
    """An object of the g4setup in the column. z is its front face [um],
    offset the x and y of its centre, side its full width along x and y."""

    name: str
    z: float
    offset: tuple[float, float]
    thickness: float
    side: tuple[float, float]


@dataclass(frozen=True)
class PlacedSlot:
    """A slot of the column holding a device of the sizes l_x, l_y, l_z
    [um] and optional front and back metal layers.

    The slot is a box enclosing the device's active layer (between local z = 0
    and l_z) together with any front and back metal layers. It is turned about its centre by
    `pose`: rotation_x, rotation_y [degree], below 90 in magnitude, then
    rotation_z; facing "downstream" turns the device about y, so that its
    front face is the one downstream. z is where the turned box begins in
    the column; its centre is at offset, z + thickness / 2.
    """

    name: str
    z: float
    offset: tuple[float, float]
    facing: str
    rotation_z: int
    colour: tuple[float, float, float]
    l_x: float
    l_y: float
    l_z: float
    rotation_x: float = 0.0
    rotation_y: float = 0.0
    front_layers: tuple[MetalLayer, ...] = ()
    back_layers: tuple[MetalLayer, ...] = ()

    def metal_volumes(self):
        """Volume names and layers, with layer centres in device coordinates."""
        for layer in (*self.front_layers, *self.back_layers):
            yield f"{self.name}:{layer.name}", layer

    @cached_property
    def _front_thickness(self) -> float:
        return sum(layer.size[2] for layer in self.front_layers)

    @cached_property
    def _back_thickness(self) -> float:
        return sum(layer.size[2] for layer in self.back_layers)

    @cached_property
    def _local_centre_z(self) -> float:
        return (self.l_z + self._back_thickness - self._front_thickness) / 2

    @cached_property
    def matrix(self):
        return pose(self.rotation_x, self.rotation_y, self.rotation_z, self.facing)

    @property
    def tilted(self) -> bool:
        return self.rotation_x != 0 or self.rotation_y != 0

    @property
    def _sizes(self) -> tuple[float, float, float]:
        return (self.l_x, self.l_y, self.l_z + self._front_thickness + self._back_thickness)

    @cached_property
    def _centre(self) -> tuple[float, float, float]:
        return (self.offset[0], self.offset[1], self.z + self.thickness / 2)

    @property
    def thickness(self) -> float:
        """The length [um] of the turned slot along z."""
        return _extent(self.matrix, self._sizes)[2]

    @property
    def front(self) -> tuple[float, float, float]:
        """The point P of the face z = 0 of the device, its middle, in the
        world [um]."""
        return self.to_world(self.l_x / 2, self.l_y / 2, 0.0)

    @property
    def side(self) -> tuple[float, float]:
        """Full width of the turned slot along x and y of the world [um]."""
        extent = _extent(self.matrix, self._sizes)
        return (extent[0], extent[1])

    @property
    def active_z(self) -> tuple[float, float]:
        """The z range [um] of the active layer in the world, of a slot that
        is not tilted; a tilted layer has no z range of its own (ValueError)."""
        if self.tilted:
            raise ValueError(f"slot {self.name!r} is tilted: its active layer has no z range")
        ends = sorted((self.front[2], self.to_world(self.l_x / 2, self.l_y / 2, self.l_z)[2]))
        return (ends[0], ends[1])

    def to_world(self, x: float, y: float, z: float) -> tuple[float, float, float]:
        """The point (x, y, z) [um] of the coordinates of the device in the
        world."""
        a = (x - self.l_x / 2, y - self.l_y / 2, z - self._local_centre_z)
        m, c = self.matrix, self._centre
        return tuple(c[i] + sum(m[i][j] * a[j] for j in range(3)) for i in range(3))

    def to_device(self, x: float, y: float, z: float) -> tuple[float, float, float]:
        """The point (x, y, z) [um] of the world in the coordinates of the
        device: the inverse of `to_world`."""
        m, c = self.matrix, self._centre
        d = (x - c[0], y - c[1], z - c[2])
        a = [sum(m[j][i] * d[j] for j in range(3)) for i in range(3)]
        return (a[0] + self.l_x / 2, a[1] + self.l_y / 2, a[2] + self._local_centre_z)

    def crossing(self, point, direction) -> tuple[float, float]:
        """Where the line point + s * direction (world [um]) crosses the
        front (device z = 0) and the back (device z = l_z) of the active
        layer: the two values of s. ValueError if the line runs along the
        layer."""
        m = self.matrix
        start = self.to_device(*point)
        along = sum(m[j][2] * direction[j] for j in range(3))
        if along == 0:
            raise ValueError(f"the line runs along the active layer of slot {self.name!r}")
        return (-start[2] / along, (self.l_z - start[2]) / along)


@dataclass(frozen=True)
class PrimaryProjection:
    """A launch direction in device axes and its dimensionless slopes, if defined."""

    status: Literal["ok", "directionless", "grazing"]
    track_id: int | None
    local_direction: tuple[float, float, float] | None = None
    slope_x: float | None = None
    slope_y: float | None = None
    forward: bool | None = None


def project_primary(
    slot: PlacedSlot, direction, track_id: int | None = None
) -> PrimaryProjection:
    """Project a world unit direction with the transpose of the slot rotation."""
    world = primary_direction(direction)
    if world is None:
        return PrimaryProjection("directionless", track_id)
    x, y, z = (sum(row[i] * d for row, d in zip(slot.matrix, world)) for i in range(3))
    if abs(z) <= 1e-12:
        return PrimaryProjection("grazing", track_id, (x, y, z))
    return PrimaryProjection("ok", track_id, (x, y, z), x / z, y / z, z > 0)


def project_primaries(
    slot: PlacedSlot, event: EventDeposits | None
) -> tuple[PrimaryProjection, ...] | None:
    """Keep every primary in launch order. None denotes absent truth columns."""
    if event is None or event.check_primaries() is None:
        return None
    dx, dy, dz = event.primary_dx, event.primary_dy, event.primary_dz
    assert dx is not None and dy is not None and dz is not None
    ids = event.primary_track_id
    return tuple(
        project_primary(slot, direction, None if ids is None else ids[i])
        for i, direction in enumerate(zip(dx, dy, dz, strict=True))
    )


def single_primary_slope(
    slot: PlacedSlot, event: EventDeposits | None
) -> tuple[float, float, bool, tuple[float, float, float]]:
    """Return dx/dz, dy/dz, forward and local direction for one valid primary."""
    projections = project_primaries(slot, event)
    if not projections:
        raise ValueError("missing primary direction truth")
    if len(projections) != 1:
        raise ValueError(f"multi_primary event has {len(projections)} primaries")
    (one,) = projections
    if one.status != "ok":
        raise ValueError(f"primary slope undefined: {one.status}")
    assert one.slope_x is not None and one.slope_y is not None
    assert one.forward is not None and one.local_direction is not None
    return one.slope_x, one.slope_y, one.forward, one.local_direction


@dataclass(frozen=True)
class Layout:
    """The items of an along_beam column. `objects` and `slots` are in the
    order of the column; length is the length of the column [um]."""

    objects: tuple[PlacedObject, ...]
    slots: tuple[PlacedSlot, ...]
    length: float

    @property
    def reach(self) -> float:
        """The farthest an item reaches from the axis along x or y [um]: the
        offset of its centre and half its width."""
        reach = 0.0
        items: list[PlacedObject | PlacedSlot] = [*self.objects, *self.slots]
        for item in items:
            reach = max(
                reach,
                abs(item.offset[0]) + item.side[0] / 2,
                abs(item.offset[1]) + item.side[1] / 2,
            )
        return reach

    def slot(self, name: str) -> PlacedSlot:
        for slot in self.slots:
            if slot.name == name:
                return slot
        raise KeyError(name)


def objects_of(g4setup: Mapping) -> dict[str, dict]:
    """The objects of the g4setup by name."""
    return dict(g4setup.get("objects") or {})


def object_thickness(body: Mapping) -> float:
    """The length [um] an object takes along z: size[2] of a "box", the
    length of a "tube", or twice the outermost z semi-axis of "ellipsoids"."""
    if body["shape"] == "ellipsoids":
        return 2.0 * float(body["shells"][0]["semi_axes"][2])
    return float(body["size"][2] if body["shape"] == "box" else body["length"])


def object_side(body: Mapping) -> tuple[float, float]:
    """The full width [um] of an object along x and y: size[0] and size[1] of
    a "box", twice the outer_radius of a "tube", or twice the outermost x and
    y semi-axes of "ellipsoids"."""
    if body["shape"] == "box":
        return (float(body["size"][0]), float(body["size"][1]))
    if body["shape"] == "ellipsoids":
        a, b, _ = body["shells"][0]["semi_axes"]
        return (2.0 * float(a), 2.0 * float(b))
    return (2.0 * float(body["outer_radius"]), 2.0 * float(body["outer_radius"]))


def ellipsoid_path_lengths(body: Mapping, x: float, y: float) -> np.ndarray:
    """Material lengths [um] from outside in along z through (x, y) [um]
    relative to the center of a validated ellipsoids object."""
    chords = []
    for shell in body["shells"]:
        a, b, c = map(float, shell["semi_axes"])
        radius = min(1.0, math.hypot(x / a, y / b))
        chords.append(2.0 * c * math.sqrt((1.0 - radius) * (1.0 + radius)))
    return np.array(chords) - np.array([*chords[1:], 0.0])


def _is_positive_finite(value: object) -> bool:
    if isinstance(value, bool) or not isinstance(value, Real):
        return False
    try:
        return 0.0 < float(value) < math.inf
    except OverflowError:
        return False


def check_materials(g4setup: Mapping) -> None:
    """Validate composition, density, and optional excitation energy without Geant4."""
    materials = g4setup.get("materials")
    if materials is not None and not isinstance(materials, Mapping):
        raise ValueError("materials of g4setup must be a mapping")
    for name, material in (materials or {}).items():
        if not isinstance(name, str) or not name.strip():
            raise ValueError(
                f"invalid material name {name!r}: expected a non-empty string"
            )
        if name in BUILTIN_DEVICE_MATERIALS:
            raise ValueError(
                f"material {name!r} conflicts with a built-in device material name"
            )
        if not isinstance(material, Mapping):
            raise ValueError(f"material {name!r} must be a mapping")
        unknown = set(material) - _MATERIAL_KEYS
        if unknown:
            raise ValueError(
                f"material {name!r} has unknown keys {sorted(unknown, key=repr)}"
            )
        if "density" not in material:
            raise ValueError(f"material {name!r} is missing required key 'density'")
        if not _is_positive_finite(material["density"]):
            raise ValueError(
                f"density of material {name!r} must be positive and finite"
            )
        if "I_eV" in material and not _is_positive_finite(material["I_eV"]):
            raise ValueError(f"I_eV of material {name!r} must be positive and finite")
        choices = [key for key in _COMPOSITION_KEYS if key in material]
        if len(choices) != 1:
            raise ValueError(
                f"material {name!r} requires exactly one of 'elements', 'mass_fractions' and 'nist'"
            )
        key = choices[0]
        composition = material[key]
        if key == "nist":
            if not isinstance(composition, str) or not composition.strip():
                raise ValueError(
                    f"material {name!r}: 'nist' must be a non-empty Geant4 NIST material name"
                )
            continue
        if not isinstance(composition, Mapping) or not composition:
            raise ValueError(f"material {name!r} has no {key}")
        for symbol, share in composition.items():
            if not isinstance(symbol, str) or not symbol.strip():
                raise ValueError(
                    f"element symbol {symbol!r} in material {name!r} must be a non-empty string"
                )
            if not _is_positive_finite(share):
                kind = "mass fraction" if key == "mass_fractions" else "element share"
                raise ValueError(
                    f"{kind} of {symbol!r} in material {name!r} must be positive and finite"
                )
        if key == "mass_fractions":
            try:
                total = math.fsum(composition.values())
            except OverflowError:
                total = math.inf
            if abs(total - 1.0) > _MASS_FRACTION_SUM_TOL:
                raise ValueError(
                    f"mass_fractions of material {name!r} sum to {total:.15g}, must equal 1"
                )
            if any(fraction > 1.0 for fraction in composition.values()):
                raise ValueError(
                    f"each mass fraction of material {name!r} must be at most 1"
                )


def _check_object_material(material: object, materials: Mapping, label: str) -> None:
    if not isinstance(material, str) or (
        material not in materials and not material.startswith("G4_")
    ):
        raise ValueError(f"unknown material {material!r} for {label}")


def _check_shells(name: str, shells: object, materials: Mapping) -> None:
    if not isinstance(shells, (list, tuple)) or not shells:
        raise ValueError(f"object {name!r} needs at least one shell")
    outer = None
    for index, shell in enumerate(shells):
        label = f"shell {index} of object {name!r}"
        if not isinstance(shell, Mapping):
            raise ValueError(f"{label} must be a mapping")
        for key in ("semi_axes", "material"):
            if key not in shell:
                raise ValueError(f"{label} is missing required key {key!r}")
        axes = shell["semi_axes"]
        if (
            not isinstance(axes, (list, tuple))
            or len(axes) != 3
            or not all(
                _is_positive_finite(axis) and math.isfinite(2.0 * float(axis))
                for axis in axes
            )
        ):
            raise ValueError(
                f"semi_axes of {label} must be three positive finite lengths with finite diameters"
            )
        if outer is not None and not all(a < b for a, b in zip(axes, outer)):
            raise ValueError(f"{label} is not strictly inside shell {index - 1}")
        _check_object_material(shell["material"], materials, label)
        outer = axes


def check_objects(g4setup: Mapping) -> None:
    """Validate object dimensions, shell containment and material references."""
    materials = g4setup.get("materials") or {}
    objects = g4setup.get("objects")
    if objects is not None and not isinstance(objects, Mapping):
        raise ValueError("objects of g4setup must be a mapping")
    for name, body in (objects or {}).items():
        if not isinstance(body, Mapping):
            raise ValueError(f"object {name!r} must be a mapping")
        shape = body.get("shape")
        if shape == "ellipsoids":
            _check_shells(name, body.get("shells"), materials)
            continue
        if shape not in ("box", "tube"):
            raise ValueError(
                f"object {name!r} has unknown shape {shape!r}: expected 'box', 'tube' or 'ellipsoids'"
            )
        required = ("size",) if shape == "box" else ("outer_radius", "length")
        for key in (*required, "material"):
            if key not in body:
                raise ValueError(f"object {name!r} is missing required key {key!r}")
        if shape == "box":
            if len(body["size"]) != 3:
                raise ValueError(f"size of object {name!r} is not [x, y, z]")
            dimensions = list(body["size"])
        else:
            dimensions = [body["outer_radius"], body["length"]]
        if "hole" in body:
            dimensions.append(body["hole"])
        if not all(_is_positive_finite(value) for value in dimensions):
            raise ValueError(
                f"dimensions of object {name!r} must be positive and finite"
            )
        if shape == "box" and "hole" in body:
            if body["hole"] >= min(body["size"][0], body["size"][1]) / 2:
                raise ValueError(
                    f"hole radius ({body['hole']} um) of object {name!r} "
                    "must be less than half of x and y sizes"
                )
        if shape == "tube":
            inner = body.get("inner_radius", 0)
            if not (
                isinstance(inner, Real)
                and not isinstance(inner, bool)
                and inner == 0
                or _is_positive_finite(inner)
            ):
                raise ValueError(
                    f"inner_radius of object {name!r} must be non-negative and finite"
                )
            if inner >= body["outer_radius"]:
                raise ValueError(
                    f"inner_radius ({inner} um) of object {name!r} "
                    f"must be less than outer_radius ({body['outer_radius']} um)"
                )
        _check_object_material(body["material"], materials, f"object {name!r}")


def slot_names(g4setup: Mapping) -> list[str]:
    """The slots of the along_beam column in the order of the column, after
    the checks of `parse_along_beam` that need no device."""
    return [slot["slot"] for _, slot in _structure(g4setup)[1]]


def parse_along_beam(g4setup: Mapping, devices: Mapping) -> Layout:
    """The positions of the items of the column along_beam of the g4setup,
    with the devices of its slots.

    devices maps the name of every slot to its device, which gives l_x, l_y
    and l_z. A column that does not start with "source", a negative gap, an
    object that the g4setup does not have, a name twice, a facing that is not
    "upstream" or "downstream", a rotation_z that is not 0, 90, 180 or 270,
    a rotation_x or rotation_y not below 90 degrees in magnitude,
    items side by side that overlap, and slots that are not the devices are
    errors (ValueError).
    """
    steps, slots = _structure(g4setup)
    placed = [slot["slot"] for _, slot in slots]
    if sorted(placed) != sorted(devices):
        raise ValueError(
            f"the g4setup places {placed}, the devices are {list(devices)}"
        )
    table = objects_of(g4setup)
    materials = g4setup.get("materials") or {}
    volume_names = {"world", *placed}
    for name, body in table.items():
        volume = object_volume_name(name)
        volume_names.add(volume)
        if body.get("hole"):
            volume_names.update((volume + "box", volume + "hole"))
    z = 0.0
    objects: list[PlacedObject] = []
    slot_items: list[PlacedSlot] = []
    for step in steps:
        if isinstance(step, float):
            z += step
            continue
        members: list[PlacedObject | PlacedSlot] = []
        for item in step:
            offset = _offset(item)
            if "slot" in item:
                device = devices[item["slot"]]
                layers = getattr(device, "metal_layers", None) or {}
                slot = PlacedSlot(
                    name=item["slot"],
                    z=z,
                    offset=offset,
                    facing=item.get("facing", "upstream"),
                    rotation_z=int(item.get("rotation_z", 0)),
                    rotation_x=float(item.get("rotation_x", 0)),
                    rotation_y=float(item.get("rotation_y", 0)),
                    colour=_colour(item),
                    l_x=float(device.l_x),
                    l_y=float(device.l_y),
                    l_z=float(device.l_z),
                    front_layers=layers.get("front", ()),
                    back_layers=layers.get("back", ()),
                )
                for name, layer in slot.metal_volumes():
                    if name in volume_names:
                        raise ValueError(f"metal volume name {name!r} collides with another volume")
                    if layer.material not in materials and not layer.material.startswith("G4_"):
                        raise ValueError(f"unknown material {layer.material!r} for metal volume {name!r}")
                    volume_names.add(name)
                members.append(slot)
            else:
                body = table[item["object"]]
                members.append(
                    PlacedObject(
                        name=item["object"],
                        z=z,
                        offset=offset,
                        thickness=object_thickness(body),
                        side=object_side(body),
                    )
                )
        _no_overlap(members)
        for member in members:
            if isinstance(member, PlacedSlot):
                slot_items.append(member)
            else:
                objects.append(member)
        z += max(member.thickness for member in members)
    return Layout(tuple(objects), tuple(slot_items), z)


def _colour(item: Mapping) -> tuple[float, float, float]:
    red, green, blue = item.get("colour", SLOT_COLOUR)
    return (float(red), float(green), float(blue))


def _offset(item: Mapping) -> tuple[float, float]:
    offset = item.get("offset", [0, 0])
    if len(offset) != 2:
        raise ValueError(f"offset {offset} of {item} is not [x, y]")
    return (float(offset[0]), float(offset[1]))


def _no_overlap(members: list[PlacedObject | PlacedSlot]) -> None:
    for first in range(len(members)):
        for second in range(first + 1, len(members)):
            a, b = members[first], members[second]
            if (
                abs(a.offset[0] - b.offset[0]) < (a.side[0] + b.side[0]) / 2
                and abs(a.offset[1] - b.offset[1]) < (a.side[1] + b.side[1]) / 2
            ):
                raise ValueError(
                    f"side-by-side items overlap: {a.name!r} and {b.name!r}"
                )


def _structure(g4setup: Mapping):
    """The column as steps, a gap [um] or the list of the items placed at one
    z, each a dict, and the slots with their dicts; the checks that need no
    device are made here."""
    if "along_beam" not in g4setup:
        raise ValueError(f"the g4setup {g4setup.get('name')!r} has no along_beam")
    column = list(g4setup["along_beam"])
    if not column or column[0] != "source":
        raise ValueError("the first item of along_beam must be 'source'")
    check_materials(g4setup)
    check_objects(g4setup)
    table = objects_of(g4setup)
    # "slots": {name: {key: value}} replaces keys of the slot of that name in
    # the column, so that a setting reaches a slot inside the list
    overrides = g4setup.get("slots")
    if overrides is None:
        overrides = {}
    if not isinstance(overrides, Mapping):
        raise ValueError("slots of the g4setup must be a mapping by slot name")
    for name, keys in overrides.items():
        if not isinstance(keys, dict) or "slot" in keys:
            raise ValueError(f"slots.{name} of the g4setup is not an object of the keys of a slot")
    seen: set[str] = set()
    placed_volumes: set[str] = set()
    shell_volumes: set[str] = set()
    steps: list = []
    slots: list = []

    def member(item):
        if isinstance(item, str):
            item = {"object": item}
        if isinstance(item, dict) and item.get("slot") in overrides:
            item = {**item, **overrides[item["slot"]]}
        if not isinstance(item, dict):
            raise ValueError(f"item {item!r} of along_beam is not an object or a slot")
        kind = ("slot" in item) + ("object" in item)
        if kind != 1:
            raise ValueError(
                f"item {item!r} of along_beam is one of an object and a slot"
            )
        known = _SLOT_KEYS if "slot" in item else _OBJECT_KEYS
        if set(item) - known:
            raise ValueError(
                f"item {item!r} of along_beam has keys {sorted(set(item) - known)}"
            )
        name = str(item.get("slot", item.get("object")))
        if "object" in item and name not in table:
            raise ValueError(f"object {name!r} is not in objects")
        if name in seen:
            raise ValueError(f"duplicate {name!r} in along_beam")
        seen.add(name)
        volume = name if "slot" in item else object_volume_name(name)
        placed_volumes.add(volume)
        if "object" in item and table[name]["shape"] == "ellipsoids":
            shell_volumes.update(
                ellipsoid_shell_volume_name(volume, k)
                for k in range(1, len(table[name]["shells"]))
            )
        if "slot" in item:
            facing = item.get("facing", "upstream")
            if facing not in FACINGS:
                raise ValueError(
                    f"slot {name!r} has facing {facing!r}: expected 'upstream' or 'downstream'"
                )
            rotation = item.get("rotation_z", 0)
            if isinstance(rotation, bool) or rotation not in ROTATIONS:
                raise ValueError(
                    f"slot {name!r} has rotation_z {rotation!r}: expected 0, 90, 180 or 270"
                )
            for axis in ("rotation_x", "rotation_y"):
                tilt = item.get(axis, 0)
                if isinstance(tilt, bool) or not isinstance(tilt, (int, float)) or not abs(tilt) < MAX_TILT:
                    raise ValueError(
                        f"slot {name!r} has {axis} {tilt!r}: expected degrees below {MAX_TILT:g} in magnitude"
                    )
            slots.append((len(steps), item))
        return item

    for item in column[1:]:
        if isinstance(item, dict) and "gap" in item:
            if set(item) != {"gap"}:
                raise ValueError(f"item {item!r} of along_beam has keys besides gap")
            if item["gap"] < 0:
                raise ValueError(f"gap must be non-negative, got {item['gap']}")
            steps.append(float(item["gap"]))
        elif isinstance(item, list):
            if not item:
                raise ValueError("a list of items side by side in along_beam is empty")
            steps.append([member(one) for one in item])
        else:
            steps.append([member(item)])
    if placed_volumes & shell_volumes:
        raise ValueError(
            f"along_beam names conflict with ellipsoid shell volumes: {sorted(placed_volumes & shell_volumes)}"
        )
    unknown = set(overrides) - {slot["slot"] for _, slot in slots}
    if unknown:
        raise ValueError(f"slots {sorted(unknown)} of the g4setup are not in along_beam")
    return steps, slots
