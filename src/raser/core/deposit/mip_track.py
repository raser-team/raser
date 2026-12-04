"""Deposits of a toy MIP: a straight track with a fixed energy loss per um."""

from __future__ import annotations

import math

from raser.core.seeding import stream

from .deposits import Deposits, EventDeposits
from .along_beam import Layout
from .generation import GENERATED_LIMIT
from .generation import generation
from .ionization import PAIR_ENERGY_EV
from .recording import event_recorded, parse_require

# Electron-hole pairs a MIP creates per um of track.
PAIRS_PER_UM = {"Si": 80.0, "SiC": 55.0}
# Width of the Landau fluctuation of the energy loss [MeV/um].
LANDAU_WIDTH_MEV_PER_UM = {"Si": 2.0e-5, "SiC": 3.2e-5}

_SOURCE_KEYS = {
    "name",
    "kind",
    "description",
    "start",
    "end",
    "position_range_um",
    "direction_sigma_mrad",
    "packets",
    "landau_sampling",
}


def mip_deposits(
    devices,
    layout: Layout,
    source: dict,
    events: int | None,
    max_step: float,
    windows,
    require: str,
    coincidence_window_ns: float | None,
    generated: int | None = None,
    generated_limit: int = GENERATED_LIMIT,
) -> Deposits:
    """Deposits of straight tracks through the devices: `events` recorded
    ones, generated until there are that many, or those recorded of
    `generated` tracks; one of the two is None. More than generated_limit
    tracks for the `events` asked for is an error.

    With one slot, the track runs in the coordinates of its device; only its
    part inside the active volume [0, l_x] x [0, l_y] x [0, l_z] is deposited,
    and a track that does not enter the volume is no hit. Keys of
    source:
        landau_sampling       whether the energy of each deposit fluctuates
        start, end            ends of the track [um]; without them the track
                              goes through the centre from z = 0 to z = l_z
        position_range_um     {"x": [lo, hi], "y": [lo, hi]}: the start is
                              drawn uniformly in it
        direction_sigma_mrad  {"x": sigma, "y": sigma}: the slopes dx/dz and
                              dy/dz are drawn around 0
        packets               number of deposits of a track; without it the
                              track is cut into pieces no longer than
                              max_step [um]
    With a position range or a drawn slope the end follows from the start
    and the slope.

    With more than one slot, the track starts at the source, the origin of
    the Geant4 world of `layout`, and runs along +z with the slopes drawn
    around 0 (direction_sigma_mrad); start, end and position_range_um are
    errors. In each slot it is the part of the track in the active layer,
    cut as above, and the pieces whose middle lies outside the device across
    x and y (outside [0, l_x] x [0, l_y]) are left out.

    All deposits of a track are at time 0. An event is recorded when the
    slots hit (the energy [MeV] of the pieces of the slot above 0 and in its
    window) satisfy `require` (see raser.core.deposit.recording); every slot
    keeps its pieces.
    """
    unknown = sorted(set(source) - _SOURCE_KEYS)
    if unknown:
        raise ValueError(
            f"keys {unknown} of the toy MIP source are not read; "
            f"known: {sorted(_SOURCE_KEYS)}"
        )
    if "landau_sampling" not in source:
        raise ValueError("the toy MIP source must say landau_sampling: true or false")
    slots = list(devices)
    for slot in slots:
        material = devices[slot].material
        if material not in PAIRS_PER_UM:
            raise ValueError(
                f"no toy MIP energy loss for the material {material!r}; "
                f"known: {sorted(PAIRS_PER_UM)}"
            )
    multi = len(slots) > 1
    if multi:
        given = sorted({"start", "end", "position_range_um"} & set(source))
        if given:
            raise ValueError(
                f"keys {given} of the toy MIP source are not read with more than one slot: "
                "the track starts at the source of the g4setup"
            )
    tree = parse_require(require, slots)
    generator = stream("toy_mip")

    recorded: list[EventDeposits] = []
    number = -1
    for number in generation(events, generated, generated_limit, lambda: len(recorded)):
        if multi:
            record = _multi_slot_event(
                number, devices, layout, source, generator, max_step, windows, tree,
                coincidence_window_ns,
            )
        else:
            record = _single_slot_event(
                number, slots[0], devices[slots[0]], source, generator, max_step, windows,
                tree, coincidence_window_ns,
            )
        if record is not None:
            recorded.append(record)
    return Deposits(number + 1, dict(windows), require, coincidence_window_ns, recorded)


def _energies(material, source, generator, count, length):
    """The energies [MeV] of `count` pieces of a track, `length` [um] long.

    The pieces of one track share its total Landau parameters: n independent
    samples of ROOT's Landau add their locations and scales but, because the
    distribution is stable, the sum of n samples also shifts its location by
    the scale times ln(n). Taking the location (m_L - xi_L ln n)/n and the
    scale xi_L/n per piece leaves the total at m_L and xi_L for any n.
    """
    energy_per_um = PAIRS_PER_UM[material] * PAIR_ENERGY_EV[material] * 1.0e-6
    width_per_um = LANDAU_WIDTH_MEV_PER_UM[material]
    total_energy = energy_per_um * length
    total_width = width_per_um * length
    energies = []
    if source["landau_sampling"]:
        location = (total_energy - total_width * math.log(count)) / count
        scale = total_width / count
        for _ in range(count):
            energies.append(max(0.0, generator.Landau(location, scale)))
    else:
        energies.extend([total_energy / count] * count)
    return energies


def _energies_for_lengths(material, source, generator, lengths):
    """The energies [MeV] of pieces with individual lengths ``lengths`` [um].

    When all pieces have equal length, this matches ``_energies`` exactly;
    when lateral clipping shortens boundary pieces, each piece takes location
    and scale proportional to its retained length so the total Landau
    parameters match ``sum(lengths)``.
    """
    energy_per_um = PAIRS_PER_UM[material] * PAIR_ENERGY_EV[material] * 1.0e-6
    width_per_um = LANDAU_WIDTH_MEV_PER_UM[material]
    total_length = sum(lengths)
    if not source["landau_sampling"]:
        return [energy_per_um * seg_len for seg_len in lengths]
    if len(lengths) == 1:
        return [
            max(
                0.0,
                generator.Landau(
                    energy_per_um * total_length, width_per_um * total_length
                ),
            )
        ]
    energies = []
    for seg_len in lengths:
        weight = seg_len / total_length
        location = energy_per_um * seg_len + width_per_um * seg_len * math.log(weight)
        scale = width_per_um * seg_len
        energies.append(max(0.0, generator.Landau(location, scale)))
    return energies


def _earlier_param(t1, s1, t2, s2):
    """Return whether parameter ``(t1, s1)`` precedes ``(t2, s2)`` on ``[0, 1]``."""
    if t1 <= 0.5 and t2 <= 0.5:
        return t1 < t2
    if s1 <= 0.5 and s2 <= 0.5:
        return s1 > s2
    return t1 < t2


def _clip_to_volume(start, end, sizes):
    """The part of the segment from `start` to `end` inside the active volume
    [0, l_x] x [0, l_y] x [0, l_z], or None when it does not enter it.

    A zero-length segment inside the volume is no hit. Endpoints that enter or
    leave through a boundary face are pinned to that exact face coordinate,
    while endpoints already inside the volume are kept untouched.
    """
    if hasattr(sizes, "l_x"):
        sizes = (sizes.l_x, sizes.l_y, sizes.l_z)
    if all(start[axis] == end[axis] for axis in range(3)):
        return None
    t_enter, s_enter, enter_axis, enter_face = 0.0, 1.0, None, 0.0
    t_leave, s_leave, leave_axis, leave_face = 1.0, 0.0, None, 0.0
    for axis, size in enumerate(sizes):
        begin = float(start[axis])
        finish = float(end[axis])
        step = finish - begin
        if step == 0.0:
            if not 0.0 <= begin <= size:
                return None
            continue
        in_face = 0.0 if step > 0.0 else float(size)
        out_face = float(size) if step > 0.0 else 0.0
        if (begin - in_face) * step < 0.0:
            if (finish - in_face) * step <= 0.0:
                return None
            t_low = (in_face - begin) / step
            s_high = (finish - in_face) / step
            if _earlier_param(t_enter, s_enter, t_low, s_high):
                t_enter, s_enter = t_low, s_high
                enter_axis, enter_face = axis, in_face
        if (out_face - finish) * step < 0.0:
            if (begin - out_face) * step >= 0.0:
                return None
            t_high = (out_face - begin) / step
            s_low = (finish - out_face) / step
            if _earlier_param(t_high, s_low, t_leave, s_leave):
                t_leave, s_leave = t_high, s_low
                leave_axis, leave_face = axis, out_face
        if not _earlier_param(t_enter, s_enter, t_leave, s_leave):
            return None
    if not _earlier_param(t_enter, s_enter, t_leave, s_leave):
        return None
    if enter_axis is None:
        first = [float(v) for v in start]
    elif t_enter <= 0.5:
        first = [float(start[i]) + t_enter * (float(end[i]) - float(start[i])) for i in range(3)]
        first[enter_axis] = enter_face
    else:
        first = [float(end[i]) + s_enter * (float(start[i]) - float(end[i])) for i in range(3)]
        first[enter_axis] = enter_face
    if leave_axis is None:
        second = [float(v) for v in end]
    elif s_leave <= 0.5:
        second = [float(end[i]) + s_leave * (float(start[i]) - float(end[i])) for i in range(3)]
        second[leave_axis] = leave_face
    else:
        second = [float(start[i]) + t_leave * (float(end[i]) - float(start[i])) for i in range(3)]
        second[leave_axis] = leave_face
    for point in (first, second):
        for axis, size in enumerate(sizes):
            point[axis] = min(max(point[axis], 0.0), float(size))
    if first == second:
        return None
    return first, second


def _count(source, length, max_step):
    if "packets" in source:
        return int(source["packets"])
    return max(1, math.ceil(length / max_step))


def _single_slot_event(
    number, slot, my_d, source, generator, max_step, windows, tree, coincidence_window_ns
):
    start, end = _track_ends(my_d, source, generator)
    inside = _clip_to_volume(start, end, my_d)
    if inside is None:
        return None
    start, end = inside
    length = math.dist(start, end)
    count = _count(source, length, max_step)
    energies = _energies(my_d.material, source, generator, count, length)
    if not event_recorded(
        tree, [slot], windows, {slot: sum(energies)}, {slot: 0.0}, coincidence_window_ns
    ):
        return None
    fractions = [(k + 0.5) / count for k in range(count)]
    x, y, z = (
        [start[axis] + f * (end[axis] - start[axis]) for f in fractions] for axis in range(3)
    )
    # each piece starts where the one before it ends
    x_start, y_start, z_start = (
        [start[axis] + k / count * (end[axis] - start[axis]) for k in range(count)]
        for axis in range(3)
    )
    return EventDeposits(
        number, [slot] * count, x, y, z, [0.0] * count, energies,
        x_start=x_start, y_start=y_start, z_start=z_start,
    )


def _multi_slot_event(
    number, devices, layout, source, generator, max_step, windows, tree, coincidence_window_ns
):
    slopes = _slopes(source, generator)
    along = math.sqrt(1.0 + slopes[0] ** 2 + slopes[1] ** 2)
    detector: list[str] = []
    columns: dict[str, list[float]] = {name: [] for name in ("x", "y", "z", "t", "e")}
    starts: dict[str, list[float]] = {name: [] for name in ("x", "y", "z")}
    energies, first_times = {}, {}
    for slot, my_d in devices.items():
        placed = layout.slot(slot)
        z_front, z_back = placed.active_z
        length = (z_back - z_front) * along
        count = _count(source, length, max_step)
        sizes = (placed.l_x, placed.l_y, placed.l_z)
        # Clip each candidate segment to the slot's 3D active volume before
        # drawing energies so clipped/discarded boundary segments keep exact
        # in-volume start coordinates and Landau parameters.
        kept = []
        for k in range(count):
            z0 = z_front + k / count * (z_back - z_front)
            z1 = z_front + (k + 1) / count * (z_back - z_front)
            seg_start = placed.to_device(*_point_on_track(slopes, z0))
            seg_end = placed.to_device(*_point_on_track(slopes, z1))
            clipped = _clip_to_volume(seg_start, seg_end, sizes)
            if clipped is None:
                continue
            c_start, c_end = clipped
            seg_len = math.dist(c_start, c_end)
            if seg_len <= 0.0:
                continue
            middle = [0.5 * (c_start[axis] + c_end[axis]) for axis in range(3)]
            kept.append((middle, c_start, seg_len))
        slot_energies = (
            _energies_for_lengths(
                my_d.material, source, generator, [item[2] for item in kept]
            )
            if kept
            else []
        )
        energies[slot] = sum(slot_energies)
        first_times[slot] = 0.0
        for (middle, begin, _), energy in zip(kept, slot_energies):
            detector.append(slot)
            for axis, name in enumerate(("x", "y", "z")):
                columns[name].append(middle[axis])
                starts[name].append(begin[axis])
            columns["t"].append(0.0)
            columns["e"].append(energy)
    if not event_recorded(
        tree, list(devices), windows, energies, first_times, coincidence_window_ns
    ):
        return None
    return EventDeposits(
        number, detector, columns["x"], columns["y"], columns["z"], columns["t"], columns["e"],
        x_start=starts["x"], y_start=starts["y"], z_start=starts["z"],
    )


def _point_on_track(slopes, z):
    return (slopes[0] * z, slopes[1] * z, z)


def _slopes(source: dict, generator) -> list[float]:
    """The slopes dx/dz and dy/dz of a track, drawn around 0 as the
    direction_sigma_mrad of the source says."""
    slopes = [0.0, 0.0]
    if "direction_sigma_mrad" in source:
        for axis, name in enumerate(("x", "y")):
            sigma = source["direction_sigma_mrad"][name] * 1.0e-3
            if sigma > 0:
                slopes[axis] = generator.Gaus(0.0, sigma)
    return slopes


def _track_ends(my_d, source: dict, generator) -> tuple[list[float], list[float]]:
    start = [float(v) for v in source.get("start", [my_d.l_x / 2, my_d.l_y / 2, 0.0])]
    end = [float(v) for v in source.get("end", [my_d.l_x / 2, my_d.l_y / 2, my_d.l_z])]
    drawn = False
    if "position_range_um" in source:
        start[0] = generator.Uniform(*source["position_range_um"]["x"])
        start[1] = generator.Uniform(*source["position_range_um"]["y"])
        drawn = True
    slopes = [0.0, 0.0]
    if "direction_sigma_mrad" in source:
        for axis, name in enumerate(("x", "y")):
            sigma = source["direction_sigma_mrad"][name] * 1.0e-3
            if sigma > 0:
                slopes[axis] = generator.Gaus(0.0, sigma)
                drawn = True
    if drawn:
        end[0] = start[0] + slopes[0] * (end[2] - start[2])
        end[1] = start[1] + slopes[1] * (end[2] - start[2])
    return start, end
