"""Where a point of a device lies in a field section, and which physical
electrode it is under.

Device coordinates are in um: the front face of the box is z = 0, the depth
runs along +z, x and y start at the low edges. Node coordinates of a field
section are in cm. See docs/cn/core/device.md.
"""

from __future__ import annotations

import math
from collections.abc import Callable
from dataclasses import dataclass, field
from operator import itemgetter


def mesh_axes(my_d):
    """The device axis that each coordinate of the device's mesh runs along."""
    if my_d.dimension == 1:
        return ("z",)
    if my_d.dimension == 2:
        plugin = (my_d.device_dict.get("mesh") or {}).get("plugin", False)
        return ("x", "y") if plugin else ("z", "x")
    return ("x", "y", "z") if my_d.mesher == "sde" else ("z", "x", "y")


class OutsideSection(ValueError):
    """A point of the device outside the range a placement is valid in."""


@dataclass(frozen=True)
class Repeat:
    """A section repeating along the device axis `axis`: the cell of the
    device that starts at `first_cm`, and every cell a whole number of
    pitches from it, is the cell of the mesh that starts at `origin_cm`."""

    axis: str
    first_cm: float
    pitch_cm: float
    origin_cm: float


@dataclass(frozen=True)
class Placement:
    """A field section placed in a device, u = u0 + B^T (r - r0).

    axes: the device axis of each node column. reference_um: r0, as x, y, z.
    origin_cm: u0, one for each column, zeros when empty. mirrored: the axes
    whose node column runs against the device axis. repeats: the axes along
    which the section repeats; there r0 and u0 are those of the cell that
    holds the point. valid_um: (axis, low, high) of the part of the device
    the placement holds in; the whole device when empty.
    """

    axes: tuple[str, ...]
    reference_um: tuple[float, float, float] = (0.0, 0.0, 0.0)
    origin_cm: tuple[float, ...] = ()
    mirrored: tuple[str, ...] = ()
    repeats: tuple[Repeat, ...] = ()
    valid_um: tuple[tuple[str, float, float], ...] = ()
    _indices: tuple[int, ...] = field(init=False, repr=False, compare=False)
    _signs: tuple[float, ...] = field(init=False, repr=False, compare=False)
    _select: Callable[[tuple[float, float, float]], tuple[float, ...]] = field(
        init=False, repr=False, compare=False
    )
    _moves: tuple[tuple[float, float, float], ...] = field(init=False, repr=False, compare=False)
    _folds: tuple[tuple[int, float, float, float], ...] = field(init=False, repr=False, compare=False)

    def __post_init__(self):
        if len(set(self.axes)) != len(self.axes) or not set(self.axes) <= set("xyz"):
            raise ValueError(f"axes of a section are different ones of x, y, z, not {self.axes}")
        if len(self.reference_um) != 3:
            raise ValueError(f"reference_um {self.reference_um} needs x, y and z")
        if self.origin_cm and len(self.origin_cm) != len(self.axes):
            raise ValueError(f"origin_cm {self.origin_cm} needs one value for each of {self.axes}")
        if not set(self.mirrored) <= set(self.axes):
            raise ValueError(f"mirrored {self.mirrored} names an axis the section {self.axes} has not")
        indices = tuple("xyz".index(axis) for axis in self.axes)
        origin = self.origin_cm or (0.0,) * len(indices)
        signs = tuple(-1.0 if axis in self.mirrored else 1.0 for axis in self.axes)
        moves = tuple(
            (self.reference_um[index] / 1e4, sign, u0)
            for index, sign, u0 in zip(indices, signs, origin)
        )
        folds = []
        for repeat in self.repeats:
            if not (math.isfinite(repeat.pitch_cm) and repeat.pitch_cm > 0):
                raise ValueError(
                    f"the period along {repeat.axis} is a positive length, not {repeat.pitch_cm} cm"
                )
            column = self.axes.index(repeat.axis)
            if moves[column] != (0.0, 1.0, 0.0):
                raise ValueError(
                    f"the section repeats along {repeat.axis}: it takes no reference point, "
                    "origin or mirror of its own along it"
                )
            folds.append((column, repeat.origin_cm, repeat.first_cm, repeat.pitch_cm))
        if len(indices) == 1:
            only = indices[0]

            def select(position):
                return (position[only],)

        else:
            select = itemgetter(*indices)
        # looked up at every step of every carrier: worked out once
        for name, value in (
            ("_indices", indices),
            ("_signs", signs),
            ("_select", select),
            ("_moves", moves if any(move != (0.0, 1.0, 0.0) for move in moves) else ()),
            ("_folds", tuple(folds)),
        ):
            object.__setattr__(self, name, value)

    def section_cm(self, x, y, z, *, repeat=True, point=None):
        """The node coordinates [cm] of the device point x, y, z [cm].
        Without `repeat` a repeating section is not taken back into its cell.
        `point` [cm] is the point the valid range is asked about, when x, y, z
        is that point moved to the electrode whose potential the section
        holds."""
        if self.valid_um:
            self._check_valid((x, y, z) if point is None else point, 1e4)
        return self._coordinates(x, y, z, repeat)

    def _coordinates(self, x, y, z, repeat):
        place = self._select((x, y, z))
        if self._moves:
            place = tuple(u0 + sign * (r - r0) for r, (r0, sign, u0) in zip(place, self._moves))
        if repeat and self._folds:
            folded = list(place)
            for column, origin, first, pitch in self._folds:
                folded[column] = origin + (folded[column] - first) % pitch
            return tuple(folded)
        return place

    def to_section(self, x, y, z, *, repeat=True, offset=(0.0, 0.0)):
        """Node coordinates [cm], checking the device point [um] before shifting it."""
        if self.valid_um:
            self._check_valid((x, y, z), 1.0)
        return self._coordinates((x - offset[0]) / 1e4, (y - offset[1]) / 1e4, z / 1e4, repeat)

    def to_device_um(self, axis, value):
        """Map a section coordinate [um] back to its device axis before repetition."""
        move = self._moves[self.axes.index(axis)] if self._moves and axis in self.axes else None
        if move is None or move == (0.0, 1.0, 0.0):
            return value
        r0, sign, u0 = move
        return (r0 + sign * (value / 1e4 - u0)) * 1e4

    def to_device_vector(self, vector):
        """A vector given along the node columns, as its x, y, z of the
        device: B v. A direction the section has not is zero; `vector` has
        one component for each node column."""
        if len(vector) != len(self._indices):
            raise ValueError(
                f"a vector of the section along {self.axes} has {len(self._indices)} "
                f"components, not {len(vector)}"
            )
        components = [0.0, 0.0, 0.0]
        for index, sign, value in zip(self._indices, self._signs, vector):
            components[index] = sign * value
        return tuple(components)

    def _check_valid(self, position, um_per_unit):
        for axis, low, high in self.valid_um:
            value = position["xyz".index(axis)]
            # a point on an edge may come out one float spacing beyond it
            if not math.nextafter(low / um_per_unit, -math.inf) <= value <= math.nextafter(high / um_per_unit, math.inf):
                x, y, z = (c * um_per_unit for c in position)
                raise OutsideSection(
                    f"x, y, z = {x:.17g}, {y:.17g}, {z:.17g} um is outside the section placed from "
                    f"{low:g} to {high:g} um along {axis}"
                )


@dataclass(frozen=True)
class Electrode:
    """A read-out electrode in the layout of a device, lengths in um.

    name, output: its name and the output that reads it (None when it is not
    read out). cell_x, cell_y: the cell of the array it has to itself, one
    pitch wide; None on a resistive layer, whose electrodes have no cells.
    extent_x, extent_y: how far the device file says the electrode itself
    reaches, None where it does not say; extent_of says what that is,
    "contact window" (the contact the field is solved with), "pad" or "strip"
    (of a resistive layer), None when neither axis is known. The outline of
    the metal is not known from a contact window.
    """

    name: str
    output: str | None
    cell_x: tuple[float, float] | None
    cell_y: tuple[float, float] | None
    extent_x: tuple[float, float] | None = None
    extent_y: tuple[float, float] | None = None
    extent_of: str | None = None


def electrode_names(read_out_contact, read_ele_num):
    """Names of the readout electrodes, in the order of the currents.

    A device that lists every electrode gives their names. One that lists a
    single electrode repeated over strips or pixels gives that name with
    the number of the electrode, counted from 1 like the listed ones.
    """
    if len(read_out_contact) == read_ele_num:
        return [contact["name"] for contact in read_out_contact]
    if len(read_out_contact) == 1:
        return [
            "{}{}".format(read_out_contact[0]["name"], number + 1)
            for number in range(read_ele_num)
        ]
    raise ValueError(
        "{} readout contacts cannot name {} electrodes".format(
            len(read_out_contact), read_ele_num
        )
    )


def first_edge(length, pitch, count):
    """The low edge of the first of `count` cells of width `pitch` centred on
    a device `length` wide, in the unit of the arguments."""
    return (length - count * pitch) / 2


def electrode_under(x, y, my_d):
    """Numbers along x and y of the electrode a position [um] is under."""
    numbers = []
    for here, length, pitch, count in (
        (x, my_d.l_x, my_d.p_x, my_d.x_ele_num), (y, my_d.l_y, my_d.p_y, my_d.y_ele_num)
    ):
        edge = first_edge(length, pitch, count)
        number = math.floor((here - edge) / pitch)
        # the far edge of the last electrode belongs to it
        numbers.append(count - 1 if here == edge + count * pitch else number)
    return numbers


def _contact_windows(my_d, repeated):
    """By the name of a contact, the (low, high) [um] across the section that
    the 2D mesh the device is solved on gives it; none for a mesh that does not say.
    With `repeated`, one listed contact stands for all: the mesh is one pitch
    from 0, and the window is counted from the low edge of a cell."""
    mesh = getattr(my_d, "mesh", None) or {}
    section = mesh.get("2D_mesh")
    if section is None or my_d.dimension != 2 or mesh.get("plugin") or mesh.get("gmsh_mesh"):
        return {}
    if repeated:
        across = [line["pos"] * 1e4 for line in section.get("mesh_line", ()) if line["dir"] == "y"]
        if not across or min(across) != 0 or not math.isclose(max(across), my_d.p_x, rel_tol=1e-6):
            return {}
    contacts = section.get("contact", ())
    names = [contact["name"] for contact in contacts]
    return {
        contact["name"]: (contact["yl"] * 1e4, contact["yh"] * 1e4)
        for contact in contacts
        if names.count(contact["name"]) == 1 and "yl" in contact and "yh" in contact
    }


def physical_electrodes(my_d):
    """The read-out electrodes of a device as they are laid out.

    The table follows current-channel order. A named contact window locates
    its electrode; repeated electrodes follow the cell order. A resistive
    layer is read out on the pads or strips it lists, each over whole RC
    nodes; the RC nodes are the channels of the currents, not electrodes.
    """
    x_first = first_edge(my_d.l_x, my_d.p_x, my_d.x_ele_num)
    y_first = first_edge(my_d.l_y, my_d.p_y, my_d.y_ele_num)

    def along_x(low, high):
        """From the low edge of cell `low` to the high edge of cell `high`."""
        return (x_first + low * my_d.p_x, x_first + (high + 1) * my_d.p_x)

    def along_y(low, high):
        return (y_first + low * my_d.p_y, y_first + (high + 1) * my_d.p_y)

    layer = getattr(my_d, "resistive_layer", None)
    if layer is None:
        names = electrode_names(my_d.read_out_contact, my_d.read_ele_num)
        repeated = len(my_d.read_out_contact) != len(names)
        windows = _contact_windows(my_d, repeated)
        electrodes: list[Electrode] = []
        placed: dict[tuple[int, int], str] = {}
        for number, name in enumerate(names):
            i, j = divmod(number, my_d.y_ele_num)
            contact = my_d.read_out_contact[0 if repeated else number]["name"]
            window = windows.get(contact)
            if window is not None and window[0] > window[1]:
                raise ValueError(f"the contact window of {contact} in {my_d.det_name} has its yl above its yh")
            if not repeated:
                how = f"{name} by its place in read_out_contact"
                if window is not None:
                    i = math.floor((sum(window) / 2 - x_first) / my_d.p_x)
                    how = f"{name} by its contact window"
                if not 0 <= i < my_d.x_ele_num:
                    raise ValueError(
                        f"{how} is in cell {i}, outside the {my_d.x_ele_num} cells of {my_d.det_name} along x"
                    )
                if (i, j) in placed:
                    raise ValueError(f"{placed[i, j]} and {how} are both in cell {i} of {my_d.det_name}")
                placed[i, j] = how
            cell = along_x(i, i)
            if window is not None and repeated:
                window = (cell[0] + window[0], cell[0] + window[1])
            electrodes.append(
                Electrode(
                    name, name, cell, along_y(j, j),
                    extent_x=window, extent_of=None if window is None else "contact window",
                )
            )
        return tuple(electrodes)
    if "pads" in layer:
        return tuple(
            Electrode(name, name, None, None, along_x(*span[:2]), along_y(*span[2:]), "pad")
            for name, span in layer["pads"].items()
        )
    if "strips" in layer:
        return tuple(
            Electrode(name, name, None, None, along_x(*span), along_y(0, my_d.y_ele_num - 1), "strip")
            for name, span in layer["strips"].items()
        )
    raise ValueError(f"the resistive_layer of {my_d.det_name} has neither pads nor strips")
