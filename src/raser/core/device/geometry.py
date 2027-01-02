"""Where a point of a device lies in a field section, and which physical
electrode it is under.

Device coordinates are in um: the front face of the box is z = 0, the depth
runs along +z, x and y start at the low edges. Node coordinates of a field
section are in cm. See docs/cn/core/device.md.
"""

from __future__ import annotations

import copy
import math
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from operator import itemgetter
from typing import Any

from .cross_section import coupled_electrodes, front_layers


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
    open_axes: tuple[str, ...] = ()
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
            if axis in self.open_axes:
                inside = low / um_per_unit < value < high / um_per_unit
            else:
                # A point on a closed edge may come out one float spacing beyond it.
                inside = math.nextafter(low / um_per_unit, -math.inf) <= value <= math.nextafter(high / um_per_unit, math.inf)
            if not inside:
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
    ac_pad: str | None = None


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
    rows = layout_rows(my_d)
    if rows:
        x_edge = first_edge(my_d.l_x, my_d.p_x, my_d.x_ele_num)
        x_number = math.floor((x - x_edge) / my_d.p_x)
        if x == x_edge + my_d.x_ele_num * my_d.p_x:
            x_number = my_d.x_ele_num - 1
        y_number = -1
        for index, row in enumerate(rows):
            low, high = row.central_y_um
            if low <= y <= high and row.y_um[0] < y < row.y_um[1]:
                y_number = index
                break
        return [x_number, y_number]
    numbers = []
    for here, length, pitch, count in (
        (x, my_d.l_x, my_d.p_x, my_d.x_ele_num), (y, my_d.l_y, my_d.p_y, my_d.y_ele_num)
    ):
        edge = first_edge(length, pitch, count)
        number = math.floor((here - edge) / pitch)
        # the far edge of the last electrode belongs to it
        numbers.append(count - 1 if here == edge + count * pitch else number)
    return numbers


def channel_names(my_d) -> list[str]:
    """Readout channel names of `my_d` in current-row order."""
    rows = layout_rows(my_d)
    if rows:
        if len(my_d.read_out_contact) != 1:
            raise ValueError(
                f"{my_d.det_name}: multi-row strip layout requires one repeated read_out_contact, "
                f"got {len(my_d.read_out_contact)}"
            )
        prefix = my_d.read_out_contact[0]["name"]
        return [
            f"{row.name}_{prefix}{strip}"
            for row in rows
            for strip in range(1, row.readout_strips + 1)
        ]
    return electrode_names(my_d.read_out_contact, my_d.read_ele_num)


def outside_opening(counts, size_um, radius_um):
    """Cells under one metal surrounding a centred, circular opening."""
    nx, ny = counts
    width, length = size_um
    if not 0 < radius_um <= min(width, length) / 2:
        raise ValueError("electrode_rc: the opening radius must be positive and fit within the electrode")
    cells = frozenset(
        (i, j)
        for i in range(nx)
        for j in range(ny)
        if ((i + 0.5 - nx / 2) * width / nx) ** 2
        + ((j + 0.5 - ny / 2) * length / ny) ** 2 >= radius_um**2
    )
    if not cells or len(cells) == nx * ny:
        raise ValueError("electrode_rc: the grid must resolve both the opening and its metal contact")
    return cells


def validate_electrode_rc(device):
    """Check independent conductor extents and connections in device units."""
    data = device.device_dict
    rc = data["electrode_rc"]
    if not isinstance(rc, dict) or not rc or "resistive_layer" in data or device.direct_edep:
        raise ValueError("electrode_rc requires independent signal electrodes without resistive_layer")

    def positive(block, key):
        x = block.get(key)
        if type(x) not in (int, float) or not math.isfinite(x) or x <= 0:
            raise ValueError(f"electrode_rc requires a finite positive {key}")

    if "capacitance_pF" in data:
        positive(data, "capacitance_pF")
    for pitch in (device.p_x, device.p_y):
        if type(pitch) not in (int, float) or not math.isfinite(pitch) or pitch <= 0:
            raise ValueError("electrode_rc needs finite positive cell dimensions")
    if device.is_strip:
        if set(rc) - {"segments", "y_um", "implant_resistance_ohm_per_cm", "bias_end", "readout_end"}:
            raise ValueError("electrode_rc: strips take segments along y, not a sheet grid")
        if type(rc.get("segments")) is not int or rc["segments"] < 1:
            raise ValueError("electrode_rc.segments must be a positive integer")
        positive(data, "metal_resistance_ohm_per_cm")
        if rc.get("readout_end") not in ("low", "high"):
            raise ValueError("electrode_rc.readout_end must be low or high")
        separate = "implant_resistance_ohm_per_cm" in rc or data.get("coupling_capacitance_pF") is not None
        if "cross_section" in data:
            readouts = {e["name"] for e in device.read_out_contact}
            if coupled_electrodes(data):
                separate = True
            elif separate and any(layer.electrode in readouts for layer in front_layers(data)):
                raise ValueError("electrode_rc: metal touching the implant cannot be a separate readout")
        if separate:
            positive(rc, "implant_resistance_ohm_per_cm")
        if data.get("coupling_capacitance_pF") is not None:
            positive(data, "coupling_capacitance_pF")
        if separate or "bias_end" in rc or data.get("bias_resistance_ohm") is not None:
            positive(data, "bias_resistance_ohm")
            if rc.get("bias_end") not in ("low", "high"):
                raise ValueError("electrode_rc.bias_end must be low or high")
        bounds = [row.y_um for row in layout_rows(device)] or [(0, device.l_y)]
        spans = rc.get("y_um")
        if not isinstance(spans, list) or len(spans) != len(bounds):
            raise ValueError("electrode_rc.y_um needs one [low, high] interval per row")
        previous = -math.inf
        for span, (low, high) in zip(spans, bounds, strict=True):
            if (not isinstance(span, list) or len(span) != 2
                    or any(type(v) not in (int, float) or not math.isfinite(v) for v in span)
                    or not low <= span[0] < span[1] <= high or span[0] <= previous
                    or not math.isclose(span[1] - span[0], spans[0][1] - spans[0][0])):
                raise ValueError("electrode_rc.y_um needs disjoint equal lengths inside the rows")
            previous = span[1]
        return

    if set(rc) - {"grid", "sheet_resistance", "contact", "opening_radius_um"} or any(
        data.get(k) is not None for k in ("metal_resistance_ohm_per_cm", "bias_resistance_ohm", "coupling_capacitance_pF")
    ):
        raise ValueError("electrode_rc: a directly read grid cannot use strip parameters")
    positive(rc, "sheet_resistance")
    grid = rc.get("grid")
    if not isinstance(grid, list) or len(grid) != 2 or any(type(n) is not int or n < 1 for n in grid):
        raise ValueError("electrode_rc.grid needs two positive integers")
    if ("contact" in rc) == ("opening_radius_um" in rc):
        raise ValueError("electrode_rc needs exactly one of contact and opening_radius_um")
    if "contact" in rc:
        span = rc["contact"]
        if (not isinstance(span, list) or len(span) != 4 or any(type(i) is not int for i in span)
                or not (0 <= span[0] <= span[1] < grid[0] and 0 <= span[2] <= span[3] < grid[1])):
            raise ValueError("electrode_rc.contact needs [x_first, x_last, y_first, y_last] inside grid")
    else:
        positive(rc, "opening_radius_um")
        outside_opening(grid, (device.p_x, device.p_y), rc["opening_radius_um"])


def sites_per_electrode(device):
    rc = getattr(device, "electrode_rc", None)
    if rc is None:
        return 1
    return rc["segments"] + 1 if device.is_strip else math.prod(rc["grid"])


def source_names(electrode, count):
    """One current input per site, including those on a common contact."""
    return [f"{electrode}_rc{k}" for k in range(count)]


def current_channels(device):
    names = channel_names(device)
    if getattr(device, "electrode_rc", None) is None:
        return names
    count = sites_per_electrode(device)
    return [source for name in names for source in source_names(name, count)]


def strip_channels_by_x(device):
    """Channel indices in increasing x within a row of independent strips."""
    columns = range(device.x_ele_num)
    if len(device.read_out_contact) == 1:
        return columns
    electrodes = physical_electrodes(device)
    return sorted(columns, key=lambda i: electrodes[i].cell_x)


def channel_index(x_index: int, y_index: int, my_d) -> int:
    """Index into the currents array for electrode cell `(x_index, y_index)`."""
    if layout_rows(my_d):
        if not (0 <= x_index < my_d.x_ele_num and 0 <= y_index < my_d.y_ele_num):
            raise IndexError(f"outside readout rows: strip={x_index}, row={y_index}")
        return y_index * my_d.x_ele_num + x_index
    return x_index * my_d.y_ele_num + y_index


@dataclass(frozen=True)
class StripRow:
    """One strip row in a multi-row sensor layout, lengths in um."""

    name: str
    y_um: tuple[float, float]
    central_y_um: tuple[float, float]
    readout_strips: int
    field_shaping_left: int = 0
    field_shaping_right: int = 0
    field_shaping_ac_pad: str | None = None


def _require_boolean_flags(**flags: object) -> None:
    for name, value in flags.items():
        if not isinstance(value, bool):
            raise ValueError(f"{name} must be a boolean, got {value!r}")


def _check_region_evidence(name: str, evidence: str) -> None:
    if not isinstance(evidence, str) or evidence not in ("direct", "predecessor_inheritance"):
        raise ValueError(
            f"{name}: evidence must explicitly be 'direct' or 'predecessor_inheritance', got {evidence!r}"
        )


@dataclass(frozen=True)
class InterRowRegion:
    """One row boundary. All distances are in um."""

    name: str
    kind: str
    center_y_um: float
    evidence: str
    standalone: bool
    mirror_proven: bool
    has_bias_rail: bool | None = None
    has_resistors: bool | None = None
    staggered_ac_pads: bool | None = None
    implant_gap_um: float | None = None
    tip_to_near_ac_pad_um: float | None = None
    near_ac_pad_from_center_um: float | None = None
    far_ac_pad_from_center_um: float | None = None
    provenance: str = ""

    def __post_init__(self) -> None:
        _check_region_evidence(self.name, self.evidence)
        _require_boolean_flags(standalone=self.standalone, mirror_proven=self.mirror_proven)
        if self.kind in ("unresolved", "nominal_partition"):
            if (not self.standalone or self.mirror_proven or any(value is not None for value in (
                self.has_bias_rail, self.has_resistors, self.staggered_ac_pads,
                self.implant_gap_um, self.tip_to_near_ac_pad_um, self.near_ac_pad_from_center_um,
                self.far_ac_pad_from_center_um,
            ))):
                raise ValueError(f"{self.name}: unresolved boundary cannot supply pad offsets or symmetry")
            return
        _require_boolean_flags(
            has_bias_rail=self.has_bias_rail, has_resistors=self.has_resistors,
            staggered_ac_pads=self.staggered_ac_pads,
        )

    def setback(self, spacing: float, half_pad: float) -> float:
        """Distance to the outside of the last pad, without placing a local field."""
        near = _distance(self.near_ac_pad_from_center_um)
        if self.has_bias_rail:
            if not self.standalone or not self.has_resistors or self.mirror_proven or self.kind != "central_bias_rail":
                raise ValueError(f"{self.name}: a bias rail requires a separate non-mirrored region")
        elif (self.kind != "no_bias_rail" or self.has_resistors or not self.mirror_proven
              or self.standalone or not self.staggered_ac_pads
              or near != _distance(self.implant_gap_um) / 2 + _distance(self.tip_to_near_ac_pad_um)
              or self.far_ac_pad_from_center_um != near + spacing):
            raise ValueError(f"{self.name}: unproven symmetry or inconsistent rail-free pad offsets")
        return near + spacing + half_pad


def _distance(value) -> float:
    if type(value) not in (int, float) or not math.isfinite(value) or value <= 0:
        raise ValueError("pad offsets and dimensions must be finite positive lengths in um")
    return float(value)


def inter_row_regions(my_d) -> tuple[InterRowRegion, ...]:
    """Check source and permission before interpreting any dimensions."""
    layout = _layout(my_d)
    allowed = layout.get("allow_predecessor_inheritance", False)
    _require_boolean_flags(allow_predecessor_inheritance=allowed)
    regions = []
    for entry in layout.get("inter_row_regions", ()):
        name, evidence = entry["name"], entry.get("evidence")
        _check_region_evidence(name, evidence)
        if evidence == "predecessor_inheritance" and not allowed:
            raise ValueError(f"{name}: inherited dimensions require explicit allow_predecessor_inheritance=true")
        try:
            regions.append(InterRowRegion(**entry))
        except TypeError as exc:
            raise ValueError(f"{name}: invalid inter-row definition: {exc}") from exc
    return tuple(regions)


def _layout(device):
    raw = device if isinstance(device, Mapping) else getattr(device, "device_dict", None)
    if not isinstance(raw, Mapping):
        return {}
    return raw.get("layout") or {}


def layout_rows(my_d) -> tuple[StripRow, ...]:
    """Rows for channel routing and field placement, empty without a layout."""
    layout = _layout(my_d)
    if not layout:
        return ()
    raw_rows = layout.get("rows")
    if not raw_rows:
        raise ValueError("multi-row strips require layout.rows")
    regions = inter_row_regions(my_d)
    if len(regions) != len(raw_rows) - 1:
        raise ValueError("each pair of rows needs an inter-row region")
    for below, above, region in zip(raw_rows[:-1], raw_rows[1:], regions, strict=True):
        if (region.name != below["ends"][1] + "/" + above["ends"][0]
                or region.center_y_um != below["y_um"][1] or region.center_y_um != above["y_um"][0]):
            raise ValueError(f"{region.name}: inter-row boundary disagrees with row endpoints")

    # Nominal row boundaries select a channel, not a physical pad or implant.
    nominal = any(r.kind == "nominal_partition" for r in regions)
    margins: list[float | None] = [None] * (len(raw_rows) + 1)
    if nominal:
        if any(r.kind != "nominal_partition" for r in regions) or "outer_near_pad_um" in layout:
            raise ValueError("nominal_partition requires all interfaces and no outer pad offset")
    elif any(r.kind != "unresolved" for r in regions):
        spacing = _distance(layout["pad_spacing_um"])
        half_pad = _distance(layout["ac_pad_um"][1]) / 2
        margins[0] = margins[-1] = _distance(layout["outer_near_pad_um"]) + spacing + half_pad
        for i, region in enumerate(regions, 1):
            if region.kind != "unresolved":
                margins[i] = region.setback(spacing, half_pad)

    rows = []
    for index, entry in enumerate(raw_rows):
        low, high = entry["y_um"]
        before, after = margins[index:index + 2]
        if nominal:
            first, last = low, high
        elif before is None or after is None:
            first = last = (low + high) / 2
        else:
            first, last = low + before, high - after
            if not low < first < last < high:
                raise ValueError(f"{entry['name']}: invalid central strip coverage")
        fs = entry.get("field_shaping_strips", {})
        left, right, pad = fs.get("left", 0), fs.get("right", 0), fs.get("ac_pad")
        if any(type(n) is not int or n < 0 for n in (left, right)):
            raise ValueError("field_shaping_strips counts must be non-negative integers")
        if (left or right) and (not isinstance(pad, str) or not pad.strip()):
            raise ValueError("field_shaping_strips require an ac_pad connection")
        rows.append(StripRow(
            name=entry["name"], y_um=(low, high), central_y_um=(first, last),
            readout_strips=entry["readout_strips"], field_shaping_left=left,
            field_shaping_right=right, field_shaping_ac_pad=pad,
        ))
    return tuple(rows)


def central_section_depth_um(my_d) -> float | None:
    """Depth [um] of `layout.sections.central`, or None when not declared."""
    device_dict = getattr(my_d, "device_dict", None)
    if not isinstance(device_dict, dict):
        return None
    central = ((device_dict.get("layout") or {}).get("sections") or {}).get("central")
    if not isinstance(central, dict) or "depth_um" not in central:
        return None
    return float(central["depth_um"])


def central_section_placements(my_d) -> dict[str, Placement]:
    """Per-row `Placement` objects for a multi-row device's central 2D section.

    Each placement repeats along `x` at `p_x` strictly over the row's readout
    strips (excluding outer field-shaping strips and outer margins), covers the
    row's `central_y_um` span, and confines `z` to `[0, depth_um]` (distinct from `l_z`).
    """
    rows = layout_rows(my_d)
    if not rows:
        raise ValueError(f"{my_d.det_name}: has no layout.rows for central section placements")
    shared_central_section_name(my_d.device_dict)
    depth_um = central_section_depth_um(my_d)
    if depth_um is None:
        depth_um = float(my_d.l_z)
    axes = mesh_axes(my_d)
    pitch_um = float(my_d.p_x)
    placements: dict[str, Placement] = {}
    for row in rows:
        x_low = first_edge(float(my_d.l_x), pitch_um, row.readout_strips)
        x_high = x_low + row.readout_strips * pitch_um
        y_low, y_high = row.central_y_um
        placements[row.name] = Placement(
            axes=axes,
            repeats=(Repeat("x", x_low / 1e4, pitch_um / 1e4, 0.0),),
            valid_um=(("x", x_low, x_high), ("y", y_low, y_high), ("z", 0.0, depth_um)),
            open_axes=("y",) if row.central_y_um == row.y_um else (),
        )
    return placements


def shared_central_section_name(device_dict: Mapping[str, Any]) -> str | None:
    """Canonical section name when `device_dict` declares a reusable central section."""
    central = ((device_dict.get("layout") or {}).get("sections") or {}).get("central")
    if not isinstance(central, dict):
        return None
    name = central.get("name")
    if not isinstance(name, str) or not name.strip() or name.strip() in (".", "..") or "/" in name:
        raise ValueError("layout.sections.central.name must be a non-empty string")
    if extra := central.keys() - {"name", "depth_um", "translation_invariant_axis"}:
        raise ValueError(f"unsupported central section conditions {sorted(extra)}: only translation is proven")
    if central.get("translation_invariant_axis") != "y":
        raise ValueError(f"{name}: shared central section requires translation_invariant_axis='y'")
    return name.strip()


def section_solve_device(
    device_dict: Mapping[str, Any],
    *,
    voltage: float | None = None,
    irradiation_flux: float | None = None,
) -> dict[str, Any]:
    """Canonicalize a device dict to its translation-invariant central section for solving.

    Devices without `layout.sections.central` are returned unchanged (as a copy).
    For devices declaring a translation-invariant central section along `y`, the
    device name, semiconductor region name, whole-die envelope, row count, and
    strip length (`area_factor`) are normalized to the section's own geometry so
    different layouts share one field node whenever
    geometry, material, temperature, irradiation, bias, and port conditions match.
    """
    central = ((device_dict.get("layout") or {}).get("sections") or {}).get("central")
    if not isinstance(central, dict):
        return dict(device_dict)
    section_name = shared_central_section_name(device_dict)
    assert section_name is not None
    depth_um = float(central["depth_um"])
    if not (math.isfinite(depth_um) and 0 < depth_um <= float(device_dict["l_z"])):
        raise ValueError(
            f"{device_dict.get('det_name')}: central section depth_um={depth_um:g} must satisfy "
            f"0 < depth_um <= l_z ({device_dict['l_z']})"
        )

    rows = layout_rows(device_dict)
    old_name = str(device_dict["det_name"])
    canonical = copy.deepcopy(dict(device_dict))
    canonical.pop("layout", None)
    canonical.pop("electrode_rc", None)
    canonical.pop("comment", None)
    canonical["det_name"] = section_name
    canonical["l_x"] = float(canonical["p_x"])
    canonical["l_y"] = 10000.0  # 1 cm unit out-of-plane length
    canonical["l_z"] = depth_um
    canonical["area_factor"] = 1.0  # per-cm unit length for translation-invariant 2D section
    if len(canonical.get("read_out_contact", ())) == 1 and int(canonical.get("read_ele_num", 1)) > 1:
        # Row-of-cells weighting field depends only on repeated-readout mode, not total strip count.
        canonical["read_ele_num"] = rows[0].readout_strips

    if voltage is not None and "bias" in canonical:
        canonical["bias"]["voltage"] = float(voltage)
    if irradiation_flux is not None and "defect" in canonical:
        canonical["defect"]["irradiation_flux"] = float(irradiation_flux)

    mesh = canonical.get("mesh")
    if isinstance(mesh, dict):
        for block_name in ("1D_mesh", "2D_mesh", "3D_mesh", "gmsh_mesh"):
            block = mesh.get(block_name)
            if not isinstance(block, dict):
                continue
            for region in block.get("region", ()):
                if region.get("region") == old_name:
                    region["region"] = section_name
            for contact in block.get("contact", ()):
                if contact.get("region") == old_name:
                    contact["region"] = section_name
            for interface in block.get("interface", ()):
                for key in ("region0", "region1"):
                    if interface.get(key) == old_name:
                        interface[key] = section_name
    return canonical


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


def _rc_span(value, count: int, kind: str, name: str, det_name: str) -> tuple[int, ...]:
    if (
        not isinstance(value, (list, tuple))
        or len(value) != count
        or any(isinstance(index, bool) or not isinstance(index, int) for index in value)
    ):
        raise ValueError(
            f"{kind} {name} of {det_name} needs {count} integer RC node indices, not {value!r}"
        )
    return tuple(value)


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
        rows = layout_rows(my_d)
        if rows:
            if len(my_d.read_out_contact) != 1:
                raise ValueError(
                    f"{my_d.det_name}: multi-row strip layout requires one repeated read_out_contact"
                )
            contact_name = my_d.read_out_contact[0]["name"]
            windows = _contact_windows(my_d, repeated=True)
            window = windows.get(contact_name)
            if window is not None and window[0] > window[1]:
                raise ValueError(
                    f"the contact window of {contact_name} in {my_d.det_name} has its yl above its yh"
                )
            extent_of = None if window is None else "contact window"
            electrodes: list[Electrode] = []
            pad: str | None
            for row in rows:
                for strip in range(-row.field_shaping_left, row.readout_strips + row.field_shaping_right):
                    cell = along_x(strip, strip)
                    extent = None if window is None else (cell[0] + window[0], cell[0] + window[1])
                    if 0 <= strip < row.readout_strips:
                        name = f"{row.name}_{contact_name}{strip + 1}"
                        output = pad = name
                    else:
                        name = f"{row.name}_fs_left" if strip < 0 else f"{row.name}_fs_right"
                        distance = -strip if strip < 0 else strip - row.readout_strips + 1
                        if distance > 1:
                            name += str(distance)
                        output, pad = None, row.field_shaping_ac_pad
                    electrodes.append(Electrode(name, output, cell, row.y_um, extent, None, extent_of, pad))
            return tuple(electrodes)
        names = electrode_names(my_d.read_out_contact, my_d.read_ele_num)
        repeated = len(my_d.read_out_contact) != len(names)
        windows = _contact_windows(my_d, repeated)
        electrodes = []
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
    has_pads, has_strips = "pads" in layer, "strips" in layer
    if has_pads and has_strips:
        raise ValueError(f"the resistive_layer of {my_d.det_name} has both pads and strips")
    if has_pads:
        pads = layer["pads"]
        if not isinstance(pads, Mapping):
            raise ValueError(f"resistive_layer.pads of {my_d.det_name} must be a mapping")
        placed_pads: list[tuple[str, tuple[int, int, int, int]]] = []
        electrodes = []
        for name, raw_span in pads.items():
            x0, x1, y0, y1 = _rc_span(raw_span, 4, "pad", name, my_d.det_name)
            if x0 > x1 or y0 > y1:
                raise ValueError(
                    f"pad {name} of {my_d.det_name} ends before it starts: "
                    f"{x0} to {x1} by {y0} to {y1}"
                )
            if not (0 <= x0 and x1 < my_d.x_ele_num and 0 <= y0 and y1 < my_d.y_ele_num):
                raise ValueError(
                    f"pad {name} of {my_d.det_name} covers RC nodes {x0} to {x1} by {y0} to {y1}, "
                    f"outside the {my_d.x_ele_num} by {my_d.y_ele_num} RC nodes"
                )
            for other, (ox0, ox1, oy0, oy1) in placed_pads:
                if x0 <= ox1 and ox0 <= x1 and y0 <= oy1 and oy0 <= y1:
                    raise ValueError(
                        f"pads {other} and {name} of {my_d.det_name} both cover RC node "
                        f"({max(x0, ox0)}, {max(y0, oy0)})"
                    )
            placed_pads.append((name, (x0, x1, y0, y1)))
            electrodes.append(
                Electrode(name, name, None, None, along_x(x0, x1), along_y(y0, y1), "pad")
            )
        return tuple(electrodes)
    if has_strips:
        strips = layer["strips"]
        if not isinstance(strips, Mapping):
            raise ValueError(f"resistive_layer.strips of {my_d.det_name} must be a mapping")
        placed_strips: list[tuple[str, tuple[int, int]]] = []
        electrodes = []
        for name, raw_span in strips.items():
            first, last = _rc_span(raw_span, 2, "strip", name, my_d.det_name)
            if first > last:
                raise ValueError(
                    f"strip {name} of {my_d.det_name} ends before it starts: {first} to {last}"
                )
            if not (0 <= first and last < my_d.x_ele_num):
                raise ValueError(
                    f"strip {name} of {my_d.det_name} covers RC nodes {first} to {last}, "
                    f"outside the {my_d.x_ele_num} RC nodes"
                )
            for other, (o_first, o_last) in placed_strips:
                if first <= o_last and o_first <= last:
                    raise ValueError(
                        f"strips {other} and {name} of {my_d.det_name} both cover RC node "
                        f"{max(first, o_first)}"
                    )
            placed_strips.append((name, (first, last)))
            electrodes.append(
                Electrode(
                    name,
                    name,
                    None,
                    None,
                    along_x(first, last),
                    along_y(0, my_d.y_ele_num - 1),
                    "strip",
                )
            )
        return tuple(electrodes)
    raise ValueError(f"the resistive_layer of {my_d.det_name} has neither pads nor strips")
